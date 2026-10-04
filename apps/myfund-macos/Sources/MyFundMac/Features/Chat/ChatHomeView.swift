import AppKit
import SwiftUI
import UniformTypeIdentifiers

private enum ChatLayout {
    static let readableWidth: CGFloat = 820
    static let composerWidth: CGFloat = 860
    static let discoveryWidth: CGFloat = MyFundLayout.pageContentWidth
    static let horizontalGutter: CGFloat = 34
}

private struct ChatComposerHeightPreferenceKey: PreferenceKey {
    static let defaultValue: CGFloat = 0

    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = nextValue()
    }
}

private struct UserMessageTopPreferenceKey: PreferenceKey {
    static let defaultValue: [UUID: CGFloat] = [:]

    static func reduce(value: inout [UUID: CGFloat], nextValue: () -> [UUID: CGFloat]) {
        value.merge(nextValue(), uniquingKeysWith: { _, new in new })
    }
}

struct ChatHomeView: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: ChatViewModel
    let onOpenArtifact: (ChatArtifact) -> Void
    @State private var prompt = ""
    @AppStorage("myfund.chat.selected-model") private var selectedModel = "auto"
    @State private var selectedCategory = "watch"
    @State private var attachments: [ChatAttachment] = []
    @State private var isUploadingAttachment = false
    @State private var attachmentError: String?
    @State private var showingShare = false
    @State private var selectedTemplate: ChatTemplateItem?
    @State private var pendingAutoSubmission: PendingAutoSubmission?
    @State private var conversationComposerHeight: CGFloat = 88
    @State private var promptFocused = false
    @State private var expandedUserMessageID: UUID?
    @State private var userMessageTops: [UUID: CGFloat] = [:]

    private let categories = [
        ("watch", "盯盘", "star"),
        ("overview", "快速概览", "chart.line.uptrend.xyaxis"),
        ("fundamental", "基本面", "doc.text"),
        ("tech", "技术", "waveform.path.ecg"),
        ("discover", "发现", "shield"),
        ("market", "市场", "magnifyingglass"),
    ]

    var body: some View {
        Group {
            if model.hasConversation {
                conversation
            } else {
                emptyState
            }
        }
        .navigationTitle(model.conversationTitle)
        .onReceive(NotificationCenter.default.publisher(for: .myFundNewTask)) { _ in
            model.reset()
            prompt = ""
            attachments = []
            attachmentError = nil
            selectedTemplate = nil
            expandedUserMessageID = nil
            userMessageTops = [:]
        }
        .onChange(of: model.sessionID) { _, _ in
            expandedUserMessageID = nil
            userMessageTops = [:]
        }
        .task {
            await model.loadComposerCatalog(apiClient: environment.apiClient, preview: environment.isPreview)
            if !model.modelOptions.contains(where: { $0.key == selectedModel }) {
                selectedModel = model.modelOptions.first(where: \.isDefault)?.key
                    ?? model.modelOptions.first?.key
                    ?? "auto"
            }
            if !availableCategories.contains(where: { $0.0 == selectedCategory }) {
                selectedCategory = availableCategories.first?.0 ?? "watch"
            }
        }
        .sheet(isPresented: $showingShare) {
            ChatShareSheet(
                model: model,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
        }
        .sheet(item: $pendingAutoSubmission) { submission in
            AutoScheduleConfirmationSheet(submission: submission) { draft in
                pendingAutoSubmission = nil
                selectedTemplate = nil
                prompt = ""
                attachments = []
                attachmentError = nil
                performSend(
                    submission.prompt,
                    attachments: submission.attachments,
                    autoMeta: draft.autoMeta(for: submission.template)
                )
            }
        }
    }

    private var emptyState: some View {
        ScrollView {
            VStack(spacing: 24) {
                Text("专属投资分析报告")
                    .font(MyFundTypography.hero)
                    .tracking(-0.4)
                    .padding(.bottom, 6)

                if environment.isPreview {
                    Label("当前是样例数据预览，不会连接在线分析服务。请使用正式版并登录后发起真实分析。", systemImage: "exclamationmark.triangle.fill")
                        .font(.callout.weight(.medium))
                        .foregroundStyle(MyFundPalette.warning)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 10)
                        .background(MyFundPalette.warning.opacity(0.09), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                ChatComposer(
                    prompt: $prompt,
                    selectedModel: $selectedModel,
                    modelOptions: model.modelOptions,
                    subagents: model.subagents,
                    factors: model.factors,
                    focused: $promptFocused,
                    compact: false,
                    running: false,
                    stopping: false,
                    attachments: $attachments,
                    isUploadingAttachment: isUploadingAttachment,
                    attachmentError: attachmentError,
                    onPickAttachments: pickAttachments,
                    onRemoveAttachment: removeAttachment,
                    onSend: submit,
                    onStop: {}
                )
                .frame(maxWidth: ChatLayout.readableWidth)

                HStack(spacing: 8) {
                    ForEach(availableCategories, id: \.0) { item in
                        ChatCategoryButton(
                            title: item.1,
                            systemImage: item.2,
                            selected: selectedCategory == item.0
                        ) {
                            withAnimation(.easeOut(duration: 0.16)) { selectedCategory = item.0 }
                        }
                    }
                }

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 270, maximum: 360), spacing: 20)], spacing: 20) {
                    ForEach(visibleTemplates) { template in
                        ChatTemplateCard(
                            title: template.title,
                            description: template.description,
                            automationSummary: ChatAutoScheduleDraft(template: template)?.summary
                        ) {
                            let templatePrompt = template.prompt.isEmpty ? template.description : template.prompt
                            if ChatAutoScheduleDraft(template: template) != nil,
                               !ChatAutoScheduleDraft.isAutoCommand(templatePrompt) {
                                prompt = "@auto \(templatePrompt)"
                            } else {
                                prompt = templatePrompt
                            }
                            selectedTemplate = template
                            promptFocused = true
                        }
                    }
                }
                .frame(maxWidth: ChatLayout.discoveryWidth)

                Color.clear.frame(height: 34)
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var conversation: some View {
        ScrollViewReader { proxy in
            ScrollView {
                    // Historical reports are usually one or two very tall Markdown
                    // messages. A lazy stack has to estimate those rows, then keeps
                    // invalidating their placement as Markdown tables and wrapped
                    // paragraphs resolve their final heights. On macOS that can turn
                    // into an AttributeGraph layout loop and make the whole window
                    // appear hung. The message count is intentionally small, so an
                    // eager stack is both cheaper and stable for this screen.
                    VStack(alignment: .leading, spacing: 22) {
                        if model.isLoadingHistory {
                            LoadingOverlay(title: "加载会话…")
                                .frame(maxWidth: ChatLayout.readableWidth, minHeight: 180)
                        }

                        ForEach(Array(model.messages.enumerated()), id: \.element.id) { index, message in
                            if message.role == .assistant, let execution = message.execution {
                                if !execution.planItems.isEmpty {
                                    ExecutionPlanCard(
                                        items: execution.planItems,
                                        states: execution.planStates,
                                        initiallyExpanded: false
                                    )
                                        .frame(maxWidth: ChatLayout.readableWidth)
                                }
                                if execution.hasVisibleDetails {
                                    ChatCompletedHarnessGroup(
                                        snapshot: execution.snapshot,
                                        events: execution.events,
                                        research: execution.research
                                    )
                                    .frame(maxWidth: ChatLayout.readableWidth)
                                }
                            } else {
                                if shouldInsertPlan(before: index) {
                                    ExecutionPlanCard(
                                        items: model.planItems,
                                        states: model.planStates,
                                        initiallyExpanded: false
                                    )
                                        .frame(maxWidth: ChatLayout.readableWidth)
                                }
                                if shouldInsertCompletedHarness(before: index) {
                                    ChatCompletedHarnessGroup(
                                        snapshot: model.harnessSnapshot,
                                        events: model.harnessEvents,
                                        research: model.researchProgress
                                    )
                                    .frame(maxWidth: ChatLayout.readableWidth)
                                }
                            }
                            if message.role == .user {
                                ChatUserMessage(
                                    content: message.content,
                                    attachments: message.attachments,
                                    pinned: false,
                                    monitorOutsideClicks: pinnedUserMessageIndex != index,
                                    expanded: expandedUserMessageID == message.id && pinnedUserMessageIndex != index,
                                    onExpandedChange: { shouldExpand in
                                        withAnimation(.easeInOut(duration: 0.18)) {
                                            expandedUserMessageID = shouldExpand ? message.id : nil
                                        }
                                    }
                                )
                                .background {
                                    GeometryReader { geometry in
                                        Color.clear.preference(
                                            key: UserMessageTopPreferenceKey.self,
                                            value: [
                                                message.id: geometry.frame(
                                                    in: .named("chat-conversation-scroll")
                                                ).minY
                                            ]
                                        )
                                    }
                                }
                            } else {
                                ChatAssistantMessage(
                                    content: message.content,
                                    snapshot: message.execution?.snapshot
                                        ?? (index == model.messages.indices.last && model.jobID != nil
                                            ? model.harnessSnapshot
                                            : nil),
                                    canShare: model.sessionID != nil,
                                    onCopy: { copyToPasteboard(message.content) },
                                    onShare: { showingShare = true }
                                )
                                .frame(maxWidth: ChatLayout.readableWidth, alignment: .leading)
                            }
                        }

                        if model.isRunning {
                            ChatHarnessStatusBar(snapshot: model.harnessSnapshot, isLive: true)
                                .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if shouldAppendPlan {
                            ExecutionPlanCard(items: model.planItems, states: model.planStates)
                                .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if !model.harnessEvents.isEmpty, !embedsCompletedHarness {
                            ChatHarnessTimeline(
                                snapshot: model.harnessSnapshot,
                                events: model.harnessEvents,
                                isLive: model.isRunning
                            )
                            .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if !model.researchProgress.isEmpty, !embedsCompletedHarness {
                            ResearchProgressSection(items: model.researchProgress)
                                .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if let proposal = model.proposedAutomation {
                            AutomationProposalCard(
                                task: proposal,
                                isResolving: model.isResolvingProposal,
                                errorMessage: model.proposalError,
                                onApprove: {
                                    Task {
                                        await model.resolveAutomationProposal(
                                            approve: true,
                                            apiClient: environment.apiClient,
                                            preview: environment.isPreview
                                        )
                                    }
                                },
                                onReject: {
                                    Task {
                                        await model.resolveAutomationProposal(
                                            approve: false,
                                            apiClient: environment.apiClient,
                                            preview: environment.isPreview
                                        )
                                    }
                                },
                                onOpen: {
                                    NotificationCenter.default.post(name: .myFundNavigate, object: AppSection.automations.rawValue)
                                }
                            )
                            .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if model.isRunning {
                            ChatActivityView(detail: model.activityDetail)
                                .frame(maxWidth: ChatLayout.readableWidth, alignment: .leading)

                            if !model.streamingAnswer.isEmpty {
                                // A growing answer changes on every poll. Parsing the whole
                                // Markdown document on each tick can monopolize the main
                                // thread for long reports, so keep the live preview deliberately
                                // lightweight. The terminal answer is warmed off-main and then
                                // swapped to the full Markdown renderer in one update.
                                ChatStreamingAnswer(content: model.streamingAnswer)
                                    .frame(maxWidth: ChatLayout.readableWidth, alignment: .leading)
                            }
                        }

                        if let clarification = model.clarification, !model.isRunning {
                            ClarificationCard(clarification: clarification) { answer in
                                Task {
                                    await model.send(
                                        answer,
                                        askUserAnswer: answer,
                                        model: selectedModel,
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    )
                                }
                            }
                            .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if let artifact = model.artifact, !model.isRunning {
                            ChatArtifactPreviewCard(artifact: artifact, onOpen: onOpenArtifact)
                                .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        if let error = model.errorMessage {
                            ChatRecoveryBanner(
                                message: error,
                                canRetry: model.canRetryCurrentOperation
                            ) {
                                Task {
                                    await model.retryCurrentOperation(
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    )
                                }
                            }
                            .frame(maxWidth: ChatLayout.readableWidth)
                        }

                        // The composer floats above the scroll view. Reserve its
                        // measured height only at the document end so the final
                        // answer can still be scrolled fully above the card.
                        Color.clear
                            .frame(height: conversationComposerHeight)
                            .id("chat-bottom")
                    }
                    // Keep every conversation element on one centered readable track.
                    // Previously the stack filled the detail pane and its leading
                    // alignment pinned 820-pt answers to the far-left edge.
                    .frame(maxWidth: ChatLayout.readableWidth, alignment: .leading)
                    .padding(.horizontal, ChatLayout.horizontalGutter)
                    .padding(.vertical, 28)
                    .frame(maxWidth: .infinity, alignment: .top)
            }
            .coordinateSpace(name: "chat-conversation-scroll")
            .overlay(alignment: .top) {
                pinnedUserMessageOverlay
            }
            .onPreferenceChange(UserMessageTopPreferenceKey.self) { positions in
                userMessageTops = positions
            }
            .onChange(of: pinnedUserMessageIndex) { oldIndex, newIndex in
                if oldIndex != newIndex {
                    expandedUserMessageID = nil
                }
            }
            // Do not force a historical report to its bottom while SwiftUI is
            // still measuring a large Markdown document. `scrollTo` makes a
            // lazy stack materialize the full report and can trap AppKit in
            // repeated placement passes. Live conversations still follow new
            // messages, while opened history starts at the report header.
            .onAppear {
                if model.isRunning { scrollToBottom(proxy, animated: false) }
            }
            .onChange(of: model.messages.count) { _, _ in
                if model.isRunning { scrollToBottom(proxy) }
            }
            // The one-line activity label has a stable height; scrolling for every
            // status tick only restarts animations and can starve pointer events.
            .onChange(of: model.streamingAnswer.count) { _, _ in
                scrollToBottom(proxy, animated: false)
            }
            .onChange(of: model.clarification != nil) { _, _ in scrollToBottom(proxy) }
        }
        .overlay(alignment: .bottom) {
            conversationComposer
        }
        .onPreferenceChange(ChatComposerHeightPreferenceKey.self) { height in
            guard height > 0, abs(conversationComposerHeight - height) > 0.5 else { return }
            withAnimation(.easeInOut(duration: 0.26)) {
                conversationComposerHeight = height
            }
        }
    }

    private var pinnedUserMessageIndex: Int? {
        var result: Int?
        for (index, message) in model.messages.enumerated() where message.role == .user {
            if let top = userMessageTops[message.id], top <= 8.5 {
                result = index
            }
        }
        return result
    }

    @ViewBuilder
    private var pinnedUserMessageOverlay: some View {
        if let index = pinnedUserMessageIndex,
           model.messages.indices.contains(index) {
            let message = model.messages[index]
            ChatUserMessage(
                content: message.content,
                attachments: message.attachments,
                pinned: true,
                monitorOutsideClicks: true,
                expanded: expandedUserMessageID == message.id,
                onExpandedChange: { shouldExpand in
                    withAnimation(.easeInOut(duration: 0.18)) {
                        expandedUserMessageID = shouldExpand ? message.id : nil
                    }
                }
            )
            .padding(.horizontal, ChatLayout.horizontalGutter)
            .padding(.top, 8)
            .frame(maxWidth: .infinity, alignment: .top)
            .zIndex(20)
        }
    }

    private var conversationComposer: some View {
        ChatComposer(
            prompt: $prompt,
            selectedModel: $selectedModel,
            modelOptions: model.modelOptions,
            subagents: model.subagents,
            factors: model.factors,
            focused: $promptFocused,
            compact: true,
            running: model.isRunning,
            stopping: model.isStopping,
            attachments: $attachments,
            isUploadingAttachment: isUploadingAttachment,
            attachmentError: attachmentError,
            onPickAttachments: pickAttachments,
            onRemoveAttachment: removeAttachment,
            onSend: submit,
            onStop: {
                Task {
                    await model.stop(apiClient: environment.apiClient, preview: environment.isPreview)
                }
            }
        )
        .frame(maxWidth: ChatLayout.composerWidth)
        .padding(.horizontal, 28)
        // Keep the live activity line visually separate from the floating card.
        // This outer padding is included in the measured bottom reservation, so
        // the final scroll position cannot tuck status text under the composer.
        .padding(.top, 28)
        .padding(.bottom, 14)
        .frame(maxWidth: .infinity)
        .background {
            GeometryReader { geometry in
                Color.clear.preference(
                    key: ChatComposerHeightPreferenceKey.self,
                    value: geometry.size.height
                )
            }
        }
    }

    private func copyToPasteboard(_ value: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
    }

    private func submit() {
        let value = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty || !attachments.isEmpty, !isUploadingAttachment, !model.isRunning, !model.isStopping else { return }
        guard !environment.isPreview else {
            attachmentError = "样例数据预览不会伪造在线分析结果。请退出预览，在正式版登录后重试。"
            return
        }
        let submittedAttachments = attachments
        if let selectedTemplate,
           ChatAutoScheduleDraft.isAutoCommand(value),
           let draft = ChatAutoScheduleDraft(template: selectedTemplate) {
            pendingAutoSubmission = PendingAutoSubmission(
                prompt: value,
                attachments: submittedAttachments,
                template: selectedTemplate,
                draft: draft
            )
            return
        }
        prompt = ""
        attachments = []
        attachmentError = nil
        selectedTemplate = nil
        performSend(value, attachments: submittedAttachments, autoMeta: nil)
    }

    private func performSend(
        _ value: String,
        attachments submittedAttachments: [ChatAttachment],
        autoMeta: [String: JSONValue]?
    ) {
        guard !environment.isPreview else {
            attachmentError = "样例数据预览不会伪造在线分析结果。请退出预览，在正式版登录后重试。"
            return
        }
        Task {
            await model.send(
                value,
                attachments: submittedAttachments,
                autoMeta: autoMeta,
                model: selectedModel,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
        }
    }

    private func scrollToBottom(_ proxy: ScrollViewProxy, animated: Bool = true) {
        Task { @MainActor in
            await Task.yield()
            if animated {
                withAnimation(.easeOut(duration: 0.2)) { proxy.scrollTo("chat-bottom", anchor: .bottom) }
            } else {
                proxy.scrollTo("chat-bottom", anchor: .bottom)
            }
        }
    }

    private func pickAttachments() {
        guard !model.isRunning, !isUploadingAttachment, attachments.count < 8 else { return }
        let panel = NSOpenPanel()
        panel.title = "选择对话附件"
        panel.prompt = "添加"
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowedContentTypes = ["png", "jpg", "jpeg", "webp", "gif", "pdf", "txt", "md", "csv", "tsv", "json", "doc", "docx", "xls", "xlsx"]
            .compactMap { UTType(filenameExtension: $0) }
        panel.begin { response in
            guard response == .OK else { return }
            let remaining = max(0, 8 - attachments.count)
            let urls = Array(panel.urls.prefix(remaining))
            guard !urls.isEmpty else { return }
            isUploadingAttachment = true
            attachmentError = nil
            Task {
                for url in urls {
                    let scoped = url.startAccessingSecurityScopedResource()
                    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                    do {
                        if environment.isPreview {
                            let kind = ["png", "jpg", "jpeg", "webp", "gif"].contains(url.pathExtension.lowercased()) ? "image" : "file"
                            attachments.append(ChatAttachment(
                                id: UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased(),
                                kind: kind,
                                name: url.lastPathComponent
                            ))
                            continue
                        }
                        let response = try await environment.apiClient.uploadChatAttachment(fileURL: url)
                        attachments.append(ChatAttachment(id: response.id, kind: response.kind, name: response.filename))
                    } catch {
                        attachmentError = "\(url.lastPathComponent)：\(error.localizedDescription)"
                    }
                }
                isUploadingAttachment = false
            }
        }
    }

    private func removeAttachment(_ attachment: ChatAttachment) {
        attachments.removeAll { $0.id == attachment.id }
        if attachments.isEmpty { attachmentError = nil }
    }

    private var availableCategories: [(String, String, String)] {
        categories.filter { category in
            model.templates.contains { normalizedCategory($0.category) == category.0 }
        }
    }

    private var visibleTemplates: [ChatTemplateItem] {
        model.templates.filter { normalizedCategory($0.category) == selectedCategory }
    }

    private func normalizedCategory(_ raw: String) -> String {
        switch raw {
        case "selfstock", "fund": "watch"
        case "": "watch"
        default: raw
        }
    }

    private func shouldInsertPlan(before index: Int) -> Bool {
        guard !model.planItems.isEmpty, model.messages.indices.contains(index) else { return false }
        return model.messages[index].role == .assistant && index == model.messages.indices.last
    }

    private func shouldInsertCompletedHarness(before index: Int) -> Bool {
        embedsCompletedHarness && index == model.messages.indices.last
    }

    private var embedsCompletedHarness: Bool {
        !model.isRunning
            && !model.harnessEvents.isEmpty
            && model.messages.last?.role == .assistant
    }

    private var shouldAppendPlan: Bool {
        guard !model.planItems.isEmpty else { return false }
        return model.messages.last?.role != .assistant
    }
}

private struct ChatCompletedHarnessGroup: View {
    let snapshot: ChatHarnessSnapshot
    let events: [ChatHarnessEventRow]
    let research: [ChatResearchProgress]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ChatHarnessStatusBar(snapshot: snapshot, isLive: false)
            if !events.isEmpty {
                ChatHarnessTimeline(snapshot: snapshot, events: events, isLive: false)
            }
            if !research.isEmpty {
                ResearchProgressSection(items: research)
            }
        }
    }
}

private struct ResearchProgressSection: View {
    let items: [ChatResearchProgress]

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            HStack {
                Label("协同研究", systemImage: "person.2.wave.2")
                    .font(.system(size: 13, weight: .semibold))
                Spacer()
                Text("\(items.filter { $0.state == .completed || $0.state == .partial }.count)/\(items.count) 已完成")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }

            LazyVGrid(
                columns: [GridItem(.adaptive(minimum: 240), spacing: 10, alignment: .top)],
                alignment: .leading,
                spacing: 10
            ) {
                ForEach(items) { item in
                    researchCard(item)
                }
            }
        }
        .padding(14)
        .background(MyFundPalette.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func researchCard(_ item: ChatResearchProgress) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                statusIcon(item.state)
                Text(item.title.isEmpty ? "研究子任务" : item.title)
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(1)
                Spacer()
                StatusPill(title: stateTitle(item.state), color: stateColor(item.state))
            }
            if !item.objective.isEmpty {
                Text(item.objective)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(2)
            }
            if !item.summary.isEmpty {
                Text(item.summary)
                    .font(.system(size: 11.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(4)
            }
            if !item.dataStatus.isEmpty, item.state == .partial || item.state == .failed {
                Label(item.dataStatus, systemImage: "exclamationmark.triangle")
                    .font(.caption2)
                    .foregroundStyle(MyFundPalette.warning)
                    .lineLimit(2)
            }
            if !item.evidenceNote.isEmpty {
                Text("证据：\(item.evidenceNote)")
                    .font(.caption2)
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .lineLimit(2)
            }
            if let confidence = item.confidence {
                HStack(spacing: 10) {
                    Label(confidenceTitle(confidence), systemImage: "checkmark.seal")
                }
                .font(.caption2)
                .foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
        .padding(12)
        // `LazyVGrid` determines a row from its tallest item, but does not
        // stretch a shorter item's decorated background by default. Accepting
        // the row's full height here keeps every card in that row aligned even
        // when only one result has findings, evidence, or confidence metadata.
        .frame(maxWidth: .infinity, minHeight: 94, maxHeight: .infinity, alignment: .topLeading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay { RoundedRectangle(cornerRadius: 10).stroke(MyFundPalette.separator.opacity(0.8)) }
    }

    @ViewBuilder
    private func statusIcon(_ state: ChatResearchProgress.State) -> some View {
        if state == .queued || state == .running {
            ProgressView().controlSize(.mini)
        } else {
            Image(systemName: state == .failed ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                .foregroundStyle(stateColor(state))
        }
    }

    private func stateTitle(_ state: ChatResearchProgress.State) -> String {
        switch state {
        case .queued: "排队中"
        case .running: "研究中"
        case .completed: "已完成"
        case .partial: "部分完成"
        case .failed: "失败"
        }
    }

    private func stateColor(_ state: ChatResearchProgress.State) -> Color {
        switch state {
        case .queued: MyFundPalette.secondaryText
        case .running: MyFundPalette.systemBlue
        case .completed: MyFundPalette.success
        case .partial: MyFundPalette.warning
        case .failed: MyFundPalette.marketUp
        }
    }

    private func confidenceTitle(_ value: String) -> String {
        switch value.lowercased() {
        case "high": "高置信"
        case "medium": "中置信"
        default: "低置信"
        }
    }
}

private struct ChatHarnessStatusBar: View {
    let snapshot: ChatHarnessSnapshot
    let isLive: Bool

    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                Circle().fill(accentColor.opacity(0.12))
                if isLive {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: snapshot.failed ? "xmark" : snapshot.partial ? "exclamationmark" : "checkmark")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(accentColor)
                }
            }
            .frame(width: 30, height: 30)

            VStack(alignment: .leading, spacing: 2) {
                Text(snapshot.stage)
                    .font(.system(size: 12.5, weight: .semibold))
                Text(isLive ? "正在整合市场数据与研究结论" : "分析过程已完成")
                    .font(.caption2)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }

            Spacer()
            ViewThatFits(in: .horizontal) {
                fullMetrics
                compactMetrics
            }
        }
        .padding(.horizontal, 13)
        .frame(height: 54)
        .background(MyFundPalette.secondarySurface.opacity(0.72), in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.separator) }
    }

    private var accentColor: Color {
        if snapshot.failed { return MyFundPalette.marketUp }
        if snapshot.partial { return MyFundPalette.warning }
        return isLive ? MyFundPalette.systemBlue : MyFundPalette.success
    }

    private var fullMetrics: some View {
        HStack(spacing: 12) {
            if snapshot.partial {
                Label("部分结果", systemImage: "exclamationmark.triangle.fill")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(MyFundPalette.warning)
            }
            if let depth = snapshot.researchDepth, !depth.isEmpty {
                metric("深度", value: depthTitle(depth))
            }
            if snapshot.toolInvocationCount > 0 {
                metric("数据步骤", value: "\(snapshot.toolInvocationCount)")
            }
            if snapshot.totalSpecialists > 0 {
                metric("研究任务", value: "\(snapshot.completedSpecialists)/\(snapshot.totalSpecialists)")
            }
        }
    }

    private var compactMetrics: some View {
        HStack(spacing: 6) {
            if snapshot.partial {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(MyFundPalette.warning)
            }
            Text(compactSummary)
                .font(.caption2.weight(.medium))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineLimit(1)
        }
    }

    private var compactSummary: String {
        var parts: [String] = []
        if snapshot.toolInvocationCount > 0 { parts.append("\(snapshot.toolInvocationCount) 项数据步骤") }
        if snapshot.totalSpecialists > 0 {
            parts.append("\(snapshot.completedSpecialists)/\(snapshot.totalSpecialists) 项研究")
        }
        return parts.isEmpty ? snapshot.stage : parts.joined(separator: " · ")
    }

    private func depthTitle(_ value: String) -> String {
        switch value.lowercased() {
        case "quick": "快速"
        case "focused": "聚焦"
        case "comprehensive": "全面"
        default: value
        }
    }

    private func metric(_ title: String, value: String) -> some View {
        VStack(alignment: .trailing, spacing: 1) {
            Text(value).font(.system(size: 12, weight: .semibold))
            Text(title).font(.system(size: 9.5)).foregroundStyle(MyFundPalette.tertiaryText)
        }
        .frame(minWidth: 38, alignment: .trailing)
    }
}

private struct ChatHarnessTimeline: View {
    let snapshot: ChatHarnessSnapshot
    let events: [ChatHarnessEventRow]
    let isLive: Bool
    @State private var expanded = false

    var body: some View {
        VStack(spacing: 0) {
            Button {
                withAnimation(.easeInOut(duration: 0.18)) { expanded.toggle() }
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .frame(width: 12)
                    Image(systemName: "point.3.connected.trianglepath.dotted")
                        .font(.system(size: 13, weight: .semibold))
                    Text("分析进度")
                        .font(.system(size: 13, weight: .semibold))
                    if isLive {
                        HStack(spacing: 5) {
                            Circle().fill(MyFundPalette.success).frame(width: 6, height: 6)
                            Text("实时")
                        }
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(MyFundPalette.success)
                    }
                    Spacer()
                    Text("\(events.count) 项")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    Text(snapshot.stage)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                .contentShape(Rectangle())
                .padding(.horizontal, 14)
                .frame(height: 44)
            }
            .buttonStyle(.plain)

            if expanded {
                Divider().padding(.horizontal, 14)
                VStack(spacing: 0) {
                    if snapshot.partial {
                        HStack(spacing: 14) {
                            Label("部分数据暂不可用，当前结论可能存在缺口", systemImage: "exclamationmark.triangle")
                                .foregroundStyle(MyFundPalette.warning)
                            Spacer()
                        }
                        .font(.caption2)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 9)
                        Divider().padding(.leading, 14)
                    }
                    ForEach(Array(events.suffix(16).enumerated()), id: \.offset) { index, event in
                        HStack(alignment: .top, spacing: 10) {
                            ZStack {
                                Circle().fill(MyFundPalette.secondarySurface)
                                Image(systemName: event.icon)
                                    .font(.system(size: 10.5, weight: .medium))
                                    .foregroundStyle(MyFundPalette.secondaryText)
                            }
                            .frame(width: 26, height: 26)

                            VStack(alignment: .leading, spacing: 3) {
                                HStack(spacing: 7) {
                                    Text(event.title)
                                        .font(.system(size: 12.5, weight: .medium))
                                        .lineLimit(1)
                                    if let status = event.status, !status.isEmpty {
                                        Text(localizedStatus(status))
                                            .font(.system(size: 9.5, weight: .semibold))
                                            .foregroundStyle(statusColor(status))
                                            .padding(.horizontal, 6)
                                            .frame(height: 18)
                                            .background(statusColor(status).opacity(0.1), in: Capsule())
                                    }
                                }
                                if !event.detail.isEmpty {
                                    Text(event.detail)
                                        .font(.caption)
                                        .foregroundStyle(MyFundPalette.secondaryText)
                                        .lineLimit(2)
                                }
                            }
                            Spacer(minLength: 8)
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 9)
                        if index < events.suffix(16).count - 1 {
                            Divider().padding(.leading, 50)
                        }
                    }
                }
            }
        }
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.separator) }
    }

    private func localizedStatus(_ value: String) -> String {
        switch value.lowercased() {
        case "success", "completed", "done", "ok": "完成"
        case "running", "active", "in_progress": "执行中"
        case "partial", "timeout": "部分完成"
        case "failed", "error": "失败"
        case "queued", "pending": "等待"
        default: value
        }
    }

    private func statusColor(_ value: String) -> Color {
        switch value.lowercased() {
        case "success", "completed", "done", "ok": MyFundPalette.success
        case "running", "active", "in_progress": MyFundPalette.systemBlue
        case "partial", "timeout": MyFundPalette.warning
        case "failed", "error": MyFundPalette.marketUp
        default: MyFundPalette.secondaryText
        }
    }

}

private struct AutomationProposalCard: View {
    let task: AutomationTask
    let isResolving: Bool
    let errorMessage: String?
    let onApprove: () -> Void
    let onReject: () -> Void
    let onOpen: () -> Void

    private var pending: Bool { task.status == "pending_approval" }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "wand.and.stars")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 32, height: 32)
                    .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 9))
                VStack(alignment: .leading, spacing: 2) {
                    Text(task.name)
                        .font(.system(size: 14, weight: .bold))
                    Text("自动化提案")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                StatusPill(title: statusTitle, color: statusColor)
            }

            HStack(spacing: 8) {
                proposalMeta("类型", value: task.taskType)
                proposalMeta("计划", value: scheduleText)
                proposalMeta("时区", value: task.timezone ?? "Asia/Shanghai")
            }

            if let description = task.description, !description.isEmpty {
                Text(description)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let symbols = task.symbols, !symbols.isEmpty {
                HStack(spacing: 6) {
                    ForEach(symbols.prefix(8), id: \.self) { symbol in
                        Text(symbol)
                            .font(.caption2.weight(.semibold).monospaced())
                            .padding(.horizontal, 8)
                            .frame(height: 24)
                            .background(MyFundPalette.secondarySurface, in: Capsule())
                    }
                }
            }

            if let errorMessage {
                ErrorBanner(message: errorMessage)
            }

            HStack {
                if pending {
                    Button(isResolving ? "处理中…" : "批准并构建", action: onApprove)
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(isResolving)
                    Button("拒绝", action: onReject)
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(isResolving)
                } else {
                    Button("在自动化中查看", systemImage: "arrow.up.right", action: onOpen)
                        .buttonStyle(SecondaryActionButtonStyle())
                }
                Spacer()
            }
        }
        .padding(16)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        .shadow(color: .black.opacity(0.04), radius: 6, y: 2)
    }

    private func proposalMeta(_ title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            Text(value.isEmpty ? "—" : value).font(.caption.weight(.medium)).lineLimit(1)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
    }

    private var scheduleText: String {
        switch task.scheduleType {
        case "none": "手动"
        case "daily": task.scheduleValue.isEmpty ? "每天" : "每天 \(task.scheduleValue)"
        case "interval": "每 \(task.scheduleValue)"
        case "cron": task.scheduleValue
        default: "\(task.scheduleType) \(task.scheduleValue)"
        }
    }

    private var statusTitle: String {
        switch task.status {
        case "pending_approval": "待批准"
        case "building": "构建中"
        case "active": "已启用"
        case "rejected": "已拒绝"
        case "failed": "构建失败"
        default: task.status
        }
    }

    private var statusColor: Color {
        switch task.status {
        case "active": MyFundPalette.success
        case "building": MyFundPalette.systemBlue
        case "rejected", "failed": MyFundPalette.marketUp
        default: MyFundPalette.warning
        }
    }
}

