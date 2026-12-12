import Foundation
import CoreLocation
import MapKit

struct WebLink: Codable, Hashable, Sendable { var label: String; var url: String }

struct SourceInfo: Codable, Hashable, Sendable {
    var id: String
    var name: String
    var attribution: String?
    var homepage: String?
    var detailsIdField: String?
}

struct PublicSource: Codable, Identifiable, Hashable, Sendable {
    var id: String
    var name: String
    var bbox: [Double]?
    var attribution: String?
    var homepage: String?
    var apnField: String?
    var detailsIdField: String?
}

struct Capabilities: Codable, Hashable, Sendable {
    var streetview = false, regrid = false, vision = false
    var rateLimit = 0
    var unlock = false, unlocked = false
}

struct SourcesResponse: Codable, Sendable { var sources: [PublicSource]; var capabilities: Capabilities }

struct SearchHit: Codable, Identifiable, Hashable, Sendable {
    var label: String; var lat: Double; var lng: Double; var type: String?
    var id: String { "\(lat),\(lng),\(label)" }
    var coordinate: CLLocationCoordinate2D { .init(latitude: lat, longitude: lng) }
}
struct SearchResponse: Codable, Sendable { var results: [SearchHit] }

/// One parcel as the server returns it. Values stay loosely typed.
struct ParcelRecord: Codable, Hashable, Sendable {
    var source: SourceInfo
    var summary: [String: JSONValue] = [:]
    var attributes: [String: JSONValue] = [:]
    var aliases: [String: String] = [:]
    var geometry: JSONValue?
    var links: [WebLink] = []
    var photos: [WebLink] = []

    var title: String {
        if let a = summary["address"]?.display, !a.isEmpty { return a }
        if let apn = summary["apn"]?.display, !apn.isEmpty { return "Parcel \(apn)" }
        return "Parcel"
    }
    var apn: String? { summary["apn"]?.display.nilIfEmpty }
    var owner: String? { summary["owner"]?.display.nilIfEmpty }
    var detailsId: String? {
        guard let f = source.detailsIdField, let v = attributes[f], !v.isEmpty else { return nil }
        return v.display
    }

    /// Exterior rings (and holes) as coordinates, from the GeoJSON geometry.
    var rings: [[CLLocationCoordinate2D]] {
        guard let g = geometry?.objectValue, let type = g["type"]?.stringValue, let coords = g["coordinates"] else { return [] }
        func ring(_ v: JSONValue) -> [CLLocationCoordinate2D] {
            (v.arrayValue ?? []).compactMap { p in
                guard let xy = p.arrayValue, xy.count >= 2, let x = xy[0].doubleValue, let y = xy[1].doubleValue else { return nil }
                return CLLocationCoordinate2D(latitude: y, longitude: x)
            }
        }
        switch type {
        case "Polygon": return [ring(coords.arrayValue?.first ?? .null)]
        case "MultiPolygon": return (coords.arrayValue ?? []).compactMap { $0.arrayValue?.first }.map(ring)
        default: return []
        }
    }
    var allPoints: [CLLocationCoordinate2D] {
        let r = rings.flatMap { $0 }
        if !r.isEmpty { return r }
        if let g = geometry?.objectValue, g["type"]?.stringValue == "Point", let xy = g["coordinates"]?.arrayValue, xy.count >= 2,
           let x = xy[0].doubleValue, let y = xy[1].doubleValue { return [CLLocationCoordinate2D(latitude: y, longitude: x)] }
        return []
    }
    var region: MKCoordinateRegion? {
        let pts = allPoints
        guard let first = pts.first else { return nil }
        var minLat = first.latitude, maxLat = first.latitude, minLng = first.longitude, maxLng = first.longitude
        for p in pts { minLat = min(minLat, p.latitude); maxLat = max(maxLat, p.latitude); minLng = min(minLng, p.longitude); maxLng = max(maxLng, p.longitude) }
        return MKCoordinateRegion(center: .init(latitude: (minLat + maxLat) / 2, longitude: (minLng + maxLng) / 2),
                                  span: .init(latitudeDelta: max(maxLat - minLat, 0.0003), longitudeDelta: max(maxLng - minLng, 0.0003)))
    }
    var center: CLLocationCoordinate2D? { region?.center }

