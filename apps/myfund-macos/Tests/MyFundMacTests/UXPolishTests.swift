import XCTest
import SwiftUI
@testable import MyFundMac

final class UXPolishTests: XCTestCase {
    func testIndicatorCatalogUsesWebLabelsAndTypes() throws {
        XCTAssertGreaterThan(WorkflowIndicatorCatalog.fields.count, 40)
        XCTAssertEqual(Set(WorkflowIndicatorCatalog.fields.map(\.path)).count, WorkflowIndicatorCatalog.fields.count)
        let boll = try XCTUnwrap(WorkflowIndicatorCatalog.field("boll_pos"))
        XCTAssertEqual(boll.label, "布林位置")
        XCTAssertEqual(boll.operators, ["eq", "ne"])
        XCTAssertEqual(boll.options.first(where: { $0.value == "lower" })?.label, "触及或超出下轨")
        XCTAssertEqual(WorkflowIndicatorCatalog.field("change_percent")?.unit, "%")
        XCTAssertTrue(WorkflowIndicatorCatalog.fields(for: "XAUUSD").allSatisfy { $0.group == "metal" })
        XCTAssertFalse(WorkflowIndicatorCatalog.fields(for: "03330.HK").contains { $0.group == "metal" })
    }

    @MainActor
    func testIndicatorSelectionResetsIncompatibleConditionAndSupportsUndo() async throws {
        let model = await previewModel()
        model.selectIndicatorField(nodeID: "wf-indicator", path: "rsi6")
        var node = try indicator(model)
        XCTAssertEqual(node.data["op"], .string("gte"))
        XCTAssertEqual(node.data["value"], .string(""))
        XCTAssertNotNil(model.indicatorValidation(node))
        model.setIndicatorValue(nodeID: node.id, key: "value", text: "30")
        node = try indicator(model)
        XCTAssertEqual(node.data["value"], .number(30))
        XCTAssertNil(model.indicatorValidation(node))
        model.selectIndicatorField(nodeID: node.id, path: "boll_pos")
        node = try indicator(model)
        XCTAssertEqual(node.data["op"], .string("eq"))
        XCTAssertEqual(node.data["value"], .string("upper"))
        XCTAssertTrue(model.nodeSummary(node).contains("触及或超出上轨"))
        model.undoGraphChange()
        XCTAssertEqual(try indicator(model).data["field"], .string("rsi6"))
    }

