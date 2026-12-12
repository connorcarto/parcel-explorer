import SwiftUI
import MapKit

/// The historic-aerials map: a flat MapKit view with one of the server's imagery
/// layers drawn over current satellite tiles, the parcel outline on top, and a
/// glass year control. Apple's SwiftUI map cannot host tile overlays, so this
/// one is UIKit's MKMapView.
struct AerialsPane: View {
    @Environment(AppModel.self) private var model
    @Environment(\.horizontalSizeClass) private var hSize

    var body: some View {
        AerialMapView()
            .ignoresSafeArea()
            .overlay(alignment: .bottomLeading) {
                VStack(alignment: .leading, spacing: 8) {
                    attribution
                    yearControl
                }
                .padding(12)
                .padding(.bottom, hSize == .compact ? 100 : 0)   // above the record sheet on a phone
            }
    }

    private var yearControl: some View {
        GlassEffectContainer(spacing: 8) {
            HStack(spacing: 8) {
                Button { model.stepImagery(1) } label: { Label("Older", systemImage: "chevron.left").labelStyle(.iconOnly) }
                    .disabled(model.imageryByYear.last?.id == model.selectedImagery?.id)
                Menu {
                    ForEach(groups, id: \.self) { g in
                        Section(g) {
                            ForEach(model.imageryByYear.filter { $0.group == g }) { l in
                                Button {
                                    model.selectedImagery = l
                                } label: {
                                    if l.id == model.selectedImagery?.id { Label(l.label, systemImage: "checkmark") } else { Text(l.label) }
                                }
                            }
                        }
                    }
                    if model.imagery.isEmpty {
                        Text(model.imageryBusy ? "Looking up flights…" : (model.imageryError ?? "No historic aerials here"))
                    }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "clock.arrow.circlepath")
                        if let l = model.selectedImagery {
                            VStack(alignment: .leading, spacing: 0) {
                                Text(String(l.year)).font(.headline.monospacedDigit())
                                Text(l.shortGroup).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            }
                        } else if model.imageryBusy {
                            ProgressView().controlSize(.small)
                        } else {
                            Text("No aerials").font(.subheadline)
                        }
                        Image(systemName: "chevron.up.chevron.down").font(.caption2).foregroundStyle(.secondary)
                    }
                    .frame(minWidth: 120, alignment: .leading)
                }
                Button { model.stepImagery(-1) } label: { Label("Newer", systemImage: "chevron.right").labelStyle(.iconOnly) }
                    .disabled(model.imageryByYear.first?.id == model.selectedImagery?.id)
            }
            .buttonStyle(.glass)
            .controlSize(.large)
        }
    }

    private var groups: [String] {
        var seen: [String] = []
        for l in model.imageryByYear where !seen.contains(l.group) { seen.append(l.group) }
        return seen
    }

    @ViewBuilder
    private var attribution: some View {
        if let a = model.selectedImagery?.attribution, !a.isEmpty {
            Text(a).font(.caption2).foregroundStyle(.secondary)
                .padding(.horizontal, 10).padding(.vertical, 5)
                .glassEffect(.regular, in: .capsule)
        }
    }
}

// MARK: - MKMapView bridge

struct AerialMapView: UIViewRepresentable {
    @Environment(AppModel.self) private var model