private struct ChatComposer: View {
    @Binding var prompt: String
    @Binding var selectedModel: String
    let modelOptions: [ChatModelOption]
    let subagents: [ChatSubagentOption]
    let factors: [ChatFactorOption]
    @Binding var focused: Bool
    let compact: Bool
    let running: Bool
    let stopping: Bool
    @Binding var attachments: [ChatAttachment]
    let isUploadingAttachment: Bool
    let attachmentError: String?
    let onPickAttachments: () -> Void
    let onRemoveAttachment: (ChatAttachment) -> Void
    let onSend: () -> Void
    let onStop: () -> Void
    @State private var selectedSuggestionID: String?
    @State private var dockExpanded = false
    @State private var pendingCollapse: Task<Void, Never>?

    private var hasContent: Bool {
        !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !attachments.isEmpty
    }

    private var expansionDemand: Bool {
        focused
            || hasContent
            || trigger != nil
            || isUploadingAttachment
            || !(attachmentError?.isEmpty ?? true)
    }

    private var expanded: Bool {
        !compact || dockExpanded
    }

    private var canSend: Bool {
        !running && !stopping && !isUploadingAttachment && hasContent
    }

    private var editorHeight: CGFloat {
        guard expanded else { return 36 }
        return compact ? 62 : 102
    }

