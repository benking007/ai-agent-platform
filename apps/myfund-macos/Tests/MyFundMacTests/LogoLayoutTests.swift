import AppKit
import SwiftUI
import XCTest
@testable import MyFundMac

final class LogoLayoutTests: XCTestCase {
    @MainActor
    func testBrandNeverWrapsWhenItsParentProposesANarrowWidth() {
        let natural = NSHostingView(rootView: MyFundLogo(size: 22)).fittingSize
        for width: CGFloat in [1, 80, 120, 150, 218] {
            let host = NSHostingView(rootView: MyFundLogo(size: 22).frame(width: width))
            XCTAssertEqual(host.fittingSize.height, natural.height, accuracy: 0.5)
        }
    }

    @MainActor
    func testSidebarHeaderKeepsOneLineAndSearchAtMinimumWidth() {
        for width: CGFloat in [200, 218, 246, 286] {
            let host = NSHostingView(rootView: MyFundSidebarBrandHeader(onSearch: {}).frame(width: width))
            XCTAssertEqual(host.fittingSize.width, width, accuracy: 0.5)
            XCTAssertEqual(host.fittingSize.height, 62, accuracy: 0.5,
                           "Brand and search must remain a single row even at the sidebar minimum.")
        }
    }

    @MainActor
    func testSharedLogoScalesForLoginWithoutDistortingItsAspectRatio() {
        let reference = NSHostingView(rootView: MyFundLogo(size: 22)).fittingSize
        for size: CGFloat in [18, 20, 28, 34, 38] {
            let rendered = NSHostingView(rootView: MyFundLogo(size: size)).fittingSize
            // SF uses optical sizes and AppKit rounds fitting sizes to pixels.
            let ratio = reference.width / reference.height
            XCTAssertEqual(rendered.width / rendered.height, ratio, accuracy: ratio * 0.03)
            XCTAssertGreaterThan(rendered.height, 0)
        }
    }

    /// Opt-in snapshots use only brand UI, never account data.
    @MainActor
    func testRenderBrandAtEverySidebarWidthWhenRequested() throws {
        guard let output = ProcessInfo.processInfo.environment["MYFUND_LOGO_QA_DIR"] else { return }
        let directory = URL(fileURLWithPath: output, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for (theme, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
            for width: CGFloat in [200, 218, 246, 286] {
                let host = NSHostingView(rootView: MyFundSidebarBrandHeader(onSearch: {})
                    .frame(width: width).background(MyFundPalette.sidebarBackground))
                host.appearance = NSAppearance(named: appearance)
                host.setFrameSize(NSSize(width: width, height: ceil(host.fittingSize.height)))
                host.layoutSubtreeIfNeeded()
                let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: bitmap)
                let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                try png.write(to: directory.appendingPathComponent("logo-\(theme)-\(Int(width)).png"))
            }
        }
    }
}
