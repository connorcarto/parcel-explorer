// swift-tools-version: 6.2
// Open this folder in Xcode to edit and run; mac/build.sh makes the .app bundle.
import PackageDescription

let package = Package(
    name: "ParcelExplorer",
    platforms: [.macOS(.v26)],
    targets: [
        .executableTarget(
            name: "ParcelExplorer",
            path: "Sources/ParcelExplorer",
            swiftSettings: [.swiftLanguageMode(.v6)]
        ),
    ]
)