    private var horizontalPadding: CGFloat {
        compact ? (expanded ? 14 : 11) : 20
    }

    private var topPadding: CGFloat {
        compact ? (expanded ? 12 : 7) : 20
    }

    private var bottomPadding: CGFloat {
        compact ? (expanded ? 10 : 7) : 14
    }

    private var trigger: ComposerSuggestionTrigger? {
        ComposerSuggestionEngine.trigger(in: prompt)
    }

    private var suggestions: [ComposerSuggestion] {
        guard let trigger else { return [] }
        switch trigger.kind {
        case .subagent:
            let filtered = subagents.filter {
                trigger.fragment.isEmpty || $0.name.localizedCaseInsensitiveContains(trigger.fragment)
            }
            return filtered.prefix(6).map(ComposerSuggestion.subagent) + [.automation]
        case .factor:
            let filtered = factors.filter { factor in
                trigger.fragment.isEmpty || factor.searchValues.contains {
                    $0.localizedCaseInsensitiveContains(trigger.fragment)
                }
            }
            return filtered.prefix(10).map(ComposerSuggestion.factor)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: expanded ? (compact ? 8 : 10) : 0) {
            if expanded, !attachments.isEmpty || isUploadingAttachment {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ForEach(attachments) { attachment in
                            AttachmentChip(attachment: attachment) {
                                onRemoveAttachment(attachment)
                            }
                        }
                        if isUploadingAttachment {
                            HStack(spacing: 7) {
                                ProgressView().controlSize(.mini)
                                Text("正在上传…")
                            }
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .padding(.horizontal, 10)
                            .frame(height: 30)
                            .background(MyFundPalette.secondarySurface, in: Capsule())
                        }
                    }
                }
            }

