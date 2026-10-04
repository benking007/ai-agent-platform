import AppKit
import Charts
import Foundation
import SwiftUI
import WebKit

struct ArtifactsFoundationView: View {
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = ArtifactsViewModel()
    @StateObject private var knowledgeModel = KnowledgeGraphViewModel()
    @State private var tab = "documents"
    @State private var documentKind: String
    let initialPath: String?

    init(initialPath: String? = nil) {
        self.initialPath = initialPath
        _documentKind = State(initialValue: initialPath?.lowercased().hasPrefix("analysis/") == true ? "analysis" : "automation")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageHeader(title: "产物", subtitle: "查看分析与自动化任务产生的文档。") {
                Button {
                    Task {
                        await model.load(
                            apiClient: environment.apiClient,
                            preview: environment.isPreview,
                            selecting: model.selection?.path ?? initialPath
                        )
                    }
                } label: { Label("刷新", systemImage: "arrow.clockwise") }
                    .buttonStyle(PrimaryActionButtonStyle())
            }

            PillSegment(options: [("documents", "产物文档"), ("knowledge", "知识图谱")], selection: $tab)
            if let error = model.errorMessage { ErrorBanner(message: error) }
            if let error = knowledgeModel.errorMessage, tab == "knowledge" { ErrorBanner(message: error) }
            if let message = model.statusMessage, tab == "documents" {
                HStack(spacing: 9) {
                    Image(systemName: "checkmark.circle.fill")
                    Text(message)
                    Spacer()
                }
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(MyFundPalette.success)
                .padding(.horizontal, 14)
                .frame(minHeight: 40)
                .background(MyFundPalette.success.opacity(0.07), in: RoundedRectangle(cornerRadius: 9))
            }

            if tab == "documents" {
                HSplitView {
                    fileList.frame(minWidth: 250, idealWidth: 285, maxWidth: 340)
                    documentPreview.frame(minWidth: 520, maxWidth: .infinity, maxHeight: .infinity)
                }
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
                .clipShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
            } else {
                KnowledgeGraphPanel(
                    model: knowledgeModel,
                    onOpenDocument: { path in
                        tab = "documents"
                        documentKind = path.lowercased().hasPrefix("analysis/") ? "analysis" : "automation"
                        Task {
                            await model.load(
                                apiClient: environment.apiClient,
                                preview: environment.isPreview,
                                selecting: path
                            )
                        }
                    }
                )
                    .environmentObject(environment)
            }
        }
        .padding(.horizontal, 36)
        .padding(.top, 30)
        .padding(.bottom, 28)
        .navigationTitle("产物")
        .task(id: initialPath) {
            tab = "documents"
            await model.load(
                apiClient: environment.apiClient,
                preview: environment.isPreview,
                selecting: initialPath
            )
            await selectFirstVisibleDocumentIfNeeded()
        }
        .onChange(of: tab) { _, value in
            guard value == "knowledge" else { return }
            Task { await knowledgeModel.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        }
    }

