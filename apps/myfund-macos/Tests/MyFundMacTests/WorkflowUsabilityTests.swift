import XCTest
@testable import MyFundMac

final class WorkflowUsabilityTests: XCTestCase {
    private func node(_ id: String = "test", x: Double, y: Double) -> WorkflowNode {
        WorkflowNode(id: id, type: "indicator", position: WorkflowPoint(x: x, y: y), data: [:])
    }

    func testCoordinateRoundTripAcrossZoomLevelsAndNegativeOffsets() {
        for zoom: CGFloat in [0.05, 0.6, 1, 3] {
            let viewport = WorkflowViewport(zoom: zoom, offset: CGSize(width: -325, height: 761))
            for point in [CGPoint(x: -5000, y: -2200), .zero, CGPoint(x: 920, y: 734)] {
                let roundTrip = viewport.worldPoint(viewport.screenPoint(point))
                XCTAssertEqual(roundTrip.x, point.x, accuracy: 0.00001)
                XCTAssertEqual(roundTrip.y, point.y, accuracy: 0.00001)
            }
        }
    }

    func testZoomKeepsCursorAnchorAndClampsWithoutNaN() {
        let viewport = WorkflowViewport(zoom: 0.8, offset: CGSize(width: 321, height: -90))
        let anchor = CGPoint(x: 178, y: 285)
        for requested: CGFloat in [0.001, 1, 10] {
            let next = viewport.zoomed(to: requested, at: anchor)
            XCTAssertEqual(next.worldPoint(anchor).x, viewport.worldPoint(anchor).x, accuracy: 0.00001)
            XCTAssertEqual(next.worldPoint(anchor).y, viewport.worldPoint(anchor).y, accuracy: 0.00001)
            XCTAssertTrue((0.05...3).contains(next.zoom))
        }
        XCTAssertEqual(viewport.zoomed(to: .nan, at: anchor), viewport)
    }

    func testFitRestoresNodesAboveAndLeftOfOrigin() {
        let nodes = [node("a", x: -1800, y: -1300), node("b", x: 800, y: 960)]
        let size = CGSize(width: 748, height: 615)
        let viewport = WorkflowViewport.fitted(nodes: nodes, in: size)
        XCTAssertLessThan(viewport.zoom, 0.6)
        for node in nodes {
            let point = viewport.screenPoint(CGPoint(x: node.position.x, y: node.position.y))
            XCTAssertGreaterThanOrEqual(point.x, 0)
            XCTAssertGreaterThanOrEqual(point.y, 0)
            XCTAssertLessThanOrEqual(point.x + WorkflowViewport.nodeSize.width * viewport.zoom, size.width)
            XCTAssertLessThanOrEqual(point.y + WorkflowViewport.nodeSize.height * viewport.zoom, size.height)
        }
    }

    func testOverviewSelectionRestoresReadableNodeAndNormalSelectionDoesNotJump() {
        let target = node(x: -2400, y: 960)
        let size = CGSize(width: 748, height: 615)
        let overview = WorkflowViewport(zoom: 0.05, offset: .zero)
        let edit = overview.revealing(target, in: size)
        XCTAssertEqual(edit.zoom, 1)
        let center = edit.screenPoint(CGPoint(x: target.position.x + 92, y: target.position.y + 43))
        XCTAssertEqual(center, CGPoint(x: size.width / 2, y: size.height / 2))
        XCTAssertEqual(edit.revealing(target, in: size), edit)
        XCTAssertEqual(WorkflowViewport.fitted(nodes: [], in: .zero), WorkflowViewport())
    }

