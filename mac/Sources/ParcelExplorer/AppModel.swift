import SwiftUI
import MapKit
import Observation

/// The selected parcel as the web panel reports it.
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
        case .satellite: "Satellite 3D"
        case .hybrid: "Hybrid 3D"
        case .standard: "Standard 3D"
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

@MainActor
@Observable
final class AppModel {
    // Map
    var camera: MapCameraPosition = .camera(MapCamera(
        centerCoordinate: CLLocationCoordinate2D(latitude: 39.1031, longitude: -84.5120), distance: 2600, heading: 0, pitch: 55))
    var style: MapStyleChoice = .hybrid
    var parcel: SelectedParcel?
    var pendingPoint: CLLocationCoordinate2D?        // where the user clicked, until the parcel arrives
    var lookAroundScene: MKLookAroundScene?
    var showLookAround = true
    var showWebMap = false { didSet { web?.setWebMap(showWebMap) } }

    // Hosts
    let server = ServerController()
    weak var web: WebBridge?

    func start() async {
        await server.ensureRunning()
    }

    // MARK: Selection flowing in from the web panel

    func didSelect(_ p: SelectedParcel) {
        parcel = p
        pendingPoint = nil
        flyToParcel()
        Task { await loadLookAround(at: p.center) }
    }

    func didClear() {
        parcel = nil
        lookAroundScene = nil
    }

    // MARK: Selection flowing out to the web panel

    func select(at coordinate: CLLocationCoordinate2D) {
        pendingPoint = coordinate
        web?.select(coordinate)
    }

    // MARK: Camera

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
            camera = .camera(MapCamera(centerCoordinate: cam.centerCoordinate, distance: cam.distance,
                                       heading: cam.heading + degrees, pitch: cam.pitch))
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