    @MainActor
    func testIndicatorEmptyNumericValueNeverSilentlyBecomesZero() async throws {
        let model = await previewModel()
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "")
        XCTAssertEqual(try indicator(model).data["value"], .string(""))
        XCTAssertNotNil(model.validationMessage)
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "0")
        XCTAssertEqual(try indicator(model).data["value"], .number(0))
        XCTAssertNil(model.validationMessage)
    }

    @MainActor
    func testIndicatorRangeValidationAndCleanup() async throws {
        let model = await previewModel()
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        model.setIndicatorOperator(nodeID: "wf-indicator", op: "between")
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "100")
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value2", text: "50")
        XCTAssertEqual(model.validationMessage, "区间上限必须大于或等于下限")
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value2", text: "150")
        XCTAssertNil(model.validationMessage)
        model.setIndicatorOperator(nodeID: "wf-indicator", op: "gt")
        XCTAssertNil(try indicator(model).data["value2"])
    }

    @MainActor
    func testLegacyIndicatorIsPreservedUntilUserChangesIt() async throws {
        let model = await previewModel()
        model.setStringData(nodeID: "wf-indicator", key: "op", value: "lte")
        XCTAssertNotNil(model.indicatorValidation(try indicator(model)))
        XCTAssertEqual(try indicator(model).data["op"], .string("lte"))
        model.setStringData(nodeID: "wf-indicator", key: "field", value: "custom_future_field")
        XCTAssertEqual(try indicator(model).data["field"], .string("custom_future_field"))
        XCTAssertTrue(model.nodeSummary(try indicator(model)).contains("custom_future_field"))
    }

    func testMarkdownDisplayKeepsLinksAndUsesRestrainedEmphasisWithoutMutatingCache() throws {
        let source = "普通 **重点** [来源](https://example.invalid) `code`"
        let raw = MarkdownInlineRenderer.attributedString(from: source)
        XCTAssertTrue(raw.runs.contains { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true })
        let display = MarkdownInlineRenderer.displayString(from: source)
        XCTAssertEqual(String(raw.characters), String(display.characters))
        XCTAssertEqual(display.runs.first?.font, Font.system(size: 16, weight: .light, design: .default))
        XCTAssertTrue(display.runs.contains { $0.font == Font.system(size: 16, weight: .medium, design: .default) })
        XCTAssertTrue(display.runs.contains { $0.link == URL(string: "https://example.invalid") })
        XCTAssertTrue(MarkdownInlineRenderer.attributedString(from: source).runs.contains { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true })
    }

    @MainActor
    func testIndicatorAllowsFractionalAndNegativeTypingWithoutLosingDecimalPoint() async throws {
        let model = await previewModel()
        model.selectIndicatorField(nodeID: "wf-indicator", path: "change_percent")
        for partial in ["-", "-0", "-0.", "1e-"] {
            model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: partial)
            XCTAssertEqual(try indicator(model).data["value"], .string(partial))
        }
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "-0.25")
        XCTAssertEqual(try indicator(model).data["value"], .number(-0.25))
        XCTAssertNil(model.validationMessage)
        XCTAssertNotNil(JSONValue.number(1e100).stringValue)
    }

    @MainActor
    func testStockAndFundCacheStateAndTimestampsAreIndependent() async {
        let model = WatchlistViewModel()
        let api = mockClient()
        UXURLProtocol.handler = { request in
            .init(json: request.url!.path.contains("fund")
                ? #"{"items":[],"stale":true,"updated_at":"fund-time"}"#
                : #"{"items":[],"stale":false,"updated_at":"stock-time"}"#)
        }
        await model.switchGroup(1, apiClient: api, preview: false)
        XCTAssertFalse(model.isStale)
        XCTAssertTrue(model.fundsAreStale)
        XCTAssertEqual(model.updatedAt, "stock-time")
        XCTAssertEqual(model.fundUpdatedAt, "fund-time")
        UXURLProtocol.handler = { _ in .init(json: #"{"items":[],"stale":false}"#) }
        await model.loadFunds(apiClient: api, preview: false)
        XCTAssertFalse(model.fundsAreStale)
        XCTAssertNil(model.fundUpdatedAt)
        XCTAssertEqual(model.updatedAt, "stock-time")
    }

    @MainActor
    func testLatestSelectedWatchlistGroupWinsOverSlowPreviousRequest() async {
        UXURLProtocol.handler = { request in
            if request.url!.path.contains("fund") { return .init(json: #"{"items":[],"stale":false}"#) }
            let first = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems?
                .first(where: { $0.name == "group_id" })?.value == "1"
            return .init(json: first
                ? #"{"items":[{"id":1,"symbol":"FIRST","name":"first"}],"stale":true}"#
                : #"{"items":[{"id":2,"symbol":"SECOND","name":"second"}],"stale":false}"#,
                delay: first ? 0.15 : 0)
        }
        let model = WatchlistViewModel()
        let api = mockClient()
        let old = Task { await model.switchGroup(1, apiClient: api, preview: false) }
        while model.selectedGroupID != 1 { await Task.yield() }
        await model.switchGroup(2, apiClient: api, preview: false)
        await old.value
        XCTAssertEqual(model.selectedGroupID, 2)
        XCTAssertEqual(model.quotes.first?.symbol, "SECOND")
        XCTAssertFalse(model.isStale)
        XCTAssertFalse(model.isLoading)
    }

    @MainActor
    func testDirtyDraftCannotRunSavedVersionAndUndoRestoresBaseline() async throws {
        let json = #"{"id":42,"name":"test","task_type":"CUSTOM","schedule_type":"none","schedule_value":"","enabled":false,"status":"paused","prompt":"OLD"}"#
        let task = try JSONDecoder().decode(AutomationTask.self, from: Data(json.utf8))
        let model = WorkflowEditorViewModel(task: task)
        await model.load(apiClient: mockClient(), preview: true)
        XCTAssertFalse(model.hasUnsavedChanges)
        model.promptText = "NEW"
        XCTAssertTrue(model.hasUnsavedChanges)
        XCTAssertFalse(model.canRun)
        await model.run(apiClient: mockClient(), preview: true)
        XCTAssertTrue(model.errorMessage?.contains("先保存") == true)
        model.promptText = "OLD"
        XCTAssertFalse(model.hasUnsavedChanges)
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        XCTAssertTrue(model.hasUnsavedChanges)
        model.undoGraphChange()
        XCTAssertFalse(model.hasUnsavedChanges)
    }

    private func mockClient() -> APIClient {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [UXURLProtocol.self]
        return APIClient(baseURL: URL(string: "https://review.invalid/api/")!, session: URLSession(configuration: configuration))
    }

    @MainActor
    private func previewModel() async -> WorkflowEditorViewModel {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://review.invalid/")!), preview: true)
        return model
    }

    @MainActor
    private func indicator(_ model: WorkflowEditorViewModel) throws -> WorkflowNode {
        try XCTUnwrap(model.graph.nodes.first { $0.id == "wf-indicator" })
    }
}

private final class UXURLProtocol: URLProtocol, @unchecked Sendable {
    struct Reply: Sendable { var json: String; var delay: Double = 0 }
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) -> Reply)?
    private let lock = NSLock()
    private var cancelled = false
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let reply = Self.handler?(request) else { return }
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay) { [self] in
            lock.lock()
            defer { lock.unlock() }
            guard !cancelled else { return }
            let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(reply.json.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
    }
    override func stopLoading() { lock.withLock { cancelled = true } }
}