            if expanded, let attachmentError, !attachmentError.isEmpty {
                Label(attachmentError, systemImage: "exclamationmark.triangle.fill")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.marketUp)
                    .lineLimit(2)
            }

            ComposerTextEditor(
                text: $prompt,
                isFocused: $focused,
                placeholder: compact
                    ? "继续追问；输入 @ 点名子代理，输入 # 选择因子"
                    : "描述问题；输入 @ 点名子代理，输入 # 选择因子",
                enabled: !running && !stopping,
                verticallyCentered: compact && !expanded
            )
            .frame(height: editorHeight)
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .padding(.leading, compact && !expanded ? 37 : 0)
            .padding(.trailing, compact && !expanded ? 164 : 0)

            if expanded {
                HStack(spacing: 8) {
                    attachmentButton(showTitle: false)
                    Spacer()
                    modelPicker
                    sendButton
                }
            }
        }
        .padding(.horizontal, horizontalPadding)
        .padding(.top, topPadding)
        .padding(.bottom, bottomPadding)
        .overlay {
            if compact && !expanded {
                HStack(spacing: 8) {
                    attachmentButton(showTitle: false)
                    Spacer(minLength: 0)
                    modelPicker
                    sendButton
                }
                .padding(.horizontal, 11)
            }
        }
        .background {
            let shape = RoundedRectangle(cornerRadius: compact ? 22 : 17, style: .continuous)
            if compact {
                ZStack {
                    shape.fill(.ultraThinMaterial)
                    shape.fill(MyFundPalette.surface.opacity(0.26))
                }
            } else {
                shape.fill(MyFundPalette.surface)
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: compact ? 22 : 17, style: .continuous)
                .stroke(
                    focused ? MyFundPalette.secondaryText.opacity(0.42) : MyFundPalette.separator.opacity(0.9),
                    lineWidth: focused ? 1.25 : 1
                )
        }
        .shadow(
            color: .black.opacity(focused ? 0.075 : compact ? 0.04 : 0.08),
            radius: focused ? 10 : compact ? 14 : 24,
            y: focused ? 1 : compact ? 5 : 10
        )
        .animation(.easeInOut(duration: 0.26), value: expanded)
        .animation(.easeOut(duration: 0.14), value: focused)
        .overlay(alignment: compact ? .topLeading : .bottomLeading) {
            if !suggestions.isEmpty {
                ComposerSuggestionMenu(
                    suggestions: suggestions,
                    selectedID: selectedSuggestionID,
                    onHighlight: { selectedSuggestionID = $0.id },
                    onSelect: selectSuggestion
                )
                    .frame(width: compact ? 520 : 590)
                    .offset(x: 0, y: compact ? -8 : 8)
                    .alignmentGuide(compact ? .top : .bottom) { dimensions in
                        compact ? dimensions[.bottom] : dimensions[.top]
                    }
                    .zIndex(20)
            }
        }
        .zIndex(suggestions.isEmpty ? 0 : 10)
        .onChange(of: suggestions.map(\.id)) { _, ids in
            guard !ids.isEmpty else {
                selectedSuggestionID = nil
                return
            }
            if selectedSuggestionID == nil || !ids.contains(selectedSuggestionID ?? "") {
                selectedSuggestionID = ids.first
            }
        }
        .onAppear {
            updateDockExpansion(expansionDemand)
        }
        .onChange(of: expansionDemand) { _, demand in
            updateDockExpansion(demand)
        }
        .onDisappear {
            pendingCollapse?.cancel()
            pendingCollapse = nil
        }
        .onKeyPress(.downArrow) {
            guard !suggestions.isEmpty else { return .ignored }
            moveSuggestionSelection(by: 1)
            return .handled
        }
        .onKeyPress(.upArrow) {
            guard !suggestions.isEmpty else { return .ignored }
            moveSuggestionSelection(by: -1)
            return .handled
        }
        .onKeyPress(.return) {
            guard !suggestions.isEmpty,
                  let selectedSuggestionID,
                  let suggestion = suggestions.first(where: { $0.id == selectedSuggestionID }) else {
                return .ignored
            }
            selectSuggestion(suggestion)
            return .handled
        }
    }

    @ViewBuilder
    private func attachmentButton(showTitle: Bool) -> some View {
        Button(action: onPickAttachments) {
            if showTitle {
                Label("添加附件", systemImage: "plus")
            } else {
                Image(systemName: "plus")
                    .font(.system(size: 15, weight: .medium))
                    .frame(width: 28, height: 28)
            }
        }
        .buttonStyle(.borderless)
        .disabled(running || stopping || isUploadingAttachment || attachments.count >= 8)
        .help("添加附件")
    }

    private var modelPicker: some View {
        ComposerModelMenu(
            selection: $selectedModel,
            options: modelOptions,
            disabled: running || stopping
        )
    }

    @ViewBuilder
    private var sendButton: some View {
        if stopping {
            ProgressView().controlSize(.small).frame(width: 34, height: 34).help("正在确认服务端停止状态")
        } else if running {
            Button(action: onStop) {
                composerActionIcon(systemName: "stop.fill", enabled: true, stop: true)
            }
            .buttonStyle(.plain)
            .help("停止任务")
        } else {
            Button(action: onSend) {
                composerActionIcon(systemName: "arrow.up", enabled: canSend, stop: false)
            }
            .buttonStyle(.plain)
            .keyboardShortcut(.return, modifiers: .command)
            .disabled(!canSend)
            .help("发送（⌘↩︎）")
        }
    }

    private func composerActionIcon(systemName: String, enabled: Bool, stop: Bool) -> some View {
        Image(systemName: systemName)
            .font(.system(size: stop ? 9 : 13, weight: .bold))
            .foregroundStyle(enabled ? MyFundPalette.actionForeground : MyFundPalette.tertiaryText)
            .frame(width: 34, height: 34)
            .background(
                enabled
                    ? (stop ? MyFundPalette.marketUp : MyFundPalette.action)
                    : MyFundPalette.secondarySurface,
                in: Circle()
            )
    }

    private func updateDockExpansion(_ demand: Bool) {
        guard compact else { return }
        pendingCollapse?.cancel()
        pendingCollapse = nil

        if demand {
            guard !dockExpanded else { return }
            withAnimation(.easeInOut(duration: 0.26)) {
                dockExpanded = true
            }
            return
        }

        guard dockExpanded else { return }
        pendingCollapse = Task { @MainActor in
            do {
                try await Task.sleep(for: .seconds(3))
            } catch {
                return
            }
            guard !Task.isCancelled else { return }
            withAnimation(.easeInOut(duration: 0.26)) {
                dockExpanded = false
            }
            pendingCollapse = nil
        }
    }

    private func selectSuggestion(_ suggestion: ComposerSuggestion) {
        let replacement: String
        switch suggestion {
        case let .subagent(option): replacement = "@\(option.name)"
        case .automation: replacement = "@auto"
        case let .factor(option): replacement = option.resolvedDisplayName
        }
        prompt = ComposerSuggestionEngine.replacingTrigger(in: prompt, with: replacement)
        focused = true
    }

    private func moveSuggestionSelection(by offset: Int) {
        guard !suggestions.isEmpty else {
            selectedSuggestionID = nil
            return
        }
        let current = suggestions.firstIndex { $0.id == selectedSuggestionID } ?? (offset > 0 ? -1 : 0)
        let next = min(max(current + offset, 0), suggestions.count - 1)
        selectedSuggestionID = suggestions[next].id
    }
}

