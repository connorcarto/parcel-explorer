import SwiftUI

/// Parcel Explorer for iPhone and iPad: a native Liquid Glass client of the
/// Parcel Explorer server (parcels.connorcarto.com by default). Apple's 3D map
/// fills the window; search, the record, the upkeep score and the news live in
/// glass surfaces that rearrange themselves with the window: one column on a
/// phone or the closed iPhone Duo, map beside record when the Duo is open.
@main
struct ParcelExplorerApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup("Parcel Explorer") {
            ContentView()
                .environment(model)
        }
    }
}
