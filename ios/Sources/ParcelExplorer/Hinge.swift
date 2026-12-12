import SwiftUI
import UIKit

/// What the device's hinge is doing, for layouts that follow the fold.
enum HingePosture: Equatable {
    case none            // no hinge in this window's hierarchy (ordinary iPhone, iPad)
    case closed
    case partiallyOpen(angle: Double)
    case fullyOpen

    var isPartiallyOpen: Bool { if case .partiallyOpen = self { return true }; return false }
}

/// Observes UIKit's hinge interaction (iOS 27.1) from inside the SwiftUI hierarchy
/// and reports the posture back. On devices without a hinge it reports `.none`.
struct HingeObserver: UIViewRepresentable {
    var onChange: (HingePosture) -> Void

    func makeUIView(context: Context) -> UIView {
        let v = UIView()
        v.isUserInteractionEnabled = false
        v.backgroundColor = .clear
        if #available(iOS 27.1, *) {
            let interaction = UIHingeInteraction { _, update in
                guard let hinge = update.hinge else { context.coordinator.report(.none); return }
                let posture: HingePosture
                switch hinge.status {
                case .closed: posture = .closed
                case .partiallyOpen: posture = .partiallyOpen(angle: hinge.angle * 180 / .pi)
                case .fullyOpen: posture = .fullyOpen
                default: posture = .none
                }
                context.coordinator.report(posture)
            }
            v.addInteraction(interaction)
        }
        return v
    }

    func updateUIView(_ uiView: UIView, context: Context) { context.coordinator.onChange = onChange }
    func makeCoordinator() -> Coordinator { Coordinator(onChange: onChange) }

    @MainActor
    final class Coordinator {
        var onChange: (HingePosture) -> Void
        private var last: HingePosture?
        init(onChange: @escaping (HingePosture) -> Void) { self.onChange = onChange }
        func report(_ p: HingePosture) {
            guard p != last else { return }
            last = p
            onChange(p)
        }
    }
}