    private var fileList: some View {
        VStack(spacing: 0) {
            HStack {
                Text("产物文档").font(.system(size: 13, weight: .semibold))
                Spacer()
                Text("\(visibleFiles.count)")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            .padding(.horizontal, 14)
            .frame(height: 46)

            HStack(spacing: 6) {
                ArtifactKindButton(title: "分析产物", selected: documentKind == "analysis") {
                    documentKind = "analysis"
                }
                ArtifactKindButton(title: "自动化产物", selected: documentKind == "automation") {
                    documentKind = "automation"
                }
            }
            .padding(.horizontal, 9)
            .padding(.bottom, 8)
            Divider()

            if model.isLoading && model.files.isEmpty {
                LoadingOverlay(title: "读取产物目录…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if visibleFiles.isEmpty {
                ContentUnavailableView("暂无产物", systemImage: "doc.text")
            } else {
                ScrollView {
                    LazyVStack(spacing: 3) {
                        ForEach(visibleFiles) { node in
                            Button {
                                Task {
                                    await model.select(node, apiClient: environment.apiClient, preview: environment.isPreview)
                                }
                            } label: {
                                ArtifactFileRow(node: node, selected: model.selection?.id == node.id)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(8)
                }
            }
        }
        .background(MyFundPalette.secondarySurface.opacity(0.55))
        .onChange(of: documentKind) { _, _ in
            Task { await selectFirstVisibleDocumentIfNeeded(force: true) }
        }
    }

    private var visibleFiles: [ArtifactNode] {
        model.filteredFiles(kind: documentKind)
    }

    @ViewBuilder
    private var documentPreview: some View {
        if model.isLoadingDocument {
            LoadingOverlay(title: "加载文档…").frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let document = model.document {
            VStack(spacing: 0) {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(document.name).font(.system(size: 14, weight: .semibold)).lineLimit(1)
                        Text("\(ByteCountFormatter.string(fromByteCount: Int64(document.size), countStyle: .file)) · \(document.ext.uppercased())")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    Spacer()
                    Button(model.isExporting ? "导出中…" : "导出", systemImage: "square.and.arrow.down") {
                        Task { await exportSelectedDocument() }
                    }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(model.isExporting)
                }
                .padding(.horizontal, 20)
                .frame(height: 66)
                Divider()

                if document.isHTML, let content = document.content {
                    SecureHTMLArtifactView(html: content)
                        .background(MyFundPalette.surface)
                } else if document.isBinary, let data = model.binaryData, let image = NSImage(data: data) {
                    ScrollView([.horizontal, .vertical]) {
                        Image(nsImage: image)
                            .resizable()
                            .scaledToFit()
                            .padding(28)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else if document.isBinary {
                    ContentUnavailableView {
                        Label("无法预览该文件", systemImage: "doc")
                    } description: {
                        Text("可以使用右上角“导出”在其他应用中打开。")
                    }
                } else {
                    ScrollView {
                        MarkdownContentView(content: document.content ?? "")
                            .padding(.horizontal, 34)
                            .padding(.vertical, 28)
                            .frame(maxWidth: 860, alignment: .leading)
                            .frame(maxWidth: .infinity, alignment: .center)
                    }
                }
            }
        } else {
            ContentUnavailableView {
                Label("选择一个产物", systemImage: "doc.richtext")
            } description: {
                Text("Markdown、CSV 与图片会在这里原生预览。")
            }
        }
    }

    @MainActor
    private func exportSelectedDocument() async {
        guard let document = model.document,
              let data = await model.exportData(
                  apiClient: environment.apiClient,
                  preview: environment.isPreview
              ) else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = document.name
        panel.canCreateDirectories = true
        panel.isExtensionHidden = false
        panel.title = "导出产物"
        panel.prompt = "导出"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            try data.write(to: url, options: .atomic)
            model.markExported(to: url.lastPathComponent)
        } catch {
            model.errorMessage = "导出失败：\(error.localizedDescription)"
        }
    }

    @MainActor
    private func selectFirstVisibleDocumentIfNeeded(force: Bool = false) async {
        if !force,
           let selection = model.selection,
           model.resolvedKind(for: selection) == documentKind {
            return
        }
        guard let first = visibleFiles.first else {
            model.clearSelection()
            return
        }
        await model.select(first, apiClient: environment.apiClient, preview: environment.isPreview)
    }
}

private struct ArtifactKindButton: View {
    let title: String
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(selected ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .frame(maxWidth: .infinity)
                .frame(height: 30)
                .background(
                    selected ? MyFundPalette.action : hovering ? MyFundPalette.selectedSurface : Color.clear,
                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                )
        }
        .buttonStyle(.plain)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

extension ArtifactDocument {
    var isHTML: Bool { ["html", "htm"].contains(ext.lowercased()) }
}

enum HTMLPreviewSandbox {
    static let policy = "default-src 'none'; script-src 'none'; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; img-src data: blob:; font-src data:; style-src 'unsafe-inline'"

    static func document(for source: String) -> String {
        let head = """
        <meta http-equiv="Content-Security-Policy" content="\(policy)">
        <meta name="referrer" content="no-referrer">
        <style>
        :root { color-scheme: light dark; }
        html, body { margin: 0; min-height: 100%; background: transparent; }
        body { padding: 28px 34px; box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, sans-serif; }
        img, svg, table { max-width: 100%; }
        </style>
        """

        if let headStart = source.range(of: "<head", options: .caseInsensitive),
           let headEnd = source[headStart.lowerBound...].firstIndex(of: ">") {
            let insertion = source.index(after: headEnd)
            return String(source[..<insertion]) + head + String(source[insertion...])
        }
        if let htmlStart = source.range(of: "<html", options: .caseInsensitive),
           let htmlEnd = source[htmlStart.lowerBound...].firstIndex(of: ">") {
            let insertion = source.index(after: htmlEnd)
            return String(source[..<insertion]) + "<head>\(head)</head>" + String(source[insertion...])
        }
        return "<!doctype html><html><head>\(head)</head><body>\(source)</body></html>"
    }
}

struct SecureHTMLArtifactView: NSViewRepresentable {
    let html: String

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = false
        configuration.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.setValue(false, forKey: "drawsBackground")
        return view
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        let secured = HTMLPreviewSandbox.document(for: html)
        guard context.coordinator.renderedDocument != secured else { return }
        context.coordinator.renderedDocument = secured
        webView.loadHTMLString(secured, baseURL: nil)
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate {
        var renderedDocument: String?

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping @MainActor @Sendable (WKNavigationActionPolicy) -> Void
        ) {
            let isInitialLoad = navigationAction.navigationType == .other
                && (navigationAction.request.url?.scheme == "about" || navigationAction.request.url == nil)
            decisionHandler(isInitialLoad ? .allow : .cancel)
        }
    }
}

private struct KnowledgeGraphPanel: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: KnowledgeGraphViewModel
    let onOpenDocument: (String) -> Void
    @State private var selectedNode: KnowledgeGraphNode?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                if let stats = model.stats {
                    graphMetric("文档", value: stats.documentCount, icon: "doc.text")
                    graphMetric("实体", value: stats.entityCount, icon: "circle.hexagongrid")
                    graphMetric("关系", value: stats.edgeCount, icon: "point.3.connected.trianglepath.dotted")
                }
                Spacer()
                if let message = model.statusMessage {
                    Label(message, systemImage: "checkmark.circle.fill")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.success)
                }
                Button {
                    Task { await model.reindex(apiClient: environment.apiClient, preview: environment.isPreview) }
                } label: {
                    Label(model.isReindexing ? "正在重建…" : "重建图谱", systemImage: "arrow.triangle.2.circlepath")
                }
                .buttonStyle(SecondaryActionButtonStyle())
                .disabled(model.isReindexing)
                Button {
                    Task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
                } label: { Image(systemName: "arrow.clockwise") }
                    .buttonStyle(.borderless)
                    .help("刷新知识图谱")
            }

            HStack(spacing: 12) {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").foregroundStyle(MyFundPalette.tertiaryText)
                    TextField("搜索证券、行业或概念", text: $model.searchQuery)
                        .textFieldStyle(.plain)
                }
                .padding(.horizontal, 11)
                .frame(width: 250, height: 36)
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }

                Picker("实体类型", selection: $model.entityType) {
                    Text("全部类型").tag("")
                    Text("A 股").tag("stock")
                    Text("港股").tag("hk")
                    Text("美股").tag("us")
                    Text("基金").tag("fund")
                    Text("行业").tag("industry")
                    Text("概念").tag("concept")
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(width: 120)

                Toggle("仅看自选", isOn: $model.watchlistedOnly)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                Toggle("显示文档", isOn: $model.includeDocuments)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                Spacer()
                Text("点击右侧实体查看来源文档与关联关系")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            .onChange(of: model.watchlistedOnly) { _, _ in reloadGraph() }
            .onChange(of: model.includeDocuments) { _, _ in reloadGraph() }
            .onChange(of: model.entityType) { _, _ in reloadGraph() }

            HStack(spacing: 0) {
                Group {
                    if model.isLoading && model.graph.nodes.isEmpty {
                        LoadingOverlay(title: "正在构建知识关系…")
                    } else if model.filteredNodes.isEmpty {
                        ContentUnavailableView {
                            Label(model.searchQuery.isEmpty ? "暂无知识关系" : "没有匹配实体", systemImage: "circle.hexagongrid")
                        } description: {
                            Text(model.searchQuery.isEmpty ? "完成分析或自动化后，报告中的证券、行业和概念会沉淀到这里。" : "换个代码、名称或实体类型试试。")
                        }
                    } else {
                        NativeKnowledgeGraph(graph: filteredGraph)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                Divider()

                VStack(alignment: .leading, spacing: 14) {
                    Text("高频实体")
                        .font(.system(size: 13.5, weight: .bold))
                    Text("按文档覆盖与提及次数排序")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)

                    ScrollView {
                        LazyVStack(spacing: 7) {
                            ForEach(model.filteredNodes.filter { $0.entityType != "doc" }.sorted(by: entitySort).prefix(14)) { node in
                                Button {
                                    selectedNode = node
                                } label: {
                                    HStack(spacing: 10) {
                                        Circle()
                                            .fill(entityColor(node.entityType))
                                            .frame(width: 9, height: 9)
                                        VStack(alignment: .leading, spacing: 3) {
                                            HStack(spacing: 6) {
                                                Text(node.name)
                                                    .font(.system(size: 12.5, weight: .semibold))
                                                    .lineLimit(1)
                                                if node.watchlisted {
                                                    Image(systemName: "star.fill")
                                                        .font(.system(size: 8))
                                                        .foregroundStyle(MyFundPalette.warning)
                                                }
                                            }
                                            Text("\(node.documentCount) 篇文档 · \(node.mentionTotal) 次提及")
                                                .font(.caption2)
                                                .foregroundStyle(MyFundPalette.tertiaryText)
                                        }
                                        Spacer()
                                        Image(systemName: "chevron.right")
                                            .font(.caption2)
                                            .foregroundStyle(MyFundPalette.tertiaryText)
                                    }
                                    .padding(.horizontal, 10)
                                    .frame(height: 48)
                                    .contentShape(Rectangle())
                                    .background(MyFundPalette.secondarySurface.opacity(0.6), in: RoundedRectangle(cornerRadius: 8))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    if let last = model.stats?.lastExtractedAt {
                        Label("更新于 \(last)", systemImage: "clock")
                            .font(.caption2)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                }
                .padding(16)
                .frame(width: 250)
                .background(MyFundPalette.surface)
            }
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
            .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
            .clipShape(RoundedRectangle(cornerRadius: 13))
        }
        .sheet(item: $selectedNode, onDismiss: { model.clearDetail() }) { node in
            KnowledgeEntityDetailSheet(
                node: node,
                model: model,
                onOpenDocument: { path in
                    selectedNode = nil
                    onOpenDocument(path)
                }
            )
            .environmentObject(environment)
        }
    }

    private var filteredGraph: KnowledgeGraphResponse {
        let nodes = model.filteredNodes
        let ids = Set(nodes.map(\.id))
        return KnowledgeGraphResponse(
            nodes: nodes,
            links: model.graph.links.filter { ids.contains($0.sourceID) && ids.contains($0.targetID) }
        )
    }

    private func reloadGraph() {
        selectedNode = nil
        Task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
    }

    private func graphMetric(_ title: String, value: Int, icon: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon).foregroundStyle(MyFundPalette.secondaryText)
            Text(title).foregroundStyle(MyFundPalette.secondaryText)
            Text(value.formatted()).fontWeight(.bold)
        }
        .font(.system(size: 12))
        .padding(.horizontal, 12)
        .frame(height: 34)
        .background(MyFundPalette.surface, in: Capsule())
        .overlay { Capsule().stroke(MyFundPalette.separator) }
    }

    private func entitySort(_ lhs: KnowledgeGraphNode, _ rhs: KnowledgeGraphNode) -> Bool {
        if lhs.documentCount == rhs.documentCount { return lhs.mentionTotal > rhs.mentionTotal }
        return lhs.documentCount > rhs.documentCount
    }
}

private struct KnowledgeEntityDetailSheet: View {
    @EnvironmentObject private var environment: AppEnvironment
    @Environment(\.dismiss) private var dismiss
    let node: KnowledgeGraphNode
    @ObservedObject var model: KnowledgeGraphViewModel
    let onOpenDocument: (String) -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                Circle().fill(entityColor(node.entityType)).frame(width: 12, height: 12)
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 8) {
                        Text(node.name).font(MyFundTypography.sheetTitle)
                        StatusPill(title: entityTitle(node.entityType), color: MyFundPalette.secondaryText)
                    }
                    Text(node.code ?? "知识实体")
                        .font(.system(size: 12.5, design: .monospaced))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .accessibilityLabel("关闭")
            }
            .padding(.horizontal, 24)
            .frame(height: 82)
            .background(MyFundPalette.surface)
            Divider()

            if model.isLoadingDetail || model.selectedDetail == nil {
                LoadingOverlay(title: "正在读取实体关系…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let detail = model.selectedDetail {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        HStack(spacing: 12) {
                            detailMetric("来源文档", value: detail.documentCount, icon: "doc.text")
                            detailMetric("累计提及", value: detail.mentionTotal, icon: "quote.bubble")
                            detailMetric("关联实体", value: detail.relatedEntities.count, icon: "point.3.connected.trianglepath.dotted")
                        }

                        detailSection("来源文档", subtitle: "打开后回到产物阅读器查看原文") {
                            if detail.documents.isEmpty {
                                Text("暂无关联文档").foregroundStyle(MyFundPalette.tertiaryText)
                            } else {
                                ForEach(detail.documents) { document in
                                    Button {
                                        if let path = document.readPath { onOpenDocument(path) }
                                    } label: {
                                        HStack(spacing: 12) {
                                            Image(systemName: "doc.text.fill")
                                                .foregroundStyle(MyFundPalette.systemBlue)
                                            VStack(alignment: .leading, spacing: 3) {
                                                Text(document.title ?? document.relativePath)
                                                    .font(.system(size: 13, weight: .semibold)).lineLimit(1)
                                                Text(document.documentDate ?? document.updatedAt ?? "日期未知")
                                                    .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                                            }
                                            Spacer()
                                            Image(systemName: "arrow.up.right")
                                                .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                                        }
                                        .padding(.horizontal, 12)
                                        .frame(height: 54)
                                        .background(MyFundPalette.secondarySurface.opacity(0.6), in: RoundedRectangle(cornerRadius: 9))
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(document.readPath == nil)
                                }
                            }
                        }

                        detailSection("关联实体", subtitle: "按共同出现强度排序") {
                            if detail.relatedEntities.isEmpty {
                                Text("暂无关联实体").foregroundStyle(MyFundPalette.tertiaryText)
                            } else {
                                ForEach(detail.relatedEntities) { entity in
                                    HStack(spacing: 10) {
                                        Circle().fill(entityColor(entity.entityType)).frame(width: 8, height: 8)
                                        Text(entity.name).font(.system(size: 13, weight: .semibold))
                                        if let code = entity.code {
                                            Text(code).font(.caption2.monospaced()).foregroundStyle(MyFundPalette.tertiaryText)
                                        }
                                        Spacer()
                                        Text("关联度 \(entity.weight)").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                                    }
                                    .padding(.horizontal, 12)
                                    .frame(height: 42)
                                    .background(MyFundPalette.secondarySurface.opacity(0.45), in: RoundedRectangle(cornerRadius: 8))
                                }
                            }
                        }
                    }
                    .padding(24)
                }
            }
        }
        .frame(width: 700, height: 650)
        .background(MyFundPalette.appBackground)
        .task(id: node.id) {
            await model.loadDetail(node, apiClient: environment.apiClient, preview: environment.isPreview)
        }
    }

