import SwiftUI
import MapKit
import Observation

/// The selected parcel's footprint for the map.
struct SelectedParcel: Equatable {
    var title: String
    var center: CLLocationCoordinate2D
    var bounds: MKCoordinateRegion?
    var polygons: [[CLLocationCoordinate2D]]

    static func == (a: SelectedParcel, b: SelectedParcel) -> Bool {
        a.title == b.title && a.center.latitude == b.center.latitude && a.center.longitude == b.center.longitude
    }
}

enum MapStyleChoice: String, CaseIterable, Identifiable {
    case satellite, hybrid, standard
    var id: String { rawValue }
    var title: String {
        switch self {
        case .satellite: "Satellite"
        case .hybrid: "Hybrid"
        case .standard: "Standard"
        }
    }
    var symbol: String {
        switch self {
        case .satellite: "globe.americas.fill"
        case .hybrid: "map.fill"
        case .standard: "map"
        }
    }
    var style: MapStyle {
        switch self {
        case .satellite: .imagery(elevation: .realistic)
        case .hybrid: .hybrid(elevation: .realistic, pointsOfInterest: .excludingAll, showsTraffic: false)
        case .standard: .standard(elevation: .realistic, emphasis: .automatic, pointsOfInterest: .excludingAll, showsTraffic: false)
        }
    }
}

/// A rate-limit refusal waiting for the owner password (or a "not now").
struct UnlockRequest: Identifiable {
    let id = UUID()
    let limit: Int
    let canUnlock: Bool
}

@MainActor
@Observable
final class AppModel {
    let api = APIClient(base: Config.serverURL)

    // Server
    var sources: [PublicSource] = []
    var capabilities = Capabilities()
    var serverError: String?

    // Map
    var camera: MapCameraPosition = .camera(MapCamera(
        centerCoordinate: CLLocationCoordinate2D(latitude: 39.1031, longitude: -84.5120), distance: 2600, heading: 0, pitch: 55))
    var style: MapStyleChoice = .hybrid
    var parcel: SelectedParcel?
    var pendingPoint: CLLocationCoordinate2D?
    var lookAroundScene: MKLookAroundScene?
    var showLookAround = true

    // Historic aerials (2D map with county / state / Wayback tiles)
    var showAerials = false { didSet { if showAerials { Task { await loadImagery() } } } }
    var imagery: [ImageryLayer] = []
    var imageryError: String?
    var imageryBusy = false
    var selectedImagery: ImageryLayer?
    var aerialCenter: CLLocationCoordinate2D?      // where the 2D map is looking, so the 3D camera can follow
    private var imageryLoadedAt: CLLocationCoordinate2D?

    // Record
    var record: ParcelRecord?
    var lookupError: String?
    var details: Details?
    var detailsProgress: Progress?
    var detailsError: String?
    var score: Score?
    var scoreProgress: Progress?
    var scoreError: String?
    var news: NewsResult?
    var newsBusy = false
    var newsQuery = ""
    var logo: LogoResult?
    var calls: CallsResult?
    var callsError: String?
    var callsSpan: CallsSpan = CallsSpan(rawValue: UserDefaults.standard.string(forKey: "calls.span") ?? "") ?? .month {
        didSet { UserDefaults.standard.set(callsSpan.rawValue, forKey: "calls.span") }
    }

    // Search
    var searchText = ""
    var searchHits: [SearchHit] = []
    var searching = false

    // Rate limit
    var unlockRequest: UnlockRequest?
    var unlockError: String?
    private var unlockContinuation: CheckedContinuation<Bool, Never>?

    private var work: Task<Void, Never>?

    // MARK: Startup

    func load() async {
        do {
            let r = try await api.sources()
            sources = r.sources
            capabilities = r.capabilities
            serverError = nil
        } catch {
            serverError = "Couldn't reach the parcel server at \(api.base.host() ?? api.base.absoluteString): \(error.localizedDescription)"
        }
    }

    // MARK: Selection

    func select(at coordinate: CLLocationCoordinate2D) {
        work?.cancel()
        pendingPoint = coordinate
        lookupError = nil
        work = Task { await lookup(coordinate) }
    }

    private func lookup(_ coordinate: CLLocationCoordinate2D) async {
        do {
            let r = try await guarded { try await self.api.parcel(at: coordinate) }
            guard !Task.isCancelled else { return }
            show(r.parcel)
        } catch APIError.noParcel(let msg, _) {
            pendingPoint = nil
            lookupError = msg
        } catch is CancellationError {
        } catch {
            pendingPoint = nil
            lookupError = error.localizedDescription
        }
    }