/// AppKit owns both the insertion point and placeholder drawing so they share
/// the exact same text-container origin. SwiftUI's vertical `TextField` draws
/// its focus editor and prompt in separate layout passes on macOS, which can
/// leave a blank focused rectangle above the prompt at larger fixed heights.
private struct ComposerTextEditor: NSViewRepresentable {
    @Binding var text: String
    @Binding var isFocused: Bool
    let placeholder: String
    let enabled: Bool
    let verticallyCentered: Bool

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> NSScrollView {
        let scrollView = NSScrollView(frame: .zero)
        scrollView.borderType = .noBorder
        scrollView.drawsBackground = false
        scrollView.hasHorizontalScroller = false
        scrollView.hasVerticalScroller = false
        scrollView.autohidesScrollers = true

        let textView = ComposerNativeTextView(frame: .zero)
        textView.delegate = context.coordinator
        textView.onUserInteraction = { [weak coordinator = context.coordinator] in
            coordinator?.activateFocus()
        }
        textView.isRichText = false
        textView.importsGraphics = false
        textView.allowsUndo = true
        textView.drawsBackground = false
        textView.backgroundColor = .clear
        textView.textColor = .labelColor
        textView.insertionPointColor = .controlAccentColor
        textView.font = .systemFont(ofSize: 15, weight: .regular)
        textView.isHorizontallyResizable = false
        textView.isVerticallyResizable = true
        textView.minSize = .zero
        textView.maxSize = NSSize(
            width: CGFloat.greatestFiniteMagnitude,
            height: CGFloat.greatestFiniteMagnitude
        )
        textView.autoresizingMask = [.width]
        textView.textContainer?.widthTracksTextView = true
        textView.textContainer?.heightTracksTextView = false
        textView.textContainer?.lineFragmentPadding = 0
        textView.placeholder = placeholder
        textView.centersSingleLineVertically = verticallyCentered
        textView.string = text
        textView.setAccessibilityLabel(placeholder)
        scrollView.documentView = textView
        return scrollView
    }

    func updateNSView(_ scrollView: NSScrollView, context: Context) {
        guard let textView = scrollView.documentView as? ComposerNativeTextView else { return }
        context.coordinator.parent = self
        textView.placeholder = placeholder
        textView.centersSingleLineVertically = verticallyCentered
        textView.isEditable = enabled
        textView.isSelectable = enabled
        textView.refreshTextInsets()

        if textView.string != text {
            textView.string = text
            let end = (text as NSString).length
            textView.setSelectedRange(NSRange(location: end, length: 0))
            textView.needsDisplay = true
        }

        let shouldFocus = isFocused && enabled
        if let window = textView.window {
            if shouldFocus, window.firstResponder !== textView {
                window.makeFirstResponder(textView)
            }
        } else if shouldFocus {
            // The view can receive its first update before AppKit installs it in
            // a window. Re-read the binding when the deferred attempt runs so a
            // stale pre-focus update can never resign a newly focused editor.
            DispatchQueue.main.async { [weak textView, weak coordinator = context.coordinator] in
                guard let textView,
                      let coordinator,
                      coordinator.parent.isFocused,
                      coordinator.parent.enabled,
                      let window = textView.window,
                      window.firstResponder !== textView else { return }
                window.makeFirstResponder(textView)
            }
        }
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: ComposerTextEditor

        init(_ parent: ComposerTextEditor) {
            self.parent = parent
        }

        func textDidChange(_ notification: Notification) {
            guard let textView = notification.object as? ComposerNativeTextView else { return }
            activateFocus()
            if parent.text != textView.string {
                parent.text = textView.string
            }
            textView.needsDisplay = true
        }

        func textDidBeginEditing(_ notification: Notification) {
            if !parent.isFocused {
                parent.isFocused = true
            }
        }

        func textDidEndEditing(_ notification: Notification) {
            if parent.isFocused {
                parent.isFocused = false
            }
        }

        func activateFocus() {
            if !parent.isFocused {
                parent.isFocused = true
            }
        }
    }
}

private final class ComposerNativeTextView: NSTextView {
    var onUserInteraction: (() -> Void)?

    var placeholder = "" {
        didSet {
            if placeholder != oldValue { needsDisplay = true }
        }
    }

    var centersSingleLineVertically = false {
        didSet {
            if centersSingleLineVertically != oldValue { refreshTextInsets() }
        }
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        refreshTextInsets()
    }

    override func mouseDown(with event: NSEvent) {
        onUserInteraction?()
        super.mouseDown(with: event)
    }

    func refreshTextInsets() {
        let lineHeight = layoutManager?.defaultLineHeight(for: font ?? .systemFont(ofSize: 15)) ?? 18
        let top = centersSingleLineVertically ? max(0, (bounds.height - lineHeight) / 2) : 1
        let next = NSSize(width: 0, height: top)
        guard textContainerInset != next else { return }
        textContainerInset = next
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard string.isEmpty, !placeholder.isEmpty else { return }

        let paragraph = NSMutableParagraphStyle()
        paragraph.lineBreakMode = .byTruncatingTail
        let attributes: [NSAttributedString.Key: Any] = [
            .font: font ?? NSFont.systemFont(ofSize: 15, weight: .regular),
            .foregroundColor: NSColor.placeholderTextColor,
            .paragraphStyle: paragraph,
        ]
        let origin = textContainerOrigin
        let availableWidth = max(0, bounds.width - origin.x)
        (placeholder as NSString).draw(
            in: NSRect(x: origin.x, y: origin.y, width: availableWidth, height: 24),
            withAttributes: attributes
        )
    }
}

private struct ComposerModelMenu: View {
    @Binding var selection: String
    let options: [ChatModelOption]
    let disabled: Bool
    @State private var hovering = false

    private var selectedOption: ChatModelOption? {
        options.first(where: { $0.key == selection }) ?? options.first
    }

    private var title: String {
        selectedOption?.displayName ?? "自动"
    }

    private var symbol: String {
        let key = selectedOption?.key.lowercased() ?? ""
        if key.contains("flash") || title.contains("快速") { return "bolt.fill" }
        if key.contains("pro") || title.contains("专业") { return "sparkles" }
        return "wand.and.stars"
    }