    private func detailMetric(_ title: String, value: Int, icon: String) -> some View {
        HStack(spacing: 11) {
            Image(systemName: icon).foregroundStyle(MyFundPalette.secondaryText)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                Text(value.formatted()).font(.system(size: 17, weight: .bold))
            }
            Spacer()
        }
        .padding(.horizontal, 14)
        .frame(maxWidth: .infinity, minHeight: 64)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.separator) }
    }

    private func detailSection<Content: View>(_ title: String, subtitle: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).font(MyFundTypography.cardTitle)
            Text(subtitle).font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func entityTitle(_ type: String) -> String {
        switch type { case "stock": "A 股"; case "hk": "港股"; case "us": "美股"; case "fund": "基金"; case "industry": "行业"; case "concept": "概念"; default: "实体" }
    }
}

private struct NativeKnowledgeGraph: View {
    let graph: KnowledgeGraphResponse

    var body: some View {
        Canvas { context, size in
            let positions = positions(in: size)
            for link in graph.links {
                guard let source = positions[link.sourceID], let target = positions[link.targetID] else { continue }
                var path = Path()
                path.move(to: source)
                path.addLine(to: target)
                context.stroke(
                    path,
                    with: .color(MyFundPalette.separator.opacity(0.72)),
                    lineWidth: min(max(CGFloat(link.weight) / 4, 0.8), 2.6)
                )
            }

            for node in graph.nodes {
                guard let point = positions[node.id] else { continue }
                let diameter = CGFloat(min(max(node.size, 24), 54))
                let rect = CGRect(x: point.x - diameter / 2, y: point.y - diameter / 2, width: diameter, height: diameter)
                context.fill(Path(ellipseIn: rect), with: .color(entityColor(node.entityType).opacity(0.88)))
                if node.watchlisted {
                    context.stroke(Path(ellipseIn: rect.insetBy(dx: -3, dy: -3)), with: .color(MyFundPalette.warning.opacity(0.9)), lineWidth: 2)
                }
                context.draw(
                    Text(String(node.name.prefix(7)))
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(.primary),
                    at: CGPoint(x: point.x, y: point.y + diameter / 2 + 13),
                    anchor: .center
                )
            }
        }
        .background(
            Canvas { context, size in
                let step: CGFloat = 22
                var path = Path()
                for x in stride(from: CGFloat.zero, through: size.width, by: step) {
                    for y in stride(from: CGFloat.zero, through: size.height, by: step) {
                        path.addEllipse(in: CGRect(x: x, y: y, width: 1.2, height: 1.2))
                    }
                }
                context.fill(path, with: .color(MyFundPalette.separator.opacity(0.45)))
            }
        )
        .overlay(alignment: .topLeading) {
            Label("实体关系图", systemImage: "circle.hexagongrid")
                .font(.system(size: 12.5, weight: .semibold))
                .foregroundStyle(MyFundPalette.secondaryText)
                .padding(15)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("知识图谱，\(graph.nodes.count) 个实体，\(graph.links.count) 条关系")
    }

    private func positions(in size: CGSize) -> [Int: CGPoint] {
        guard !graph.nodes.isEmpty else { return [:] }
        let center = CGPoint(x: size.width / 2, y: size.height / 2)
        let radiusX = max(90, size.width * 0.34)
        let radiusY = max(80, size.height * 0.32)
        var values: [Int: CGPoint] = [:]
        let sorted = graph.nodes.sorted { $0.documentCount > $1.documentCount }
        for (index, node) in sorted.enumerated() {
            if index == 0 {
                values[node.id] = center
                continue
            }
            let ringIndex = index - 1
            let angle = Double(ringIndex) / Double(max(sorted.count - 1, 1)) * Double.pi * 2 - Double.pi / 2
            let wave = 0.78 + Double(ringIndex % 3) * 0.1
            values[node.id] = CGPoint(
                x: center.x + cos(angle) * radiusX * wave,
                y: center.y + sin(angle) * radiusY * wave
            )
        }
        return values
    }
}

private func entityColor(_ type: String) -> Color {
    switch type {
    case "stock": Color(red: 0.13, green: 0.48, blue: 0.92)
    case "hk": Color(red: 0.91, green: 0.29, blue: 0.25)
    case "us": Color(red: 0.42, green: 0.31, blue: 0.92)
    case "fund": Color(red: 0.06, green: 0.58, blue: 0.39)
    case "industry": Color(red: 0.94, green: 0.60, blue: 0.13)
    case "concept": Color(red: 0.82, green: 0.23, blue: 0.55)
    default: MyFundPalette.secondaryText
    }
}

private struct ArtifactFileRow: View {
    let node: ArtifactNode
    let selected: Bool
    @State private var hovering = false