    func show(_ rec: ParcelRecord) {
        record = rec
        details = nil; detailsProgress = nil; detailsError = nil
        score = nil; scoreProgress = nil; scoreError = nil
        news = nil; newsQuery = ""; logo = nil
        calls = nil; callsError = nil
        lookupError = nil
        pendingPoint = nil
        if let c = rec.center {
            parcel = SelectedParcel(title: rec.title, center: c, bounds: rec.region, polygons: rec.rings)
            flyToParcel()
            Task { await loadLookAround(at: c) }
        }
        work = Task { await enrich(rec) }
    }

    func clear() {
        work?.cancel()
        record = nil; parcel = nil; lookAroundScene = nil; pendingPoint = nil
        details = nil; score = nil; news = nil; logo = nil; calls = nil; lookupError = nil
    }

    private func enrich(_ rec: ParcelRecord) async {
        async let logoTask: Void = loadLogo(rec)
        async let callsTask: Void = loadCalls(rec)
        if let id = rec.detailsId {
            detailsProgress = Progress(step: "Opening the auditor's site…", done: 0, total: 0)
            do {
                let d = try await guarded { try await self.api.details(source: rec.source.id, id: id) { p in Task { @MainActor in self.detailsProgress = p } } }
                guard !Task.isCancelled, record == rec else { return }
                details = d
            } catch is CancellationError { return } catch {
                detailsError = error.localizedDescription
            }
            detailsProgress = nil
        }
        await runScore(rec, newsQuery: nil)
        await logoTask
        await callsTask
    }

    private func loadCalls(_ rec: ParcelRecord) async {
        do {
            let c = try await guarded { try await self.api.incidents(for: rec, days: 365) }
            if record == rec { calls = c }
        } catch is CancellationError {
        } catch {
            if record == rec { callsError = error.localizedDescription }
        }
    }

    func runScore(_ rec: ParcelRecord, newsQuery: String?) async {
        scoreProgress = Progress(step: "Gathering evidence…", done: 0, total: 0)
        scoreError = nil
        do {
            let s = try await guarded { try await self.api.score(for: rec, newsQuery: newsQuery) { p in Task { @MainActor in self.scoreProgress = p } } }
            guard !Task.isCancelled, record == rec else { return }
            score = s
            if let n = s.news { news = n }
        } catch is CancellationError { return } catch {
            scoreError = error.localizedDescription
        }
        scoreProgress = nil
    }

    func rescore(with query: String) {
        guard let rec = record else { return }
        work?.cancel()
        work = Task { await runScore(rec, newsQuery: query.nilIfEmpty) }
    }

    func searchNews(_ q: String) {
        guard let rec = record else { return }
        newsBusy = true
        Task {
            defer { newsBusy = false }
            do { news = try await guarded { try await self.api.news(for: rec, q: q.nilIfEmpty) } }
            catch { news = NewsResult(candidates: news?.candidates, articles: [], errors: [error.localizedDescription]) }
        }
    }

    private func loadLogo(_ rec: ParcelRecord) async {
        guard let owner = rec.owner else { return }
        let state = Self.stateName(for: rec.source.id)
        if let l = try? await api.logo(name: owner, state: state), l.image != nil, record == rec { logo = l }
    }

    static func stateName(for sourceId: String) -> String? {
        let codes = ["oh": "Ohio", "ky": "Kentucky", "in": "Indiana", "ca": "California", "pa": "Pennsylvania", "mi": "Michigan", "il": "Illinois", "ny": "New York", "tx": "Texas", "fl": "Florida", "wv": "West Virginia", "tn": "Tennessee", "nc": "North Carolina", "ga": "Georgia"]
        let parts = sourceId.split(separator: "-").map(String.init)
        for p in parts.reversed() where codes[p] != nil { return codes[p] }
        return nil
    }

    // MARK: Search

    func search() {
        let q = searchText.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { searchHits = []; return }
        if let c = Self.coordinate(from: q) { searchHits = []; goTo(c); return }
        searching = true
        Task {
            defer { searching = false }
            do { searchHits = try await api.search(q) } catch { searchHits = []; lookupError = error.localizedDescription }
        }
    }

    func choose(_ hit: SearchHit) {
        searchHits = []
        searchText = hit.label
        goTo(hit.coordinate)
    }

    private func goTo(_ c: CLLocationCoordinate2D) {
        withAnimation(.smooth(duration: 1.2)) {
            camera = .camera(MapCamera(centerCoordinate: c, distance: 600, heading: camera.camera?.heading ?? 0, pitch: 55))
        }
        select(at: c)
    }

    static func coordinate(from text: String) -> CLLocationCoordinate2D? {
        let parts = text.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
        guard parts.count == 2, let lat = Double(parts[0]), let lng = Double(parts[1]), abs(lat) <= 90, abs(lng) <= 180 else { return nil }
        return CLLocationCoordinate2D(latitude: lat, longitude: lng)
    }

    // MARK: Rate limit

