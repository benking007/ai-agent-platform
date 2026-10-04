import Foundation

/// Pure viewport geometry so negative coordinates, cursor-anchored zoom and
/// editing from overview mode can be tested without synthesizing mouse input.
struct WorkflowViewport: Equatable {
    var zoom: CGFloat = 1
    var offset: CGSize = .zero

    static let nodeSize = CGSize(width: 184, height: 86)

    func worldPoint(_ point: CGPoint) -> CGPoint {
        CGPoint(x: (point.x - offset.width) / zoom, y: (point.y - offset.height) / zoom)
    }

    func screenPoint(_ point: CGPoint) -> CGPoint {
        CGPoint(x: point.x * zoom + offset.width, y: point.y * zoom + offset.height)
    }

    func zoomed(to requested: CGFloat, at anchor: CGPoint) -> Self {
        guard requested.isFinite, anchor.x.isFinite, anchor.y.isFinite else { return self }
        let next = min(3, max(0.05, requested))
        let world = worldPoint(anchor)
        return Self(zoom: next, offset: CGSize(width: anchor.x - world.x * next, height: anchor.y - world.y * next))
    }

    static func fitted(nodes: [WorkflowNode], in size: CGSize) -> Self {
        guard !nodes.isEmpty, size.width > 0, size.height > 0 else { return Self() }
        let minX = nodes.map { CGFloat($0.position.x) }.min()!
        let minY = nodes.map { CGFloat($0.position.y) }.min()!
        let maxX = nodes.map { CGFloat($0.position.x) + nodeSize.width }.max()!
        let maxY = nodes.map { CGFloat($0.position.y) + nodeSize.height }.max()!
        let bounds = CGRect(x: minX, y: minY, width: max(1, maxX - minX), height: max(1, maxY - minY))
        let scale = min(1.25, max(0.05, min(max(1, size.width - 120) / bounds.width, max(1, size.height - 110) / bounds.height)))
        return Self(zoom: scale, offset: CGSize(width: size.width / 2 - bounds.midX * scale, height: size.height / 2 - bounds.midY * scale))
    }

    func revealing(_ node: WorkflowNode, in size: CGSize) -> Self {
        guard size.width > 0, size.height > 0 else { return self }
        let worldRect = CGRect(x: node.position.x, y: node.position.y, width: Self.nodeSize.width, height: Self.nodeSize.height)
        // Fit-all is an overview, not an editing scale. Restore a readable scale
        // when selecting a tiny node, while keeping ordinary selections still.
        if zoom < 0.6 {
            let scale: CGFloat = 1
            return Self(zoom: scale, offset: CGSize(width: size.width / 2 - worldRect.midX * scale, height: size.height / 2 - worldRect.midY * scale))
        }
        let rect = CGRect(origin: screenPoint(worldRect.origin), size: CGSize(width: worldRect.width * zoom, height: worldRect.height * zoom))
        let safe = CGRect(x: 42, y: 42, width: max(1, size.width - 84), height: max(1, size.height - 112))
        guard !safe.contains(rect) else { return self }
        var next = self
        if rect.minX < safe.minX { next.offset.width += safe.minX - rect.minX }
        else if rect.maxX > safe.maxX { next.offset.width -= rect.maxX - safe.maxX }
        if rect.minY < safe.minY { next.offset.height += safe.minY - rect.minY }
        else if rect.maxY > safe.maxY { next.offset.height -= rect.maxY - safe.maxY }
        return next
    }
}