    var body: some View {
        HStack(spacing: 10) {
            Text((node.ext ?? "FILE").uppercased())
                .font(.system(size: 8.5, weight: .bold))
                .foregroundStyle(MyFundPalette.actionForeground)
                .frame(width: 31, height: 21)
                .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 5))
            VStack(alignment: .leading, spacing: 3) {
                Text(node.name)
                    .font(.system(size: 12.5, weight: .medium))
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
                Text(Date(timeIntervalSince1970: node.mtime).formatted(date: .abbreviated, time: .shortened))
                    .font(.system(size: 10.5))
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            selected ? MyFundPalette.surface : hovering ? MyFundPalette.selectedSurface.opacity(0.72) : Color.clear,
            in: RoundedRectangle(cornerRadius: 8, style: .continuous)
        )
        .overlay(alignment: .leading) {
            if selected {
                Capsule()
                    .fill(MyFundPalette.systemBlue)
                    .frame(width: 3, height: 24)
                    .padding(.leading, 2)
            }
        }
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

struct MarkdownContentView: View {
    let content: String
    @State private var browserTarget: MarkdownBrowserTarget?

    var body: some View {
        // Markdown is commonly embedded inside the conversation's lazy scroll
        // stack. A nested LazyVStack can enter repeated placement passes when a
        // long history immediately scrolls to its bottom anchor on macOS. The
        // parser already emits a bounded block list, so eager vertical layout is
        // both predictable and materially cheaper than a nested lazy container.
        VStack(alignment: .leading, spacing: 16) {
            ForEach(Array(MarkdownRenderSection.make(from: MarkdownParser.parse(content)).enumerated()), id: \.offset) { _, section in
                switch section {
                case let .selectableText(blocks):
                    MarkdownSelectableText(blocks: blocks)
                case let .interactiveBlock(block):
                    MarkdownBlockView(block: block)
                }
            }
        }
        .textSelection(.enabled)
        .frame(maxWidth: .infinity, alignment: .leading)
        .environment(\.openURL, OpenURLAction { url in
            guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
                return .systemAction
            }
            browserTarget = MarkdownBrowserTarget(url: url)
            return .handled
        })
        .sheet(item: $browserTarget) { target in
            MarkdownBrowserSheet(url: target.url)
        }
    }
}

struct MarkdownBrowserTarget: Identifiable {
    let url: URL
    var id: String { url.absoluteString }
}

@MainActor
final class MarkdownBrowserModel: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate {
    let webView: WKWebView
    @Published private(set) var canGoBack = false
    @Published private(set) var canGoForward = false
    @Published private(set) var isLoading = false

    private var requestedURL: URL?

    override init() {
        let configuration = WKWebViewConfiguration()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        webView = WKWebView(frame: .zero, configuration: configuration)
        super.init()
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
    }

    func load(_ url: URL) {
        guard requestedURL != url || webView.url == nil else { return }
        requestedURL = url
        webView.load(URLRequest(url: url))
    }

    func goBack() {
        if webView.canGoBack { webView.goBack() }
    }

    func goForward() {
        if webView.canGoForward { webView.goForward() }
    }

    func reload() {
        if webView.url == nil, let requestedURL {
            webView.load(URLRequest(url: requestedURL))
        } else {
            webView.reload()
        }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        isLoading = true
        refreshNavigationState()
    }

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        refreshNavigationState()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        isLoading = false
        refreshNavigationState()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        isLoading = false
        refreshNavigationState()
    }

    func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        isLoading = false
        refreshNavigationState()
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        if navigationAction.targetFrame == nil, let url = navigationAction.request.url {
            webView.load(URLRequest(url: url))
        }
        return nil
    }

    private func refreshNavigationState() {
        canGoBack = webView.canGoBack
        canGoForward = webView.canGoForward
    }
}

private struct MarkdownBrowserWebView: NSViewRepresentable {
    @ObservedObject var model: MarkdownBrowserModel
    let url: URL

    func makeNSView(context: Context) -> WKWebView {
        model.webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {
        model.load(url)
    }
}

private struct MarkdownBrowserSheet: View {
    @Environment(\.dismiss) private var dismiss
    @StateObject private var model: MarkdownBrowserModel
    let url: URL

    init(url: URL) {
        self.url = url
        _model = StateObject(wrappedValue: MarkdownBrowserModel())
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Button(action: model.goBack) {
                    Image(systemName: "chevron.left")
                }
                .disabled(!model.canGoBack)
                .help("后退")

                Button(action: model.goForward) {
                    Image(systemName: "chevron.right")
                }
                .disabled(!model.canGoForward)
                .help("前进")

                Button(action: model.reload) {
                    Image(systemName: "arrow.clockwise")
                }
                .help("重新载入")

                HStack(spacing: 7) {
                    Image(systemName: url.scheme?.lowercased() == "https" ? "lock.fill" : "globe")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    Text(url.host(percentEncoded: false) ?? "网页")
                        .font(.system(size: 12.5, weight: .medium))
                        .lineLimit(1)
                }
                .frame(maxWidth: .infinity)
                .padding(.horizontal, 13)
                .frame(height: 30)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))

                Button {
                    NSWorkspace.shared.open(url)
                } label: {
                    Image(systemName: "safari")
                }
                .help("在默认浏览器中打开")

                Button("完成") { dismiss() }
                    .buttonStyle(.borderedProminent)
            }
            .buttonStyle(.borderless)
            .padding(10)

            Divider()

            ZStack(alignment: .top) {
                MarkdownBrowserWebView(model: model, url: url)
                if model.isLoading {
                    ProgressView()
                        .controlSize(.small)
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .trailing)
                }
            }
        }
        .frame(minWidth: 860, idealWidth: 1040, minHeight: 580, idealHeight: 720)
    }
}

enum MarkdownInlineRenderer {
    private final class CacheEntry: NSObject {
        let value: AttributedString

        init(_ value: AttributedString) {
            self.value = value
        }
    }

    // NSCache synchronizes its own access. `nonisolated(unsafe)` only bridges
    // Foundation's missing Sendable annotation; callers never mutate entries.
    nonisolated(unsafe) private static let cache: NSCache<NSString, CacheEntry> = {
        let cache = NSCache<NSString, CacheEntry>()
        cache.countLimit = 1_200
        cache.totalCostLimit = 4 * 1_024 * 1_024
        return cache
    }()

