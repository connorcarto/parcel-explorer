import SwiftUI
import MapKit

/// Parcel Explorer for Mac: Apple's 3D map on the left, the record panel served
/// by the Python server on the right. The two stay in sync through a small
/// JavaScript bridge (see WebPane.swift).
@main
struct ParcelExplorerApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup("Parcel Explorer") {
            ContentView()
                .environment(model)
                .frame(minWidth: 1100, minHeight: 700)
                .task { await model.start() }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in
                    model.server.stop()   // a server this app started goes down with it
                }
        }
        .windowStyle(.hiddenTitleBar)
        .commands {
            CommandGroup(replacing: .newItem) {}
            CommandMenu("Map") {
                Picker("Style", selection: Bindable(model).style) {
                    ForEach(MapStyleChoice.allCases) { Text($0.title).tag($0) }
                }
                Divider()
                Button("Fly to Parcel") { model.flyToParcel() }
                    .keyboardShortcut("f", modifiers: [.command, .shift])
                    .disabled(model.parcel == nil)
                Toggle("Historic Aerials (web map)", isOn: Bindable(model).showWebMap)
                    .keyboardShortcut("h", modifiers: [.command, .shift])
                Toggle("Look Around", isOn: Bindable(model).showLookAround)
                    .keyboardShortcut("l", modifiers: [.command, .shift])
            }
        }
    }
}

struct ContentView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        HSplitView {
            if !model.showWebMap {
                MapPane()
                    .frame(minWidth: 480, idealWidth: 900, maxWidth: .infinity)
            }
            WebPane()
                .frame(minWidth: 460, idealWidth: model.showWebMap ? 1400 : 520, maxWidth: .infinity)
        }
        .overlay(alignment: .center) {
            if case .starting(let note) = model.server.state {
                StatusCard(title: "Starting the parcel server…", detail: note)
            } else if case .failed(let why) = model.server.state {
                StatusCard(title: "The parcel server isn't running", detail: why, isError: true)
            }
        }
        .background(.black)
    }
}

/// A glass card in the middle of the window while the Python server comes up.
struct StatusCard: View {
    var title: String
    var detail: String
    var isError = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                if isError { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange) } else { ProgressView().controlSize(.small) }
                Text(title).font(.headline)
            }
            Text(detail).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
        }
        .padding(18)
        .frame(maxWidth: 520, alignment: .leading)
        .glassEffect(.regular, in: .rect(cornerRadius: 22))
        .padding()
    }
}
