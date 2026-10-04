import Foundation

enum ChatTracePresentation {
    nonisolated(unsafe) private static let expressionCache: NSCache<NSString, NSRegularExpression> = {
        let cache = NSCache<NSString, NSRegularExpression>()
        cache.countLimit = 32
        return cache
    }()

    static func sanitize(_ rawValue: String?) -> String {
        guard var value = rawValue?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty else {
            return ""
        }
        guard !looksLikeStructuredPayload(value) else { return "" }
        value = replacing(#"\[证据已落盘\][^\n]*"#, in: value, with: "")
        value = replacing(#"\bchild_[0-9]{2}\b"#, in: value, with: " ")
        value = replacing(#"\bevidence_(?:path|locator)\b"#, in: value, with: " ")
        value = replacing(#"(?:https?://[^\s/]+)?/api/(?:v[0-9]+/)?[^\s，。；、]*"#, in: value, with: " ")
        value = replacing(#"\b(?:trace|run|dispatch|stream|event)_id\s*[:=]\s*[^\s，。；、]+"#, in: value, with: " ")
        value = replacing(
            #"(?:^|\s)(?:[^\s]*[/\\])?(?:workspace|derived|evidence)[/\\][^\s]*"#,
            in: value,
            with: " "
        )
        value = replacing(#"[ \t]+"#, in: value, with: " ")
        value = replacing(#"\n{3,}"#, in: value, with: "\n\n")
        return value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func publicLabel(_ rawValue: String?, fallback: String) -> String {
        let value = sanitize(rawValue).replacingOccurrences(of: "\n", with: " ")
        guard !value.isEmpty, !looksLikeImplementationIdentifier(value) else { return fallback }
        return String(value.prefix(80))
    }

    static func publicToolTitle(_ rawValue: String?) -> String {
        let value = (rawValue ?? "").lowercased()
        if value.contains("moneyflow") || value.contains("money_flow") || value.contains("fund_flow") {
            return "分析资金流向"
        }
        if value.contains("corporate") || value.contains("repurchase") || value.contains("share_float") {
            return "核验公司动态"
        }
        if value.contains("financial") || value.contains("finance") || value.contains("fina_")
            || value.contains("income") || value.contains("balance") || value.contains("cashflow")
            || value.contains("forecast") || value.contains("eps") {
            return "读取财务与预期数据"
        }
        if value.contains("news") || value.contains("research") || value.contains("report")
            || value.contains("announcement") || value.contains("filing") {
            return "检索公开资料"
        }
        if value.contains("kline") || value.contains("quote") || value.contains("market")
            || value.contains("price") || value.contains("daily") {
            return "读取市场行情"
        }
        if value.contains("search") || value.contains("index") || value.contains("catalog") {
            return "检索可用数据"
        }
        if value.contains("factor") || value.contains("indicator") || value.contains("technical") {
            return "计算分析指标"
        }
        return "查询分析数据"
    }

    static func conciseProgressLabel(_ rawValue: String?) -> String? {
        let value = sanitize(rawValue).replacingOccurrences(of: "\n", with: " ")
        guard !value.isEmpty, value.count <= 140, !looksLikeImplementationIdentifier(value) else { return nil }
        guard planProgressCounter(value) == nil else { return nil }
        let markdownMarkers = ["## ", "### ", "```", "|---", "**结论", "# 结论"]
        guard !markdownMarkers.contains(where: value.contains) else { return nil }
        return value
    }

    static func planProgressCounter(_ rawValue: String?) -> (completed: Int, total: Int)? {
        let value = sanitize(rawValue).replacingOccurrences(of: "\n", with: " ")
        guard let expression = expression(for: #"^(\d+)\s*/\s*(\d+)(?:\s*(?:已完成|完成))?$"#) else { return nil }
        let fullRange = NSRange(value.startIndex..<value.endIndex, in: value)
        guard let match = expression.firstMatch(in: value, range: fullRange), match.range == fullRange,
              let completedRange = Range(match.range(at: 1), in: value),
              let totalRange = Range(match.range(at: 2), in: value),
              let completed = Int(value[completedRange]),
              let total = Int(value[totalRange]),
              total > 0, completed >= 0, completed <= total else { return nil }
        return (completed, total)
    }

    static func isPlaceholderReason(_ event: ChatEvent) -> Bool {
        let kind = (event.kind ?? "").lowercased()
        guard kind.isEmpty || ["reason", "reflect", "status", "think", "thinking"].contains(kind) else {
            return false
        }
        var value = sanitize(event.displayText)
        value = replacing(#"^(?:推理|操作|注入|工具使用)\s*[\u00b7•.\-—]?\s*"#, in: value, with: "")
        value = replacing(#"^[💭🔍📚🌐🔄📰📈]\s*"#, in: value, with: "")
        if value.isEmpty || replacing(#"\s+"#, in: value, with: "").isEmpty { return true }
        if matches(#"^(?:分析[:：]\s*(?:思考(?:研究)?)?|思考)$"#, in: value) {
            return true
        }
        let meaningful = value.unicodeScalars.filter {
            CharacterSet.alphanumerics.contains($0) || (0x4E00...0x9FFF).contains(Int($0.value))
        }
        return meaningful.count < 6
    }

    private static func looksLikeStructuredPayload(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if (trimmed.hasPrefix("{") && trimmed.hasSuffix("}"))
            || (trimmed.hasPrefix("[") && trimmed.hasSuffix("]")) {
            return true
        }
        let lowercased = trimmed.lowercased()
        let markers = [
            "\"source\"", "\"items_compact\"", "\"query\"", "\"matched\"",
            "\"returned\"", "\"path\"", "\"ok\"", "\"event\"",
        ]
        let markerCount = markers.reduce(0) { $0 + (lowercased.contains($1) ? 1 : 0) }
        return markerCount >= 2 || (lowercased.contains("/api/") && lowercased.contains("\""))
    }

    private static func looksLikeImplementationIdentifier(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        return matches(#"^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+$"#, in: trimmed)
    }

    private static func replacing(_ pattern: String, in value: String, with replacement: String) -> String {
        guard let expression = expression(for: pattern, options: [.caseInsensitive]) else {
            return value
        }
        let range = NSRange(value.startIndex..<value.endIndex, in: value)
        return expression.stringByReplacingMatches(in: value, range: range, withTemplate: replacement)
    }

    private static func matches(_ pattern: String, in value: String) -> Bool {
        guard let expression = expression(for: pattern) else { return false }
        let range = NSRange(value.startIndex..<value.endIndex, in: value)
        return expression.firstMatch(in: value, range: range) != nil
    }

    private static func expression(
        for pattern: String,
        options: NSRegularExpression.Options = []
    ) -> NSRegularExpression? {
        let key = "\(options.rawValue):\(pattern)" as NSString
        if let cached = expressionCache.object(forKey: key) {
            return cached
        }
        guard let expression = try? NSRegularExpression(pattern: pattern, options: options) else {
            return nil
        }
        expressionCache.setObject(expression, forKey: key)
        return expression
    }
}

enum ChatPlanProgress {
    static func states(for items: [String], events: [ChatEvent], terminalStatus: String) -> [String] {
        guard !items.isEmpty else { return [] }
        var states = Array(repeating: "pending", count: items.count)
        let latestPlanSequence = events.last(where: { $0.kind == "todo" })?.sequence
        let relevantEvents = events.filter { event in
            guard let latestPlanSequence, let sequence = event.sequence else { return true }
            return sequence >= latestPlanSequence
        }

        for event in relevantEvents where event.kind == "todo_step" {
            guard let rawIndex = event.index else { continue }
            let index = rawIndex > 0 ? rawIndex - 1 : rawIndex
            guard states.indices.contains(index) else { continue }
            states[index] = normalizedStepState(event.status)
        }

        let inferredCompleted = relevantEvents
            .compactMap { ChatTracePresentation.planProgressCounter($0.displayText) }
            .filter { $0.total == items.count }
            .map(\.completed)
            .max()
        if let inferredCompleted {
            for index in states.indices {
                if index < inferredCompleted {
                    states[index] = "done"
                } else if index == inferredCompleted, states[index] == "pending" {
                    states[index] = "running"
                }
            }
        }

        if terminalStatus == "done" || terminalStatus == "ok" {
            return states.map { _ in "done" }
        }
        return states
    }

    private static func normalizedStepState(_ value: String?) -> String {
        switch value?.lowercased() {
        case "done", "completed", "success", "ok": "done"
        case "running", "active", "in_progress": "running"
        default: "pending"
        }
    }
}

struct ChatHarnessSnapshot: Equatable {
    let stage: String
    let traceID: String?
    let eventCount: Int
    let toolInvocationCount: Int
    let tokenCount: Int
    let completedSpecialists: Int
    let totalSpecialists: Int
    let answerGeneration: Int
    let executionMode: String?
    let researchDepth: String?
    let model: String?
    let partial: Bool
    let failed: Bool
    let finishReason: String?

    static func build(
        events: [ChatEvent],
        isRunning: Bool,
        hasAnswer: Bool,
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
    ) -> ChatHarnessSnapshot {
        let specialistEvents = events.filter {
            ["subagent_queued", "subagent_started", "subagent_terminal"].contains($0.kind ?? "")
        }
        let specialistKeys = Set(specialistEvents.compactMap {
            $0.dispatchID ?? $0.traceID ?? $0.runID ?? $0.subagent
        })
        let completed = Set(specialistEvents.compactMap { event -> String? in
            guard event.kind == "subagent_terminal" else { return nil }
            return event.dispatchID ?? event.traceID ?? event.runID ?? event.subagent
        })
        let toolCount = events.reduce(0) { partial, event in
            partial + (event.toolCalls?.count ?? 0) + (["tool", "op", "skill"].contains(event.kind ?? "") ? 1 : 0)
        }
        let childTokenCount = events.reduce(0) { total, event in
            total + tokenTotal(event.tokenUsage)
        }
        let stage: String
        if events.contains(where: { $0.clarification != nil && $0.answered != true }) {
            stage = "等待补充信息"
        } else if failed {
            stage = "执行失败"
        } else if !isRunning && partial {
            stage = "部分完成"
        } else if !isRunning {
            stage = "已完成"
        } else if hasAnswer && isRunning {
            stage = "生成回答"
        } else if specialistEvents.contains(where: { $0.kind == "subagent_started" }) {
            stage = "并行研究"
        } else if events.contains(where: { $0.kind == "todo" || $0.kind == "todo_step" }) {
            stage = "执行计划"
        } else if isRunning {
            stage = "分析请求"
        } else {
            stage = "已完成"
        }
        return ChatHarnessSnapshot(
            stage: stage,
            traceID: events.reversed().compactMap { $0.spanTraceID ?? $0.traceID }.first ?? fallbackTraceID,
            eventCount: events.count,
            toolInvocationCount: max(toolCount, topLevelToolCallCount),
            tokenCount: max(childTokenCount, fallbackTokenCount),
            completedSpecialists: completed.count,
            totalSpecialists: specialistKeys.count,
            answerGeneration: max(events.compactMap(\.generation).max() ?? 0, fallbackAnswerGeneration),
            executionMode: executionMode,
            researchDepth: researchDepth,
            model: model,
            partial: partial,
            failed: failed,
            finishReason: finishReason
        )
    }

    private static func tokenTotal(_ usage: [String: JSONValue]?) -> Int {
        guard let usage else { return 0 }
        if let total = usage["total_tokens"]?.numberValue { return max(0, Int(total)) }
        let input = usage["input_tokens"]?.numberValue ?? usage["prompt_tokens"]?.numberValue ?? 0
        let output = usage["output_tokens"]?.numberValue ?? usage["completion_tokens"]?.numberValue ?? 0
        return max(0, Int(input + output))
    }
}

struct ChatHarnessEventRow: Identifiable, Equatable {
    let id: String
    let icon: String
    let title: String
    let detail: String
    let status: String?
    let durationMilliseconds: Int?
    let sequence: Int?

    static func rows(from events: [ChatEvent]) -> [ChatHarnessEventRow] {
        let mapped = events.compactMap(row(from:))
        var compacted: [ChatHarnessEventRow] = []
        var indexes: [String: Int] = [:]
        for row in mapped {
            let key = row.title + "\u{001F}" + row.detail
            if let index = indexes[key] {
                compacted[index] = row
            } else {
                indexes[key] = compacted.count
                compacted.append(row)
            }
        }
        return compacted
    }

    static func currentProgressDetail(from events: [ChatEvent], status: String) -> String {
        for event in events.reversed() {
            switch event.kind {
            case "answer_delta", "answer_reset", "answer", "final", "response":
                return "正在生成分析结论…"
            default:
                if let row = row(from: event) { return row.title }
            }
        }
        if status == "running" {
            return "正在查询数据并组织分析…"
        }
        return ""
    }

    private static func row(from event: ChatEvent) -> ChatHarnessEventRow? {
        guard !["answer", "final", "response", "answer_delta", "answer_reset", "todo_clear"].contains(event.kind ?? "") else { return nil }
        guard !ChatTracePresentation.isPlaceholderReason(event) else { return nil }
        let kind = event.kind ?? "event"
        let title: String
        switch kind {
        case "todo": title = "执行计划已建立"
        case "todo_step":
            guard let publicText = ChatTracePresentation.conciseProgressLabel(event.displayText) else { return nil }
            title = publicText
        case "subagent_queued": title = "\(ChatTracePresentation.publicLabel(event.displayName ?? event.subagent, fallback: "专职研究员"))等待执行"
        case "subagent_started": title = "\(ChatTracePresentation.publicLabel(event.displayName ?? event.subagent, fallback: "专职研究员"))开始研究"
        case "subagent_terminal": title = "\(ChatTracePresentation.publicLabel(event.displayName ?? event.subagent, fallback: "专职研究员"))返回结果"
        case "child_started": title = "\(ChatTracePresentation.publicLabel(event.childLabel, fallback: "分项研究"))开始执行"
        case "child_complete": title = "\(ChatTracePresentation.publicLabel(event.childLabel, fallback: "分项研究"))完成"
        case "artifact": title = ChatTracePresentation.publicLabel(event.artifactTitle, fallback: "分析产物已生成")
        case "clarification", "ask_user": title = "等待用户确认"
        case "denied": title = "请求被策略拒绝"
        case "tool", "op", "skill":
            title = ChatTracePresentation.publicToolTitle(event.label ?? event.displayText ?? event.source)
        default:
            guard let publicText = ChatTracePresentation.conciseProgressLabel(event.displayText ?? event.label) else {
                return nil
            }
            title = publicText
        }
        let hidesTechnicalDetail = ["tool", "op", "skill", "reason", "reflect", "status"].contains(kind)
        let detail = hidesTechnicalDetail
            ? ""
            : ([event.summary, event.objectiveSummary, event.detail, event.description]
                .map(ChatTracePresentation.sanitize)
                .first(where: { !$0.isEmpty })
                ?? ((kind == "todo") ? (event.items ?? []).map(ChatTracePresentation.sanitize).filter { !$0.isEmpty }.joined(separator: " · ") : ""))
        return ChatHarnessEventRow(
            id: event.eventID ?? event.sequence.map { "seq-\($0)" }
                ?? "\(kind)-\(title)-\(event.dispatchID ?? event.cardKey ?? "")",
            icon: icon(for: kind),
            title: title,
            detail: detail,
            status: publicStatus(event.status),
            durationMilliseconds: event.durationMilliseconds,
            sequence: event.sequence
        )
    }

    private static func icon(for kind: String) -> String {
        switch kind {
        case "todo", "todo_step": "checklist"
        case "subagent_queued", "subagent_started", "subagent_terminal": "person.2"
        case "child_started", "child_complete": "arrow.triangle.branch"
        case "artifact": "doc.richtext"
        case "clarification", "ask_user": "questionmark.bubble"
        case "denied", "error": "exclamationmark.shield"
        case "tool", "op", "skill": "wrench.and.screwdriver"
        case "reason", "reflect", "status": "brain.head.profile"
        default: "circle.dotted"
        }
    }

    private static func publicStatus(_ value: String?) -> String? {
        guard let value else { return nil }
        let supported = [
            "success", "completed", "done", "ok", "running", "active", "in_progress",
            "partial", "timeout", "failed", "error", "queued", "pending",
        ]
        return supported.contains(value.lowercased()) ? value : nil
    }
}

enum ChatPollRetryPolicy {
    static let maximumServiceFailures = 4

    static func delayNanoseconds(after failureCount: Int, error: Error) -> UInt64? {
        guard failureCount > 0, isRetryable(error) else { return nil }
        if !isConnectivityFailure(error), failureCount > maximumServiceFailures { return nil }
        let exponent = min(5, failureCount - 1)
        let milliseconds = min(15_000, 500 * (1 << exponent))
        return UInt64(milliseconds) * 1_000_000
    }

    static func isConnectivityFailure(_ error: Error) -> Bool {
        guard let error = error as? APIError else { return false }
        return switch error {
        case .transport, .timedOut: true
        default: false
        }
    }

    static func isRetryable(_ error: Error) -> Bool {
        guard let error = error as? APIError else { return false }
        switch error {
        case .transport, .timedOut:
            return true
        case let .server(status, _):
            return [408, 425, 429, 500, 502, 503, 504].contains(status)
        default:
            return false
        }
    }
}

enum ChatEventStream {
    static func legacyEvents(from logTail: String?) -> [ChatEvent] {
        guard let logTail, !logTail.isEmpty else { return [] }
        return logTail.split(whereSeparator: \.isNewline).compactMap { rawLine in
            let line = String(rawLine)
            for marker in ["[event] ", "[agim_ask] event "] {
                if let range = line.range(of: marker) {
                    return ChatEvent.decodeLegacy(String(line[range.upperBound...]))
                }
            }
            return nil
        }
    }

    static func legacyAnswer(from logTail: String?) -> String? {
        guard let logTail, !logTail.isEmpty else { return nil }
        for rawLine in logTail.split(whereSeparator: \.isNewline).reversed() {
            let line = String(rawLine).trimmingCharacters(in: .whitespacesAndNewlines)
            guard line.first == "{", let data = line.data(using: .utf8),
                  let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  object["ok"] as? Bool == true,
                  let answer = object["answer"] as? String,
                  !answer.isEmpty else { continue }
            return answer
        }
        return nil
    }

    static func merge(previous: [ChatEvent], incoming: [ChatEvent]) -> [ChatEvent] {
        var merged = previous
        for event in incoming {
            switch event.kind {
            case "todo_clear":
                merged.removeAll { ["todo", "todo_step", "todo_clear"].contains($0.kind ?? "") }
                insert(event, into: &merged)
                continue
            case "todo":
                let clearSequence = merged.reversed().first(where: { $0.kind == "todo_clear" })?.sequence
                if let clearSequence, (event.sequence ?? 0) <= clearSequence { continue }
                if !merged.contains(where: { sameEvent($0, event) }),
                   merged.contains(where: { $0.kind == "todo" }) {
                    merged.removeAll { ["todo", "todo_step", "todo_clear"].contains($0.kind ?? "") }
                }
            default:
                break
            }

            if let slot = lifecycleSlot(for: event),
               let index = merged.firstIndex(where: { lifecycleSlot(for: $0) == slot }) {
                merged[index] = mergeLifecycle(previous: merged[index], incoming: event)
                continue
            }
            if let index = merged.firstIndex(where: { sameEvent($0, event) }) {
                merged[index] = event.merging(over: merged[index])
            } else {
                insert(event, into: &merged)
            }
        }
        return merged.enumerated().sorted { lhs, rhs in
            let left = lhs.element.sequence ?? Int.max
            let right = rhs.element.sequence ?? Int.max
            return left == right ? lhs.offset < rhs.offset : left < right
        }.map(\.element)
    }

    static func answer(from events: [ChatEvent], fallback: String = "") -> String {
        var answer = ""
        var started = false
        var seen = Set<String>()
        for event in events {
            guard event.kind == "answer_delta" || event.kind == "answer_reset" else { continue }
            let key = event.sequence.map { "seq:\($0)" }
                ?? [event.kind ?? "", event.streamID ?? "", event.text ?? ""].joined(separator: "\u{001F}")
            guard seen.insert(key).inserted else { continue }
            started = true
            if event.kind == "answer_reset" {
                answer = ""
            } else {
                answer += event.text ?? ""
            }
        }
        return started ? answer : fallback
    }

    static func latestClarification(in events: [ChatEvent]) -> ChatClarification? {
        events.reversed().compactMap(\.clarification).first(where: { !$0.answered })
    }

    static func latestArtifact(in events: [ChatEvent]) -> ChatArtifact? {
        events.reversed().compactMap(\.artifact).first
    }

    static func deniedMessage(in events: [ChatEvent]) -> String? {
        events.reversed().first(where: { $0.kind == "denied" })?.displayText
    }

    private static func lifecycleSlot(for event: ChatEvent) -> String? {
        if ["subagent_queued", "subagent_started", "subagent_terminal"].contains(event.kind ?? "") {
            guard let key = event.dispatchID ?? event.traceID ?? event.runID ?? event.subagent else { return nil }
            return "specialist:\(key)"
        }
        if ["child_started", "child_complete"].contains(event.kind ?? "") {
            guard let key = event.cardKey ?? event.childLabel else { return nil }
            return "child:\(key)"
        }
        return nil
    }

    private static func mergeLifecycle(previous: ChatEvent, incoming: ChatEvent) -> ChatEvent {
        let previousTerminal = ["subagent_terminal", "child_complete"].contains(previous.kind ?? "")
        let incomingTerminal = ["subagent_terminal", "child_complete"].contains(incoming.kind ?? "")
        if previousTerminal && !incomingTerminal {
            return previous.merging(over: incoming)
        }
        if let previousSequence = previous.sequence,
           let incomingSequence = incoming.sequence,
           incomingSequence < previousSequence,
           !incomingTerminal {
            return previous.merging(over: incoming)
        }
        return incoming.merging(over: previous)
    }

    private static func sameEvent(_ lhs: ChatEvent, _ rhs: ChatEvent) -> Bool {
        if let lhsID = lhs.eventID, let rhsID = rhs.eventID { return lhsID == rhsID }
        if let lhsSequence = lhs.sequence, let rhsSequence = rhs.sequence { return lhsSequence == rhsSequence }
        return lhs == rhs
    }

    private static func insert(_ event: ChatEvent, into events: inout [ChatEvent]) {
        guard let sequence = event.sequence else {
            events.append(event)
            return
        }
        if let index = events.firstIndex(where: { ($0.sequence ?? Int.max) > sequence }) {
            events.insert(event, at: index)
        } else {
            events.append(event)
        }
    }
}
