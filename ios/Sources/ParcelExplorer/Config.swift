import Foundation

/// Where the app talks to. The hosted server by default; a different one can be
/// set for development with `defaults write local.parcel-explorer.ios serverURL http://192.168.1.5:8000`
/// or the SERVER_URL environment variable in a scheme.
enum Config {
    static var serverURL: URL {
        let env = ProcessInfo.processInfo.environment["SERVER_URL"]
        let stored = UserDefaults.standard.string(forKey: "serverURL")
        let raw = (env?.isEmpty == false ? env : nil) ?? (stored?.isEmpty == false ? stored : nil) ?? "https://parcels.connorcarto.com"
        return URL(string: raw.hasSuffix("/") ? raw : raw + "/")!
    }
}