    func makeUIView(context: Context) -> MKMapView {
        let map = MKMapView()
        map.delegate = context.coordinator
        let cfg = MKImageryMapConfiguration(elevationStyle: .flat)
        map.preferredConfiguration = cfg
        map.isPitchEnabled = false
        map.isRotateEnabled = false
        map.showsCompass = false
        map.pointOfInterestFilter = .excludingAll
        map.addGestureRecognizer(UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.tapped(_:))))
        // Start where the 3D camera is looking.
        if let cam = model.camera.camera {
            map.setRegion(MKCoordinateRegion(center: cam.centerCoordinate, latitudinalMeters: max(cam.distance, 300), longitudinalMeters: max(cam.distance, 300)), animated: false)
        }
        context.coordinator.map = map
        return map
    }

    func updateUIView(_ map: MKMapView, context: Context) {
        let c = context.coordinator
        c.model = model
        // Imagery overlay
        let want = model.selectedImagery
        if want?.id != c.layerId {
            if let old = c.overlay { map.removeOverlay(old) }
            c.overlay = nil
            c.layerId = want?.id
            if let l = want, let ov = Self.overlay(for: l) {
                ov.canReplaceMapContent = false
                map.insertOverlay(ov, at: 0, level: .aboveRoads)
                c.overlay = ov
            }
        }
        // Parcel outline
        let title = model.parcel?.title
        if title != c.parcelTitle {
            map.removeOverlays(c.parcelOverlays)
            c.parcelOverlays = []
            c.parcelTitle = title
            if let p = model.parcel {
                for ring in p.polygons where ring.count > 2 {
                    let poly = MKPolygon(coordinates: ring, count: ring.count)
                    c.parcelOverlays.append(poly)
                    map.addOverlay(poly, level: .aboveLabels)
                }
                if let b = p.bounds {
                    var r = b; r.span.latitudeDelta *= 2.2; r.span.longitudeDelta *= 2.2
                    r.span.latitudeDelta = max(r.span.latitudeDelta, 0.0025); r.span.longitudeDelta = max(r.span.longitudeDelta, 0.0025)
                    map.setRegion(r, animated: true)
                }
            }
        }
    }

    static func overlay(for l: ImageryLayer) -> MKTileOverlay? {
        if l.isXYZ, let t = l.tileUrl {
            let ov = MKTileOverlay(urlTemplate: t)
            ov.minimumZ = l.minZoom ?? 0
            ov.maximumZ = l.maxZoom ?? 20
            ov.tileSize = CGSize(width: 256, height: 256)
            return ov
        }
        if let e = l.exportUrl {
            return ExportTileOverlay(exportURL: e, mapServer: l.kind != "imageserver")
        }
        return nil
    }

    func makeCoordinator() -> Coordinator { Coordinator(model: model) }

    @MainActor
    final class Coordinator: NSObject, @preconcurrency MKMapViewDelegate {
        var model: AppModel
        weak var map: MKMapView?
        var overlay: MKTileOverlay?
        var layerId: String?
        var parcelOverlays: [MKPolygon] = []
        var parcelTitle: String?

        init(model: AppModel) { self.model = model }

        func mapView(_ mapView: MKMapView, rendererFor overlay: MKOverlay) -> MKOverlayRenderer {
            if let t = overlay as? MKTileOverlay { return MKTileOverlayRenderer(tileOverlay: t) }
            if let p = overlay as? MKPolygon {
                let r = MKPolygonRenderer(polygon: p)
                r.strokeColor = .systemOrange
                r.lineWidth = 3
                r.fillColor = UIColor.systemOrange.withAlphaComponent(0.15)
                return r
            }
            return MKOverlayRenderer(overlay: overlay)
        }

        func mapView(_ mapView: MKMapView, regionDidChangeAnimated animated: Bool) {
            model.aerialMapMoved(to: mapView.centerCoordinate)
        }

        @objc func tapped(_ g: UITapGestureRecognizer) {
            guard let map else { return }
            let pt = g.location(in: map)
            model.select(at: map.convert(pt, toCoordinateFrom: map))
        }
    }
}

/// A tile source for ArcGIS services that have no Web Mercator tile cache: each
/// 256-pixel tile is asked for as an export of its own bounding box in EPSG:3857.
/// That covers the county caches in State Plane (which the web app reprojects on
/// the client) and dynamic services alike.
final class ExportTileOverlay: MKTileOverlay {
    let exportURL: String
    let mapServer: Bool

    init(exportURL: String, mapServer: Bool) {
        self.exportURL = exportURL
        self.mapServer = mapServer
        super.init(urlTemplate: nil)
        tileSize = CGSize(width: 256, height: 256)
        minimumZ = 10
        maximumZ = 21
    }

    override func url(forTilePath path: MKTileOverlayPath) -> URL {
        let n = pow(2.0, Double(path.z))
        let origin = 20037508.342789244
        let size = 2 * origin / n
        let xmin = -origin + Double(path.x) * size
        let xmax = xmin + size
        let ymax = origin - Double(path.y) * size
        let ymin = ymax - size
        let px = Int(tileSize.width) * max(1, path.contentScaleFactor > 1.5 ? 2 : 1)
        var s = "\(exportURL)?bbox=\(xmin),\(ymin),\(xmax),\(ymax)&bboxSR=3857&imageSR=3857&size=\(px),\(px)&format=jpg&f=image"
        if mapServer { s += "&transparent=false" }
        return URL(string: s)!
    }
}