    /// Runs a server call; on a rate-limit refusal asks for the owner password once and retries.
    private func guarded<T: Sendable>(_ op: @escaping @Sendable () async throws -> T) async throws -> T {
        do { return try await op() }
        catch APIError.limited(let limit, let canUnlock) {
            let unlocked = await withCheckedContinuation { (k: CheckedContinuation<Bool, Never>) in
                unlockContinuation = k
                unlockRequest = UnlockRequest(limit: limit, canUnlock: canUnlock)
            }
            if unlocked { return try await op() }
            throw APIError.limited(limit: limit, unlock: canUnlock)
        }
    }

    func submitUnlock(password: String) async {
        do {
            try await api.unlock(password: password)
            capabilities.unlocked = true
            unlockError = nil
            unlockRequest = nil
            unlockContinuation?.resume(returning: true); unlockContinuation = nil
        } catch {
            unlockError = error.localizedDescription
        }
    }

    func dismissUnlock() {
        unlockRequest = nil
        unlockError = nil
        unlockContinuation?.resume(returning: false); unlockContinuation = nil
    }

    // MARK: Historic aerials

    /// The point the aerial list should describe: the parcel, else the map centre.
    private var imageryPoint: CLLocationCoordinate2D? {
        parcel?.center ?? aerialCenter ?? camera.camera?.centerCoordinate
    }

    func loadImagery(force: Bool = false) async {
        guard let p = imageryPoint else { return }
        if !force, let at = imageryLoadedAt, Self.distance(at, p) < 8_000, !imagery.isEmpty { return }
        imageryBusy = true
        defer { imageryBusy = false }
        do {
            let layers = try await api.imagery(at: p).filter(\.canDraw)
            imagery = layers
            imageryLoadedAt = p
            imageryError = nil
            if let sel = selectedImagery, let same = layers.first(where: { $0.id == sel.id }) { selectedImagery = same }
            else { selectedImagery = layers.first }
        } catch {
            imageryError = error.localizedDescription
        }
    }

    /// Called as the 2D map settles; refreshes the layer list when it has moved far.
    func aerialMapMoved(to c: CLLocationCoordinate2D) {
        aerialCenter = c
        if let at = imageryLoadedAt, Self.distance(at, c) > 8_000, parcel == nil { Task { await loadImagery() } }
    }

    /// Layers sorted newest first, as the picker lists them.
    var imageryByYear: [ImageryLayer] {
        // Newest first; within a year the local county/state flight before the nationwide Wayback capture.
        imagery.sorted {
            if $0.year != $1.year { return $0.year > $1.year }
            let a = $0.id.hasPrefix("wayback"), b = $1.id.hasPrefix("wayback")
            if a != b { return !a }
            return $0.group < $1.group
        }
    }

    func stepImagery(_ delta: Int) {
        let list = imageryByYear
        guard !list.isEmpty else { return }
        let i = list.firstIndex { $0.id == selectedImagery?.id } ?? 0
        selectedImagery = list[min(max(i + delta, 0), list.count - 1)]
    }

    static func distance(_ a: CLLocationCoordinate2D, _ b: CLLocationCoordinate2D) -> CLLocationDistance {
        CLLocation(latitude: a.latitude, longitude: a.longitude).distance(from: CLLocation(latitude: b.latitude, longitude: b.longitude))
    }

    // MARK: Camera

    func leaveAerials() {
        showAerials = false
        if let c = aerialCenter, parcel == nil, let cam = camera.camera {
            camera = .camera(MapCamera(centerCoordinate: c, distance: cam.distance, heading: cam.heading, pitch: cam.pitch))
        }
    }

    func flyToParcel() {
        guard let p = parcel else { return }
        let span = p.bounds.map { max($0.span.latitudeDelta * 111_320, $0.span.longitudeDelta * 111_320 * cos(p.center.latitude * .pi / 180)) } ?? 80
        let distance = max(220, span * 2.4 + 120)
        let heading = camera.camera?.heading ?? 0
        withAnimation(.smooth(duration: 1.4)) {
            camera = .camera(MapCamera(centerCoordinate: p.center, distance: distance, heading: heading, pitch: 62))
        }
    }

    func orbit(by degrees: Double) {
        guard let cam = camera.camera else { return }
        withAnimation(.smooth(duration: 0.9)) {
            camera = .camera(MapCamera(centerCoordinate: cam.centerCoordinate, distance: cam.distance, heading: cam.heading + degrees, pitch: cam.pitch))
        }
    }

    func lookStraightDown() {
        guard let cam = camera.camera else { return }
        withAnimation(.smooth(duration: 0.9)) {
            camera = .camera(MapCamera(centerCoordinate: cam.centerCoordinate, distance: cam.distance, heading: 0, pitch: 0))
        }
    }

    private func loadLookAround(at coordinate: CLLocationCoordinate2D) async {
        lookAroundScene = nil
        let request = MKLookAroundSceneRequest(coordinate: coordinate)
        lookAroundScene = try? await request.scene
    }
}
