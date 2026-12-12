import SwiftUI
import MapKit

/// Lays the app out from the window it is given, never from the device:
/// - compact width (any iPhone upright, the closed iPhone Duo): the map fills the
///   window and the record rides in a bottom sheet, Apple Maps style;
/// - regular width at least 700 points across (the open Duo, iPad, split view):
///   map on the left half, record on the right half. The split sits exactly on
///   the centre line, which on a half-open Duo is the hinge.
enum Layout: Equatable { case sheet, sideBySide, stacked }

/// Where the record panel sits and how big it is on a wide window. Remembered
/// across launches; a fraction of 0.5 means "half the window", which on the Duo
/// is the fold.
@MainActor @Observable
final class PanelLayout {
    var onRight: Bool { didSet { UserDefaults.standard.set(onRight, forKey: "panel.onRight") } }
    var fraction: Double { didSet { UserDefaults.standard.set(fraction, forKey: "panel.fraction") } }   // of the window's width or height
    var hidden = false
    static let minPanel: CGFloat = 300
    static let minMap: CGFloat = 240

    init() {
        onRight = UserDefaults.standard.object(forKey: "panel.onRight") as? Bool ?? true
        fraction = UserDefaults.standard.object(forKey: "panel.fraction") as? Double ?? 0.5
    }

    func size(in total: CGFloat) -> CGFloat {
        min(max(total * fraction, Self.minPanel), total - Self.minMap)
    }

    /// Sets the panel size from a drag, snapping to the centre line (the hinge on a Duo).
    func set(size: CGFloat, in total: CGFloat) -> Bool {
        var f = min(max(size, Self.minPanel), total - Self.minMap) / total
        let snapped = abs(f - 0.5) * total < 22
        if snapped { f = 0.5 }
        fraction = f
        return snapped
    }
}

struct ContentView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.horizontalSizeClass) private var hSize
    @State private var sheetDetent: PresentationDetent = .fraction(0.42)
    @State private var hinge: HingePosture = .none
    @State private var panel = PanelLayout()
    @State private var dragStart: CGFloat?
    @State private var snapTick = 0

    /// Which arrangement fits this window. A half-open Duo held like a laptop
    /// (hinge horizontal, window taller than wide) gets the map on the upper
    /// half and the record on the lower half, so the fold is the seam.
    private func layout(for size: CGSize) -> Layout {
        let tall = size.height > size.width
        if hinge.isPartiallyOpen, tall, size.height >= 600 { return .stacked }
        if hSize == .regular, size.width >= 700 { return .sideBySide }
        if hinge.isPartiallyOpen, !tall, size.width >= 600 { return .sideBySide }
        return .sheet
    }

    var body: some View {
        GeometryReader { geo in
            let layout = layout(for: geo.size)
            let split = layout != .sheet
            ZStack {
                switch layout {
                case .sideBySide:
                    let w = panel.size(in: geo.size.width)
                    HStack(spacing: 0) {
                        if !panel.onRight, !panel.hidden {
                            PanelColumn(controls: controls).frame(width: w)
                            handle(axis: .horizontal, total: geo.size.width, invert: false)
                        }
                        MapPane().frame(maxWidth: .infinity)
                        if panel.onRight, !panel.hidden {
                            handle(axis: .horizontal, total: geo.size.width, invert: true)
                            PanelColumn(controls: controls).frame(width: w)
                        }
                    }
                case .stacked:
                    let h = panel.size(in: geo.size.height)
                    VStack(spacing: 0) {
                        MapPane().frame(maxHeight: .infinity)
                        if !panel.hidden {
                            handle(axis: .vertical, total: geo.size.height, invert: true)
                            PanelColumn(controls: controls).frame(height: h)
                        }
                    }
                case .sheet:
                    MapPane()
                }
            }
            .overlay(alignment: panel.onRight ? .topTrailing : .topLeading) {
                if split, panel.hidden {
                    Button { withAnimation(.smooth(duration: 0.35)) { panel.hidden = false } } label: {
                        Label("Show record", systemImage: panel.onRight ? "sidebar.trailing" : "sidebar.leading")
                            .labelStyle(.iconOnly)
                    }
                    .buttonStyle(.glass)
                    .controlSize(.large)
                    .padding(12)
                    .transition(.scale.combined(with: .opacity))
                }
            }
            .background(HingeObserver { hinge = $0 }.frame(width: 1, height: 1).allowsHitTesting(false))
            .animation(.smooth(duration: 0.4), value: layout)
            .sensoryFeedback(.alignment, trigger: snapTick)
            .sheet(isPresented: .constant(!split)) {
                PanelSheet()
                    .presentationDetents([.height(96), .fraction(0.42), .large], selection: $sheetDetent)
                    .presentationBackgroundInteraction(.enabled(upThrough: .fraction(0.42)))
                    .presentationDragIndicator(.visible)
                    .interactiveDismissDisabled()
                    .presentationCornerRadius(28)
            }
            .onChange(of: model.record?.title) { _, new in
                if new != nil, sheetDetent == .height(96) { sheetDetent = .fraction(0.42) }
            }
        }
        .task { await model.load() }
        .sheet(item: Binding(get: { model.unlockRequest }, set: { if $0 == nil { model.dismissUnlock() } })) { req in
            UnlockView(request: req)
                .presentationDetents([.medium])
        }
    }

    /// The sidebar's own controls, shown beside its search field on wide windows.
    private var controls: PanelControls {
        PanelControls(
            onRight: panel.onRight,
            move: { withAnimation(.smooth(duration: 0.4)) { panel.onRight.toggle() } },
            reset: { withAnimation(.smooth(duration: 0.3)) { panel.fraction = 0.5 } },
            hide: { withAnimation(.smooth(duration: 0.35)) { panel.hidden = true } })
    }

    /// The seam between map and record: a glass grip you drag to resize. It snaps
    /// to the centre, which on a Duo is the hinge.
    private func handle(axis: Axis, total: CGFloat, invert: Bool) -> some View {
        let horizontal = axis == .horizontal
        return ZStack {
            Color.clear
            Capsule()
                .fill(.secondary.opacity(0.55))
                .frame(width: horizontal ? 5 : 44, height: horizontal ? 44 : 5)
                .padding(4)
                .glassEffect(.regular, in: .capsule)
        }
        .frame(width: horizontal ? 18 : nil, height: horizontal ? nil : 18)
        .contentShape(Rectangle())
        .gesture(
            DragGesture(minimumDistance: 1, coordinateSpace: .global)
                .onChanged { g in
                    if dragStart == nil { dragStart = panel.size(in: total) }
                    let delta = horizontal ? g.translation.width : g.translation.height
                    let proposed = (dragStart ?? 0) + (invert ? -delta : delta)
                    let wasSnapped = panel.fraction == 0.5
                    if panel.set(size: proposed, in: total), !wasSnapped { snapTick += 1 }
                }
                .onEnded { _ in dragStart = nil }
        )
        .accessibilityLabel("Resize the record panel")
        .accessibilityAdjustableAction { direction in
            let step: CGFloat = direction == .increment ? 40 : -40
            _ = panel.set(size: panel.size(in: total) + step, in: total)
        }
    }
}

