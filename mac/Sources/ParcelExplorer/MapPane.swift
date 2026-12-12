import SwiftUI
import MapKit

/// Apple's map with realistic 3D terrain and buildings, the parcel outline,
/// a Look Around card, and a glass toolbar for style and camera.
struct MapPane: View {
    @Environment(AppModel.self) private var model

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
                MapZoomStepper()
            }
            .mapControlVisibility(.visible)
            .onTapGesture { location in
                if let coordinate = proxy.convert(location, from: .local) {
                    model.select(at: coordinate)
                }
            }
        }
        .overlay(alignment: .topLeading) { toolbar.padding(14) }
        .overlay(alignment: .bottomLeading) { lookAroundCard.padding(14) }
    }

    private var toolbar: some View {
        @Bindable var model = model
        return GlassEffectContainer(spacing: 10) {
            VStack(alignment: .leading, spacing: 10) {
                if let p = model.parcel {
                    HStack(spacing: 8) {
                        Image(systemName: "mappin.circle.fill").foregroundStyle(.red)
                        Text(p.title).font(.system(size: 14, weight: .semibold)).lineLimit(1)
                    }
                    .padding(.horizontal, 14).padding(.vertical, 8)
                    .glassEffect(.regular, in: .capsule)
                    .transition(.move(edge: .top).combined(with: .opacity))
                }
                Picker("Style", selection: $model.style) {
                    ForEach(MapStyleChoice.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 320)
                .padding(6)
                .glassEffect(.regular, in: .capsule)

                HStack(spacing: 8) {
                    Button { model.flyToParcel() } label: { Label("Fly to parcel", systemImage: "airplane") }
                        .disabled(model.parcel == nil)
                    Button { model.orbit(by: 45) } label: { Label("Orbit", systemImage: "arrow.trianglehead.2.clockwise.rotate.90") }
                        .labelStyle(.iconOnly)
                        .help("Orbit 45° around the current view")
                    Button { model.lookStraightDown() } label: { Label("Top-down", systemImage: "arrow.down.to.line") }
                        .labelStyle(.iconOnly)
                        .help("Look straight down")
                    Toggle(isOn: $model.showLookAround) { Label("Look Around", systemImage: "binoculars") }
                        .toggleStyle(.button)
                        .labelStyle(.iconOnly)
                        .help("Show Apple's street-level Look Around for the parcel")
                    Toggle(isOn: $model.showWebMap) { Label("Historic aerials", systemImage: "clock.arrow.circlepath") }
                        .toggleStyle(.button)
                        .help("Switch to the web map with county and state historic aerials")
                }
                .buttonStyle(.glass)
                .controlSize(.large)
            }
        }
    }

    @ViewBuilder
    private var lookAroundCard: some View {
        if model.showLookAround, let scene = model.lookAroundScene {
            VStack(alignment: .leading, spacing: 6) {
                LookAroundPreview(initialScene: scene)
                    .frame(width: 360, height: 220)
                    .clipShape(.rect(cornerRadius: 16))
                Text("Look Around · Apple Maps")
                    .font(.caption).foregroundStyle(.secondary)
                    .padding(.horizontal, 4)
            }
            .padding(8)
            .glassEffect(.regular, in: .rect(cornerRadius: 22))
            .transition(.scale(scale: 0.96).combined(with: .opacity))
        } else if model.showLookAround, model.parcel != nil {
            Text("No Look Around imagery here")
                .font(.caption).foregroundStyle(.secondary)
                .padding(.horizontal, 12).padding(.vertical, 8)
                .glassEffect(.regular, in: .capsule)
        }
    }
}
