import Foundation

struct ChatDisplayMessage: Identifiable, Equatable {
    enum Role: Equatable { case user, assistant }

    let id: UUID
    let serverID: String?
    let role: Role
    let content: String
    let attachments: [ChatAttachment]
    let execution: ChatTurnExecution?

    init(
        id: UUID = UUID(),
        serverID: String? = nil,
        role: Role,
        content: String,
        attachments: [ChatAttachment] = [],
        execution: ChatTurnExecution? = nil
    ) {
        self.id = id
        self.serverID = serverID
        self.role = role
        self.content = content
        self.attachments = attachments
        self.execution = execution
    }
}

/// An immutable presentation snapshot for one completed conversation turn.
///
/// Live execution remains on `ChatViewModel`, but once an assistant answer is
/// persisted its plan and Harness events must travel with that answer. Keeping
/// this state per message prevents a later turn from replacing the details of
/// every earlier turn in the conversation.
struct ChatTurnExecution: Equatable {
    let planItems: [String]
    let planStates: [String]
    let snapshot: ChatHarnessSnapshot
    let events: [ChatHarnessEventRow]
    let research: [ChatResearchProgress]

    var hasVisibleDetails: Bool {
        !planItems.isEmpty
            || !events.isEmpty
            || !research.isEmpty
            || snapshot.toolInvocationCount > 0
            || snapshot.totalSpecialists > 0
    }

    static func completed(
        from sourceEvents: [ChatEvent],
        status: String = "done",
        hasAnswer: Bool = true,
        fallbackTraceID: String? = nil,
        topLevelToolCallCount: Int = 0,
        fallbackAnswerGeneration: Int = 0,
        fallbackTokenCount: Int = 0,
        executionMode: String? = nil,
        researchDepth: String? = nil,
        model: String? = nil,
        partial: Bool = false,
        failed: Bool = false,
        finishReason: String? = nil
    ) -> ChatTurnExecution? {
        guard !sourceEvents.isEmpty else { return nil }
        let planItems = sourceEvents.last(where: { $0.kind == "todo" })?.items ?? []
        let planStates = ChatPlanProgress.states(
            for: planItems,
            events: sourceEvents,
            terminalStatus: status
        )
        let rows = ChatHarnessEventRow.rows(from: sourceEvents)
        let research = ChatResearchProgress.merged(from: sourceEvents)
        let snapshot = ChatHarnessSnapshot.build(
            events: sourceEvents,
            isRunning: false,
            hasAnswer: hasAnswer,
            fallbackTraceID: fallbackTraceID,
            topLevelToolCallCount: topLevelToolCallCount,
            fallbackAnswerGeneration: fallbackAnswerGeneration,
            fallbackTokenCount: fallbackTokenCount,
            executionMode: executionMode,
            researchDepth: researchDepth,
            model: model,
            partial: partial,
            failed: failed,
            finishReason: finishReason
        )
        return ChatTurnExecution(
            planItems: planItems,
            planStates: planStates,
            snapshot: snapshot,
            events: rows,
            research: research
        )
    }
}

struct ChatShareTurn: Identifiable, Equatable {
    let index: Int
    let summary: String
    let messages: [ChatDisplayMessage]

    var id: Int { index }
}

struct ChatResearchProgress: Identifiable, Equatable {
    enum State: String, Equatable {
        case queued, running, completed, partial, failed
    }

    let id: String
    var title: String
    var objective: String
    var summary: String
    var state: State
    var durationMilliseconds: Int
    var toolCalls: [String]
    var confidence: String?
    var tokenCount: Int
    var dataStatus: String
    var evidenceNote: String

    static func merged(from events: [ChatEvent]) -> [ChatResearchProgress] {
        var cards: [ChatResearchProgress] = []
        var indexes: [String: Int] = [:]

        for event in events {
            guard let candidate = candidate(from: event) else { continue }
            if let index = indexes[candidate.id] {
                let previous = cards[index]
                if previous.state == .completed || previous.state == .partial || previous.state == .failed,
                   candidate.state == .queued || candidate.state == .running {
                    continue
                }
                cards[index] = ChatResearchProgress(
                    id: previous.id,
                    title: candidate.title.isEmpty ? previous.title : candidate.title,
                    objective: candidate.objective.isEmpty ? previous.objective : candidate.objective,
                    summary: candidate.summary.isEmpty ? previous.summary : candidate.summary,
                    state: candidate.state,
                    durationMilliseconds: max(previous.durationMilliseconds, candidate.durationMilliseconds),
                    toolCalls: candidate.toolCalls.isEmpty ? previous.toolCalls : candidate.toolCalls,
                    confidence: candidate.confidence ?? previous.confidence,
                    tokenCount: max(previous.tokenCount, candidate.tokenCount),
                    dataStatus: candidate.dataStatus.isEmpty ? previous.dataStatus : candidate.dataStatus,
                    evidenceNote: candidate.evidenceNote.isEmpty ? previous.evidenceNote : candidate.evidenceNote
                )
            } else {
                indexes[candidate.id] = cards.count
                cards.append(candidate)
            }
        }
        return cards
    }

    private static func candidate(from event: ChatEvent) -> ChatResearchProgress? {
        let kind = event.kind ?? ""
        if ["subagent_queued", "subagent_started", "subagent_terminal"].contains(kind) {
            let key = event.dispatchID ?? event.traceID ?? event.runID ?? event.subagent
            guard let key, !key.isEmpty else { return nil }
            let state: State
            switch kind {
            case "subagent_queued": state = .queued
            case "subagent_started": state = .running
            default:
                state = normalizedTerminalState(event.status)
            }
            return ChatResearchProgress(
                id: "specialist:\(key)",
                title: ChatTracePresentation.publicLabel(event.displayName ?? event.subagent, fallback: "专职研究员"),
                objective: ChatTracePresentation.sanitize(event.description),
                summary: ChatTracePresentation.sanitize(event.summary ?? event.text),
                state: state,
                durationMilliseconds: max(0, event.durationMilliseconds ?? 0),
                toolCalls: event.toolCalls ?? [],
                confidence: nil,
                tokenCount: tokenTotal(event.tokenUsage),
                dataStatus: dataStatusText(event.dataStatus),
                evidenceNote: ChatTracePresentation.sanitize(event.evidenceNote)
            )
        }

        if kind == "child_started" || kind == "child_complete" {
            let key = event.cardKey ?? event.childLabel
            guard let key, !key.isEmpty else { return nil }
            let findings = (event.keyFindings ?? []).map(ChatTracePresentation.sanitize).filter { !$0.isEmpty }
            let summary = !findings.isEmpty
                ? findings.map { "• \($0)" }.joined(separator: "\n")
                : ChatTracePresentation.sanitize(event.evidenceNote ?? event.text)
            return ChatResearchProgress(
                id: "child:\(key)",
                title: ChatTracePresentation.publicLabel(event.childLabel, fallback: "分项研究"),
                objective: ChatTracePresentation.sanitize(event.objectiveSummary),
                summary: summary,
                state: kind == "child_started" ? .running : normalizedTerminalState(event.status),
                durationMilliseconds: max(0, event.durationMilliseconds ?? 0),
                toolCalls: event.toolCalls ?? [],
                confidence: event.confidence,
                tokenCount: tokenTotal(event.tokenUsage),
                dataStatus: dataStatusText(event.dataStatus),
                evidenceNote: ChatTracePresentation.sanitize(event.evidenceNote)
            )
        }
        return nil
    }