    func testIndicatorSearchUsesTranslatedLabelsAbbreviationsStatesAndProductScope() {
        let stock = WorkflowIndicatorCatalog.fields(for: "03330.HK")
        XCTAssertEqual(Set(WorkflowIndicatorCatalog.matching("rsi", in: stock).map(\.path)), ["rsi6", "rsi14"])
        XCTAssertEqual(WorkflowIndicatorCatalog.matching("布林 下轨", in: stock).map(\.path), ["boll_lower", "boll_pos", "boll_break"])
        XCTAssertTrue(WorkflowIndicatorCatalog.matching("   \n", in: stock).count == stock.count)
        XCTAssertTrue(WorkflowIndicatorCatalog.matching("不存在的字段", in: stock).isEmpty)
        XCTAssertTrue(WorkflowIndicatorCatalog.matching("伦敦金", in: stock).isEmpty)
        XCTAssertFalse(WorkflowIndicatorCatalog.matching("伦敦金", in: WorkflowIndicatorCatalog.fields(for: "XAUUSD")).isEmpty)
        XCTAssertEqual(WorkflowIndicatorCatalog.groups(in: stock).first, "price")
        XCTAssertEqual(WorkflowIndicatorCatalog.groups(in: stock).last, "metadata")
    }

    @MainActor
    func testInvalidNodeBadgeAndSaveIssueUseTheSameValidationAndFocus() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://usability.invalid/api/")!), preview: true)
        XCTAssertTrue(model.graph.nodes.allSatisfy { model.nodeValidation($0) == nil })
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        let indicator = try XCTUnwrap(model.graph.nodes.first { $0.id == "wf-indicator" })
        XCTAssertFalse(model.nodeSummary(indicator).isEmpty)
        XCTAssertNotNil(model.nodeValidation(indicator), "A summary must not turn an invalid node green")
        model.selectNode("wf-product")
        XCTAssertTrue(model.presentValidationIssue())
        XCTAssertEqual(model.selectedNodeID, "wf-indicator")
        XCTAssertEqual(model.errorMessage, model.indicatorValidation(indicator))
        model.setIndicatorValue(nodeID: indicator.id, key: "value", text: "12.5")
        XCTAssertFalse(model.presentValidationIssue())
        let edge = try XCTUnwrap(model.graph.edges.first { $0.source == "wf-product" })
        model.removeEdge(edge.id)
        XCTAssertTrue(model.presentValidationIssue())
        XCTAssertEqual(model.selectedNodeID, "wf-product")
    }

    @MainActor
    func testFixedValidationClearsOnlyLocalBannerNotNetworkErrors() async {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://usability.invalid/api/")!), preview: true)
        model.selectIndicatorField(nodeID: "wf-indicator", path: "last")
        XCTAssertTrue(model.presentValidationIssue())
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "30")
        model.refreshPresentedValidationIssue()
        XCTAssertNil(model.errorMessage)
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "")
        XCTAssertTrue(model.presentValidationIssue())
        model.errorMessage = "网络连接失败，请重试"
        model.setIndicatorValue(nodeID: "wf-indicator", key: "value", text: "30")
        model.refreshPresentedValidationIssue()
        XCTAssertEqual(model.errorMessage, "网络连接失败，请重试")
    }

    @MainActor
    func testEveryPromptNodeIsValidatedNotOnlyFirstPrompt() async {
        let model = WorkflowEditorViewModel(task: nil)
        await model.load(apiClient: APIClient(baseURL: URL(string: "https://usability.invalid/api/")!), preview: true)
        model.graph.nodes.append(WorkflowNode(id: "empty-second-prompt", type: "prompt", position: WorkflowPoint(x: 900, y: 700), data: ["text": .string(" ")]))
        XCTAssertTrue(model.presentValidationIssue())
        XCTAssertEqual(model.selectedNodeID, "empty-second-prompt")
        XCTAssertEqual(model.errorMessage, "Harness 节点还没有分析指令")
    }

    @MainActor
    func testDiscardProtectionTracksChangesAndSaveBaseline() async {
        let model = WorkflowEditorViewModel(task: nil)
        let api = APIClient(baseURL: URL(string: "https://usability.invalid/api/")!)
        await model.load(apiClient: api, preview: true)
        XCTAssertFalse(model.requiresDiscardConfirmation)
        model.name += "修改"
        XCTAssertTrue(model.requiresDiscardConfirmation)
        let saved = await model.save(apiClient: api, preview: true)
        XCTAssertTrue(saved)
        XCTAssertFalse(model.requiresDiscardConfirmation)
        model.setStringData(nodeID: "wf-product", key: "symbol", value: "600519.SH")
        XCTAssertTrue(model.requiresDiscardConfirmation)
        model.undoGraphChange()
        XCTAssertFalse(model.requiresDiscardConfirmation)
    }
}
