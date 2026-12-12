import Foundation
import CoreLocation

enum APIError: Error, LocalizedError, Sendable {
    case limited(limit: Int, unlock: Bool)
    case server(String, status: Int)
    case noParcel(String, tried: [Tried])
    case stream(String)

    var errorDescription: String? {
        switch self {
        case .limited(let limit, _): "This address has used its \(limit) requests for the last 10 minutes."
        case .server(let msg, _): msg
        case .noParcel(let msg, _): msg
        case .stream(let msg): msg
        }
    }
}

/// Talks to the Parcel Explorer server. Cookies (the rate-limit unlock) live in
/// the shared cookie store, so they survive relaunches.
final class APIClient: Sendable {
    let base: URL
    private let session: URLSession
    private let decoder = JSONDecoder()

    init(base: URL) {
        self.base = base
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.timeoutIntervalForRequest = 90
        cfg.timeoutIntervalForResource = 300
        session = URLSession(configuration: cfg)
    }

    func url(_ path: String, _ query: [String: String] = [:]) -> URL {
        var c = URLComponents(url: base.appending(path: path.hasPrefix("/") ? String(path.dropFirst()) : path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { c.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
        return c.url!
    }

    // MARK: Plain JSON

    private func request(_ path: String, query: [String: String] = [:], body: (any Encodable)? = nil) throws -> URLRequest {
        var req = URLRequest(url: url(path, query))
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONEncoder().encode(AnyEncodable(body))
        }
        return req
    }

    private func check(_ data: Data, _ response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) else { return }
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        let msg = obj?["error"] as? String ?? "HTTP \(http.statusCode)"
        if http.statusCode == 429, obj?["limited"] as? Bool == true {
            throw APIError.limited(limit: obj?["limit"] as? Int ?? 0, unlock: obj?["unlock"] as? Bool ?? false)
        }
        if http.statusCode == 404, let triedRaw = obj?["tried"], let triedData = try? JSONSerialization.data(withJSONObject: triedRaw),
           let tried = try? decoder.decode([Tried].self, from: triedData) {
            throw APIError.noParcel(msg, tried: tried)
        }
        throw APIError.server(msg, status: http.statusCode)
    }

    private func get<T: Decodable>(_ type: T.Type, _ path: String, query: [String: String] = [:], body: (any Encodable)? = nil) async throws -> T {
        let (data, response) = try await session.data(for: request(path, query: query, body: body))
        try check(data, response)
        return try decoder.decode(T.self, from: data)
    }

    func sources() async throws -> SourcesResponse { try await get(SourcesResponse.self, "api/sources") }

    func parcel(at c: CLLocationCoordinate2D) async throws -> ParcelResponse {
        try await get(ParcelResponse.self, "api/parcel", query: ["lat": String(c.latitude), "lng": String(c.longitude)])
    }

    func search(_ q: String) async throws -> [SearchHit] {
        try await get(SearchResponse.self, "api/search", query: ["q": q]).results
    }

    func imagery(at c: CLLocationCoordinate2D) async throws -> [ImageryLayer] {
        try await get(ImageryResponse.self, "api/imagery", query: ["lat": String(c.latitude), "lng": String(c.longitude)]).layers
    }

    func incidents(for rec: ParcelRecord, days: Int = 365) async throws -> CallsResult {
        struct Body: Encodable { var parcel: ParcelRecord; var days: Int }
        return try await get(CallsResult.self, "api/incidents", body: Body(parcel: rec, days: days))
    }

    func news(for rec: ParcelRecord, q: String?) async throws -> NewsResult {
        try await get(NewsResult.self, "api/news", body: NewsBody(parcel: rec, q: q))
    }

    func logo(name: String, state: String?) async throws -> LogoResult {
        var q = ["name": name]
        if let state { q["state"] = state }
        return try await get(LogoResult.self, "api/owner/logo", query: q)
    }

    func unlock(password: String) async throws {
        struct Body: Encodable { var password: String }
        struct Reply: Decodable { var ok: Bool? }
        _ = try await get(Reply.self, "api/unlock", body: Body(password: password))
    }

    // MARK: NDJSON streams

    private struct StreamLine<T: Decodable>: Decodable { var progress: Progress?; var result: T?; var error: String? }

    private func stream<T: Decodable & Sendable>(_ type: T.Type, _ path: String, query: [String: String] = [:], body: (any Encodable)? = nil,
                                                 progress: @escaping @Sendable (Progress) -> Void) async throws -> T {
        let (bytes, response) = try await session.bytes(for: request(path, query: query, body: body))
        if let http = response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
            var data = Data()
            for try await b in bytes { data.append(b) }
            try check(data, response)
        }
        var result: T?
        var error: String?
        for try await line in bytes.lines {
            guard let data = line.data(using: .utf8), !line.isEmpty else { continue }
            guard let msg = try? decoder.decode(StreamLine<T>.self, from: data) else { continue }
            if let p = msg.progress { progress(p) }
            if let r = msg.result { result = r }
            if let e = msg.error { error = e }
        }
        if let error { throw APIError.stream(error) }
        guard let result else { throw APIError.stream("The server closed the connection before finishing.") }
        return result
    }

    func details(source: String, id: String, progress: @escaping @Sendable (Progress) -> Void) async throws -> Details {
        try await stream(Details.self, "api/parcel/details/stream", query: ["source": source, "id": id], progress: progress)
    }

    func score(for rec: ParcelRecord, newsQuery: String?, progress: @escaping @Sendable (Progress) -> Void) async throws -> Score {
        try await stream(Score.self, "api/parcel/score/stream", body: ScoreBody(parcel: rec, newsQuery: newsQuery), progress: progress)
    }

    // MARK: Image URLs

    func photoFetchURL(source: String, photo: String) -> URL { url("api/photos/fetch", ["source": source, "url": photo]) }
    func streetViewURL(_ c: CLLocationCoordinate2D) -> URL { url("api/photos/streetview", ["lat": String(c.latitude), "lng": String(c.longitude)]) }
    func logoImageURL(_ relative: String) -> URL? {
        if relative.hasPrefix("http") { return URL(string: relative) }
        return URL(string: relative, relativeTo: base)?.absoluteURL
    }
    func aerialURL(for rec: ParcelRecord) -> URL? {
        guard let r = rec.region else { return nil }
        let latPad = max(r.span.latitudeDelta * 1.8, 0.0013), lngPad = max(r.span.longitudeDelta * 1.8, 0.0027)
        let w = r.center.longitude - lngPad / 2, e = r.center.longitude + lngPad / 2
        let s = r.center.latitude - latPad / 2, n = r.center.latitude + latPad / 2
        return URL(string: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export?bbox=\(w),\(s),\(e),\(n)&bboxSR=4326&imageSR=3857&size=640,400&format=jpg&f=image")
    }
}

private struct NewsBody: Encodable { var parcel: ParcelRecord; var q: String? }
private struct ScoreBody: Encodable { var parcel: ParcelRecord; var newsQuery: String? }
private struct AnyEncodable: Encodable {
    let value: any Encodable
    init(_ value: any Encodable) { self.value = value }
    func encode(to encoder: Encoder) throws { try value.encode(to: encoder) }
}