    private static let bareURLExpression = try? NSRegularExpression(
        pattern: #"https?://[^\s<>\"'\[\]，。；：！？、（）【】]+"#,
        options: [.caseInsensitive]
    )

    static func attributedString(from source: String) -> AttributedString {
        let key = source as NSString
        if let cached = cache.object(forKey: key) {
            return cached.value
        }
        let compacted = compactingBareURLs(in: source)
        let value = (try? AttributedString(markdown: compacted)) ?? AttributedString(source)
        cache.setObject(CacheEntry(value), forKey: key, cost: max(1, source.utf8.count))
        return value
    }

    static func displayString(from source: String, size: CGFloat = 16, weight: Font.Weight = .light) -> AttributedString {
        var value = attributedString(from: source)
        // Keep links, italics and code intact, but avoid Markdown's default
        // heavy bold substitution on Chinese glyphs. Work on a copy of cache.
        for run in Array(value.runs) {
            var intent = run.inlinePresentationIntent ?? []
            let strong = intent.contains(.stronglyEmphasized)
            let code = intent.contains(.code)
            if strong {
                intent.remove(.stronglyEmphasized)
                value[run.range].inlinePresentationIntent = intent
            }
            value[run.range].font = .system(
                size: size, weight: strong ? .medium : weight,
                design: code ? .monospaced : .default
            )
        }
        return value
    }

    static func compactingBareURLs(in source: String) -> String {
        guard let expression = bareURLExpression else { return source }
        let sourceNSString = source as NSString
        let fullRange = NSRange(location: 0, length: sourceNSString.length)
        let matches = expression.matches(in: source, range: fullRange)
        var result = source

        for match in matches.reversed() {
            guard match.range.location != NSNotFound else { continue }

            // Preserve normal Markdown links: their descriptive label is already concise.
            let hasPlainMarkdownDestination = match.range.location >= 2 &&
                sourceNSString.substring(with: NSRange(location: match.range.location - 2, length: 2)) == String("](")
            let hasWrappedMarkdownDestination = match.range.location >= 3
                && sourceNSString.substring(with: NSRange(location: match.range.location - 3, length: 3)) == "](<"
            if hasPlainMarkdownDestination || hasWrappedMarkdownDestination {
                continue
            }

            var visibleRange = match.range
            var candidate = sourceNSString.substring(with: visibleRange)
            while let last = candidate.last, shouldTrimFromBareURL(last, in: candidate) {
                candidate.removeLast()
                visibleRange.length -= 1
            }
            guard !candidate.isEmpty, URL(string: candidate) != nil else { continue }

            var replacementRange = visibleRange
            if visibleRange.location > 0, NSMaxRange(visibleRange) < sourceNSString.length,
               sourceNSString.substring(with: NSRange(location: visibleRange.location - 1, length: 1)) == "<",
               sourceNSString.substring(with: NSRange(location: NSMaxRange(visibleRange), length: 1)) == ">" {
                replacementRange.location -= 1
                replacementRange.length += 2
            }
            guard let swiftRange = Range(replacementRange, in: result) else { continue }

            result.replaceSubrange(swiftRange, with: "[↗︎](<\(candidate)>)")
        }
        return result
    }

    private static func shouldTrimFromBareURL(_ character: Character, in candidate: String) -> Bool {
        if ".,;:!?，。；：！？、".contains(character) { return true }
        if character == ")" {
            return candidate.filter { $0 == ")" }.count > candidate.filter { $0 == "(" }.count
        }
        if character == "]" {
            return candidate.filter { $0 == "]" }.count > candidate.filter { $0 == "[" }.count
        }
        return false
    }
}

enum MarkdownChartType: String {
    case line
    case bar
    case pie
    case candlestick
}

struct MarkdownChartSpec: Equatable {
    struct Series: Equatable {
        let name: String
        let values: [Double]
        let candles: [[Double]]
    }

    let type: MarkdownChartType
    let title: String
    let unit: String
    let source: String
    let note: String
    let categories: [String]
    let series: [Series]

    static func parse(_ source: String) -> MarkdownChartSpec? {
        guard let data = source.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data),
              let root = object as? [String: Any],
              let type = MarkdownChartType(rawValue: String(describing: root["type"] ?? "").lowercased()),
              let rawSeries = root["series"] as? [[String: Any]],
              (1...6).contains(rawSeries.count) else { return nil }

        let title = String(describing: root["title"] ?? "")
        let unit = String(describing: root["unit"] ?? "")
        let sourceText = String(describing: root["source"] ?? "")
        let note = String(describing: root["note"] ?? "")
        guard title.count <= 60, note.count <= 200 else { return nil }

        var series: [Series] = []
        for (index, item) in rawSeries.enumerated() {
            let name = String(describing: item["name"] ?? "\(index + 1)")
            guard name.count <= 30, let rawData = item["data"] as? [Any] else { return nil }
            if type == .candlestick {
                var candles: [[Double]] = []
                for rawPoint in rawData {
                    guard let point = rawPoint as? [Any], point.count >= 4 else { return nil }
                    let converted = point.prefix(4).compactMap(numericValue)
                    guard converted.count == 4 else { return nil }
                    candles.append(converted)
                }
                series.append(Series(name: name, values: [], candles: candles))
            } else {
                let values = rawData.compactMap(numericValue)
                guard values.count == rawData.count else { return nil }
                series.append(Series(name: name, values: values, candles: []))
            }
        }

        var categories = (root["categories"] as? [Any])?.map { String(describing: $0) } ?? []
        if type == .pie, categories.isEmpty, let count = series.first?.values.count, count > 0 {
            categories = (1...count).map(String.init)
        }
        guard (1...120).contains(categories.count) else { return nil }
        if type == .candlestick {
            guard series.first?.candles.count == categories.count else { return nil }
            series = [series[0]]
        } else {
            guard series.allSatisfy({ $0.values.count == categories.count }) else { return nil }
            if type == .pie { series = [series[0]] }
        }

