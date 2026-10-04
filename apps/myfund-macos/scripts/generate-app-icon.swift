import AppKit
import Foundation

guard CommandLine.arguments.count == 2 else {
    fputs("usage: generate-app-icon.swift <iconset-directory>\n", stderr)
    exit(64)
}

let outputDirectory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: outputDirectory, withIntermediateDirectories: true)

let variants: [(name: String, pixels: Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1_024),
]

func roundedRect(_ rect: NSRect, radius: CGFloat) -> NSBezierPath {
    NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
}

func renderIcon(pixelSize: Int) throws -> Data {
    guard let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pixelSize,
        pixelsHigh: pixelSize,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        throw NSError(domain: "MyFundIcon", code: 1)
    }

    bitmap.size = NSSize(width: 1_024, height: 1_024)
    guard let context = NSGraphicsContext(bitmapImageRep: bitmap) else {
        throw NSError(domain: "MyFundIcon", code: 2)
    }

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    context.imageInterpolation = .high

    NSColor.clear.setFill()
    NSRect(x: 0, y: 0, width: 1_024, height: 1_024).fill()

    let tile = NSRect(x: 42, y: 42, width: 940, height: 940)
    NSColor(calibratedWhite: 0.055, alpha: 1).setFill()
    roundedRect(tile, radius: 214).fill()

    let gloss = NSGradient(
        starting: NSColor(calibratedWhite: 0.18, alpha: 0.34),
        ending: NSColor(calibratedWhite: 0.03, alpha: 0.06)
    )
    gloss?.draw(in: roundedRect(tile.insetBy(dx: 1, dy: 1), radius: 213), angle: -65)

    NSColor.white.withAlphaComponent(0.96).setFill()
    let barWidth: CGFloat = 88
    let gap: CGFloat = 42
    let heights: [CGFloat] = [260, 430, 610, 365]
    let totalWidth = barWidth * 4 + gap * 3
    let originX = (1_024 - totalWidth) / 2
    let baseline: CGFloat = 282

    for (index, height) in heights.enumerated() {
        let rect = NSRect(
            x: originX + CGFloat(index) * (barWidth + gap),
            y: baseline,
            width: barWidth,
            height: height
        )
        roundedRect(rect, radius: barWidth / 2).fill()
    }

    NSColor.white.withAlphaComponent(0.10).setStroke()
    let rim = roundedRect(tile.insetBy(dx: 3, dy: 3), radius: 211)
    rim.lineWidth = 6
    rim.stroke()

    context.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()

    guard let data = bitmap.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "MyFundIcon", code: 3)
    }
    return data
}

for variant in variants {
    let data = try renderIcon(pixelSize: variant.pixels)
    try data.write(to: outputDirectory.appendingPathComponent(variant.name), options: .atomic)
}
