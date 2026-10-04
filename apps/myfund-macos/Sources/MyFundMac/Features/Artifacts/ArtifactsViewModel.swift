import Foundation

@MainActor
final class ArtifactsViewModel: ObservableObject {
    @Published private(set) var nodes: [ArtifactNode] = []
    @Published private(set) var document: ArtifactDocument?
    @Published private(set) var binaryData: Data?
    @Published private(set) var isLoading = false
    @Published private(set) var isLoadingDocument = false
    @Published private(set) var isExporting = false
    @Published var selection: ArtifactNode?
    @Published var errorMessage: String?
    @Published var statusMessage: String?
    private var selectionGeneration = 0

    var files: [ArtifactNode] { flatten(nodes).filter { !$0.isDirectory } }

    func filteredFiles(kind: String) -> [ArtifactNode] {
        files.filter { resolvedKind(for: $0) == kind }
    }

    func resolvedKind(for node: ArtifactNode) -> String {
        if let kind = node.kind?.lowercased(), !kind.isEmpty { return kind }
        let root = node.path.split(separator: "/").first.map(String.init)?.lowercased()
        return root == "automation" ? "automation" : "analysis"
    }

    func clearSelection() {
        selectionGeneration += 1
        isLoadingDocument = false
        selection = nil
        document = nil
        binaryData = nil
    }

    func load(apiClient: APIClient, preview: Bool, selecting preferredPath: String? = nil) async {
        if preview {
            nodes = Self.previewNodes
            let selected = preferredPath.flatMap { path in files.first(where: { $0.path == path }) } ?? files.first
            if let selected {
                await select(selected, apiClient: apiClient, preview: true)
            }
            return
        }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            let response: ArtifactTreeResponse = try await apiClient.request(APIEndpoint.artifactTree)
            nodes = response.children
            var selected = preferredPath.flatMap { path in files.first(where: { $0.path == path }) }
            if selected == nil, let preferredPath, !preferredPath.isEmpty {
                let name = (preferredPath as NSString).lastPathComponent
                let ext = (name as NSString).pathExtension
                let synthetic = ArtifactNode(
                    name: name.isEmpty ? "分析产物" : name,
                    path: preferredPath,
                    type: "file",
                    ext: ext.isEmpty ? nil : ext,
                    kind: "analysis",
                    size: 0,
                    mtime: 0,
                    children: nil
                )
                nodes.insert(synthetic, at: 0)
                selected = synthetic
            }
            if let selected = selected ?? files.first {
                await select(selected, apiClient: apiClient, preview: false)
            }
        } catch {
            nodes = []
            errorMessage = error.localizedDescription
        }
    }

    func select(_ node: ArtifactNode, apiClient: APIClient, preview: Bool) async {
        guard !node.isDirectory else { return }
        selectionGeneration += 1
        let generation = selectionGeneration
        selection = node
        document = nil
        binaryData = nil
        errorMessage = nil
        statusMessage = nil
        if preview {
            isLoadingDocument = false
            document = ArtifactDocument(
                name: node.name,
                ext: node.ext ?? "md",
                size: node.size,
                content: Self.previewDocument.content,
                isBinary: false
            )
            return
        }
        isLoadingDocument = true
        defer { if generation == selectionGeneration { isLoadingDocument = false } }
        do {
            let response: ArtifactDocument = try await apiClient.request(APIEndpoint.artifactRead(node.path))
            guard generation == selectionGeneration else { return }
            let bytes = response.isBinary ? try await apiClient.download(APIEndpoint.artifactFile(node.path)) : nil
            guard generation == selectionGeneration else { return }
            document = response
            binaryData = bytes
        } catch {
            guard generation == selectionGeneration else { return }
            document = nil
            binaryData = nil
            errorMessage = error.localizedDescription
        }
    }

    func exportData(apiClient: APIClient, preview: Bool) async -> Data? {
        guard let selection, !isExporting else { return nil }
        isExporting = true
        errorMessage = nil
        statusMessage = nil
        defer { isExporting = false }
        if preview {
            return binaryData ?? document?.content?.data(using: .utf8)
        }
        do {
            return try await apiClient.download(APIEndpoint.artifactFile(selection.path))
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    func markExported(to filename: String) {
        statusMessage = "已导出到 \(filename)"
    }

    private func flatten(_ values: [ArtifactNode]) -> [ArtifactNode] {
        values.flatMap { node in [node] + flatten(node.children ?? []) }
    }

    private static let previewNodes = [
        ArtifactNode(name: "专属投资分析报告.md", path: "analysis/preview.md", type: "file", ext: "md", kind: "analysis", size: 3_842, mtime: 1_759_258_600, children: nil),
        ArtifactNode(name: "监控伦敦金现价_20261001_0203.md", path: "automation/监控伦敦金现价_20261001_0203.md", type: "file", ext: "md", kind: "automation", size: 4_912, mtime: 1_759_252_580, children: nil),
        ArtifactNode(name: "监控伦敦金现价_20261001_0132.md", path: "automation/监控伦敦金现价_20261001_0132.md", type: "file", ext: "md", kind: "automation", size: 4_630, mtime: 1_759_250_320, children: nil),
        ArtifactNode(name: "趋势跟踪选品_20260930_1801.md", path: "automation/趋势跟踪选品_20260930_1801.md", type: "file", ext: "md", kind: "automation", size: 7_201, mtime: 1_759_223_660, children: nil),
        ArtifactNode(name: "红K短波·周三选股扫描.md", path: "automation/红K短波·周三选股扫描.md", type: "file", ext: "md", kind: "automation", size: 8_012, mtime: 1_759_196_200, children: nil),
    ]

    private static let previewDocument = ArtifactDocument(
        name: "监控伦敦金现价_20261001_0203.md",
        ext: "md",
        size: 4_912,
        content: """
        # 伦敦金监控命中报告：现价 4149.74 美元/盎司，已跌破 4290 阈值

        ## 一、监控结论

        监控条件已触发。截至北京时间 2026-10-01 02:02，伦敦金（XAUUSD）现价 **4149.74 美元/盎司**，低于配置阈值 4290 美元/盎司，条件「现价 ≤ 4290」成立。

        - 触发条件：伦敦金现价 ≤ 4290.00 美元/盎司
        - 当前读数：4149.74 美元/盎司
        - 日内变动：-0.77%
        - 检查间隔：60 秒；每日通知上限 3 次

        ## 二、触发时的市场读数

        | 指标 | 读数 | 变动 | 时点 |
        | --- | ---: | ---: | --- |
        | 伦敦金 XAUUSD | 4149.74 | -0.77% | 02:02 |
        | 伦敦银 XAGUSD | 60.11 | -2.18% | 02:02 |
        """,
        isBinary: false
    )
}