        return MarkdownChartSpec(
            type: type,
            title: title,
            unit: unit,
            source: sourceText,
            note: note,
            categories: categories,
            series: series
        )
    }

    static func infer(from rows: [[String]]) -> MarkdownChartSpec? {
        guard rows.count >= 4, let headers = rows.first, headers.count >= 2 else { return nil }
        let body = Array(rows.dropFirst().prefix(120)).filter { row in
            row.first?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
        }
        guard body.count >= 3 else { return nil }
        let categories = body.compactMap(\.first)
        guard categoryLike(categories) else { return nil }

        let ohlcAliases: [String: Set<String>] = [
            "open": ["open", "开", "开盘", "开盘价"],
            "high": ["high", "高", "最高", "最高价"],
            "low": ["low", "低", "最低", "最低价"],
            "close": ["close", "收", "收盘", "收盘价"],
        ]
        var ohlc: [String: Int] = [:]
        for (index, header) in headers.enumerated() where index > 0 {
            let normalized = normalizedHeader(header)
            for (key, aliases) in ohlcAliases where aliases.contains(normalized) { ohlc[key] = index }
        }
        if ["open", "high", "low", "close"].allSatisfy({ ohlc[$0] != nil }) {
            let candles = body.compactMap { row -> [Double]? in
                guard let open = value(in: row, at: ohlc["open"]!),
                      let close = value(in: row, at: ohlc["close"]!),
                      let low = value(in: row, at: ohlc["low"]!),
                      let high = value(in: row, at: ohlc["high"]!) else { return nil }
                return [open, close, low, high]
            }
            if candles.count == body.count {
                return MarkdownChartSpec(
                    type: .candlestick,
                    title: "",
                    unit: "",
                    source: "",
                    note: "",
                    categories: categories,
                    series: [Series(name: headers[ohlc["close"]!] , values: [], candles: candles)]
                )
            }
        }

        var inferredSeries: [Series] = []
        for column in 1..<headers.count {
            let values = body.compactMap { value(in: $0, at: column) }
            if values.count == body.count {
                inferredSeries.append(Series(name: headers[column], values: values, candles: []))
                if inferredSeries.count == 6 { break }
            }
        }
        guard !inferredSeries.isEmpty else { return nil }
        let timeRatio = Double(categories.filter(looksLikeTime).count) / Double(categories.count)
        return MarkdownChartSpec(
            type: timeRatio >= 0.6 ? .line : .bar,
            title: "",
            unit: "",
            source: "",
            note: "",
            categories: categories,
            series: inferredSeries
        )
    }

    private static func numericValue(_ value: Any) -> Double? {
        if let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() {
            let result = number.doubleValue
            return result.isFinite ? result : nil
        }
        var text = String(describing: value).trimmingCharacters(in: .whitespacesAndNewlines)
        [",", "，", " ", "¥", "￥", "$", "€", "£", "%"].forEach {
            text = text.replacingOccurrences(of: $0, with: "")
        }
        guard let result = Double(text), result.isFinite else { return nil }
        return result
    }

    private static func value(in row: [String], at index: Int) -> Double? {
        guard row.indices.contains(index) else { return nil }
        return numericValue(row[index])
    }

    private static func normalizedHeader(_ value: String) -> String {
        value.lowercased()
            .replacingOccurrences(of: " ", with: "")
            .replacingOccurrences(of: "（[^）]*）|\\([^)]*\\)", with: "", options: .regularExpression)
    }

    private static func categoryLike(_ values: [String]) -> Bool {
        guard values.count >= 3 else { return false }
        let timeRatio = Double(values.filter(looksLikeTime).count) / Double(values.count)
        if timeRatio >= 0.6 { return true }
        let nonNumeric = values.filter { numericValue($0) == nil }.count
        return Double(nonNumeric) / Double(values.count) >= 0.5
    }

    private static func looksLikeTime(_ value: String) -> Bool {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if let year = Int(text), text.count == 4 { return (1900...2100).contains(year) }
        return text.range(
            of: "^(?:\\d{4}[-/.年]\\d{1,2}(?:月(?:\\d{1,2}日?)?|[-/.]\\d{1,2}日?)?|\\d{4}[-/]?[qQ][1-4]|\\d{1,2}[-/]\\d{1,2}(?:[-/]\\d{2,4})?)$",
            options: .regularExpression
        ) != nil
    }
}

private enum MarkdownBlock {
    case heading(level: Int, text: String)
    case paragraph(String)
    case unorderedItem(String)
    case orderedItem(number: String, text: String)
    case quote(String)
    case code(String)
    case chart(MarkdownChartSpec)
    case rule
    case table([[String]])
}

/// SwiftUI's text selection is scoped to a single `Text` view. Rendering every
/// Markdown paragraph/list item as a separate child therefore makes a drag stop
/// at the first block boundary. Keep tables and charts interactive, but coalesce
/// adjacent prose blocks into one `Text` so native macOS selection and copy can
/// flow across paragraphs, headings, and list rows.
private enum MarkdownRenderSection {
    case selectableText([MarkdownBlock])
    case interactiveBlock(MarkdownBlock)

    static func make(from blocks: [MarkdownBlock]) -> [MarkdownRenderSection] {
        var sections: [MarkdownRenderSection] = []
        var textBlocks: [MarkdownBlock] = []

        func flushText() {
            guard !textBlocks.isEmpty else { return }
            sections.append(.selectableText(textBlocks))
            textBlocks.removeAll(keepingCapacity: true)
        }

        for block in blocks {
            switch block {
            case .table, .chart, .quote, .code, .rule:
                flushText()
                sections.append(.interactiveBlock(block))
            default:
                textBlocks.append(block)
            }
        }
        flushText()
        return sections
    }
}

private final class MarkdownBlockCacheEntry: NSObject {
    let blocks: [MarkdownBlock]

    init(_ blocks: [MarkdownBlock]) {
        self.blocks = blocks
    }
}

private enum MarkdownParser {
    nonisolated(unsafe) private static let cache: NSCache<NSString, MarkdownBlockCacheEntry> = {
        let cache = NSCache<NSString, MarkdownBlockCacheEntry>()
        cache.countLimit = 32
        cache.totalCostLimit = 8 * 1_024 * 1_024
        return cache
    }()

    static func parse(_ source: String) -> [MarkdownBlock] {
        let key = source as NSString
        if let cached = cache.object(forKey: key) {
            return cached.blocks
        }

        let blocks = parseUncached(source)
        cache.setObject(MarkdownBlockCacheEntry(blocks), forKey: key, cost: max(1, source.utf8.count))
        return blocks
    }

    private static func parseUncached(_ source: String) -> [MarkdownBlock] {
        let lines = source.components(separatedBy: .newlines)
        var blocks: [MarkdownBlock] = []
        var index = 0

        while index < lines.count {
            let raw = lines[index]
            let line = raw.trimmingCharacters(in: .whitespaces)

            guard !line.isEmpty else {
                index += 1
                continue
            }

            if line.hasPrefix("```") {
                let language = String(line.dropFirst(3))
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .lowercased()
                var code: [String] = []
                index += 1
                while index < lines.count, !lines[index].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                    code.append(lines[index])
                    index += 1
                }
                let value = code.joined(separator: "\n")
                if language == "chart", let chart = MarkdownChartSpec.parse(value) {
                    blocks.append(.chart(chart))
                } else {
                    blocks.append(.code(value))
                }
                index += 1
                continue
            }

            if line == "---" || line == "***" || line == "___" {
                blocks.append(.rule)
                index += 1
                continue
            }

            let headingLevel = line.prefix { $0 == "#" }.count
            if (1...6).contains(headingLevel), line.dropFirst(headingLevel).first == " " {
                blocks.append(.heading(
                    level: headingLevel,
                    text: String(line.dropFirst(headingLevel)).trimmingCharacters(in: .whitespaces)
                ))
                index += 1
                continue
            }

            if index + 1 < lines.count,
               line.contains("|"),
               isTableDivider(lines[index + 1]) {
                var rows = [tableCells(line)]
                index += 2
                while index < lines.count {
                    let candidate = lines[index].trimmingCharacters(in: .whitespaces)
                    guard !candidate.isEmpty, candidate.contains("|") else { break }
                    rows.append(tableCells(candidate))
                    index += 1
                }
                blocks.append(.table(rows))
                continue
            }

            if line.hasPrefix("- ") || line.hasPrefix("* ") || line.hasPrefix("+ ") {
                blocks.append(.unorderedItem(String(line.dropFirst(2))))
                index += 1
                continue
            }

            if let ordered = orderedListItem(line) {
                blocks.append(.orderedItem(number: ordered.number, text: ordered.text))
                index += 1
                continue
            }

            if line.hasPrefix("> ") {
                blocks.append(.quote(String(line.dropFirst(2))))
                index += 1
                continue
            }

            var paragraph = [line]
            index += 1
            while index < lines.count {
                let candidate = lines[index].trimmingCharacters(in: .whitespaces)
                guard !candidate.isEmpty, !startsBlock(candidate) else { break }
                paragraph.append(candidate)
                index += 1
            }
            blocks.append(.paragraph(paragraph.joined(separator: " ")))
        }