    var body: some View {
        Menu {
            ForEach(options) { option in
                Button {
                    selection = option.key
                } label: {
                    if option.key == selection {
                        Label(option.displayName, systemImage: "checkmark")
                    } else {
                        Text(option.displayName)
                    }
                }
            }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: symbol)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Color.primary)
                Text(title)
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(1)
            }
            .padding(.horizontal, 7)
            .frame(height: 30)
            .background(
                hovering ? MyFundPalette.secondarySurface.opacity(0.72) : Color.clear,
                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
            )
            .contentShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .menuStyle(.borderlessButton)
        // Use AppKit's actual menu indicator. A symbol inside the label may
        // be discarded when the native borderless menu extracts its title.
        .menuIndicator(.visible)
        .fixedSize(horizontal: true, vertical: false)
        .disabled(disabled)
        .opacity(disabled ? 0.48 : 1)
        .onHover { hovering = $0 }
        .animation(.easeOut(duration: 0.12), value: hovering)
        .accessibilityLabel("分析模型，\(title)")
    }
}

private struct ChatCategoryButton: View {
    let title: String
    let systemImage: String
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Label(title, systemImage: systemImage)
                .font(MyFundTypography.label)
                .padding(.horizontal, 13)
                .frame(height: 31)
                .background(
                    selected ? MyFundPalette.action : hovering ? MyFundPalette.selectedSurface : MyFundPalette.secondarySurface,
                    in: Capsule()
                )
                .foregroundStyle(selected ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .overlay {
                    if hovering && !selected {
                        Capsule().stroke(MyFundPalette.separator, lineWidth: 1)
                    }
                }
        }
        .buttonStyle(.plain)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

private struct ChatTemplateCard: View {
    let title: String
    let description: String
    let automationSummary: String?
    let action: () -> Void
    @State private var hovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(title)
                        .font(MyFundTypography.templateTitle)
                        .foregroundStyle(Color.primary)
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Image(systemName: "arrow.right")
                        .font(.system(size: 11, weight: .regular))
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .opacity(hovering ? 1 : 0)
                }
                Text(description)
                    .font(MyFundTypography.templateBody)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    // Web uses a 1.65 line-height. Add breathing room above the
                    // native font's line height and keep every card's text track aligned.
                    .lineSpacing(6)
                    .lineLimit(3, reservesSpace: true)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Spacer(minLength: 2)
                if let automationSummary {
                    Label(automationSummary, systemImage: "clock.arrow.circlepath")
                        .font(MyFundTypography.metadata)
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .lineLimit(1)
                } else {
                    // Reserve the same footer space for manual templates.
                    Color.clear.frame(height: 16)
                }
            }
            .padding(.horizontal, 24)
            .padding(.vertical, 22)
            .frame(maxWidth: .infinity, minHeight: 184, alignment: .topLeading)
            .multilineTextAlignment(.leading)
            .contentShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(
                        hovering ? MyFundPalette.tertiaryText.opacity(0.5) : MyFundPalette.separator.opacity(0.55),
                        lineWidth: 1
                    )
            }
            .shadow(color: .black.opacity(hovering ? 0.055 : 0.025), radius: hovering ? 9 : 3, y: hovering ? 3 : 1)
        }
        .buttonStyle(.plain)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: hovering)
        .onHover { hovering = $0 }
        .help([title, description, automationSummary].compactMap { $0 }.joined(separator: "\n"))
        .accessibilityHint(automationSummary == nil ? "将此模板填入输入框" : "填入自动化指令并在发送前确认执行计划")
    }
}

private struct PendingAutoSubmission: Identifiable {
    let id = UUID()
    let prompt: String
    let attachments: [ChatAttachment]
    let template: ChatTemplateItem
    let draft: ChatAutoScheduleDraft
}

private struct ChatRecoveryBanner: View {
    let message: String
    let canRetry: Bool
    let onRetry: () -> Void

    var body: some View {
        HStack(spacing: 11) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(MyFundPalette.marketUp)
            VStack(alignment: .leading, spacing: 2) {
                Text("分析暂时中断")
                    .font(MyFundTypography.label)
                Text(message)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(3)
            }
            Spacer()
            if canRetry {
                Button("重新连接", action: onRetry)
                    .buttonStyle(SecondaryActionButtonStyle())
            }
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 10)
        .background(MyFundPalette.marketUp.opacity(0.07), in: RoundedRectangle(cornerRadius: 10))
        .overlay {
            RoundedRectangle(cornerRadius: 10)
                .stroke(MyFundPalette.marketUp.opacity(0.18))
        }
    }
}

private struct AutoScheduleConfirmationSheet: View {
    @Environment(\.dismiss) private var dismiss
    let submission: PendingAutoSubmission
    let onConfirm: (ChatAutoScheduleDraft) -> Void
    @State private var draft: ChatAutoScheduleDraft

    init(submission: PendingAutoSubmission, onConfirm: @escaping (ChatAutoScheduleDraft) -> Void) {
        self.submission = submission
        self.onConfirm = onConfirm
        _draft = State(initialValue: submission.draft)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            HStack(alignment: .top, spacing: 14) {
                Image(systemName: "clock.badge.checkmark")
                    .font(.system(size: 22, weight: .semibold))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 46, height: 46)
                    .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 12))
                VStack(alignment: .leading, spacing: 4) {
                    Text("确认自动化计划")
                        .font(MyFundTypography.sheetTitle)
                    Text(submission.template.title)
                        .font(MyFundTypography.secondary)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(SecondaryActionButtonStyle())
            }

            VStack(alignment: .leading, spacing: 16) {
                fieldLabel("执行频率")
                Picker("执行频率", selection: $draft.frequency) {
                    Text("每天").tag("daily")
                    Text("每周").tag("weekly")
                    Text("按间隔").tag("interval")
                    Text("Cron").tag("custom")
                }
                .labelsHidden()
                .pickerStyle(.segmented)

                HStack(alignment: .top, spacing: 12) {
                    switch draft.frequency {
                    case "weekly":
                        VStack(alignment: .leading, spacing: 7) {
                            fieldLabel("星期")
                            Picker("星期", selection: $draft.weekday) {
                                ForEach(Array(["日", "一", "二", "三", "四", "五", "六"].enumerated()), id: \.offset) { index, title in
                                    Text("周\(title)").tag(String(index))
                                }
                            }
                            .labelsHidden()
                        }
                        VStack(alignment: .leading, spacing: 7) {
                            fieldLabel("执行时间")
                            TextField("09:30", text: $draft.time)
                                .textFieldStyle(.roundedBorder)
                        }
                    case "interval":
                        VStack(alignment: .leading, spacing: 7) {
                            fieldLabel("执行间隔")
                            TextField("30m / 1h", text: $draft.interval)
                                .textFieldStyle(.roundedBorder)
                        }
                    case "custom":
                        VStack(alignment: .leading, spacing: 7) {
                            fieldLabel("Cron 表达式")
                            TextField("30 9 * * *", text: $draft.cron)
                                .textFieldStyle(.roundedBorder)
                                .font(.system(.body, design: .monospaced))
                        }
                    default:
                        VStack(alignment: .leading, spacing: 7) {
                            fieldLabel("执行时间")
                            TextField("09:30", text: $draft.time)
                                .textFieldStyle(.roundedBorder)
                        }
                    }

                    VStack(alignment: .leading, spacing: 7) {
                        fieldLabel("时区")
                        TextField("Asia/Shanghai", text: $draft.timezone)
                            .textFieldStyle(.roundedBorder)
                    }
                }
            }
            .padding(18)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 13))
            .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }

            HStack(spacing: 10) {
                Label(draft.summary, systemImage: "calendar.badge.clock")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                Button("确认并创建自动化") {
                    onConfirm(draft)
                    dismiss()
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(!draft.isValid)
            }
        }
        .padding(24)
        .frame(width: 540)
    }

    private func fieldLabel(_ title: String) -> some View {
        Text(title)
            .font(.caption.weight(.semibold))
            .foregroundStyle(MyFundPalette.secondaryText)
    }
}

private enum ComposerSuggestion: Identifiable {
    case subagent(ChatSubagentOption)
    case automation
    case factor(ChatFactorOption)

    var id: String {
        switch self {
        case let .subagent(option): "agent:\(option.name)"
        case .automation: "agent:auto"
        case let .factor(option): "factor:\(option.factorKey)"
        }
    }
}

private struct ComposerSuggestionMenu: View {
    let suggestions: [ComposerSuggestion]
    let selectedID: String?
    let onHighlight: (ComposerSuggestion) -> Void
    let onSelect: (ComposerSuggestion) -> Void

    var body: some View {
        ScrollView {
            LazyVStack(spacing: 2) {
                ForEach(suggestions) { suggestion in
                    Button {
                        onSelect(suggestion)
                    } label: {
                        HStack(spacing: 11) {
                            suggestionIcon(suggestion)
                                .frame(width: 30, height: 30)
                                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))

                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 8) {
                                    Text(suggestionTitle(suggestion))
                                        .font(.system(size: 13, weight: .semibold))
                                    Text(suggestionToken(suggestion))
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundStyle(MyFundPalette.tertiaryText)
                                }
                                Text(suggestionDescription(suggestion))
                                    .font(.caption)
                                    .foregroundStyle(MyFundPalette.secondaryText)
                                    .lineLimit(1)
                            }
                            Spacer()
                            Image(systemName: "return")
                                .font(.caption2)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                        .padding(.horizontal, 10)
                        .frame(height: 48)
                        .contentShape(Rectangle())
                        .background(
                            selectedID == suggestion.id ? MyFundPalette.selectedSurface : Color.clear,
                            in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                        )
                    }
                    .buttonStyle(.plain)
                    .onHover { hovering in
                        if hovering { onHighlight(suggestion) }
                    }
                }
            }
            .padding(6)
        }
        .frame(maxHeight: 312)
        .background(.ultraThickMaterial, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 13, style: .continuous).stroke(MyFundPalette.separator) }
        .shadow(color: .black.opacity(0.14), radius: 24, y: 10)
    }

    @ViewBuilder
    private func suggestionIcon(_ suggestion: ComposerSuggestion) -> some View {
        switch suggestion {
        case .subagent:
            Image(systemName: "person.crop.circle")
        case .automation:
            Image(systemName: "plus")
        case .factor:
            Text("#").font(.system(size: 15, weight: .bold))
        }
    }

    private func suggestionTitle(_ suggestion: ComposerSuggestion) -> String {
        switch suggestion {
        case let .subagent(option): option.displayName.isEmpty ? option.name : option.displayName
        case .automation: "创建自动化"
        case let .factor(option): option.resolvedDisplayName
        }
    }

    private func suggestionToken(_ suggestion: ComposerSuggestion) -> String {
        switch suggestion {
        case let .subagent(option): "@\(option.name)"
        case .automation: "@auto"
        case let .factor(option): "#\(option.factorKey)"
        }
    }

    private func suggestionDescription(_ suggestion: ComposerSuggestion) -> String {
        switch suggestion {
        case let .subagent(option):
            return option.description.isEmpty ? "点名该专属 Agent 执行任务" : option.description
        case .automation:
            return "把当前需求转成可持续运行的自动化任务"
        case let .factor(option):
            if !option.description.isEmpty { return option.description }
            if !option.descriptionEnglish.isEmpty { return option.descriptionEnglish }
            return "在分析中引用这个量化因子"
        }
    }
}

