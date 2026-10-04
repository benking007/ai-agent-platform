import XCTest
@testable import MyFundMac

/// Exhaustive, offline designer contract tests. These do not claim to execute
/// financial calculations, production schedules or real notification delivery.
final class AutomationIndicatorMatrixTests: XCTestCase {
    private struct WebFixture: Decodable {
        struct Field: Decodable {
            let path: String
            let label: String
            let type: String
            let unit: String
            let role: String?
            let options: [WorkflowIndicatorField.Option]?
        }
        let stock: [Field]
        let metal: [Field]
    }

    func testEntireCatalogMatchesIndependentWebFixture() throws {
        let url = try XCTUnwrap(Bundle.module.url(forResource: "WebIndicatorFields", withExtension: "json", subdirectory: "Fixtures"))
        let fixture = try JSONDecoder().decode(WebFixture.self, from: Data(contentsOf: url))
        let expected = fixture.stock + fixture.metal.filter { $0.role != "meta" }
        XCTAssertEqual(expected.count, 64)
        XCTAssertEqual(Set(WorkflowIndicatorCatalog.fields.map(\.path)), Set(expected.map(\.path)))
        XCTAssertEqual(WorkflowIndicatorCatalog.fields.count, expected.count)
        for field in expected {
            let actual = try XCTUnwrap(WorkflowIndicatorCatalog.field(field.path), field.path)
            XCTAssertEqual(actual.label, field.label, field.path)
            XCTAssertEqual(actual.type, field.type, field.path)
            XCTAssertEqual(actual.unit, field.unit, field.path)
            XCTAssertEqual(actual.options.map(\.value), field.options?.map(\.value) ?? [], field.path)
            XCTAssertEqual(actual.options.map(\.label), field.options?.map(\.label) ?? [], field.path)
            XCTAssertFalse(WorkflowIndicatorCatalog.groupTitle(actual.group).isEmpty)
        }
        XCTAssertEqual(WorkflowIndicatorCatalog.fields(for: "600519.SH").count, 39)
        XCTAssertEqual(WorkflowIndicatorCatalog.fields(for: "xauusd").count, 25)
        XCTAssertEqual(WorkflowIndicatorCatalog.fields(for: " XAGUSD ").count, 25)
    }