    /// Key facts in the order the web app shows them.
    static let factLabels: [(String, String)] = [
        ("owner", "Owner"), ("apn", "Parcel number"), ("county", "County"), ("landUse", "Land use"), ("propertyClass", "Property class"),
        ("zoning", "Zoning"), ("acres", "Acres"), ("yearBuilt", "Year built"), ("sqft", "Building sq ft"), ("units", "Units"),
        ("bedrooms", "Bedrooms"), ("bathrooms", "Bathrooms"), ("landValue", "Land value"), ("improvementValue", "Improvement value"),
        ("totalValue", "Total value"), ("annualTaxes", "Annual taxes"), ("saleDate", "Last sale date"), ("salePrice", "Last sale price"),
        ("neighborhood", "Neighborhood"), ("taxDistrict", "Tax district"), ("school", "School district"), ("mailing", "Mailing address"), ("legal", "Legal description"),
    ]
    static let moneyKeys: Set<String> = ["landValue", "improvementValue", "totalValue", "salePrice", "annualTaxes"]
    static let wideKeys: Set<String> = ["owner", "mailing", "legal", "landUse"]

    var facts: [(key: String, label: String, value: String)] {
        Self.factLabels.compactMap { key, label in
            guard let v = summary[key], !v.isEmpty else { return nil }
            return (key, label, Self.format(key: key, value: v))
        }
    }

    static func format(key: String, value: JSONValue) -> String {
        if moneyKeys.contains(key), let n = value.doubleValue {
            return n.formatted(.currency(code: "USD").precision(.fractionLength(0)))
        }
        if key == "acres" || key == "sqft", let n = value.doubleValue {
            return n.formatted(.number.precision(.fractionLength(0...2)))
        }
        var s = value.display
        if key == "saleDate", s.count > 10, s.hasSuffix("00:00:00") || s.contains(" 00:00") { s = String(s.prefix(10)) }
        return s
    }

    /// Supplement tables stashed inside attributes (bulk county exports).
    var attributeTables: [(key: String, title: String, headers: [String], rows: [[String]])] {
        attributes.compactMap { key, v in
            guard let o = v.objectValue, let rows = o["rows"]?.arrayValue else { return nil }
            let headers = (o["headers"]?.arrayValue ?? []).map(\.display)
            return (key, o["title"]?.display ?? key, headers, rows.map { ($0.arrayValue ?? []).map(\.display) })
        }.sorted { $0.key < $1.key }
    }

    /// Every plain field, aliased, sorted like the web app.
    var allFields: [(label: String, raw: String, value: String)] {
        let tail = ["objectid", "shape", "globalid", "st_area", "st_perimeter"]
        return attributes.compactMap { key, v -> (String, String, String)? in
            if key.hasPrefix("_") || v.objectValue != nil { return nil }
            return (aliases[key] ?? key, key, v.display)
        }.sorted { a, b in
            let ta = tail.contains { a.1.lowercased().hasPrefix($0) }, tb = tail.contains { b.1.lowercased().hasPrefix($0) }
            if ta != tb { return !ta }
            return a.0.localizedCaseInsensitiveCompare(b.0) == .orderedAscending
        }
    }
}

struct ParcelResponse: Codable, Sendable { var parcel: ParcelRecord; var tried: [Tried]? }
struct Tried: Codable, Hashable, Sendable { var source: String; var result: String }

struct Progress: Codable, Hashable, Sendable { var step: String; var done: Int; var total: Int }

struct DetailsTable: Codable, Hashable, Sendable { var title: String?; var rows: [[String]]; var header: Bool? }
struct DetailsSection: Codable, Hashable, Sendable, Identifiable {
    var title: String; var url: String?; var tables: [DetailsTable]; var error: String?
    var id: String { title + (url ?? "") }
}
struct Details: Codable, Hashable, Sendable {
    var sections: [DetailsSection] = []
    var photos: [WebLink] = []
    var fetched: String?
}

