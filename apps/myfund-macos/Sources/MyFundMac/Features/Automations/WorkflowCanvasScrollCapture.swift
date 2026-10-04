import AppKit
import SwiftUI

/// Native wheel/trackpad events are scoped to this viewport, never to the inspector.
struct WorkflowCanvasScrollCapture: NSViewRepresentable {
    var scroll: (CGSize, CGPoint, Bool) -> Void
    func makeNSView(context: Context) -> CaptureView { CaptureView() }
    func updateNSView(_ view: CaptureView, context: Context) { view.scroll = scroll }
    static func dismantleNSView(_ view: CaptureView, coordinator: ()) { view.stopMonitoring() }

    final class CaptureView: NSView {
        var scroll: ((CGSize, CGPoint, Bool) -> Void)?
        private var monitor: Any?
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            stopMonitoring()
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { [weak self] event in
                let handled = MainActor.assumeIsolated {
                    guard let self, self.window === event.window else { return false }
                    let point = self.convert(event.locationInWindow, from: nil)
                    guard self.bounds.contains(point) else { return false }
                    let multiplier: CGFloat = event.hasPreciseScrollingDeltas ? 1 : 12
                    self.scroll?(CGSize(width: event.scrollingDeltaX * multiplier, height: event.scrollingDeltaY * multiplier), point, event.modifierFlags.contains(.command))
                    return true
                }
                return handled ? nil : event
            }
        }
        func stopMonitoring() {
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
        }
    }
}
