import SwiftUI
import MapKit

/// Apple's map with realistic 3D terrain and buildings, the parcel outline, a
/// Look Around card, and glass controls that shrink to icons in a narrow window.
struct MapPane: View {
    @Environment(AppModel.self) private var model
    @Environment(\.horizontalSizeClass) private var hSize

    var body: some View {
        @Bindable var model = model
        MapReader { proxy in
            Map(position: $model.camera, interactionModes: .all) {
                if let p = model.parcel {
                    ForEach(Array(p.polygons.enumerated()), id: \.offset) { _, ring in
                        MapPolygon(coordinates: ring)
                            .foregroundStyle(Color.orange.opacity(0.18))
                            .stroke(Color.orange, lineWidth: 3)
                    }
                    Annotation(p.title, coordinate: p.center, anchor: .bottom) {
                        Image(systemName: "mappin.circle.fill")
                            .font(.title)
                            .foregroundStyle(.white, .red)
                            .shadow(radius: 3)
                    }
                    .annotationTitles(.hidden)
                }
                if model.parcel == nil, let pt = model.pendingPoint {
                    Annotation("", coordinate: pt) {
                        ProgressView().controlSize(.small).padding(6).glassEffect(.regular, in: .circle)
                    }
                }
            }
            .mapStyle(model.style.style)
            .mapControls {
                MapCompass()
                MapPitchToggle()
                MapScaleView()
            }
            .mapControlVisibility(.visible)
            .onTapGesture { location in
                if let coordinate = proxy.convert(location, from: .local) {
                    model.select(at: coordinate)
                }
            }
            .ignoresSafeArea()   // the map runs under the status bar and home indicator; the controls below do not
        }
        .overlay(alignment: .topLeading) { toolbar.padding(.horizontal, 12).padding(.top, 8) }
    }

    private var toolbar: some View {
        @Bindable var model = model
        return GlassEffectContainer(spacing: 10) {
            HStack(spacing: 8) {
                Menu {
                    Picker("Map style", selection: $model.style) {
                        ForEach(MapStyleChoice.allCases) { Label($0.title, systemImage: $0.symbol).tag($0) }
                    }
                } label: {
                    if hSize == .compact {
                        Label(model.style.title, systemImage: "square.3.layers.3d").labelStyle(.iconOnly)
                    } else {
                        Label(model.style.title, systemImage: "square.3.layers.3d")
                    }
                }
                Button { model.flyToParcel() } label: { Label("Fly to parcel", systemImage: "airplane") }
                    .labelStyle(.iconOnly)
                    .disabled(model.parcel == nil)
                Button { model.orbit(by: 45) } label: { Label("Orbit", systemImage: "arrow.trianglehead.2.clockwise.rotate.90") }
                    .labelStyle(.iconOnly)
                Button { model.lookStraightDown() } label: { Label("Top-down", systemImage: "arrow.down.to.line") }
                    .labelStyle(.iconOnly)
            }
            .buttonStyle(.glass)
            .controlSize(.regular)
        }
    }
}