struct Factor: Codable, Hashable, Sendable, Identifiable {
    var key: String; var label: String; var points: Int; var kind: String; var evidence: String; var direct: String?
    var id: String { key }
}
struct ScoreInputs: Codable, Hashable, Sendable {
    var auditorSite: Bool?; var neighbors: Int?; var osm: Int?; var photos: String?; var news: String?; var signals: [String]?
}
struct Score: Codable, Hashable, Sendable {
    var score: Int; var raw: Int?; var insufficient: Bool?; var label: String; var flags: [String]?
    var floor: Int?; var headline: String?; var confidence: String?; var evaluated: Int?; var total: Int?
    var kind: String?; var ownerKind: String?; var factors: [Factor] = []; var inputs: ScoreInputs?
    var news: NewsResult?
    var band: Int { min(4, max(0, score / 20)) }
}

struct NewsCandidate: Codable, Hashable, Sendable, Identifiable {
    var label: String; var phrase: String?; var query: String; var kind: String?
    var id: String { query }
}
struct Article: Codable, Hashable, Sendable, Identifiable {
    var title: String; var url: String; var source: String?; var date: String?; var snippet: String?; var tone: String?; var cue: String?
    var id: String { url }
}
struct NewsSignal: Codable, Hashable, Sendable { var distress: Double?; var revival: Double?; var count: Int? }
struct NewsResult: Codable, Hashable, Sendable {
    var candidates: [NewsCandidate]? ; var place: String?; var query: String?; var chosen: [NewsCandidate]?
    var articles: [Article]?; var total: Int?; var errors: [String]?; var signal: NewsSignal?; var note: String?; var error: String?
}

struct LogoResult: Codable, Hashable, Sendable {
    var name: String?; var org: Bool?; var logo: String?; var image: String?; var kind: String?; var label: String?; var description: String?; var website: String?
}

extension String { var nilIfEmpty: String? { isEmpty ? nil : self } }

/// One historic aerial layer from GET /api/imagery.
struct ImageryLayer: Codable, Hashable, Sendable, Identifiable {
    var id: String
    var label: String
    var year: Int
    var group: String
    var attribution: String?
    var mode: String            // "tile" | "tile-reproject" | "export"
    var date: String?
    var kind: String?           // "imageserver" | "mapserver"
    var exportUrl: String?
    var tileUrl: String?
    var minZoom: Int?
    var maxZoom: Int?

    /// Short name for the year chip: "2004 · Franklin County".
    var shortGroup: String {
        group.replacingOccurrences(of: "Esri World Imagery archive (nationwide)", with: "Esri Wayback")
            .replacingOccurrences(of: " (nationwide)", with: "")
    }
    var isXYZ: Bool { mode == "tile" && tileUrl != nil }
    var canDraw: Bool { isXYZ || exportUrl != nil }
}
struct ImageryResponse: Codable, Sendable { var layers: [ImageryLayer] }

/// Police and fire calls for service near a parcel (POST /api/incidents).
struct CallsWindow: Codable, Hashable, Sendable { var total: Int; var police: Int; var fire: Int; var onParcel: Int }
struct CallsSource: Codable, Hashable, Sendable, Identifiable {
    var id: String; var name: String; var agency: String; var attribution: String?; var homepage: String?; var area: String?
    var latest: String?; var error: String?
}
struct ServiceCall: Codable, Hashable, Sendable, Identifiable {
    var time: String; var agency: String; var source: String; var type: String; var category: String
    var address: String?; var disposition: String?; var extra: String?; var onParcel: Bool; var distance: Int
    var id: String { time + source + type + (address ?? "") }
}
struct CallsResult: Codable, Hashable, Sendable {
    var coverage: Bool
    var sources: [CallsSource] = []
    var calls: [ServiceCall] = []
    var windows: [String: CallsWindow] = [:]
    var radius: Double?
    var note: String?
    var errors: [String]?
    var days: Int?
}

enum CallsSpan: String, CaseIterable, Identifiable {
    case day, week, month, year
    var id: String { rawValue }
    var title: String { rawValue.capitalized }
    var days: Int { switch self { case .day: 1; case .week: 7; case .month: 30; case .year: 365 } }
}
