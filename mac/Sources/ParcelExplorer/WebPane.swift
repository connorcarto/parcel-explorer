import SwiftUI
import WebKit
import MapKit

/// What the native side can ask of the page.
@MainActor
protocol WebBridge: AnyObject {
    func select(_ coordinate: CLLocationCoordinate2D)
    func setWebMap(_ on: Bool)
}

/// The record panel: the web app in embed mode, loaded from the local server.
struct WebPane: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        ZStack {
            if model.server.state == .running {
                WebView(url: model.server.baseURL.appending(queryItems: [URLQueryItem(name: "embed", value: "1")]))
            } else {
                Color.black.opacity(0.001)
            }
        }
    }
}

struct WebView: NSViewRepresentable {
    @Environment(AppModel.self) private var model
    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator(model: model) }

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.userContentController.add(context.coordinator, name: "native")
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        let web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = context.coordinator
        web.setValue(false, forKey: "drawsBackground")
        web.allowsMagnification = false
        context.coordinator.webView = web
        model.web = context.coordinator
        web.load(URLRequest(url: url))
        return web
    }

    func updateNSView(_ nsView: WKWebView, context: Context) {}

    @MainActor
    final class Coordinator: NSObject, WKScriptMessageHandler, WKNavigationDelegate, WebBridge {
        let model: AppModel
        weak var webView: WKWebView?
        private var loaded = false
        private var queued: [String] = []

        init(model: AppModel) { self.model = model }

        // Page -> app
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard let body = message.body as? [String: Any], let type = body["type"] as? String else { return }
            handle(type: type, body: body)
        }

        private func handle(type: String, body: [String: Any]) {
            switch type {
            case "parcel":
                guard let lat = body["lat"] as? Double, let lng = body["lng"] as? Double else { return }
                var region: MKCoordinateRegion?
                if let b = body["bounds"] as? [String: Double], let s = b["s"], let w = b["w"], let n = b["n"], let e = b["e"] {
                    region = MKCoordinateRegion(center: CLLocationCoordinate2D(latitude: (s + n) / 2, longitude: (w + e) / 2),
                                                span: MKCoordinateSpan(latitudeDelta: n - s, longitudeDelta: e - w))
                }
                let polys = (body["polygons"] as? [[[Double]]] ?? []).map { ring in
                    ring.compactMap { pt -> CLLocationCoordinate2D? in
                        pt.count >= 2 ? CLLocationCoordinate2D(latitude: pt[0], longitude: pt[1]) : nil
                    }
                }
                model.didSelect(SelectedParcel(title: body["title"] as? String ?? "Parcel",
                                               center: CLLocationCoordinate2D(latitude: lat, longitude: lng),
                                               bounds: region, polygons: polys))
            case "clear":
                model.didClear()
            default:
                break
            }
        }

        // App -> page
        func select(_ c: CLLocationCoordinate2D) {
            run("window.embed && window.embed.select(\(c.latitude), \(c.longitude))")
        }

        func setWebMap(_ on: Bool) {
            run("window.embed && window.embed.showWebMap(\(on ? "true" : "false"))")
        }

        private func run(_ js: String) {
            guard loaded, let web = webView else { queued.append(js); return }
            web.evaluateJavaScript(js) { _, error in
                if let error { NSLog("bridge: %@", error.localizedDescription) }
            }
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            loaded = true
            let pending = queued
            queued.removeAll()
            pending.forEach(run)
        }
    }
}