enum ComposerSuggestionKind: Equatable { case subagent, factor }

struct ComposerSuggestionTrigger: Equatable {
    let kind: ComposerSuggestionKind
    let fragment: String
    let markerIndex: String.Index
}

enum ComposerSuggestionEngine {
    static func trigger(in text: String) -> ComposerSuggestionTrigger? {
        guard let markerIndex = text.lastIndex(where: { $0 == "@" || $0 == "#" }) else { return nil }
        let marker = text[markerIndex]
        let suffixStart = text.index(after: markerIndex)
        let suffix = String(text[suffixStart...])
        guard !suffix.contains(where: { $0.isWhitespace || $0 == "@" || $0 == "#" }) else { return nil }

        if marker == "@" {
            if markerIndex != text.startIndex {
                let previous = text[text.index(before: markerIndex)]
                if previous.isASCII && (previous.isLetter || previous.isNumber || previous == "_" || previous == "@") {
                    return nil
                }
            }
            guard suffix.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_") }) else { return nil }
            return ComposerSuggestionTrigger(kind: .subagent, fragment: suffix.lowercased(), markerIndex: markerIndex)
        }
        return ComposerSuggestionTrigger(kind: .factor, fragment: suffix.lowercased(), markerIndex: markerIndex)
    }

    static func replacingTrigger(in text: String, with replacement: String) -> String {
        guard let trigger = trigger(in: text) else { return text }
        return String(text[..<trigger.markerIndex]) + replacement + " "
    }
}

private struct AttachmentChip: View {
    let attachment: ChatAttachment
    let onRemove: () -> Void

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: attachment.kind == "image" ? "photo" : "doc")
                .font(.system(size: 11, weight: .semibold))
            Text(attachment.name ?? "附件")
                .font(.caption)
                .lineLimit(1)
            Button(action: onRemove) {
                Image(systemName: "xmark")
                    .font(.system(size: 8, weight: .bold))
                    .frame(width: 18, height: 18)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("移除\(attachment.name ?? "附件")")
        }
        .padding(.leading, 10)
        .padding(.trailing, 5)
        .frame(height: 30)
        .background(MyFundPalette.secondarySurface, in: Capsule())
        .overlay { Capsule().stroke(MyFundPalette.separator) }
    }
}

private struct AttachmentSummaryRow: View {
    let attachments: [ChatAttachment]

    var body: some View {
        HStack(spacing: 6) {
            ForEach(attachments.prefix(3)) { attachment in
                Label(attachment.name ?? "附件", systemImage: attachment.kind == "image" ? "photo" : "doc")
                    .font(.caption2)
                    .lineLimit(1)
                    .padding(.horizontal, 8)
                    .frame(height: 23)
                    .background(MyFundPalette.surface, in: Capsule())
                    .overlay { Capsule().stroke(MyFundPalette.separator) }
            }
            if attachments.count > 3 {
                Text("+\(attachments.count - 3)")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
        }
    }
}

private struct ChatAssistantMessage: View {
    let content: String
    let snapshot: ChatHarnessSnapshot?
    let canShare: Bool
    let onCopy: () -> Void
    let onShare: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack(spacing: 9) {
                Image(systemName: "chart.bar.xaxis")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 27, height: 27)
                    .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                VStack(alignment: .leading, spacing: 1) {
                    Text("myfund")
                        .font(MyFundTypography.label)
                    if let snapshot {
                        Text(metadataText(snapshot))
                            .font(.system(size: 10.5))
                            .foregroundStyle(MyFundPalette.tertiaryText)
                            .lineLimit(1)
                    } else {
                        Text("投资分析助手")
                            .font(.system(size: 10.5))
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                }
                Spacer()
                if let snapshot {
                    HStack(spacing: 5) {
                        Circle()
                            .fill(snapshot.failed ? MyFundPalette.marketUp : snapshot.partial ? MyFundPalette.warning : MyFundPalette.success)
                            .frame(width: 6, height: 6)
                        Text(snapshot.stage)
                    }
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(snapshot.failed ? MyFundPalette.marketUp : snapshot.partial ? MyFundPalette.warning : MyFundPalette.secondaryText)
                }
            }

            MarkdownContentView(content: content)

            HStack(spacing: 14) {
                Button("复制", systemImage: "doc.on.doc", action: onCopy)
                Button("分享", systemImage: "square.and.arrow.up", action: onShare)
                    .disabled(!canShare)
                Spacer()
            }
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(MyFundPalette.secondaryText)
            .buttonStyle(.plain)
        }
    }

    private func metadataText(_ snapshot: ChatHarnessSnapshot) -> String {
        var parts: [String] = []
        if let depth = snapshot.researchDepth, !depth.isEmpty { parts.append(depthTitle(depth)) }
        if snapshot.toolInvocationCount > 0 { parts.append("\(snapshot.toolInvocationCount) 项数据步骤") }
        return parts.isEmpty ? "线上分析结果" : parts.joined(separator: " · ")
    }

    private func depthTitle(_ value: String) -> String {
        switch value.lowercased() {
        case "quick": "快速研究"
        case "focused": "聚焦研究"
        case "comprehensive": "全面研究"
        default: value
        }
    }
}

private struct UserMessageFullTextHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0

    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

private struct UserMessageCollapsedTextHeightKey: PreferenceKey {
    static let defaultValue: CGFloat = 0

    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

private struct OutsideClickMonitor: NSViewRepresentable {
    let active: Bool
    let onOutsideClick: () -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(onOutsideClick: onOutsideClick)
    }

    func makeNSView(context: Context) -> NSView {
        let view = NSView(frame: .zero)
        context.coordinator.view = view
        context.coordinator.update(active: active, onOutsideClick: onOutsideClick)
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.view = nsView
        context.coordinator.update(active: active, onOutsideClick: onOutsideClick)
    }

    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        coordinator.stop()
    }

    @MainActor
    final class Coordinator {
        weak var view: NSView?
        private var monitor: Any?
        private var active = false
        private var onOutsideClick: () -> Void

        init(onOutsideClick: @escaping () -> Void) {
            self.onOutsideClick = onOutsideClick
        }

        func update(active: Bool, onOutsideClick: @escaping () -> Void) {
            self.onOutsideClick = onOutsideClick
            guard active != self.active else { return }
            self.active = active
            active ? start() : stop()
        }

        func stop() {
            if let monitor {
                NSEvent.removeMonitor(monitor)
                self.monitor = nil
            }
            active = false
        }

        private func start() {
            guard monitor == nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] event in
                guard let self, self.active, let view = self.view, event.window === view.window else {
                    return event
                }
                let point = view.convert(event.locationInWindow, from: nil)
                guard !view.bounds.contains(point) else { return event }
                self.active = false
                self.onOutsideClick()
                return event
            }
        }
    }
}

private struct ChatUserMessage: View {
    let content: String
    let attachments: [ChatAttachment]
    let pinned: Bool
    let monitorOutsideClicks: Bool
    let expanded: Bool
    let onExpandedChange: (Bool) -> Void
    @State private var fullTextHeight: CGFloat = 0
    @State private var collapsedTextHeight: CGFloat = 0

    private var foldable: Bool {
        fullTextHeight > collapsedTextHeight + 1
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !attachments.isEmpty {
                AttachmentSummaryRow(attachments: attachments)
            }
            if !content.isEmpty {
                Text(content)
                    .font(MyFundTypography.body)
                    .lineSpacing(4)
                    .lineLimit(expanded ? nil : 4)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .padding(.trailing, foldable && !expanded ? 22 : 0)
                    .background {
                        ZStack(alignment: .topLeading) {
                            Text(content)
                                .font(MyFundTypography.body)
                                .lineSpacing(4)
                                .fixedSize(horizontal: false, vertical: true)
                                .hidden()
                                .background {
                                    GeometryReader { geometry in
                                        Color.clear.preference(
                                            key: UserMessageFullTextHeightKey.self,
                                            value: geometry.size.height
                                        )
                                    }
                                }
                            Text(content)
                                .font(MyFundTypography.body)
                                .lineSpacing(4)
                                .lineLimit(4)
                                .fixedSize(horizontal: false, vertical: true)
                                .hidden()
                                .background {
                                    GeometryReader { geometry in
                                        Color.clear.preference(
                                            key: UserMessageCollapsedTextHeightKey.self,
                                            value: geometry.size.height
                                        )
                                    }
                                }
                        }
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                    }
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 13)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            let shape = RoundedRectangle(cornerRadius: 15, style: .continuous)
            ZStack {
                shape.fill(.ultraThinMaterial)
                shape.fill(MyFundPalette.surface.opacity(0.24))
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .stroke(MyFundPalette.separator.opacity(0.95), lineWidth: 1)
        }
        .overlay(alignment: .topTrailing) {
            if foldable && !expanded {
                Image(systemName: "chevron.down")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .padding(15)
                    .allowsHitTesting(false)
            }
        }
        .overlay {
            if foldable && !expanded {
                RoundedRectangle(cornerRadius: 15, style: .continuous)
                    .fill(Color.clear)
                    .contentShape(RoundedRectangle(cornerRadius: 15, style: .continuous))
                    .onTapGesture {
                        onExpandedChange(true)
                    }
                    .accessibilityLabel("展开完整提问")
            }
        }
        .background {
            OutsideClickMonitor(active: expanded && monitorOutsideClicks) {
                onExpandedChange(false)
            }
            .allowsHitTesting(false)
        }
        .contentShape(RoundedRectangle(cornerRadius: 15, style: .continuous))
        .help(foldable && !expanded ? "展开完整提问" : "")
        .onPreferenceChange(UserMessageFullTextHeightKey.self) { fullTextHeight = $0 }
        .onPreferenceChange(UserMessageCollapsedTextHeightKey.self) { collapsedTextHeight = $0 }
        .shadow(
            color: .black.opacity(pinned ? 0.10 : 0.045),
            radius: pinned ? 14 : 6,
            y: pinned ? 5 : 2
        )
        .frame(maxWidth: ChatLayout.readableWidth, alignment: .leading)
    }
}