    private static func normalizedTerminalState(_ value: String?) -> State {
        switch value?.lowercased() {
        case "success", "completed", "done", "ok": .completed
        case "partial", "timeout": .partial
        default: .failed
        }
    }

    private static func tokenTotal(_ usage: [String: JSONValue]?) -> Int {
        guard let usage else { return 0 }
        if let total = usage["total_tokens"]?.numberValue { return max(0, Int(total)) }
        let input = usage["input_tokens"]?.numberValue ?? usage["prompt_tokens"]?.numberValue ?? 0
        let output = usage["output_tokens"]?.numberValue ?? usage["completion_tokens"]?.numberValue ?? 0
        return max(0, Int(input + output))
    }

    private static func dataStatusText(_ status: [String: JSONValue]?) -> String {
        guard let status else { return "" }
        if let message = status["message"]?.stringValue, !message.isEmpty {
            return ChatTracePresentation.sanitize(message)
        }
        return ChatTracePresentation.sanitize(status["state"]?.stringValue)
    }
}

enum ChatShareLogic {
    static func turns(from messages: [ChatDisplayMessage]) -> [ChatShareTurn] {
        var grouped: [[ChatDisplayMessage]] = []
        for message in messages {
            if message.role == .user || grouped.isEmpty {
                grouped.append([message])
            } else {
                grouped[grouped.count - 1].append(message)
            }
        }
        return grouped.enumerated().map { offset, values in
            let value = values.first(where: { $0.role == .user })?.content
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            return ChatShareTurn(
                index: offset + 1,
                summary: value.isEmpty ? "未命名对话" : String(value.prefix(72)),
                messages: values
            )
        }
    }
}

@MainActor
final class ChatViewModel: ObservableObject {
    @Published private(set) var messages: [ChatDisplayMessage] = []
    @Published private(set) var isRunning = false
    @Published private(set) var isStopping = false
    @Published private(set) var isLoadingHistory = false
    @Published private(set) var sessionID: String?
    @Published private(set) var jobID: String?
    @Published private(set) var traceID: String?
    @Published private(set) var activeModel: String?
    @Published private(set) var executionMode: String?
    @Published private(set) var researchDepth: String?
    @Published private(set) var isPartialResult = false
    @Published private(set) var finishReason: String?
    @Published private(set) var planItems: [String] = []
    @Published private(set) var planStates: [String] = []
    @Published private(set) var activityDetail = ""
    @Published private(set) var streamingAnswer = ""
    @Published private(set) var researchProgress: [ChatResearchProgress] = []
    @Published private(set) var harnessEvents: [ChatHarnessEventRow] = []
    @Published private(set) var harnessSnapshot = ChatHarnessSnapshot.build(
        events: [],
        isRunning: false,
        hasAnswer: false
    )
    @Published private(set) var artifact: ChatArtifact?
    @Published private(set) var clarification: ChatClarification?
    @Published private(set) var proposedAutomation: AutomationTask?
    @Published private(set) var isResolvingProposal = false
    @Published var proposalError: String?
    @Published private(set) var modelOptions: [ChatModelOption] = ChatViewModel.fallbackModels
    @Published private(set) var templates: [ChatTemplateItem] = ChatViewModel.fallbackTemplates
    @Published private(set) var subagents: [ChatSubagentOption] = []
    @Published private(set) var factors: [ChatFactorOption] = ChatViewModel.fallbackFactors
    @Published private(set) var isLoadingComposerCatalog = false
    @Published private(set) var isCreatingShare = false
    @Published private(set) var shareError: String?
    @Published var errorMessage: String?
    @Published private(set) var canRetryCurrentOperation = false

    private var events: [ChatEvent] = []
    private var stopRequested = false
    private var topLevelToolCallCount = 0
    private var topLevelAnswerGeneration = 0
    private var topLevelTokenCount = 0
    private var operationGeneration = 0
    private var pendingSubmitGeneration: Int?
    private var pendingStops: [Int: Int] = [:]
    private var retryStopSessionID: String?
    private var stopMessageID: UUID?
    private var terminalJobFailed = false
    private var lastDerivedStatus = ""
    private var renderWarmupTask: Task<Void, Never>?

    var hasConversation: Bool { !messages.isEmpty || isRunning || isLoadingHistory || errorMessage != nil }
    var conversationTitle: String {
        guard hasConversation else { return "新任务" }
        guard let firstUserMessage = messages.first(where: { $0.role == .user }) else {
            return isLoadingHistory ? "加载会话…" : "分析任务"
        }

        let normalized = firstUserMessage.content
            .split(whereSeparator: \Character.isWhitespace)
            .joined(separator: " ")
        if !normalized.isEmpty { return String(normalized.prefix(28)) }
        if let attachmentName = firstUserMessage.attachments.first?.name, !attachmentName.isEmpty {
            return "分析 \(String(attachmentName.prefix(24)))"
        }
        return "分析任务"
    }
    var shareTurns: [ChatShareTurn] { ChatShareLogic.turns(from: messages) }

