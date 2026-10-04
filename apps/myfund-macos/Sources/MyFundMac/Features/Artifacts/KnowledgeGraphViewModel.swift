import Foundation

@MainActor
final class KnowledgeGraphViewModel: ObservableObject {
    @Published private(set) var graph = KnowledgeGraphResponse(nodes: [], links: [])
    @Published private(set) var stats: KnowledgeStats?
    @Published private(set) var isLoading = false
    @Published private(set) var selectedDetail: KnowledgeEntityDetail?
    @Published private(set) var isLoadingDetail = false
    @Published private(set) var isReindexing = false
    @Published var watchlistedOnly = false
    @Published var includeDocuments = false
    @Published var entityType = ""
    @Published var searchQuery = ""
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    var filteredNodes: [KnowledgeGraphNode] {
        let query = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return graph.nodes }
        return graph.nodes.filter {
            $0.name.localizedCaseInsensitiveContains(query)
                || ($0.code?.localizedCaseInsensitiveContains(query) == true)
        }
    }

    func load(apiClient: APIClient, preview: Bool) async {
        guard !isLoading else { return }
        isLoading = true
        errorMessage = nil
        statusMessage = nil
        defer { isLoading = false }

        if preview {
            let full = Self.previewGraph
            let nodes = full.nodes.filter { node in
                (!watchlistedOnly || node.watchlisted)
                    && (entityType.isEmpty || node.entityType == entityType)
            }
            let ids = Set(nodes.map(\.id))
            graph = KnowledgeGraphResponse(
                nodes: nodes,
                links: full.links.filter { ids.contains($0.sourceID) && ids.contains($0.targetID) }
            )
            stats = KnowledgeStats(
                documentCount: 36,
                entityCount: 18,
                edgeCount: 42,
                lastExtractedAt: "2026-10-01 15:45",
                documentsByStatus: ["done": 36]
            )
            return
        }

        do {
            let graphResponse: KnowledgeGraphResponse = try await apiClient.request(
                APIEndpoint.knowledgeGraph(
                    entityType: entityType.isEmpty ? nil : entityType,
                    watchlisted: watchlistedOnly,
                    includeDocuments: includeDocuments
                )
            )
            let statsResponse: KnowledgeStats = try await apiClient.request(APIEndpoint.knowledgeStats)
            graph = graphResponse
            stats = statsResponse
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func loadDetail(_ node: KnowledgeGraphNode, apiClient: APIClient, preview: Bool) async {
        guard node.id > 0, node.entityType != "doc", !isLoadingDetail else { return }
        isLoadingDetail = true
        selectedDetail = nil
        errorMessage = nil
        defer { isLoadingDetail = false }
        if preview {
            selectedDetail = Self.previewDetail(for: node)
            return
        }
        do {
            let response: KnowledgeEntityDetail = try await apiClient.request(APIEndpoint.knowledgeEntity(node.id))
            selectedDetail = response
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func clearDetail() {
        selectedDetail = nil
    }

    func reindex(apiClient: APIClient, preview: Bool) async {
        guard !isReindexing else { return }
        isReindexing = true
        errorMessage = nil
        statusMessage = nil
        defer { isReindexing = false }
        if preview {
            statusMessage = "知识图谱重建任务已启动"
            return
        }
        do {
            let response: KnowledgeReindexResponse = try await apiClient.request(
                APIEndpoint.knowledgeReindex,
                method: .post,
                body: [String: String]()
            )
            statusMessage = response.started ? "知识图谱重建任务已启动" : "知识图谱正在重建中"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private static func previewDetail(for node: KnowledgeGraphNode) -> KnowledgeEntityDetail {
        let documents = [
            KnowledgeDocument(id: 301, title: "\(node.name)投资分析报告", relativePath: "15/artifacts/analysis/\(node.name)-analysis.md", readPath: "analysis/\(node.name)-analysis.md", documentDate: "2026-10-01", status: "done", updatedAt: "2026-10-01 15:45"),
            KnowledgeDocument(id: 302, title: "\(node.name)跟踪纪要", relativePath: "15/artifacts/automation/\(node.name)-watch.md", readPath: "automation/\(node.name)-watch.md", documentDate: "2026-09-30", status: "done", updatedAt: "2026-09-30 18:00"),
        ]
        let related = previewGraph.nodes.filter { $0.id != node.id }.prefix(3).enumerated().map { offset, item in
            KnowledgeRelatedEntity(
                id: item.id,
                entityType: item.entityType,
                name: item.name,
                code: item.code,
                watchlisted: item.watchlisted,
                documentCount: item.documentCount,
                mentionTotal: item.mentionTotal,
                weight: 8 - offset,
                relationNote: "在多份研究产物中共同出现",
                relationType: "co_occurrence"
            )
        }
        return KnowledgeEntityDetail(
            id: node.id,
            entityType: node.entityType,
            name: node.name,
            code: node.code,
            watchlisted: node.watchlisted,
            documentCount: node.documentCount,
            mentionTotal: node.mentionTotal,
            documents: documents,
            relatedEntities: Array(related)
        )
    }

    private static let previewGraph: KnowledgeGraphResponse = {
        let nodes = [
            KnowledgeGraphNode(id: 1, entityType: "hk", name: "腾讯控股", code: "00700", watchlisted: true, documentCount: 12, mentionTotal: 36, size: 46),
            KnowledgeGraphNode(id: 2, entityType: "industry", name: "互联网平台", code: nil, watchlisted: false, documentCount: 10, mentionTotal: 24, size: 40),
            KnowledgeGraphNode(id: 3, entityType: "hk", name: "灵宝黄金", code: "03330", watchlisted: true, documentCount: 8, mentionTotal: 19, size: 36),
            KnowledgeGraphNode(id: 4, entityType: "industry", name: "贵金属", code: nil, watchlisted: false, documentCount: 9, mentionTotal: 28, size: 40),
            KnowledgeGraphNode(id: 5, entityType: "us", name: "苹果", code: "AAPL", watchlisted: true, documentCount: 7, mentionTotal: 18, size: 34),
            KnowledgeGraphNode(id: 6, entityType: "concept", name: "人工智能", code: nil, watchlisted: false, documentCount: 11, mentionTotal: 32, size: 43),
            KnowledgeGraphNode(id: 7, entityType: "stock", name: "贵州茅台", code: "600519", watchlisted: true, documentCount: 6, mentionTotal: 12, size: 31),
            KnowledgeGraphNode(id: 8, entityType: "industry", name: "消费", code: nil, watchlisted: false, documentCount: 8, mentionTotal: 16, size: 35),
            KnowledgeGraphNode(id: 9, entityType: "stock", name: "兴业银锡", code: "000426", watchlisted: true, documentCount: 5, mentionTotal: 13, size: 30),
        ]
        let links = [
            KnowledgeGraphLink(sourceID: 1, targetID: 2, relationType: "co_occur", weight: 9),
            KnowledgeGraphLink(sourceID: 1, targetID: 6, relationType: "co_occur", weight: 7),
            KnowledgeGraphLink(sourceID: 3, targetID: 4, relationType: "co_occur", weight: 8),
            KnowledgeGraphLink(sourceID: 9, targetID: 4, relationType: "co_occur", weight: 6),
            KnowledgeGraphLink(sourceID: 5, targetID: 6, relationType: "co_occur", weight: 8),
            KnowledgeGraphLink(sourceID: 7, targetID: 8, relationType: "co_occur", weight: 7),
            KnowledgeGraphLink(sourceID: 2, targetID: 6, relationType: "co_occur", weight: 5),
            KnowledgeGraphLink(sourceID: 4, targetID: 8, relationType: "co_occur", weight: 3),
        ]
        return KnowledgeGraphResponse(nodes: nodes, links: links)
    }()
}
