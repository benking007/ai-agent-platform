import AppKit
import SwiftUI

@MainActor
final class ChatArtifactPreviewViewModel: ObservableObject {
    @Published private(set) var document: ArtifactDocument?
    @Published private(set) var isLoading = false
    @Published private(set) var isExporting = false
    @Published var errorMessage: String?

    private var loadedPath: String?
    private var requestedPath: String?
    private var loadGeneration = 0

    func load(path: String, apiClient: APIClient, preview: Bool) async {
        guard !path.isEmpty, !(requestedPath == path && (isLoading || loadedPath == path)) else { return }
        loadGeneration += 1
        let generation = loadGeneration
        requestedPath = path
        document = nil
        isLoading = true
        errorMessage = nil
        defer { if generation == loadGeneration { isLoading = false } }
        if preview {
            document = ArtifactDocument(
                name: (path as NSString).lastPathComponent,
                ext: (path as NSString).pathExtension.isEmpty ? "md" : (path as NSString).pathExtension,
                size: Self.previewContent.utf8.count,
                content: Self.previewContent,
                isBinary: false
            )
            loadedPath = path
            return
        }
        do {
            let response: ArtifactDocument = try await apiClient.request(APIEndpoint.artifactRead(path))
            guard generation == loadGeneration else { return }
            document = response
            loadedPath = path
        } catch {
            guard generation == loadGeneration else { return }
            document = nil
            errorMessage = error.localizedDescription
        }
    }

    func export(path: String, apiClient: APIClient, preview: Bool) async -> Data? {
        guard !isExporting else { return nil }
        isExporting = true
        errorMessage = nil
        defer { isExporting = false }
        if preview { return document?.content?.data(using: .utf8) }
        do {
            return try await apiClient.download(APIEndpoint.artifactFile(path))
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    private static let previewContent = """
    # 专属投资分析报告

    ## 结论

    当前标的基本面仍具韧性，趋势中性偏强，但估值已进入需要结合增长兑现度判断的区间。

    - 盈利质量保持稳定
    - 价格位于中期均线上方
    - 需关注行业景气与盈利预测变化
    """
}

struct ChatArtifactPreviewCard: View {
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = ChatArtifactPreviewViewModel()
    @State private var isExpanded = false
    @State private var tab: PreviewTab
    let artifact: ChatArtifact
    let onOpen: (ChatArtifact) -> Void

    private enum PreviewTab: String { case markdown, html }

    init(artifact: ChatArtifact, onOpen: @escaping (ChatArtifact) -> Void) {
        self.artifact = artifact
        self.onOpen = onOpen
        _tab = State(initialValue: artifact.markdownPath == nil ? .html : .markdown)
    }

    private var selectedPath: String? {
        switch tab {
        case .markdown: artifact.markdownPath ?? artifact.htmlPath
        case .html: artifact.htmlPath ?? artifact.markdownPath
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 13) {
                Image(systemName: "doc.text.fill")
                    .font(.system(size: 16, weight: .medium))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 36, height: 36)
                    .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 9))

                VStack(alignment: .leading, spacing: 4) {
                    Text("分析产物")
                        .font(.system(size: 10.5, weight: .bold))
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    HStack(spacing: 7) {
                        Text(artifact.title ?? "专属投资分析报告")
                            .font(.system(size: 14, weight: .bold))
                            .lineLimit(1)
                        if artifact.markdownPath != nil { typeBadge("MD") }
                        if artifact.htmlPath != nil { typeBadge("HTML") }
                    }
                }
                Spacer()
                Button("在产物中打开", systemImage: "arrow.up.right") { onOpen(artifact) }
                    .buttonStyle(.plain)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(MyFundPalette.secondaryText)
                Button {
                    withAnimation(.easeOut(duration: 0.18)) { isExpanded.toggle() }
                } label: {
                    Label(isExpanded ? "收起" : "预览", systemImage: isExpanded ? "chevron.up" : "chevron.down")
                }
                .buttonStyle(SecondaryActionButtonStyle())
            }
            .padding(15)

            if isExpanded {
                Divider()
                VStack(spacing: 12) {
                    HStack(spacing: 6) {
                        if artifact.markdownPath != nil {
                            tabButton("Markdown", value: .markdown)
                        }
                        if artifact.htmlPath != nil {
                            tabButton("HTML", value: .html)
                        }
                        Spacer()
                        if let path = selectedPath {
                            Button(model.isExporting ? "导出中…" : "导出", systemImage: "square.and.arrow.down") {
                                Task { await export(path: path) }
                            }
                            .buttonStyle(.plain)
                            .font(.system(size: 11.5, weight: .medium))
                            .disabled(model.isExporting)
                        }
                    }

                    Group {
                        if model.isLoading {
                            LoadingOverlay(title: "正在读取产物…")
                        } else if let error = model.errorMessage {
                            ErrorBanner(message: error)
                        } else if let document = model.document, let content = document.content {
                            if document.isHTML || tab == .html {
                                SecureHTMLArtifactView(html: content)
                            } else {
                                ScrollView {
                                    MarkdownContentView(content: content)
                                        .padding(18)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                        } else {
                            ContentUnavailableView("暂无可预览内容", systemImage: "doc")
                        }
                    }
                    .frame(minHeight: 230, idealHeight: 320, maxHeight: 440)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 9))
                    .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                }
                .padding(14)
                .background(MyFundPalette.secondarySurface.opacity(0.48))
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        .shadow(color: .black.opacity(0.035), radius: 5, y: 2)
        .task(id: isExpanded ? selectedPath : nil) {
            guard isExpanded, let path = selectedPath else { return }
            await model.load(path: path, apiClient: environment.apiClient, preview: environment.isPreview)
        }
        .onChange(of: tab) { _, _ in model.errorMessage = nil }
    }

    private func typeBadge(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 8.5, weight: .bold))
            .foregroundStyle(MyFundPalette.secondaryText)
            .padding(.horizontal, 6)
            .frame(height: 19)
            .background(MyFundPalette.secondarySurface, in: Capsule())
    }

    private func tabButton(_ title: String, value: PreviewTab) -> some View {
        Button(title) { tab = value }
            .font(.system(size: 11.5, weight: .semibold))
            .foregroundStyle(tab == value ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
            .padding(.horizontal, 11)
            .frame(height: 28)
            .background(tab == value ? MyFundPalette.action : MyFundPalette.secondarySurface, in: Capsule())
            .buttonStyle(.plain)
    }

    @MainActor
    private func export(path: String) async {
        guard let data = await model.export(path: path, apiClient: environment.apiClient, preview: environment.isPreview) else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (path as NSString).lastPathComponent
        panel.canCreateDirectories = true
        panel.title = "导出分析产物"
        panel.prompt = "导出"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            try data.write(to: url, options: .atomic)
        } catch {
            model.errorMessage = "导出失败：\(error.localizedDescription)"
        }
    }
}