    func loadComposerCatalog(apiClient: APIClient, preview: Bool) async {
        guard !isLoadingComposerCatalog else { return }
        if preview {
            modelOptions = Self.fallbackModels
            templates = Self.fallbackTemplates
            subagents = Self.previewSubagents
            factors = Self.fallbackFactors
            return
        }
        isLoadingComposerCatalog = true
        defer { isLoadingComposerCatalog = false }

        do {
            let response: ChatModelCatalogResponse = try await apiClient.request(APIEndpoint.models)
            let enabled = response.items
                .filter { $0.enabled && !$0.key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
                .sorted { lhs, rhs in
                    lhs.sortOrder == rhs.sortOrder
                        ? lhs.displayName.localizedStandardCompare(rhs.displayName) == .orderedAscending
                        : lhs.sortOrder < rhs.sortOrder
                }
            if !enabled.isEmpty { modelOptions = enabled }
        } catch {
            modelOptions = Self.fallbackModels
        }

        do {
            let response: ChatTemplateCatalogResponse = try await apiClient.request(APIEndpoint.templates)
            let enabled = response.items.filter(\.enabled).sorted {
                $0.sortOrder == $1.sortOrder ? $0.title < $1.title : $0.sortOrder < $1.sortOrder
            }
            if !enabled.isEmpty { templates = enabled }
        } catch {
            templates = Self.fallbackTemplates
        }

        do {
            let response: ChatSubagentCatalogResponse = try await apiClient.request(APIEndpoint.chatSubagents)
            subagents = response.items.filter { !$0.name.isEmpty && $0.name.lowercased() != "auto" }
        } catch {
            subagents = []
        }

        do {
            let response: ChatFactorCatalogResponse = try await apiClient.request(APIEndpoint.factorCatalog)
            let enabled = response.items.filter { $0.enabled && !$0.factorKey.isEmpty }
            factors = enabled.isEmpty ? Self.fallbackFactors : enabled
        } catch {
            factors = Self.fallbackFactors
        }
    }

    func loadSession(_ id: String, apiClient: APIClient, preview: Bool) async {
        guard !isRunning, !isStopping else { return }
        reset()
        let generation = operationGeneration
        sessionID = id

        if preview {
#if DEBUG
            if ProcessInfo.processInfo.arguments.contains("--preview-multiturn-chat") {
                seedCompletedPreviewHarness()
                let execution = currentTurnExecution(status: "done")
                messages = [
                    ChatDisplayMessage(
                        serverID: "preview-user-long",
                        role: .user,
                        content: """
                        请完整分析这项投资任务，并明确说明当前市场环境。
                        核对近期价格、成交量、估值与盈利变化。
                        比较行业水平和主要竞争对手。
                        分析资金面、技术趋势和关键价位。
                        列出最重要的风险、失效条件与数据缺口。
                        最后给出可以继续跟踪的验证清单。
                        """
                    ),
                    ChatDisplayMessage(
                        serverID: "preview-assistant-long",
                        role: .assistant,
                        content: Self.previewAnswer,
                        execution: execution
                    ),
                    ChatDisplayMessage(serverID: "preview-user-followup", role: .user, content: "如果市场继续走弱，应该重点观察什么？"),
                    ChatDisplayMessage(
                        serverID: "preview-assistant-followup",
                        role: .assistant,
                        content: Self.previewAnswer,
                        execution: execution
                    ),
                ]
                return
            }
#endif
            seedCompletedPreviewHarness()
            let execution = currentTurnExecution(status: "done")
            messages = [
                ChatDisplayMessage(serverID: "preview-user-1", role: .user, content: "分析这项任务，并给出可核验的投资结论。"),
                ChatDisplayMessage(
                    serverID: "preview-assistant-1",
                    role: .assistant,
                    content: Self.previewAnswer,
                    execution: execution
                ),
            ]
            return
        }

        isLoadingHistory = true
        defer {
            if generation == operationGeneration { isLoadingHistory = false }
        }
        do {
            let history: ChatSessionHistory = try await apiClient.request(APIEndpoint.chatSession(id))
            guard generation == operationGeneration else { return }
            sessionID = history.sessionID
            jobID = history.jobID
            let loadedMessages = Self.displayMessages(from: history.messages)
            let assistantDocuments = loadedMessages.compactMap { message in
                message.role == .assistant ? message.content : nil
            }
            let warmupTask = Task.detached(priority: .userInitiated) {
                MarkdownRenderPreheater.warm(assistantDocuments)
            }
            renderWarmupTask = warmupTask
            await warmupTask.value
            guard generation == operationGeneration else { return }
            renderWarmupTask = nil
            messages = loadedMessages
            events = history.messages.reversed().first(where: { !$0.events.isEmpty })?.events ?? []
            artifact = history.messages.compactMap(\.artifact).last ?? ChatEventStream.latestArtifact(in: events)
            if history.messages.last?.role == "assistant" {
                clarification = ChatEventStream.latestClarification(in: events)
            }
            rebuildDerivedState(status: history.status)

            if let proposalID = events.compactMap(\.proposalID).last {
                await loadProposal(proposalID, apiClient: apiClient, preview: false, generation: generation)
                guard generation == operationGeneration else { return }
            }

            let hasAssistant = messages.last?.role == .assistant
            let shouldResumeJob = history.status == "running"
                || (["done", "failed"].contains(history.status) && !hasAssistant)
            if shouldResumeJob, let jobID = history.jobID {
                isRunning = true
                try await poll(jobID, apiClient: apiClient, generation: generation)
            }
        } catch {
            guard generation == operationGeneration else { return }
            errorMessage = error.localizedDescription
            canRetryCurrentOperation = sessionID != nil
        }
    }

    func send(
        _ rawPrompt: String,
        attachments: [ChatAttachment] = [],
        askUserAnswer: String? = nil,
        autoMeta: [String: JSONValue]? = nil,
        model: String,
        apiClient: APIClient,
        preview: Bool
    ) async {
        let prompt = rawPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (!prompt.isEmpty || !attachments.isEmpty), !isRunning, !isStopping else { return }
        guard retryStopSessionID == nil else {
            errorMessage = "上一轮的服务端停止尚未确认，请先重试停止或在历史会话中核实。"
            return
        }
        guard !preview else {
            errorMessage = "样例数据预览未连接在线分析服务，已拒绝生成本地假回复。请使用正式版并登录后重试。"
            canRetryCurrentOperation = false
            return
        }
        operationGeneration += 1
        let generation = operationGeneration
        pendingSubmitGeneration = generation
        jobID = nil

        messages.append(ChatDisplayMessage(role: .user, content: prompt, attachments: attachments))
        isRunning = true
        stopRequested = false
        errorMessage = nil
        canRetryCurrentOperation = false
        terminalJobFailed = false
        planItems = []
        planStates = []
        activityDetail = "正在理解你的研究目标…"
        streamingAnswer = ""
        artifact = nil
        clarification = nil
        proposedAutomation = nil
        proposalError = nil
        events = []
        traceID = nil
        activeModel = model
        executionMode = nil
        researchDepth = nil
        isPartialResult = false
        finishReason = nil
        topLevelToolCallCount = 0
        topLevelAnswerGeneration = 0
        topLevelTokenCount = 0
        isLoadingHistory = false
        rebuildDerivedState(status: "running")

        do {
            let request = ChatSubmitRequest(
                message: prompt,
                model: model,
                sessionID: sessionID,
                attachments: attachments.isEmpty ? nil : attachments,
                askUserAnswer: askUserAnswer,
                autoMeta: autoMeta
            )
            let created: ChatSubmitResponse = try await apiClient.request(
                APIEndpoint.chat,
                method: .post,
                body: request,
                timeout: 35
            )
            if pendingSubmitGeneration == generation { pendingSubmitGeneration = nil }
            if let stopGeneration = pendingStops.removeValue(forKey: generation) {
                if stopGeneration == operationGeneration { sessionID = created.sessionID }
                await requestRemoteStop(session: created.sessionID, apiClient: apiClient, generation: stopGeneration)
                return
            }
            guard generation == operationGeneration else { return }
            jobID = created.jobID
            sessionID = created.sessionID
            traceID = created.traceID
            activeModel = created.model
            try await poll(created.jobID, apiClient: apiClient, generation: generation)
        } catch is CancellationError {
            if finishUnresolvedSubmissionStop(generation: generation) { return }
            guard generation == operationGeneration else { return }
            finishStopped()
        } catch let error as APIError where error == .cancelled {
            if finishUnresolvedSubmissionStop(generation: generation) { return }
            guard generation == operationGeneration else { return }
            finishStopped()
        } catch {
            if finishUnresolvedSubmissionStop(generation: generation) { return }
            guard generation == operationGeneration else { return }
            if pendingSubmitGeneration == generation { pendingSubmitGeneration = nil }
            guard !stopRequested else {
                finishStopped()
                return
            }
            errorMessage = error.localizedDescription
            canRetryCurrentOperation = !terminalJobFailed && jobID != nil
            activityDetail = ""
            isRunning = false
            rebuildDerivedState(status: "failed", eventsChanged: false)
        }
    }

    func retryCurrentOperation(apiClient: APIClient, preview: Bool) async {
        guard canRetryCurrentOperation, !isRunning else { return }
        if let session = retryStopSessionID {
            canRetryCurrentOperation = false
            isStopping = true
            await requestRemoteStop(session: session, apiClient: apiClient, generation: operationGeneration)
            return
        }
        canRetryCurrentOperation = false
        errorMessage = nil

        if let jobID, !terminalJobFailed {
            operationGeneration += 1
            let generation = operationGeneration
            stopRequested = false
            isRunning = true
            activityDetail = "正在重新连接在线分析服务并恢复任务…"
            rebuildDerivedState(status: "running", eventsChanged: false)
            do {
                try await poll(jobID, apiClient: apiClient, generation: generation)
            } catch is CancellationError {
                guard generation == operationGeneration else { return }
                finishStopped()
            } catch {
                guard generation == operationGeneration else { return }
                errorMessage = error.localizedDescription
                canRetryCurrentOperation = !terminalJobFailed
                activityDetail = ""
                isRunning = false
                rebuildDerivedState(status: "failed", eventsChanged: false)
            }
            return
        }

        if let sessionID {
            await loadSession(sessionID, apiClient: apiClient, preview: preview)
        }
    }

    func stop(apiClient: APIClient, preview: Bool) async {
        guard isRunning, !isStopping else { return }
        let stoppedGeneration = operationGeneration
        let stoppedSessionID = sessionID
        operationGeneration += 1
        let stopGeneration = operationGeneration
        stopRequested = true
        isStopping = !preview
        finishStopped(message: preview ? "预览接收已停止。" : "已停止本地接收，正在请求服务端停止。")

        if !preview, pendingSubmitGeneration == stoppedGeneration {
            // Do not stop the previous session's job before this POST has created the new job.
            pendingStops[stoppedGeneration] = stopGeneration
            return
        }

        if !preview, let stoppedSessionID {
            await requestRemoteStop(session: stoppedSessionID, apiClient: apiClient, generation: stopGeneration)
        } else { isStopping = false }
    }

    private func requestRemoteStop(session: String, apiClient: APIClient, generation: Int) async {
        do {
            let response: ChatStopResponse = try await apiClient.request(APIEndpoint.chatStop(session), method: .post, timeout: 20)
            guard generation == operationGeneration else { return }
            guard response.ok else { throw APIError.transport("服务端未接受停止请求") }
            isStopping = false
            retryStopSessionID = nil
            canRetryCurrentOperation = false
            errorMessage = nil
            replaceStopMessage(response.status == "stopped" ? "任务已停止（服务端已确认）。" : "服务端已接收停止请求，请在历史会话中核实最终状态。")
        } catch {
            guard generation == operationGeneration else { return }
            isStopping = false
            retryStopSessionID = session
            canRetryCurrentOperation = true
            errorMessage = "服务端停止未确认，任务可能仍在运行：\(error.localizedDescription)。请重试停止。"
            replaceStopMessage("已停止本地接收；服务端停止未确认。")
        }
    }

    private func finishUnresolvedSubmissionStop(generation: Int) -> Bool {
        if pendingSubmitGeneration == generation { pendingSubmitGeneration = nil }
        guard let stopGeneration = pendingStops.removeValue(forKey: generation) else { return false }
        guard stopGeneration == operationGeneration else { return true }
        isStopping = false
        errorMessage = "提交响应未返回，无法确认服务端任务是否已停止。请打开历史会话核实。"
        replaceStopMessage("本地接收已停止；无法确认服务端状态。")
        return true
    }

    private func replaceStopMessage(_ content: String) {
        guard let stopMessageID, let index = messages.firstIndex(where: { $0.id == stopMessageID }) else { return }
        let previous = messages[index]
        messages[index] = ChatDisplayMessage(id: previous.id, serverID: previous.serverID, role: .assistant, content: content, execution: previous.execution)
    }

    func createShare(
        turnIndexes: Set<Int>,
        apiClient: APIClient,
        preview: Bool
    ) async -> String? {
        guard let sessionID, !turnIndexes.isEmpty, !isCreatingShare else {
            shareError = sessionID == nil ? "当前会话尚未保存，暂时无法分享。" : "请至少选择一轮对话。"
            return nil
        }
        isCreatingShare = true
        shareError = nil
        defer { isCreatingShare = false }

        if preview {
            return "https://myfund.work/share/preview-\(sessionID.prefix(12))"
        }

        do {
            let history: ChatSessionHistory = try await apiClient.request(APIEndpoint.chatSession(sessionID))
            let freshMessages = history.messages.compactMap { item -> ChatDisplayMessage? in
                let role: ChatDisplayMessage.Role
                switch item.role {
                case "user": role = .user
                case "assistant": role = .assistant
                default: return nil
                }
                return ChatDisplayMessage(serverID: item.messageID, role: role, content: item.content)
            }
            let selected = ChatShareLogic.turns(from: freshMessages)
                .filter { turnIndexes.contains($0.index) }
            let messageIDs = selected.flatMap(\.messages).compactMap(\.serverID)
            let expectedCount = selected.reduce(0) { $0 + $1.messages.count }
            guard !messageIDs.isEmpty, messageIDs.count == expectedCount else {
                shareError = "会话消息尚未同步，请稍后再试。"
                return nil
            }
            let response: ShareCreateResponse = try await apiClient.request(
                APIEndpoint.shares,
                method: .post,
                body: ShareCreateRequest(sessionID: sessionID, messageIDs: messageIDs)
            )
            guard response.urlPath.hasPrefix("/") else {
                shareError = "服务返回了无效的分享地址。"
                return nil
            }
            return "https://myfund.work\(response.urlPath)"
        } catch {
            shareError = error.localizedDescription
            return nil
        }
    }

    func clearShareError() {
        shareError = nil
    }

    func resolveAutomationProposal(
        approve: Bool,
        apiClient: APIClient,
        preview: Bool
    ) async {
        guard let task = proposedAutomation, task.status == "pending_approval", !isResolvingProposal else { return }
        isResolvingProposal = true
        proposalError = nil
        defer { isResolvingProposal = false }

        if preview {
            proposedAutomation = replacingProposalStatus(task, status: approve ? "building" : "rejected")
            return
        }

        do {
            let updated: AutomationTask
            if approve {
                updated = try await apiClient.request(
                    APIEndpoint.automationApprove(task.id),
                    method: .post,
                    body: [String: String]()
                )
            } else {
                updated = try await apiClient.request(
                    APIEndpoint.automationReject(task.id),
                    method: .post,
                    body: AutomationRejectRequest(reason: nil)
                )
            }
            proposedAutomation = updated
        } catch {
            proposalError = error.localizedDescription
        }
    }

    func reset() {
        guard !isRunning, !isStopping else { return }
        retryStopSessionID = nil
        stopMessageID = nil
        renderWarmupTask?.cancel()
        renderWarmupTask = nil
        operationGeneration += 1
        messages = []
        sessionID = nil
        jobID = nil
        traceID = nil
        activeModel = nil
        executionMode = nil
        researchDepth = nil
        isPartialResult = false
        finishReason = nil
        planItems = []
        planStates = []
        activityDetail = ""
        streamingAnswer = ""
        artifact = nil
        clarification = nil
        proposedAutomation = nil
        proposalError = nil
        errorMessage = nil
        canRetryCurrentOperation = false
        terminalJobFailed = false
        shareError = nil
        events = []
        topLevelToolCallCount = 0
        topLevelAnswerGeneration = 0
        topLevelTokenCount = 0
        isLoadingHistory = false
        rebuildDerivedState(status: "done")
    }

    private func poll(_ jobID: String, apiClient: APIClient, generation: Int) async throws {
        var consecutiveFailures = 0
        var unexpectedStatusPolls = 0
        while true {
            guard generation == operationGeneration else { return }

            let status: ChatJobStatus
            do {
                status = try await apiClient.request(APIEndpoint.chatJob(jobID), timeout: 30)
                guard generation == operationGeneration else { return }
                consecutiveFailures = 0
            } catch {
                guard generation == operationGeneration else { return }
                consecutiveFailures += 1
                guard let delay = ChatPollRetryPolicy.delayNanoseconds(
                    after: consecutiveFailures,
                    error: error
                ) else {
                    throw error
                }
                if ChatPollRetryPolicy.isConnectivityFailure(error) {
                    activityDetail = "网络连接中断，分析任务仍在运行；正在等待恢复（第 \(consecutiveFailures) 次）…"
                } else {
                    activityDetail = "服务暂时不可用，正在恢复任务状态（\(consecutiveFailures)/\(ChatPollRetryPolicy.maximumServiceFailures)）…"
                }
                try await Task.sleep(nanoseconds: delay)
                continue
            }
            apply(status)
            if let proposalID = status.proposalID, proposedAutomation?.id != proposalID {
                await loadProposal(proposalID, apiClient: apiClient, preview: false, generation: generation)
                guard generation == operationGeneration else { return }
            }

            switch status.status {
            case "done", "ok":
                let answer = (status.answer ?? ChatEventStream.legacyAnswer(from: status.logTail) ?? streamingAnswer)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                let completedAnswer = status.partial && !answer.isEmpty
                    ? "\(answer)\n\n> 本次分析仅返回了部分结果，请结合分析进度中提示的数据缺口谨慎使用。"
                    : answer
                let terminalText = completedAnswer.isEmpty ? ChatEventStream.deniedMessage(in: events) : completedAnswer
                if let terminalText, !terminalText.isEmpty {
                    guard await warmTerminalMarkdown(terminalText, generation: generation) else { return }
                    messages.append(ChatDisplayMessage(
                        role: .assistant,
                        content: terminalText,
                        execution: currentTurnExecution(status: status.status)
                    ))
                } else if clarification == nil, proposedAutomation == nil, artifact == nil {
                    messages.append(ChatDisplayMessage(
                        role: .assistant,
                        content: "分析已完成，但服务没有返回可展示的正文。",
                        execution: currentTurnExecution(status: status.status)
                    ))
                }
                planStates = planStates.map { _ in "done" }
                streamingAnswer = ""
                activityDetail = ""
                isRunning = false
                return

            case "failed":
                terminalJobFailed = true
                let partialAnswer = (status.answer ?? ChatEventStream.legacyAnswer(from: status.logTail) ?? streamingAnswer)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !partialAnswer.isEmpty {
                    let terminalText = status.partial
                        ? "\(partialAnswer)\n\n> 本次执行只返回了部分结果。"
                        : partialAnswer
                    guard await warmTerminalMarkdown(terminalText, generation: generation) else { return }
                    messages.append(ChatDisplayMessage(
                        role: .assistant,
                        content: terminalText,
                        execution: currentTurnExecution(status: status.status, failed: true)
                    ))
                }
                streamingAnswer = ""
                activityDetail = ""
                isRunning = false
                throw APIError.server(status: 500, message: status.error ?? "分析任务执行失败")

            case "stopped":
                finishStopped()
                return

            case "running":
                unexpectedStatusPolls = 0
                try await Task.sleep(nanoseconds: 1_000_000_000)

            default:
                unexpectedStatusPolls += 1
                guard unexpectedStatusPolls < 600 else { throw APIError.timedOut }
                try await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }

    /// Prepare the immutable terminal document away from the main actor before
    /// SwiftUI sees it. This removes the single largest hitch at the moment a
    /// long streaming response becomes a fully rendered Markdown answer.
    private func warmTerminalMarkdown(_ content: String, generation: Int) async -> Bool {
        let task = Task.detached(priority: .userInitiated) {
            MarkdownRenderPreheater.warm([content])
        }
        renderWarmupTask = task
        await task.value
        guard generation == operationGeneration, !Task.isCancelled else { return false }
        renderWarmupTask = nil
        return true
    }

    private func apply(_ status: ChatJobStatus) {
        var presentationChanged = status.status != lastDerivedStatus
        presentationChanged = setIfChanged(status.sessionID, at: \.sessionID) || presentationChanged
        presentationChanged = setIfChanged(status.runTraceID ?? traceID, at: \.traceID) || presentationChanged
        presentationChanged = setIfChanged(status.model ?? activeModel, at: \.activeModel) || presentationChanged
        let nextExecutionMode = status.orchestration?["effective_mode"]?.stringValue
            ?? status.researchDecision?["effective_mode"]?.stringValue
            ?? status.researchShadow?["effective_mode"]?.stringValue
            ?? status.agentRun?["mode"]?.stringValue
            ?? executionMode
        presentationChanged = setIfChanged(nextExecutionMode, at: \.executionMode) || presentationChanged
        let nextResearchDepth = status.researchDecision?["depth"]?.stringValue
            ?? status.researchShadow?["depth"]?.stringValue
            ?? status.agentRun?["research_depth"]?.stringValue
            ?? researchDepth
        presentationChanged = setIfChanged(nextResearchDepth, at: \.researchDepth) || presentationChanged
        presentationChanged = setIfChanged(status.partial, at: \.isPartialResult) || presentationChanged
        presentationChanged = setIfChanged(status.finishReason ?? finishReason, at: \.finishReason) || presentationChanged

        let nextToolCallCount = max(topLevelToolCallCount, status.toolCalls.count)
        let nextAnswerGeneration = max(topLevelAnswerGeneration, status.answerGeneration ?? 0)
        let nextTokenCount = max(topLevelTokenCount, Self.tokenTotal(status.usage))
        if nextToolCallCount != topLevelToolCallCount {
            topLevelToolCallCount = nextToolCallCount
            presentationChanged = true
        }
        if nextAnswerGeneration != topLevelAnswerGeneration {
            topLevelAnswerGeneration = nextAnswerGeneration
            presentationChanged = true
        }
        if nextTokenCount != topLevelTokenCount {
            topLevelTokenCount = nextTokenCount
            presentationChanged = true
        }

        let incomingEvents = status.events.isEmpty
            ? ChatEventStream.legacyEvents(from: status.logTail)
            : status.events
        let mergedEvents = incomingEvents.isEmpty || incomingEvents == events
            ? events
            : ChatEventStream.merge(previous: events, incoming: incomingEvents)
        let eventsChanged = mergedEvents != events
        let timelineEventsChanged = eventsChanged && !Self.timelineEventsEqual(events, mergedEvents)
        if eventsChanged {
            events = mergedEvents
            presentationChanged = true
        }

        let nextStreamingAnswer = ChatEventStream.answer(
            from: events,
            fallback: status.answerSoFar ?? ChatEventStream.legacyAnswer(from: status.logTail) ?? streamingAnswer
        )
        presentationChanged = setIfChanged(nextStreamingAnswer, at: \.streamingAnswer) || presentationChanged
        _ = setIfChanged(status.artifact ?? ChatEventStream.latestArtifact(in: events) ?? artifact, at: \.artifact)
        let nextClarification = status.clarification ?? ChatEventStream.latestClarification(in: events)
        _ = setIfChanged(nextClarification?.answered == true ? nil : nextClarification, at: \.clarification)

        if presentationChanged {
            rebuildDerivedState(status: status.status, eventsChanged: timelineEventsChanged)
        }
    }

    private func loadProposal(
        _ id: Int,
        apiClient: APIClient,
        preview: Bool,
        generation: Int? = nil
    ) async {
        if preview {
            proposedAutomation = AutomationTask(
                id: id,
                name: "监控黄金价格",
                description: "每 5 分钟检查一次价格，命中阈值后发送通知。",
                taskType: "workflow",
                scheduleType: "interval",
                scheduleValue: "5m",
                enabled: false,
                status: "pending_approval",
                timezone: "Asia/Shanghai",
                executing: false,
                notifyChannel: "dingtalk",
                createdAt: nil,
                symbols: ["XAUUSD"]
            )
            return
        }
        do {
            let task: AutomationTask = try await apiClient.request(APIEndpoint.automation(id))
            if let generation, generation != operationGeneration { return }
            proposedAutomation = task
        } catch {
            if let generation, generation != operationGeneration { return }
            proposalError = error.localizedDescription
        }
    }

    private func replacingProposalStatus(_ task: AutomationTask, status: String) -> AutomationTask {
        AutomationTask(
            id: task.id,
            name: task.name,
            description: task.description,
            taskType: task.taskType,
            scheduleType: task.scheduleType,
            scheduleValue: task.scheduleValue,
            planType: task.planType,
            enabled: status == "active",
            status: status,
            timezone: task.timezone,
            executing: task.executing,
            notifyChannel: task.notifyChannel,
            createdAt: task.createdAt,
            symbols: task.symbols,
            prompt: task.prompt,
            definitionVersion: task.definitionVersion,
            approvedAt: task.approvedAt,
            params: task.params
        )
    }

    private func rebuildDerivedState(status: String, eventsChanged: Bool = true) {
        if eventsChanged || status != lastDerivedStatus {
            var nextPlanItems = planItems
            if let todo = events.last(where: { $0.kind == "todo" }), let items = todo.items, !items.isEmpty {
                nextPlanItems = items
            } else if events.contains(where: { $0.kind == "todo_clear" }) {
                nextPlanItems = []
            }

            _ = setIfChanged(nextPlanItems, at: \.planItems)
            _ = setIfChanged(
                ChatPlanProgress.states(for: nextPlanItems, events: events, terminalStatus: status),
                at: \.planStates
            )
        }
        _ = setIfChanged(
            ChatHarnessEventRow.currentProgressDetail(from: events, status: status),
            at: \.activityDetail
        )

        if eventsChanged {
            _ = setIfChanged(ChatResearchProgress.merged(from: events), at: \.researchProgress)
            _ = setIfChanged(ChatHarnessEventRow.rows(from: events), at: \.harnessEvents)
        }

        let terminalStatuses = ["done", "ok", "failed", "stopped"]
        let snapshot = ChatHarnessSnapshot.build(
            events: events,
            isRunning: !terminalStatuses.contains(status),
            hasAnswer: !streamingAnswer.isEmpty,
            fallbackTraceID: traceID,
            topLevelToolCallCount: topLevelToolCallCount,
            fallbackAnswerGeneration: topLevelAnswerGeneration,
            fallbackTokenCount: topLevelTokenCount,
            executionMode: executionMode,
            researchDepth: researchDepth,
            model: activeModel,
            partial: isPartialResult,
            failed: status == "failed" || errorMessage != nil,
            finishReason: finishReason
        )
        _ = setIfChanged(snapshot, at: \.harnessSnapshot)
        lastDerivedStatus = status
    }

    @discardableResult
    private func setIfChanged<Value: Equatable>(
        _ value: Value,
        at keyPath: ReferenceWritableKeyPath<ChatViewModel, Value>
    ) -> Bool {
        guard self[keyPath: keyPath] != value else { return false }
        self[keyPath: keyPath] = value
        return true
    }

    private static func tokenTotal(_ usage: [String: JSONValue]?) -> Int {
        guard let usage else { return 0 }
        if let total = usage["total_tokens"]?.numberValue { return max(0, Int(total)) }
        let input = usage["input_tokens"]?.numberValue ?? usage["prompt_tokens"]?.numberValue ?? 0
        let output = usage["output_tokens"]?.numberValue ?? usage["completion_tokens"]?.numberValue ?? 0
        return max(0, Int(input + output))
    }

    private static func timelineEventsEqual(_ lhs: [ChatEvent], _ rhs: [ChatEvent]) -> Bool {
        let hiddenKinds = ["answer", "final", "response", "answer_delta", "answer_reset"]
        return lhs.filter { !hiddenKinds.contains($0.kind ?? "") }
            == rhs.filter { !hiddenKinds.contains($0.kind ?? "") }
    }

    private func finishStopped(message: String = "本地接收已停止。") {
        if isRunning {
            let id = UUID()
            stopMessageID = id
            messages.append(ChatDisplayMessage(
                id: id,
                role: .assistant,
                content: message,
                execution: currentTurnExecution(status: "stopped")
            ))
        }
        isRunning = false
        streamingAnswer = ""
        activityDetail = ""
        rebuildDerivedState(status: "stopped", eventsChanged: false)
    }

    private func currentTurnExecution(status: String, failed: Bool = false) -> ChatTurnExecution? {
        ChatTurnExecution.completed(
            from: events,
            status: status,
            fallbackTraceID: traceID,
            topLevelToolCallCount: topLevelToolCallCount,
            fallbackAnswerGeneration: topLevelAnswerGeneration,
            fallbackTokenCount: topLevelTokenCount,
            executionMode: executionMode,
            researchDepth: researchDepth,
            model: activeModel,
            partial: isPartialResult,
            failed: failed,
            finishReason: finishReason
        )
    }

    /// Converts persisted history into display messages while retaining the
    /// Harness data that belongs to each user/assistant turn. Some server
    /// versions attach events to the user message, others to the assistant
    /// message, so merge the events inside the turn before taking the snapshot.
    private static func displayMessages(from history: [ChatHistoryMessage]) -> [ChatDisplayMessage] {
        var result: [ChatDisplayMessage] = []
        var turnEvents: [ChatEvent] = []

        for item in history {
            switch item.role {
            case "user":
                turnEvents = item.events
                result.append(ChatDisplayMessage(
                    serverID: item.messageID,
                    role: .user,
                    content: item.content
                ))
            case "assistant":
                if !item.events.isEmpty {
                    turnEvents = turnEvents.isEmpty
                        ? item.events
                        : ChatEventStream.merge(previous: turnEvents, incoming: item.events)
                }
                result.append(ChatDisplayMessage(
                    serverID: item.messageID,
                    role: .assistant,
                    content: item.content,
                    execution: ChatTurnExecution.completed(from: turnEvents)
                ))
                turnEvents = []
            default:
                continue
            }
        }
        return result
    }

    private func ingestPreviewEvent(_ payload: [String: Any]) {
        guard JSONSerialization.isValidJSONObject(payload),
              let data = try? JSONSerialization.data(withJSONObject: payload),
              let event = try? JSONDecoder().decode(ChatEvent.self, from: data) else { return }
        events = ChatEventStream.merge(previous: events, incoming: [event])
        rebuildDerivedState(status: "running")
    }

    private func seedCompletedPreviewHarness() {
        traceID = "preview-harness-trace"
        activeModel = "auto"
        executionMode = "orchestrated"
        researchDepth = "focused"
        let items = ["确认研究范围", "获取市场数据", "计算核心指标", "交叉验证结论", "生成报告"]
        ingestPreviewEvent(["seq": 1, "kind": "todo", "items": items])
        for index in items.indices {
            ingestPreviewEvent([
                "seq": 10 + index,
                "kind": "todo_step",
                "index": index + 1,
                "status": "done",
                "text": "\(items[index])完成",
            ])
        }
        ingestPreviewEvent([
            "seq": 20,
            "kind": "subagent_terminal",
            "dispatch_id": "preview-history-specialist",
            "trace_id": "preview-history-specialist-trace",
            "display_name": "数据与基本面研究",
            "description": "核验行情、财务与估值口径",
            "summary": "核心数据已完成双源核验",
            "status": "success",
            "duration_ms": 2_180,
            "tool_calls": ["quote", "fundamentals", "valuation"],
        ])
        ingestPreviewEvent([
            "seq": 21,
            "kind": "child_complete",
            "card_key": "preview-history-child",
            "child_label": "趋势与风险研究",
            "objective_summary": "核对中期趋势、波动与风险因素",
            "status": "success",
            "confidence": "high",
            "duration_ms": 2_760,
            "key_findings": ["趋势中性偏强", "波动率有所抬升"],
            "tool_calls": ["kline", "factors"],
        ])
        ingestPreviewEvent([
            "seq": 30,
            "kind": "artifact",
            "title": "专属投资分析报告",
            "md_rel": "analysis/preview.md",
        ])
        planStates = planStates.map { _ in "done" }
        artifact = ChatEventStream.latestArtifact(in: events)
        isRunning = false
        rebuildDerivedState(status: "done", eventsChanged: false)
    }

    private static let previewAnswer = """
    # 结论

    当前样例标的的基本面仍具韧性，趋势指标保持中性偏强，但估值已经进入需要结合增长兑现度判断的区间。更适合采用**分批观察、等待确认**的策略，而不是仅依据单一指标追涨。

    ## 关键观察

    - 盈利质量：经营现金流与利润方向一致，短期没有明显背离。
    - 估值位置：处于近五年中高分位，需要后续业绩继续兑现。
    - 趋势状态：价格位于中期均线上方，但波动率有所抬升。
    - 风险因素：行业景气回落、盈利预测下修以及流动性变化。

    ## 下一步

    建议继续跟踪下一期财报、成交量结构和关键均线位置。以上内容仅用于研究，不构成投资建议。
    """

    private static let fallbackModels = [
        ChatModelOption(key: "flash", name: "myfund flash", sortOrder: 10),
        ChatModelOption(key: "pro", name: "myfund Pro", sortOrder: 20),
        ChatModelOption(key: "auto", name: "自动", sortOrder: 30, isDefault: true),
    ]

    private static let fallbackTemplates = [
        ChatTemplateItem(id: 1, key: "W1", taskType: "W1_WATCH_TIME", category: "watch", title: "个股三好学生", description: "分析盈利质量、估值与趋势是否同时满足标准。", prompt: "分析 <标的> 是否满足三好学生标准：盈利质量、估值与趋势，先给结论。", enabled: true, sortOrder: 1),
        ChatTemplateItem(id: 2, key: "W2", taskType: "W2_MOVING_AVERAGE", category: "watch", title: "均线躺平盯盘", description: "检查价格与 250 日均线的位置关系并持续跟踪。", prompt: "盯住 <标的>，判断现价与 250 日均线的位置关系，并在关键变化时提醒我。", schedule: ["planType": .string("repeat"), "freq": .string("daily"), "time": .string("09:30")], enabled: true, sortOrder: 2),
        ChatTemplateItem(id: 8, key: "W3", taskType: "W3_CONDITION", category: "watch", title: "盯创 20 日新高", description: "扫描自选池并筛选平台突破候选。", prompt: "扫描我的自选池，筛选创 20 日新高并形成平台突破的候选。", schedule: ["planType": .string("repeat"), "freq": .string("30m"), "time": .string("09:30")], enabled: true, sortOrder: 3),
        ChatTemplateItem(id: 3, key: "O1", taskType: "OVERVIEW", category: "overview", title: "快速全景扫描", description: "用行情、资金、新闻和风险信号快速建立全景。", prompt: "快速扫描 <标的> 的行情、资金、新闻与主要风险，先给结论。", enabled: true, sortOrder: 10),
        ChatTemplateItem(id: 4, key: "F1", taskType: "FUNDAMENTAL", category: "fundamental", title: "一致预期与预期差", description: "跟踪 EPS 、盈利预期与上下修方向。", prompt: "分析 <标的> 的一致预期 EPS、预期差与盈利修正方向。", enabled: true, sortOrder: 20),
        ChatTemplateItem(id: 5, key: "T1", taskType: "TECH", category: "tech", title: "趋势与关键位", description: "核对均线、动量、波动率与量价结构。", prompt: "分析 <标的> 的中短期趋势、关键位、量价和波动率。", enabled: true, sortOrder: 30),
        ChatTemplateItem(id: 6, key: "D1", taskType: "DISCOVER", category: "discover", title: "发现候选标的", description: "从自选池中按可验证条件筛选候选。", prompt: "从我的自选池中按盈利质量、估值与趋势筛选候选。", enabled: true, sortOrder: 40),
        ChatTemplateItem(id: 7, key: "M1", taskType: "MARKET", category: "market", title: "市场复盘", description: "汇总宽基、行业、资金与宏观驱动。", prompt: "复盘今日市场，覆盖宽基、行业、资金和重要宏观驱动。", enabled: true, sortOrder: 50),
    ]

    private static let previewSubagents = [
        ChatSubagentOption(name: "data_fetcher", displayName: "数据检索", description: "获取行情、财务和宏观数据"),
        ChatSubagentOption(name: "fundamental", displayName: "基本面研究", description: "分析盈利质量、估值与预期差"),
        ChatSubagentOption(name: "technical", displayName: "技术分析", description: "分析趋势、动量、量价与波动"),
    ]

    private static let fallbackFactors = [
        ChatFactorOption(factorKey: "earnings_to_price", displayName: "#EP因子", description: "盈利收益率，用于衡量估值吸引力"),
        ChatFactorOption(factorKey: "pegh5", displayName: "#PEG5Y因子", description: "结合增长与估值的五年 PEG 指标"),
        ChatFactorOption(factorKey: "yoy_net_profit", displayName: "#净利增速", description: "归母净利润同比增长率"),
        ChatFactorOption(factorKey: "return_63d", displayName: "#60日动量", description: "近 60 个交易日价格动量"),
        ChatFactorOption(factorKey: "return_252d", displayName: "#年动量", description: "近一年价格动量"),
        ChatFactorOption(factorKey: "rsrs", displayName: "#RSRS", description: "基于高低价回归的趋势强度"),
        ChatFactorOption(factorKey: "rsi", displayName: "#RSI", description: "相对强弱指标"),
        ChatFactorOption(factorKey: "return_std_21d", displayName: "#波动率", description: "近 21 日收益波动率"),
        ChatFactorOption(factorKey: "beta_250d_000300", displayName: "#Beta", description: "相对沪深 300 的一年 Beta"),
        ChatFactorOption(factorKey: "sharpe_60d", displayName: "#60日收益波动比", description: "近 60 日风险调整后收益"),
        ChatFactorOption(factorKey: "avg_turnover_21d", displayName: "#换手率", description: "近 21 日平均换手率"),
    ]
}