private struct ChatShareSheet: View {
    private enum Stage { case select, confirm, done }

    @Environment(\.dismiss) private var dismiss
    @ObservedObject var model: ChatViewModel
    let apiClient: APIClient
    let preview: Bool
    @State private var stage: Stage = .select
    @State private var selected: Set<Int> = []
    @State private var shareURL = ""

    private var allSelected: Bool {
        !model.shareTurns.isEmpty && selected.count == model.shareTurns.count
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text(stage == .select ? "选择要分享的对话" : stage == .confirm ? "确认公开分享" : "分享链接已创建")
                        .font(MyFundTypography.sectionTitle)
                    Text(stage == .done ? "链接已复制到剪贴板" : "公开内容只包含你选中的对话轮次。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .bold))
                        .frame(width: 28, height: 28)
                        .background(MyFundPalette.secondarySurface, in: Circle())
                }
                .buttonStyle(.plain)
                .help("关闭")
            }
            .padding(20)
            Divider()

            Group {
                switch stage {
                case .select:
                    selectionContent
                case .confirm:
                    confirmationContent
                case .done:
                    completedContent
                }
            }
            .padding(20)
        }
        .frame(width: 580, height: stage == .select ? 520 : 315)
        .background(MyFundPalette.surface)
        .onAppear { model.clearShareError() }
    }

    private var selectionContent: some View {
        VStack(spacing: 14) {
            ScrollView {
                LazyVStack(spacing: 8) {
                    ForEach(model.shareTurns) { turn in
                        Button {
                            if selected.contains(turn.index) {
                                selected.remove(turn.index)
                            } else {
                                selected.insert(turn.index)
                            }
                            model.clearShareError()
                        } label: {
                            HStack(spacing: 12) {
                                Image(systemName: selected.contains(turn.index) ? "checkmark.square.fill" : "square")
                                    .foregroundStyle(selected.contains(turn.index) ? MyFundPalette.systemBlue : MyFundPalette.tertiaryText)
                                    .font(.system(size: 17))
                                Text("\(turn.index)")
                                    .font(.system(size: 11, weight: .bold))
                                    .frame(width: 24, height: 24)
                                    .background(MyFundPalette.secondarySurface, in: Circle())
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(turn.summary)
                                        .font(.system(size: 13, weight: .semibold))
                                        .lineLimit(2)
                                    Text("\(turn.messages.count) 条消息")
                                        .font(.caption)
                                        .foregroundStyle(MyFundPalette.tertiaryText)
                                }
                                Spacer()
                            }
                            .padding(.horizontal, 13)
                            .frame(minHeight: 62)
                            .background(
                                selected.contains(turn.index) ? MyFundPalette.systemBlue.opacity(0.08) : MyFundPalette.secondarySurface.opacity(0.5),
                                in: RoundedRectangle(cornerRadius: 10)
                            )
                            .overlay {
                                RoundedRectangle(cornerRadius: 10)
                                    .stroke(selected.contains(turn.index) ? MyFundPalette.systemBlue.opacity(0.42) : MyFundPalette.separator)
                            }
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            if let error = model.shareError { ErrorBanner(message: error) }
            HStack {
                Text("已选择 \(selected.count) 轮")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                Spacer()
                Button(allSelected ? "清空" : "全选") {
                    selected = allSelected ? [] : Set(model.shareTurns.map(\.index))
                }
                .buttonStyle(SecondaryActionButtonStyle())
                Button("创建链接") {
                    guard !selected.isEmpty else { return }
                    stage = .confirm
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(selected.isEmpty)
            }
        }
    }

    private var confirmationContent: some View {
        VStack(alignment: .leading, spacing: 18) {
            Label("将公开 \(selected.count) 轮对话", systemImage: "globe.asia.australia.fill")
                .font(.system(size: 15, weight: .semibold))
            Text("任何获得链接的人都能查看选中的问题与回答。链接不会包含你的账户资料、其他会话或未选中的轮次；之后可在“设置 → 管理我的分享”中关闭。")
                .font(.system(size: 13.5))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineSpacing(5)
            if let error = model.shareError { ErrorBanner(message: error) }
            Spacer()
            HStack {
                Button("返回") { stage = .select }
                    .buttonStyle(SecondaryActionButtonStyle())
                Spacer()
                Button(model.isCreatingShare ? "创建中…" : "创建并复制") {
                    Task {
                        guard let url = await model.createShare(
                            turnIndexes: selected,
                            apiClient: apiClient,
                            preview: preview
                        ) else { return }
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(url, forType: .string)
                        shareURL = url
                        stage = .done
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(model.isCreatingShare)
            }
        }
    }

    private var completedContent: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("公开链接", systemImage: "checkmark.circle.fill")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(MyFundPalette.success)
            TextField("分享链接", text: $shareURL)
                .textFieldStyle(.roundedBorder)
                .disabled(true)
            Spacer()
            HStack {
                Button("在浏览器中打开") {
                    if let url = URL(string: shareURL) { NSWorkspace.shared.open(url) }
                }
                .buttonStyle(SecondaryActionButtonStyle())
                Spacer()
                Button("再次复制") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(shareURL, forType: .string)
                }
                .buttonStyle(SecondaryActionButtonStyle())
                Button("完成") { dismiss() }
                    .buttonStyle(PrimaryActionButtonStyle())
            }
        }
    }
}

private struct ExecutionPlanCard: View {
    let items: [String]
    let states: [String]
    @State private var isExpanded: Bool

    init(items: [String], states: [String], initiallyExpanded: Bool = true) {
        self.items = items
        self.states = states
        _isExpanded = State(initialValue: initiallyExpanded)
    }

    private var doneCount: Int { states.filter { $0 == "done" }.count }

    var body: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 0) {
                Button {
                    withAnimation(.easeInOut(duration: 0.18)) {
                        isExpanded.toggle()
                    }
                } label: {
                    HStack {
                        Image(systemName: isExpanded ? "chevron.down" : "chevron.right")
                            .font(.system(size: 12, weight: .semibold))
                            .frame(width: 14)
                        Text("执行计划")
                            .font(MyFundTypography.bodyEmphasis)
                        Spacer()
                        Text("\(doneCount)/\(items.count) 已完成")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("执行计划")
                .accessibilityValue(isExpanded ? "已展开，完成 \(doneCount) 项，共 \(items.count) 项" : "已折叠，完成 \(doneCount) 项，共 \(items.count) 项")
                .accessibilityHint(isExpanded ? "点击折叠" : "点击展开")

                if isExpanded {
                    Divider()
                        .padding(.horizontal, -18)
                        .padding(.top, 13)

                    VStack(alignment: .leading, spacing: 11) {
                        ForEach(items.indices, id: \.self) { index in
                            HStack(spacing: 10) {
                                PlanStateIcon(state: states.indices.contains(index) ? states[index] : "pending", index: index)
                                Text(items[index])
                                    .font(MyFundTypography.secondary)
                                    .foregroundStyle(states.indices.contains(index) && states[index] == "done" ? MyFundPalette.secondaryText : Color.primary)
                            }
                        }
                    }
                    .padding(.top, 13)
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }
            }
        }
    }
}

private struct PlanStateIcon: View {
    let state: String
    let index: Int

    var body: some View {
        Group {
            switch state {
            case "done":
                Image(systemName: "checkmark").foregroundStyle(MyFundPalette.success)
            case "running":
                ProgressView().controlSize(.mini)
            default:
                Text("\(index + 1)")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
        .frame(width: 14, height: 14)
    }
}

private struct ChatStreamingAnswer: View {
    let content: String

    var body: some View {
        Text(content)
            .font(MyFundTypography.bodyLarge)
            .foregroundStyle(Color.primary)
            .lineSpacing(9)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct ChatActivityView: View {
    let detail: String

    var body: some View {
        HStack(spacing: 8) {
            ProgressView().controlSize(.small)
            Text("分析中")
                .font(MyFundTypography.bodyEmphasis)
                .fixedSize(horizontal: true, vertical: false)
            Text("·")
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(MyFundPalette.tertiaryText)
            Text(detail.isEmpty ? "正在查询数据并组织分析…" : detail)
                .font(MyFundTypography.secondary)
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineLimit(1)
                .truncationMode(.tail)
                .contentTransition(.opacity)
                .animation(.easeOut(duration: 0.12), value: detail)
        }
        .padding(.horizontal, 4)
        .frame(height: 24)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

private struct ClarificationCard: View {
    let clarification: ChatClarification
    let onAnswer: (String) -> Void
    @State private var customAnswer = ""

    var body: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 13) {
                Label("需要你确认", systemImage: "questionmark.bubble")
                    .font(.system(size: 14, weight: .semibold))
                Text(clarification.question).font(.system(size: 14))
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 110), spacing: 8)], alignment: .leading, spacing: 8) {
                    ForEach(clarification.choices, id: \.self) { choice in
                        Button(choice) { onAnswer(choice) }
                            .buttonStyle(SecondaryActionButtonStyle())
                    }
                }
                if clarification.allowsCustomAnswer {
                    HStack(spacing: 8) {
                        TextField("输入其他答案", text: $customAnswer)
                            .textFieldStyle(.roundedBorder)
                            .onSubmit(submitCustomAnswer)
                        Button("提交", action: submitCustomAnswer)
                            .buttonStyle(PrimaryActionButtonStyle())
                            .disabled(customAnswer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
            }
        }
    }

    private func submitCustomAnswer() {
        let value = customAnswer.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return }
        onAnswer(value)
    }
}