        return blocks
    }

    private static func startsBlock(_ line: String) -> Bool {
        line.hasPrefix("#") || line.hasPrefix("- ") || line.hasPrefix("* ") ||
            line.hasPrefix("+ ") || line.hasPrefix("> ") || line.hasPrefix("```") ||
            line == "---" || orderedListItem(line) != nil
    }

    private static func orderedListItem(_ line: String) -> (number: String, text: String)? {
        guard let dot = line.firstIndex(of: "."), dot != line.startIndex else { return nil }
        let number = String(line[..<dot])
        let textStart = line.index(after: dot)
        guard number.allSatisfy(\.isNumber), textStart < line.endIndex, line[textStart] == " " else { return nil }
        return (number, String(line[line.index(after: textStart)...]))
    }

    private static func isTableDivider(_ line: String) -> Bool {
        let cells = tableCells(line)
        return !cells.isEmpty && cells.allSatisfy {
            $0.replacingOccurrences(of: ":", with: "").allSatisfy { $0 == "-" } &&
                $0.filter { $0 == "-" }.count >= 3
        }
    }

    private static func tableCells(_ line: String) -> [String] {
        var value = line.trimmingCharacters(in: .whitespaces)
        if value.hasPrefix("|") { value.removeFirst() }
        if value.hasSuffix("|") { value.removeLast() }
        return value.split(separator: "|", omittingEmptySubsequences: false)
            .map { $0.trimmingCharacters(in: .whitespaces) }
    }
}

enum MarkdownRenderPreheater {
    static func warm(_ documents: [String]) {
        for document in documents where !document.isEmpty {
            guard !Task.isCancelled else { return }
            for block in MarkdownParser.parse(document) {
                guard !Task.isCancelled else { return }
                switch block {
                case let .heading(_, text), let .paragraph(text), let .unorderedItem(text),
                     let .quote(text):
                    _ = MarkdownInlineRenderer.attributedString(from: text)
                case let .orderedItem(_, text):
                    _ = MarkdownInlineRenderer.attributedString(from: text)
                case let .table(rows):
                    for cell in rows.joined() where !cell.isEmpty {
                        _ = MarkdownInlineRenderer.attributedString(from: cell)
                    }
                case .code, .chart, .rule:
                    break
                }
            }
        }
    }
}

private struct MarkdownSelectableText: View {
    let blocks: [MarkdownBlock]

    var body: some View {
        composedText
            .lineSpacing(9)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var composedText: Text {
        blocks.indices.reduce(Text("")) { result, index in
            let separator = index == blocks.startIndex
                ? Text("")
                : Text(separator(before: blocks[index], after: blocks[index - 1]))
            return result + separator + fragment(for: blocks[index])
        }
    }

    private func fragment(for block: MarkdownBlock) -> Text {
        switch block {
        case let .heading(level, text):
            return inline(text, size: headingSize(level), weight: .medium)
        case let .paragraph(text):
            return inline(text).font(MyFundTypography.bodyLarge)
        case let .unorderedItem(text):
            return Text("•  ").font(MyFundTypography.bodyLarge)
                + inline(text).font(MyFundTypography.bodyLarge)
        case let .orderedItem(number, text):
            return Text("\(number).  ").font(MyFundTypography.bodyEmphasis)
                + inline(text).font(MyFundTypography.bodyLarge)
        case .quote, .code, .rule, .chart, .table:
            return Text("")
        }
    }

    private func separator(before current: MarkdownBlock, after previous: MarkdownBlock) -> String {
        switch (previous, current) {
        case (.unorderedItem, .unorderedItem), (.orderedItem, .orderedItem), (.quote, .quote):
            return "\n"
        default:
            return "\n\n"
        }
    }

    private func inline(_ text: String, size: CGFloat = 16, weight: Font.Weight = .light) -> Text {
        Text(MarkdownInlineRenderer.displayString(from: text, size: size, weight: weight))
    }

    private func headingSize(_ level: Int) -> CGFloat {
        switch level {
        case 1: 22
        case 2: 20
        case 3: 18
        default: 16
        }
    }
}

private struct MarkdownBlockView: View {
    let block: MarkdownBlock

    var body: some View {
        switch block {
        case let .heading(level, text):
            inline(text, size: headingSize(level), weight: .medium)
                .padding(.top, level == 1 ? 2 : 10)

        case let .paragraph(text):
            inline(text)
                .font(MyFundTypography.bodyLarge)
                .lineSpacing(9)

        case let .unorderedItem(text):
            HStack(alignment: .firstTextBaseline, spacing: 11) {
                Circle().fill(Color.primary).frame(width: 4.5, height: 4.5)
                inline(text).font(MyFundTypography.bodyLarge).lineSpacing(9)
            }
            .padding(.leading, 4)

        case let .orderedItem(number, text):
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                Text("\(number).")
                    .font(MyFundTypography.bodyEmphasis)
                    .frame(minWidth: 22, alignment: .trailing)
                inline(text).font(MyFundTypography.bodyLarge).lineSpacing(9)
            }

        case let .quote(text):
            HStack(spacing: 13) {
                Capsule().fill(MyFundPalette.separator).frame(width: 3)
                inline(text)
                    .font(MyFundTypography.bodyLarge)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineSpacing(9)
                    .padding(.vertical, 4)
            }

        case let .code(code):
            ScrollView(.horizontal) {
                Text(code)
                    .font(MyFundTypography.code)
                    .padding(14)
            }
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))

        case let .chart(spec):
            NativeMarkdownChart(spec: spec)

        case .rule:
            Divider()

        case let .table(rows):
            MarkdownTable(rows: rows)
        }
    }

    private func inline(_ text: String, size: CGFloat = 16, weight: Font.Weight = .light) -> Text {
        Text(MarkdownInlineRenderer.displayString(from: text, size: size, weight: weight))
    }

    private func headingSize(_ level: Int) -> CGFloat {
        switch level {
        case 1: 22
        case 2: 20
        case 3: 18
        default: 16
        }
    }
}

private struct MarkdownTable: View {
    @State private var mode = "table"
    @State private var availableWidth: CGFloat = 680
    private let displayRows: [[String]]
    private let inferredChart: MarkdownChartSpec?

    init(rows: [[String]]) {
        let normalized = MarkdownTableRows.normalized(rows)
        displayRows = normalized
        inferredChart = MarkdownChartSpec.infer(from: normalized)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if inferredChart != nil {
                HStack(spacing: 4) {
                    tableModeButton(title: "表格", value: "table", icon: "tablecells")
                    tableModeButton(title: "图表", value: "chart", icon: "chart.xyaxis.line")
                }
                .padding(3)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .frame(maxWidth: .infinity, alignment: .trailing)
            }

            if mode == "chart", let inferredChart {
                NativeMarkdownChart(spec: inferredChart)
            } else {
                ScrollView(.horizontal) {
                    MarkdownTableGrid(
                        rows: displayRows,
                        widths: MarkdownTableMetrics.columnWidths(rows: displayRows, availableWidth: availableWidth)
                    )
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .background {
                    GeometryReader { geometry in
                        Color.clear.preference(key: MarkdownTableWidthKey.self, value: geometry.size.width)
                    }
                }
                .onPreferenceChange(MarkdownTableWidthKey.self) { width in
                    guard width.isFinite, width > 0, abs(width - availableWidth) > 0.5 else { return }
                    availableWidth = width
                }
            }
        }
    }

    private func tableModeButton(title: String, value: String, icon: String) -> some View {
        Button {
            withAnimation(.easeOut(duration: 0.14)) { mode = value }
        } label: {
            Label(title, systemImage: icon)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(mode == value ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .padding(.horizontal, 10)
                .frame(height: 27)
                .background(mode == value ? MyFundPalette.action : Color.clear, in: RoundedRectangle(cornerRadius: 6))
        }
        .buttonStyle(.plain)
    }

}

private struct MarkdownTableWidthKey: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = nextValue() }
}

