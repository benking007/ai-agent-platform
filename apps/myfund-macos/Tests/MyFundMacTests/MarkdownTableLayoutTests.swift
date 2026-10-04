import AppKit
import SwiftUI
import XCTest
@testable import MyFundMac

final class MarkdownTableLayoutTests: XCTestCase {
    private let proseRows = [
        ["往下压的", "往上托的"],
        ["港股10月2日跌超2%、年内第二次跌破24000", "9·29政策组合拳（房贷贴息+PSL降息25bp+再贷款）"],
        ["美债10年期5.28%、30年期5.62%，24年新高", "9月制造业PMI回到50.1，重上扩张区"],
        ["布伦特原油破100美元，输入型通胀", "三季报近七成预喜，134家节后集中披露"],
    ]

    func testTableUsesSmallerRegularBodyAndMediumHeader() {
        let body = MarkdownTableMetrics.displayString("普通 **重点** [来源](https://example.invalid)", header: false)
        XCTAssertEqual(body.runs.first?.font, .system(size: 13, weight: .regular, design: .default))
        XCTAssertTrue(body.runs.contains { $0.font == .system(size: 13, weight: .medium, design: .default) })
        XCTAssertTrue(body.runs.contains { $0.link == URL(string: "https://example.invalid") })
        XCTAssertEqual(MarkdownTableMetrics.displayString("表头", header: true).runs.first?.font,
                       .system(size: 13, weight: .medium, design: .default))
        XCTAssertGreaterThanOrEqual(MarkdownTableMetrics.verticalPadding, 14)
        XCTAssertGreaterThanOrEqual(MarkdownTableMetrics.horizontalPadding, 16)
        XCTAssertGreaterThanOrEqual(MarkdownTableMetrics.lineSpacing, 5)
    }

    func testColumnWidthsUseAvailableTrackAndGiveProseMoreRoom() {
        let rows = [["范围", "实际操作与结果", "结论边界"],
                    ["登录恢复", "正常恢复真实账号，历史会话与业务列表加载。长文字完整显示，不得截断。", "未退出登录。"]]
        let widths = MarkdownTableMetrics.columnWidths(rows: rows, availableWidth: 820)
        XCTAssertEqual(widths.count, 3)
        XCTAssertEqual(widths.reduce(0, +), 820, accuracy: 0.01)
        XCTAssertGreaterThan(widths[1], widths[0])
        XCTAssertGreaterThan(widths[1], widths[2])
        XCTAssertTrue(widths.allSatisfy { $0 >= 140 })
    }

    func testNarrowAndManyColumnTablesScrollInsteadOfCrushingText() {
        for width: CGFloat in [0, 200, 320, 640, .infinity, .nan] {
            let widths = MarkdownTableMetrics.columnWidths(rows: [Array(repeating: "指标", count: 8)], availableWidth: width)
            XCTAssertEqual(widths.count, 8)
            XCTAssertTrue(widths.allSatisfy { $0.isFinite && $0 >= 140 })
            XCTAssertGreaterThanOrEqual(widths.reduce(0, +), 1120)
        }
        XCTAssertEqual(MarkdownTableMetrics.columnWidths(rows: [], availableWidth: 640), [])
    }

    @MainActor
    func testMultilineRowsGrowWithTheirFullContent() {
        let single = [["项目", "说明"], ["短", "短"]]
        let long = [["项目", "说明"], ["短", String(repeating: "这是一段需要完整换行而不能省略的中文内容。", count: 10)]]
        let shortHeight = hosting(single, width: 320).fittingSize.height
        let tallHeight = hosting(long, width: 320).fittingSize.height
        XCTAssertGreaterThan(shortHeight, 80, "Rows need actual vertical breathing room, not only a minimum height.")
        XCTAssertGreaterThan(tallHeight, shortHeight + 180, "Long cells must increase row height rather than truncate.")
    }

    @MainActor
    func testReferenceTableFitsWholeRowsAtNarrowAndWideWidths() {
        let narrow = hosting(proseRows, width: 320).fittingSize.height
        let wide = hosting(proseRows, width: 820).fittingSize.height
        XCTAssertGreaterThan(narrow, wide)
        let paddingHeight = 24 + CGFloat(proseRows.count - 1) * MarkdownTableMetrics.verticalPadding * 2
        let minimumTextHeight = CGFloat(proseRows.count) * MarkdownTableMetrics.fontSize
        XCTAssertGreaterThanOrEqual(wide, paddingHeight + minimumTextHeight)
    }

    /// Optional offscreen snapshots: no account data and no production writes.
    @MainActor
    func testRenderReferenceFixturesWhenRequested() throws {
        guard let output = ProcessInfo.processInfo.environment["MYFUND_TABLE_QA_DIR"] else { return }
        let directory = URL(fileURLWithPath: output, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for (theme, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
            for width: CGFloat in [320, 640, 820] {
                let host = hosting(proseRows, width: width)
                host.appearance = NSAppearance(named: appearance)
                host.setFrameSize(NSSize(width: width, height: ceil(host.fittingSize.height)))
                host.layoutSubtreeIfNeeded()
                let bitmap = try XCTUnwrap(host.bitmapImageRepForCachingDisplay(in: host.bounds))
                host.cacheDisplay(in: host.bounds, to: bitmap)
                let png = try XCTUnwrap(bitmap.representation(using: .png, properties: [:]))
                try png.write(to: directory.appendingPathComponent("table-\(theme)-\(Int(width)).png"))
            }
        }
    }

    @MainActor
    private func hosting(_ rows: [[String]], width: CGFloat) -> NSHostingView<some View> {
        let widths = MarkdownTableMetrics.columnWidths(rows: rows, availableWidth: width)
        return NSHostingView(rootView: MarkdownTableGrid(rows: rows, widths: widths)
            .background(MyFundPalette.surface)
            .frame(width: widths.reduce(0, +)))
    }
}
