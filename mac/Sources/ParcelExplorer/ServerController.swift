import Foundation
import Observation

/// Starts the Python server if nothing answers on the port, and keeps it alive
/// for the life of the app. The server directory comes from, in order: the
/// PARCEL_SERVER_DIR environment variable, the path build.sh wrote into the
/// bundle (Resources/server-path.txt), and a `server` folder inside the bundle.
@MainActor
@Observable
final class ServerController {
    enum State: Equatable { case idle, starting(String), running, failed(String) }

    var state: State = .idle
    var log: [String] = []
    let port: Int = Int(ProcessInfo.processInfo.environment["PORT"] ?? "") ?? 8000
    var baseURL: URL { URL(string: "http://127.0.0.1:\(port)")! }

    private var process: Process?

    var serverDirectory: URL? {
        if let env = ProcessInfo.processInfo.environment["PARCEL_SERVER_DIR"], !env.isEmpty {
            return URL(fileURLWithPath: env)
        }
        // build.sh writes the project folder's path into the bundle (Resources/server-path.txt).
        if let url = Bundle.main.url(forResource: "server-path", withExtension: "txt"),
           let baked = try? String(contentsOf: url, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           !baked.isEmpty, FileManager.default.fileExists(atPath: baked + "/server.py") {
            return URL(fileURLWithPath: baked)
        }
        if let bundled = Bundle.main.resourceURL?.appendingPathComponent("server"),
           FileManager.default.fileExists(atPath: bundled.appendingPathComponent("server.py").path) {
            return bundled
        }
        return nil
    }

    func ensureRunning() async {
        if await isUp() { state = .running; return }
        guard let dir = serverDirectory else {
            state = .failed("Couldn't find server.py. Set PARCEL_SERVER_DIR to the parcel-explorer folder, or rebuild with mac/build.sh from inside it.")
            return
        }
        state = .starting("python3 server.py in \(dir.path)")
        launch(in: dir)
        for _ in 0..<60 {                       // up to ~30 s; the Warren supplement can take a moment on first start
            try? await Task.sleep(for: .milliseconds(500))
            if await isUp() { state = .running; return }
            if let p = process, !p.isRunning {
                state = .failed("The server exited (code \(p.terminationStatus)). Last output:\n" + log.suffix(8).joined(separator: "\n"))
                return
            }
        }
        state = .failed("The server didn't answer on port \(port) within 30 s. Last output:\n" + log.suffix(8).joined(separator: "\n"))
    }

    func isUp() async -> Bool {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/sources"))
        req.timeoutInterval = 1.5
        guard let (_, resp) = try? await URLSession.shared.data(for: req) else { return false }
        return (resp as? HTTPURLResponse)?.statusCode == 200
    }

    private func launch(in dir: URL) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", "server.py"]
        p.currentDirectoryURL = dir
        var env = ProcessInfo.processInfo.environment
        env["PORT"] = String(port)
        env["PYTHONUNBUFFERED"] = "1"
        p.environment = env
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            let lines = text.split(whereSeparator: \.isNewline).map(String.init)
            Task { @MainActor in
                guard let self else { return }
                self.log.append(contentsOf: lines)
                if self.log.count > 400 { self.log.removeFirst(self.log.count - 400) }
            }
        }
        p.terminationHandler = { _ in
            pipe.fileHandleForReading.readabilityHandler = nil
        }
        do {
            try p.run()
            process = p
        } catch {
            state = .failed("Couldn't launch python3: \(error.localizedDescription)")
        }
    }

    nonisolated deinit {
        // The process is tied to this app: take it down with us.
    }

    func stop() {
        process?.terminate()
        process = nil
    }
}