struct PanelControls {
    var onRight: Bool
    var move: () -> Void
    var reset: () -> Void
    var hide: () -> Void
}

/// The right half on a wide window: search on top, then the record.
struct PanelColumn: View {
    @Environment(AppModel.self) private var model
    var controls: PanelControls? = nil

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                SearchBar()
                if let c = controls {
                    GlassEffectContainer(spacing: 6) {
                        HStack(spacing: 6) {
                            Menu {
                                Button { c.move() } label: {
                                    Label(c.onRight ? "Move to the left" : "Move to the right", systemImage: c.onRight ? "arrow.left.to.line" : "arrow.right.to.line")
                                }
                                Button { c.reset() } label: { Label("Split at the centre", systemImage: "rectangle.split.2x1") }
                            } label: {
                                Label("Sidebar", systemImage: c.onRight ? "sidebar.trailing" : "sidebar.leading").labelStyle(.iconOnly)
                            }
                            Button { c.hide() } label: { Label("Hide the record", systemImage: "rectangle.expand.diagonal").labelStyle(.iconOnly) }
                        }
                        .buttonStyle(.glass)
                        .controlSize(.regular)
                    }
                }
            }
            .padding(.horizontal, 16).padding(.top, 10).padding(.bottom, 6)
            ScrollView {
                PanelBody().padding(.horizontal, 16).padding(.bottom, 24)
            }
            .scrollDismissesKeyboard(.immediately)
        }
        .background(Color(.systemGroupedBackground))
    }
}

/// The same content inside the compact bottom sheet.
struct PanelSheet: View {
    var body: some View {
        ScrollView {
            VStack(spacing: 12) {
                SearchBar()
                PanelBody()
            }
            .padding(.horizontal, 16).padding(.top, 14).padding(.bottom, 24)
        }
        .scrollDismissesKeyboard(.immediately)
    }
}

