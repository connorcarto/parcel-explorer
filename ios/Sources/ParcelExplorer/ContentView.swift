import SwiftUI
import MapKit

/// Lays the app out from the window it is given, never from the device:
/// - compact width (any iPhone upright, the closed iPhone Duo): the map fills the
///   window and the record rides in a bottom sheet, Apple Maps style;
/// - regular width at least 700 points across (the open Duo, iPad, split view):
///   map on the left half, record on the right half. The split sits exactly on
///   the centre line, which on a half-open Duo is the hinge.
enum Layout: Equatable { case sheet, sideBySide, stacked }

struct ContentView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.horizontalSizeClass) private var hSize
    @State private var sheetDetent: PresentationDetent = .fraction(0.42)
    @State private var hinge: HingePosture = .none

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
                    HStack(spacing: 0) {
                        MapPane()
                            .frame(width: geo.size.width / 2)
                        PanelColumn()
                            .frame(maxWidth: .infinity)
                    }
                case .stacked:
                    VStack(spacing: 0) {
                        MapPane()
                            .frame(height: geo.size.height / 2)
                        PanelColumn()
                            .frame(maxHeight: .infinity)
                    }
                case .sheet:
                    MapPane()
                }
            }
            .background(HingeObserver { hinge = $0 }.frame(width: 1, height: 1).allowsHitTesting(false))
            .animation(.smooth(duration: 0.4), value: layout)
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
}

/// The right half on a wide window: search on top, then the record.
struct PanelColumn: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(spacing: 0) {
            SearchBar().padding(.horizontal, 16).padding(.top, 10).padding(.bottom, 6)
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