    @MainActor
    func testEveryFieldEveryOperatorAndEveryEnumChoiceRoundTrips() async throws {
        var cases = 0
        for field in WorkflowIndicatorCatalog.fields {
            let model = await makeModel(field)
            for op in field.operators {
                model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
                model.setIndicatorOperator(nodeID: "wf-indicator", op: op)
                let values = field.isNumber ? ["-1.25", "0", "123.75"] : field.options.isEmpty ? ["测试文本"] : field.options.map(\.value)
                for value in values {
                    model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: value)
                    if ["between", "not_between"].contains(op) {
                        model.setIndicatorValue(nodeID: "wf-indicator", key: "value2", text: "200.5")
                    }
                    let node = try indicator(model)
                    let context = "\(field.path) / \(op) / \(value)"
                    XCTAssertNil(model.indicatorValidation(node), context)
                    XCTAssertNil(model.validationMessage, context)
                    XCTAssertTrue(model.indicatorSummary(node).contains(field.label), context)
                    let expectedValue = field.options.first { $0.value == value }?.label ?? value
                    XCTAssertTrue(model.indicatorSummary(node).contains(expectedValue), context)
                    if !field.unit.isEmpty { XCTAssertTrue(model.indicatorSummary(node).contains(field.unit), context) }
                    let data = try JSONEncoder().encode(model.graph)
                    let decoded = try JSONDecoder().decode(WorkflowGraph.self, from: data)
                    XCTAssertEqual(decoded, model.graph, context)
                    XCTAssertEqual(decoded.nodes.first { $0.id == node.id }?.data, node.data, context)
                    if field.isNumber { XCTAssertEqual(node.data["value"]?.numberValue, Double(value), context) }
                    cases += 1
                }
            }
            print("INDICATOR_MATRIX_PASS \(field.path) | \(field.label) | \(field.operators.count) operators")
        }
        print("INDICATOR_MATRIX_CASES \(cases)")
        XCTAssertGreaterThan(cases, 1_000)
    }

    @MainActor
    func testEveryNumericFieldRejectsInvalidAndReversedRanges() async throws {
        for field in WorkflowIndicatorCatalog.fields where field.isNumber {
            let model = await makeModel(field)
            model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
            for invalid in ["", " ", "abc", "NaN", "Infinity", "1e999", "-", "1e-", "1,000"] {
                model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: invalid)
                XCTAssertNotNil(model.indicatorValidation(try indicator(model)), "\(field.path): \(invalid)")
            }
            for op in ["between", "not_between"] {
                model.setIndicatorOperator(nodeID: "wf-indicator", op: op)
                model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "50")
                for invalid in ["", "abc", "NaN", "49.99"] {
                    model.setIndicatorValue(nodeID: "wf-indicator", key: "value2", text: invalid)
                    XCTAssertNotNil(model.indicatorValidation(try indicator(model)), "\(field.path): \(op): \(invalid)")
                }
                model.setIndicatorValue(nodeID: "wf-indicator", key: "value2", text: "50")
                XCTAssertNil(model.indicatorValidation(try indicator(model)), "\(field.path): equality bounds")
            }
            model.setIndicatorOperator(nodeID: "wf-indicator", op: "contains")
            XCTAssertNotNil(model.indicatorValidation(try indicator(model)), field.path)
        }
    }

    @MainActor
    func testEveryTextAndEnumFieldRejectsWrongTypeOperatorAndEmptyChoice() async throws {
        for field in WorkflowIndicatorCatalog.fields where !field.isNumber {
            let model = await makeModel(field)
            model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
            for invalid in ["", " "] {
                model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: invalid)
                XCTAssertNotNil(model.indicatorValidation(try indicator(model)), field.path)
            }
            if !field.options.isEmpty {
                model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "unsupported-state")
                XCTAssertNotNil(model.indicatorValidation(try indicator(model)), field.path)
            }
            model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: field.options.first?.value ?? "text")
            model.setIndicatorOperator(nodeID: "wf-indicator", op: "between")
            XCTAssertNotNil(model.indicatorValidation(try indicator(model)), field.path)
        }
    }

    @MainActor
    func testEveryFieldSelectionClearsOldRangeAndUndoRedoPreserveValues() async throws {
        for field in WorkflowIndicatorCatalog.fields {
            let model = await makeModel(field)
            model.setStringData(nodeID: "wf-indicator", key: "value2", value: "obsolete")
            let before = model.graph
            model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
            let after = model.graph
            let node = try indicator(model)
            XCTAssertNil(node.data["value2"], field.path)
            XCTAssertEqual(node.data["op"], .string(field.isNumber ? "gte" : "eq"), field.path)
            XCTAssertEqual(node.data["value"], .string(field.options.first?.value ?? ""), field.path)
            model.undoGraphChange()
            XCTAssertEqual(model.graph, before, field.path)
            model.redoGraphChange()
            XCTAssertEqual(model.graph, after, field.path)
        }
    }

    @MainActor
    func testEveryFieldIsScopedToCorrectProductAndProductSwitchIsVisible() async throws {
        for field in WorkflowIndicatorCatalog.fields {
            let model = await makeModel(field)
            model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
            model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: field.isNumber ? "1" : field.options.first?.value ?? "text")
            XCTAssertNil(model.indicatorValidation(try indicator(model)), field.path)
            model.setStringData(nodeID: "wf-product", key: "symbol", value: field.group == "metal" ? "600519.SH" : "XAUUSD")
            XCTAssertTrue(model.indicatorValidation(try indicator(model))?.contains("不适用") == true, field.path)
        }
    }

    @MainActor
    func testEveryFieldSavePayloadAndReopenedDraft() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [IndicatorEchoURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "https://indicator.invalid/api/")!, session: URLSession(configuration: configuration))
        for field in WorkflowIndicatorCatalog.fields {
            let model = await makeModel(field)
            model.selectIndicatorField(nodeID: "wf-indicator", path: field.path)
            model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: field.isNumber ? "123.75" : field.options.first?.value ?? "测试文本")
            let saved = await model.save(apiClient: api, preview: false)
            XCTAssertTrue(saved, "\(field.path): \(model.errorMessage ?? "")")
            let task = try XCTUnwrap(model.task, field.path)
            let reopened = WorkflowEditorViewModel(task: task)
            XCTAssertEqual(reopened.graph, model.graph, field.path)
            XCTAssertEqual(try indicator(reopened).data, try indicator(model).data, field.path)
            XCTAssertEqual(reopened.symbolsText, field.group == "metal" ? "XAUUSD" : "03330.HK")
            XCTAssertFalse(model.hasUnsavedChanges, field.path)
        }
    }

    @MainActor
    func testTriggerBoundariesAndOptionalCooldownUndo() async throws {
        let model = await makeModel(WorkflowIndicatorCatalog.fields[0])
        func trigger() throws -> WorkflowNode { try XCTUnwrap(model.graph.nodes.first { $0.type == "trigger" }) }
        let id = try trigger().id
        for value in ["", "abc", "NaN", "1e999", "0", "59", "60.5", "-60"] {
            model.setNumberData(nodeID: id, key: "intervalSec", value: value)
            XCTAssertNotNil(model.triggerValidation(try trigger()), value)
        }
        model.setNumberData(nodeID: id, key: "intervalSec", value: "60")
        for value in ["", "abc", "-1", "101", "0.5"] {
            model.setNumberData(nodeID: id, key: "dailyLimit", value: value)
            XCTAssertNotNil(model.triggerValidation(try trigger()), value)
        }
        for value in ["0", "3", "100"] {
            model.setNumberData(nodeID: id, key: "dailyLimit", value: value)
            XCTAssertNil(model.triggerValidation(try trigger()), value)
        }
        for value in ["-1", "1.5", "NaN"] {
            model.setOptionalNumberData(nodeID: id, key: "cooldownSec", text: value)
            XCTAssertNotNil(model.triggerValidation(try trigger()), value)
        }
        model.setOptionalNumberData(nodeID: id, key: "cooldownSec", text: "120")
        XCTAssertNil(model.triggerValidation(try trigger()))
        model.setOptionalNumberData(nodeID: id, key: "cooldownSec", text: "")
        XCTAssertNil(try trigger().data["cooldownSec"])
        XCTAssertNil(model.triggerValidation(try trigger()))
        model.undoGraphChange()
        XCTAssertEqual(try trigger().data["cooldownSec"], .number(120))
    }

    @MainActor
    func testDisconnectedDisplayChainCannotSaveAndReconnectRestoresValidity() async throws {
        let model = await makeModel(WorkflowIndicatorCatalog.fields[0])
        let edge = try XCTUnwrap(model.graph.edges.first { $0.source == "wf-product" })
        model.removeEdge(edge.id)
        XCTAssertNotNil(model.validationMessage)
        let saved = await model.save(apiClient: APIClient(baseURL: URL(string: "https://indicator.invalid/api/")!), preview: true)
        XCTAssertFalse(saved)
        model.connect(edge.source, to: edge.target)
        XCTAssertNil(model.validationMessage)
        model.addNode("indicator")
        let product = try XCTUnwrap(model.graph.nodes.first { $0.id == edge.source })
        XCTAssertTrue(model.validTargets(from: product).isEmpty, "Display nodes cannot fan out and silently break Web chain resolution")
        model.undoGraphChange()
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "1.")
        let normalizedSave = await model.save(apiClient: APIClient(baseURL: URL(string: "https://indicator.invalid/api/")!), preview: true)
        XCTAssertTrue(normalizedSave)
        XCTAssertEqual(try indicator(model).data["value"], .number(1))
    }

    @MainActor
    private func makeModel(_ field: WorkflowIndicatorField) async -> WorkflowEditorViewModel {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://indicator.invalid/api/")!), preview: true)
        if field.group == "metal" {
            model.setStringData(nodeID: "wf-product", key: "symbol", value: "XAUUSD")
            model.symbolsText = "XAUUSD"
        }
        return model
    }

    @MainActor
    private func indicator(_ model: WorkflowEditorViewModel) throws -> WorkflowNode {
        try XCTUnwrap(model.graph.nodes.first { $0.id == "wf-indicator" })
    }
}

private final class IndicatorEchoURLProtocol: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        do {
            var data = request.httpBody
            if data == nil, let stream = request.httpBodyStream {
                stream.open(); defer { stream.close() }
                var bytes = [UInt8](repeating: 0, count: 4096)
                var body = Data()
                while stream.hasBytesAvailable {
                    let count = stream.read(&bytes, maxLength: bytes.count)
                    if count <= 0 { break }
                    body.append(bytes, count: count)
                }
                data = body
            }
            var json = try XCTUnwrap(try JSONSerialization.jsonObject(with: XCTUnwrap(data)) as? [String: Any])
            XCTAssertEqual(request.url?.path, "/api/automations")
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertEqual(json["task_type"] as? String, "workflow")
            json["id"] = 700
            json["status"] = "paused"
            json["definition_version"] = 1
            let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: try JSONSerialization.data(withJSONObject: json))
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}
