import XCTest
@testable import MyFundMac

final class WorkflowSecuritySearchTests: XCTestCase {
    private let tencent = WorkflowSecurity(symbol: "00700.HK", name: "腾讯控股", market: "HK")
    private let apple = WorkflowSecurity(symbol: "AAPL", name: "苹果", market: "US")

    func testWebContractPreservesCanonicalExchangeCodeAndSupportsSymbolFallback() throws {
        let response = try JSONDecoder().decode(WorkflowSecurityResponse.self, from: Data(#"{"items":[{"ts_code":"00700.HK","symbol":"00700","name":"腾讯控股","market":"HK"},{"symbol":"AAPL","name":"苹果","market":"US"},{"ts_code":"","symbol":"600519.SH"}]}"#.utf8))
        XCTAssertEqual(response.items.map(\.symbol), ["00700.HK", "AAPL", "600519.SH"])
        XCTAssertEqual(response.items[2].name, "")
        XCTAssertEqual(APIEndpoint.securitySearch("腾讯 控股", limit: 8), "search?q=%E8%85%BE%E8%AE%AF%20%E6%8E%A7%E8%82%A1&limit=8")
    }

    func testMultiSymbolQueryAndSelectionReplaceOnlyActiveFragment() {
        XCTAssertEqual(WorkflowSecuritySearchModel.query(in: "600519.SH，腾讯", multiple: true), "腾讯")
        XCTAssertEqual(WorkflowSecuritySearchModel.query(in: "600519.SH\n苹", multiple: true), "苹")
        XCTAssertEqual(WorkflowSecuritySearchModel.query(in: "AAPL, ", multiple: true), "")
        XCTAssertEqual(WorkflowSecuritySearchModel.selecting(tencent, in: "腾讯", multiple: false), "00700.HK")
        XCTAssertEqual(WorkflowSecuritySearchModel.selecting(tencent, in: "AAPL, 腾", multiple: true), "AAPL, 00700.HK, ")
        XCTAssertEqual(WorkflowSecuritySearchModel.selecting(tencent, in: "AAPL, ", multiple: true), "AAPL, 00700.HK, ")
        XCTAssertEqual(WorkflowSecuritySearchModel.selecting(apple, in: "AAPL，苹果", multiple: true), "AAPL, ")
        XCTAssertEqual(WorkflowSecuritySearchModel.selecting(apple, in: "600519.SH\n苹果", multiple: true), "600519.SH, AAPL, ")
    }

    @MainActor
    func testTypedNameCannotBeSavedAsProductCodeAndSelectionSupportsUndo() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://search.invalid/")!), preview: true)
        let product = try XCTUnwrap(model.graph.nodes.first { $0.type == "product" })
        model.setStringData(nodeID: product.id, key: "symbol", value: "腾讯")
        XCTAssertTrue(model.validationMessage?.contains("选择产品") == true)
        model.setStringData(nodeID: product.id, key: "symbol", value: tencent.symbol)
        XCTAssertNil(model.validationMessage)
        model.undoGraphChange()
        XCTAssertEqual(model.graph.nodes.first(where: { $0.id == product.id })?.data["symbol"], .string("腾讯"))
        model.undoGraphChange()
        XCTAssertNil(model.validationMessage)
        model.symbolsText = "00700.HK, 苹果"
        XCTAssertTrue(model.validationMessage?.contains("选择标的") == true)
        model.symbolsText = "00700.HK, AAPL, "
        XCTAssertNil(model.validationMessage)
    }

    @MainActor
    func testDebounceCancelsPreviousQueryBeforeRequest() async {
        let calls = QueryRecorder()
        let model = WorkflowSecuritySearchModel()
        let result = tencent
        model.update("腾", fetch: { query in await calls.append(query); return [result] }, debounce: 30_000_000)
        model.update("腾讯", fetch: { query in await calls.append(query); return [result] }, debounce: 1_000_000)
        await model.pendingSearch?.value
        let recorded = await calls.queries
        XCTAssertEqual(recorded, ["腾讯"])
        XCTAssertEqual(model.results, [tencent])
        XCTAssertFalse(model.isSearching)
    }

    @MainActor
    func testLateOldResponseNeverReplacesNewResults() async {
        let model = WorkflowSecuritySearchModel()
        let oldResult = tencent
        let newResult = apple
        let started = expectation(description: "old request entered fetch")
        model.update("腾讯", fetch: { _ in
            started.fulfill()
            // Simulate a transport that returns a value even after cancellation.
            try? await Task.sleep(nanoseconds: 100_000_000)
            return [oldResult]
        }, debounce: 0)
        let oldTask = model.pendingSearch
        await fulfillment(of: [started], timeout: 1)
        model.update("苹果", fetch: { _ in [newResult] }, debounce: 0)
        await model.pendingSearch?.value
        await oldTask?.value
        XCTAssertEqual(model.results, [apple])
        XCTAssertNil(model.errorMessage)
        XCTAssertFalse(model.isSearching)
    }

    @MainActor
    func testDismissAndEmptyQueryCancelAndClearPendingResults() async {
        let model = WorkflowSecuritySearchModel()
        let result = tencent
        model.update("腾讯", fetch: { _ in [result] }, debounce: 30_000_000)
        let task = model.pendingSearch
        model.dismiss()
        await task?.value
        XCTAssertTrue(model.results.isEmpty)
        XCTAssertFalse(model.isSearching)
        XCTAssertFalse(model.didSearch)
        model.update(" \n ", fetch: { _ in XCTFail("Empty query must not hit API"); return [] }, debounce: 0)
        XCTAssertNil(model.pendingSearch)
    }

    @MainActor
    func testEmptyErrorRetryAndKeyboardSelection() async {
        let model = WorkflowSecuritySearchModel()
        model.update("unknown", fetch: { _ in [] }, debounce: 0)
        await model.pendingSearch?.value
        XCTAssertTrue(model.didSearch)
        XCTAssertTrue(model.results.isEmpty)
        model.update("腾讯", fetch: { _ in throw APIError.timedOut }, debounce: 0)
        await model.pendingSearch?.value
        XCTAssertNotNil(model.errorMessage)
        XCTAssertFalse(model.isSearching)
        let items = [tencent, apple, tencent, WorkflowSecurity(symbol: "", name: "bad", market: "")]
        model.update("retry", fetch: { _ in items }, debounce: 0)
        await model.pendingSearch?.value
        XCTAssertEqual(model.results, [tencent, apple])
        XCTAssertNil(model.errorMessage)
        model.moveSelection(-1)
        XCTAssertEqual(model.activeIndex, 1)
        model.moveSelection(1)
        XCTAssertEqual(model.activeIndex, 0)
    }

    @MainActor
    func testSearchUsesEncodedWebEndpointAndDecodesResponse() async {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SecuritySearchURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "https://search.invalid/api/")!, session: URLSession(configuration: configuration))
        let model = WorkflowSecuritySearchModel()
        model.update("腾讯") { query in
            let response: WorkflowSecurityResponse = try await api.request(APIEndpoint.securitySearch(query))
            return response.items
        }
        await model.pendingSearch?.value
        XCTAssertEqual(model.results, [tencent])
        XCTAssertNil(model.errorMessage)
    }
}

private actor QueryRecorder {
    private(set) var queries: [String] = []
    func append(_ query: String) { queries.append(query) }
}

private final class SecuritySearchURLProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        guard let url = request.url else { return }
        let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
        XCTAssertEqual(url.path, "/api/search")
        XCTAssertEqual(components?.queryItems?.first(where: { $0.name == "q" })?.value, "腾讯")
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(#"{"items":[{"ts_code":"00700.HK","symbol":"00700","name":"腾讯控股","market":"HK"}]}"#.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