/// One row owns its spacing and separator. Fixed vertical text sizing prevents
/// a proposed Grid row height from compressing multiline cells into ellipses.
struct MarkdownTableGrid: View {
    let rows: [[String]]
    let widths: [CGFloat]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(rows.indices, id: \.self) { row in
                HStack(alignment: .top, spacing: 0) {
                    ForEach(widths.indices, id: \.self) { column in
                        Text(MarkdownTableMetrics.displayString(
                            rows[row].indices.contains(column) ? rows[row][column] : "", header: row == 0
                        ))
                        .lineLimit(nil)
                        .lineSpacing(MarkdownTableMetrics.lineSpacing)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(width: max(1, widths[column] - 2 * MarkdownTableMetrics.horizontalPadding), alignment: .leading)
                        .padding(.horizontal, MarkdownTableMetrics.horizontalPadding)
                    }
                }
                .padding(.vertical, row == 0 ? 12 : MarkdownTableMetrics.verticalPadding)
                .frame(width: widths.reduce(0, +), alignment: .leading)
                .overlay(alignment: .bottom) {
                    // No cell borders, stripe fill or outer box. A single quiet
                    // rule separates rows without competing with their content.
                    if row < rows.count - 1 {
                        Rectangle()
                            .fill(MyFundPalette.separator.opacity(row == 0 ? 0.8 : 0.5))
                            .frame(height: 0.5)
                    }
                }
            }
        }
        .textSelection(.enabled)
    }
}

enum MarkdownTableMetrics {
    static let fontSize: CGFloat = 13
    static let horizontalPadding: CGFloat = 16
    static let verticalPadding: CGFloat = 14
    static let lineSpacing: CGFloat = 5
    static let minimumColumnWidth: CGFloat = 140

    static func displayString(_ source: String, header: Bool) -> AttributedString {
        MarkdownInlineRenderer.displayString(from: source, size: fontSize, weight: header ? .medium : .regular)
    }

    /// Spend width on prose columns, not on short labels or numbers. On narrow
    /// windows retain a readable minimum and scroll rather than crushing cells.
    static func columnWidths(rows: [[String]], availableWidth: CGFloat) -> [CGFloat] {
        let count = rows.map(\.count).max() ?? 0
        guard count > 0 else { return [] }
        let ideal = (0..<count).map { column -> CGFloat in
            let natural = rows.reduce(CGFloat.zero) { result, row in
                guard row.indices.contains(column) else { return result }
                let plain = String(MarkdownInlineRenderer.attributedString(from: row[column]).characters)
                let width = (plain as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: fontSize)]).width
                return max(result, width + 2 * horizontalPadding)
            }
            return min(440, max(minimumColumnWidth, natural))
        }
        let safeWidth = availableWidth.isFinite ? max(0, availableWidth) : 680
        let total = max(safeWidth, CGFloat(count) * minimumColumnWidth)
        let remaining = total - CGFloat(count) * minimumColumnWidth
        let weights = ideal.map { max(24, $0 - minimumColumnWidth) }
        let weightSum = weights.reduce(0, +)
        return weights.map { minimumColumnWidth + remaining * $0 / weightSum }
    }
}

enum MarkdownTableRows {
    static func normalized(_ rows: [[String]]) -> [[String]] {
        guard let header = rows.first else { return [] }
        let body = rows.dropFirst().filter { row in
            row.contains { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        }
        return [header] + body
    }
}

private struct ChartValuePoint: Identifiable {
    let series: String
    let category: String
    let value: Double
    let index: Int
    var id: String { "\(series)-\(index)" }
}

private struct ChartCandlePoint: Identifiable {
    let category: String
    let open: Double
    let close: Double
    let low: Double
    let high: Double
    let index: Int
    var id: Int { index }
}

private struct NativeMarkdownChart: View {
    let spec: MarkdownChartSpec

    private let seriesColors: [Color] = [
        MyFundPalette.marketUp,
        MyFundPalette.systemBlue,
        MyFundPalette.warning,
        MyFundPalette.success,
        Color.purple,
        Color.indigo,
    ]

    private var points: [ChartValuePoint] {
        spec.series.flatMap { series in
            series.values.enumerated().map { index, value in
                ChartValuePoint(series: series.name, category: spec.categories[index], value: value, index: index)
            }
        }
    }

    private var candles: [ChartCandlePoint] {
        guard let values = spec.series.first?.candles else { return [] }
        return values.enumerated().map { index, value in
            ChartCandlePoint(
                category: spec.categories[index],
                open: value[0],
                close: value[1],
                low: value[2],
                high: value[3],
                index: index
            )
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !spec.title.isEmpty || !spec.unit.isEmpty {
                HStack(alignment: .firstTextBaseline) {
                    Text(spec.title.isEmpty ? chartTypeTitle : spec.title)
                        .font(MyFundTypography.cardTitle)
                    Spacer()
                    if !spec.unit.isEmpty {
                        Text("单位：\(spec.unit)")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                }
            }

            Chart {
                chartContent
            }
            .frame(minHeight: 250, idealHeight: 280, maxHeight: 320)
            .chartForegroundStyleScale(range: seriesColors)
            .chartXAxis {
                AxisMarks(values: .automatic(desiredCount: min(spec.categories.count, 8))) {
                    AxisGridLine().foregroundStyle(MyFundPalette.separator.opacity(0.6))
                    AxisValueLabel().font(.system(size: 10))
                }
            }
            .chartYAxis {
                AxisMarks(position: .leading) {
                    AxisGridLine().foregroundStyle(MyFundPalette.separator.opacity(0.7))
                    AxisValueLabel().font(.system(size: 10))
                }
            }

            if !spec.source.isEmpty {
                Text("来源：\(spec.source)")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            if !spec.note.isEmpty {
                Text(spec.note)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
        }
        .padding(16)
        .background(MyFundPalette.secondarySurface.opacity(0.45), in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.separator) }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(spec.title.isEmpty ? chartTypeTitle : spec.title)
    }

    @ChartContentBuilder
    private var chartContent: some ChartContent {
        switch spec.type {
        case .line:
            ForEach(points) { point in
                LineMark(
                    x: .value("类别", point.category),
                    y: .value(spec.unit.isEmpty ? "数值" : spec.unit, point.value)
                )
                .foregroundStyle(by: .value("系列", point.series))
                .symbol(by: .value("系列", point.series))
                .interpolationMethod(.catmullRom)
            }
        case .bar:
            ForEach(points) { point in
                BarMark(
                    x: .value("类别", point.category),
                    y: .value(spec.unit.isEmpty ? "数值" : spec.unit, point.value)
                )
                .foregroundStyle(by: .value("系列", point.series))
                .position(by: .value("系列", point.series))
                .cornerRadius(2)
            }
        case .pie:
            ForEach(points) { point in
                SectorMark(
                    angle: .value("数值", point.value),
                    innerRadius: .ratio(0.48),
                    angularInset: 1.5
                )
                .foregroundStyle(by: .value("类别", point.category))
                .cornerRadius(3)
            }
        case .candlestick:
            ForEach(candles) { point in
                RuleMark(
                    x: .value("日期", point.category),
                    yStart: .value("最低", point.low),
                    yEnd: .value("最高", point.high)
                )
                .foregroundStyle(point.close >= point.open ? MyFundPalette.marketUp : MyFundPalette.marketDown)
                BarMark(
                    x: .value("日期", point.category),
                    yStart: .value("开盘", min(point.open, point.close)),
                    yEnd: .value("收盘", max(point.open, point.close)),
                    width: .fixed(9)
                )
                .foregroundStyle(point.close >= point.open ? MyFundPalette.marketUp : MyFundPalette.marketDown)
            }
        }
    }

    private var chartTypeTitle: String {
        switch spec.type {
        case .line: "趋势图"
        case .bar: "对比图"
        case .pie: "占比图"
        case .candlestick: "K 线图"
        }
    }
}