/// Everything below the search field: a welcome card, or the parcel.
struct PanelBody: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if !model.searchHits.isEmpty {
                SearchResults()
            }
            if let err = model.serverError {
                Notice(text: err, kind: .error)
            }
            if let err = model.lookupError {
                Notice(text: err, kind: .warning)
            }
            if model.pendingPoint != nil, model.record == nil {
                HStack(spacing: 10) { ProgressView(); Text("Finding the parcel…").foregroundStyle(.secondary) }
                    .padding(14).frame(maxWidth: .infinity, alignment: .leading)
                    .background(.fill.tertiary, in: .rect(cornerRadius: 18))
            }
            if let rec = model.record {
                RecordView(record: rec)
            } else if model.pendingPoint == nil {
                WelcomeCard()
            }
        }
        .animation(.smooth(duration: 0.35), value: model.record?.title)
    }
}

// MARK: - Search

struct SearchBar: View {
    @Environment(AppModel.self) private var model
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var model = model
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
            TextField("Search an address, city, or place", text: $model.searchText)
                .textInputAutocapitalization(.words)
                .autocorrectionDisabled()
                .submitLabel(.search)
                .focused($focused)
                .onSubmit { model.search() }
            if model.searching {
                ProgressView().controlSize(.small)
            } else if !model.searchText.isEmpty {
                Button { model.searchText = ""; model.searchHits = [] } label: { Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary) }
                    .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 11)
        .glassEffect(.regular.interactive(), in: .capsule)
    }
}

struct SearchResults: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(model.searchHits) { hit in
                Button { model.choose(hit) } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: "mappin.and.ellipse").foregroundStyle(.red)
                        Text(hit.label).font(.subheadline).multilineTextAlignment(.leading).foregroundStyle(.primary)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 10).padding(.horizontal, 12)
                }
                .buttonStyle(.plain)
                if hit.id != model.searchHits.last?.id { Divider().padding(.leading, 40) }
            }
        }
        .background(.fill.tertiary, in: .rect(cornerRadius: 18))
    }
}

// MARK: - Welcome

struct WelcomeCard: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Tap any parcel").font(.title2.weight(.bold))
            Text("Tap the map, or search an address, to pull the county's assessor record for that parcel: boundary, owner, values, sale history, photos, and an upkeep score built from taxes, permits, news and the map.")
                .font(.subheadline).foregroundStyle(.secondary)
            if !model.sources.isEmpty {
                Text("Free data loaded").font(.caption.weight(.semibold)).textCase(.uppercase).foregroundStyle(.secondary).padding(.top, 6)
                ForEach(model.sources) { s in
                    Label(s.name, systemImage: "building.columns").font(.footnote)
                        .padding(.vertical, 6)
                }
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.fill.tertiary, in: .rect(cornerRadius: 22))
    }
}

// MARK: - Small pieces

struct Notice: View {
    enum Kind { case info, warning, error }
    var text: String
    var kind: Kind = .info
    var body: some View {
        Label(text, systemImage: kind == .info ? "info.circle" : "exclamationmark.triangle")
            .font(.footnote)
            .foregroundStyle(kind == .error ? Color.red : kind == .warning ? Color.orange : Color.blue)
            .padding(12).frame(maxWidth: .infinity, alignment: .leading)
            .background((kind == .error ? Color.red : kind == .warning ? Color.orange : Color.blue).opacity(0.12), in: .rect(cornerRadius: 14))
    }
}

struct ProgressCard: View {
    var title: String
    var progress: Progress
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.subheadline.weight(.semibold))
            if progress.total > 0 {
                ProgressView(value: Double(progress.done), total: Double(progress.total)).tint(.orange)
            } else {
                ProgressView().controlSize(.small)
            }
            Text(progress.step).font(.caption).foregroundStyle(.secondary).lineLimit(2)
        }
        .padding(14).frame(maxWidth: .infinity, alignment: .leading)
        .background(.fill.tertiary, in: .rect(cornerRadius: 18))
    }
}

struct UnlockView: View {
    @Environment(AppModel.self) private var model
    var request: UnlockRequest
    @State private var password = ""
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text("This address has used its \(request.limit) expensive requests for the last 10 minutes. Wait a few minutes, or enter the owner password to lift the limit on this device.")
                        .font(.subheadline)
                }
                if request.canUnlock {
                    Section("Owner password") {
                        SecureField("Password", text: $password)
                            .textContentType(.password)
                            .submitLabel(.go)
                            .onSubmit { submit() }
                        if let e = model.unlockError { Text(e).font(.footnote).foregroundStyle(.red) }
                    }
                }
            }
            .navigationTitle("Request limit reached")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Not now") { model.dismissUnlock() } }
                if request.canUnlock {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Unlock") { submit() }.disabled(password.isEmpty || busy)
                    }
                }
            }
        }
    }

    private func submit() {
        busy = true
        Task { await model.submitUnlock(password: password); busy = false }
    }
}
