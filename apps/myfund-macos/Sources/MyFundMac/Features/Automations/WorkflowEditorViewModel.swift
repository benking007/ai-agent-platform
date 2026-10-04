import Foundation

enum AutomationEditorMode: String, CaseIterable, Identifiable {
    case workflow
    case prompt

    var id: String { rawValue }
}

struct AutomationPromptTemplate: Identifiable, Equatable {
    let id: String
    let title: String
    let subtitle: String
    let name: String
    let description: String
    let prompt: String
    let taskType: String
}

@MainActor
final class WorkflowEditorViewModel: ObservableObject {
    @Published private(set) var task: AutomationTask?
    @Published var graph: WorkflowGraph = .empty
    @Published private(set) var catalog: [String: WorkflowNodeSpec]
    @Published private(set) var scripts: [WorkflowScript] = []
    @Published private(set) var scriptLibraryUnavailable = false
    @Published private(set) var capabilities: [WorkflowCapability] = []
    @Published private(set) var capabilityCatalogUnavailable = false
    @Published var selectedNodeID: String?
    @Published var name = ""
    @Published var description = ""
    @Published var symbolsText = ""
    @Published var scheduleType = "none"
    @Published var scheduleValue = ""
    @Published var planType = "manual"
    @Published var timezone = "Asia/Shanghai"
    @Published var enabled = true
    @Published var editorMode: AutomationEditorMode = .workflow
    @Published var promptText = ""
    @Published var promptTaskType = "CUSTOM"
    @Published var notifyChannel = ""
    @Published var selectedTemplateID: String?
    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    @Published private(set) var isRunning = false
    @Published private(set) var draftingPromptNodeID: String?
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    private let initialTask: AutomationTask?
    private var baseParams: [String: JSONValue] = [:]
    private var undoStack: [WorkflowGraph] = []
    private var redoStack: [WorkflowGraph] = []
    private struct DraftSnapshot: Equatable {
        let fields: [String]
        let enabled: Bool
        let graph: WorkflowGraph
    }
    private var savedDraft: DraftSnapshot?
    private var presentedValidationMessage: String?
    private var currentDraft: DraftSnapshot {
        DraftSnapshot(fields: [name, description, symbolsText, scheduleType, scheduleValue, planType, timezone, editorMode.rawValue, promptText, promptTaskType, notifyChannel], enabled: enabled, graph: graph)
    }
    var hasUnsavedChanges: Bool { savedDraft.map { $0 != currentDraft } ?? false }

    init(task: AutomationTask?) {
        initialTask = task
        catalog = WorkflowEditorViewModel.fallbackCatalog
        hydrateMetadata(task)
        if let graph = WorkflowGraph.decode(from: task?.params?["workflow"]) {
            self.graph = graph
        }
        savedDraft = currentDraft
    }

    var selectedNode: WorkflowNode? {
        graph.nodes.first(where: { $0.id == selectedNodeID })
    }

    var isNew: Bool { task == nil }

    var canRun: Bool { task != nil && !isLoading && !isSaving && !isRunning && !hasUnsavedChanges }
    var canUndo: Bool { !undoStack.isEmpty }
    var canRedo: Bool { !redoStack.isEmpty }
    var requiresDiscardConfirmation: Bool { hasUnsavedChanges && !isLoading }

    /// The badge and save guidance use the same checks as submission. A nonempty
    /// summary alone is not evidence that a node is configured correctly.
    func nodeValidation(_ node: WorkflowNode) -> String? {
        if node.type == "product" {
            let symbol = stringData(node, key: "symbol").trimmingCharacters(in: .whitespacesAndNewlines)
            if symbol.isEmpty { return "产品节点还没有选择股票代码" }
            if symbol.range(of: "\\p{Han}", options: .regularExpression) != nil {
                return "请从搜索结果选择产品，名称需要转换为股票代码后才能保存"
            }
        }
        if node.type == "indicator", let error = indicatorValidation(node) { return error }
        if node.type == "trigger", let error = triggerValidation(node) { return error }
        if ["product", "indicator", "trigger"].contains(node.type) {
            let incoming = graph.edges.filter { $0.target == node.id }.count
            let outgoing = graph.edges.filter { $0.source == node.id }.count
            if incoming != (node.type == "product" ? 0 : 1) || outgoing != 1 {
                return "\(nodeTitle(node.type))节点需要连接完整监控链，每个节点仅支持一条后续连线"
            }
        }
        if node.type == "prompt", stringData(node, key: "text").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Harness 节点还没有分析指令"
        }
        return nil
    }

    /// Locate the node responsible for the reported validation message instead
    /// of making users hunt through a graph after pressing Save.
    @discardableResult
    func presentValidationIssue() -> Bool {
        guard let message = validationMessage else { return false }
        presentedValidationMessage = message
        errorMessage = message
        if editorMode == .workflow,
           let node = graph.nodes.first(where: { nodeValidation($0) == message }) {
            selectedNodeID = node.id
        }
        return true
    }

    func refreshPresentedValidationIssue() {
        guard let presentedValidationMessage else { return }
        guard errorMessage == presentedValidationMessage else {
            self.presentedValidationMessage = nil
            return
        }
        let next = validationMessage
        errorMessage = next
        self.presentedValidationMessage = next
    }

    var validationMessage: String? {
        if name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "请填写自动化名称" }
        if symbolsText.range(of: "\\p{Han}", options: .regularExpression) != nil {
            return "请从搜索结果选择标的，名称需要转换为股票代码后才能保存"
        }
        if editorMode == .prompt {
            if promptText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "请填写任务提示词" }
            if planType == "repeat", scheduleType == "cron",
               scheduleValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "请填写 Cron 表达式"
            }
            return nil
        }
        if graph.nodes.isEmpty { return "请至少添加一个节点" }
        if hasCycle { return "工作流中不能存在循环连线" }
        for product in graph.nodes where product.type == "product" {
            if stringData(product, key: "symbol").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "产品节点还没有选择股票代码" }
            if stringData(product, key: "symbol").range(of: "\\p{Han}", options: .regularExpression) != nil {
                return "请从搜索结果选择产品，名称需要转换为股票代码后才能保存"
            }
        }
        for indicator in graph.nodes where indicator.type == "indicator" {
            if let error = indicatorValidation(indicator) { return error }
        }
        for trigger in graph.nodes where trigger.type == "trigger" {
            if let error = triggerValidation(trigger) { return error }
        }
        for node in graph.nodes where ["product", "indicator", "trigger"].contains(node.type) {
            let incoming = graph.edges.filter { $0.target == node.id }.count
            let outgoing = graph.edges.filter { $0.source == node.id }.count
            if incoming != (node.type == "product" ? 0 : 1) || outgoing != 1 {
                return "\(nodeTitle(node.type))节点需要连接完整监控链，每个节点仅支持一条后续连线"
            }
        }
        if graph.nodes.contains(where: {
            $0.type == "prompt" && stringData($0, key: "text").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }) {
            return "Harness 节点还没有分析指令"
        }
        return nil
    }

    var saveConfirmationMessage: String {
        if editorMode == .workflow {
            return "将校验节点与连线，并把当前图作为新版本写入 myfund。"
        }
        return "将保存任务提示词、执行计划和通知渠道；已有任务类型会安全保留。"
    }

    var modeTitle: String { editorMode == .workflow ? "工作流" : "提示词" }

    var scheduleSummary: String {
        let tz = timezone.isEmpty ? "Asia/Shanghai" : timezone
        if planType == "manual" || scheduleType == "none" { return "不自动执行" }
        if planType == "once" { return "单次 · \(scheduleValue.isEmpty ? "18:00" : scheduleValue) · \(tz)" }
        switch scheduleType {
        case "daily": return "每天 \(scheduleValue.isEmpty ? "18:00" : scheduleValue) · \(tz)"
        case "interval": return "每 \(scheduleValue.isEmpty ? "30m" : scheduleValue) · \(tz)"
        case "cron": return "cron \(scheduleValue.isEmpty ? "0 8 * * *" : scheduleValue) · \(tz)"
        default: return "不自动执行"
        }
    }

    static let promptTemplates: [AutomationPromptTemplate] = [
        AutomationPromptTemplate(
            id: "stock-brief",
            title: "个股研究简报",
            subtitle: "基本面、技术面与主要风险一次讲清",
            name: "个股投资分析",
            description: "定期输出指定股票的结构化研究简报",
            prompt: "请分析指定股票。先核对最新价格与数据时间，再从基本面、技术面、催化因素和主要风险四部分展开；区分事实与判断，给出可验证的数据来源和简明结论。输出 Markdown。",
            taskType: "CUSTOM"
        ),
        AutomationPromptTemplate(
            id: "market-scan",
            title: "市场机会扫描",
            subtitle: "按条件筛选候选标的并说明入选原因",
            name: "市场机会扫描",
            description: "扫描市场并输出可复核的候选清单",
            prompt: "请扫描我的自选池，寻找趋势延续且成交量健康的标的。列出不超过 8 个候选，逐一说明关键读数、入选原因、失效条件和风险；数据不足时明确标注未核实。输出 Markdown 表格和摘要。",
            taskType: "screen"
        ),
        AutomationPromptTemplate(
            id: "portfolio-watch",
            title: "持仓风险巡检",
            subtitle: "关注异动、事件与组合暴露",
            name: "持仓风险巡检",
            description: "检查持仓异动与潜在风险",
            prompt: "请巡检我的持仓：核对当日涨跌、成交量异常、重要公告与行业事件，指出需要关注的风险暴露。只报告有可靠数据支撑的事项，并为每项风险写出影响、紧迫度和下一步检查建议。",
            taskType: "CUSTOM"
        ),
    ]

    func load(apiClient: APIClient, preview: Bool) async {
        defer { if errorMessage == nil { savedDraft = currentDraft } }
        undoStack.removeAll()
        redoStack.removeAll()
        if preview {
            catalog = Self.fallbackCatalog
            scripts = Self.previewScripts
            scriptLibraryUnavailable = false
            capabilities = Self.previewCapabilities
            capabilityCatalogUnavailable = false
            if graph.nodes.isEmpty { graph = Self.previewGraph }
            if name.isEmpty {
                name = initialTask?.name ?? "监控灵宝黄金"
                description = initialTask?.description ?? "到布林下轨时生成报告并通知我"
                symbolsText = "03330.HK"
            }
            if editorMode == .prompt, promptText.isEmpty {
                promptText = "请按红K短波规则扫描自选池，输出前 8 只候选。逐项列出关键行情、入选原因、失效条件与风险；事实数据需要标注时间，无法核实的内容明确写“未核实”。输出 Markdown。"
            }
            return
        }

        isLoading = true
        errorMessage = nil
        defer { isLoading = false }

        do {
            if let initialTask {
                let taskResponse: AutomationTask = try await apiClient.request(APIEndpoint.automation(initialTask.id))
                task = taskResponse
                hydrateMetadata(taskResponse)
                baseParams = taskResponse.params ?? [:]
                graph = WorkflowGraph.decode(from: baseParams["workflow"]) ?? .empty
                do {
                    let catalogResponse: WorkflowNodeCatalogResponse = try await apiClient.request(APIEndpoint.workflowNodeCatalog)
                    catalog = catalogResponse.nodeTypes
                } catch {
                    // Prompt tasks do not depend on the workflow catalog. The bundled schema also
                    // keeps workflow editing usable if this optional discovery request is offline.
                    catalog = Self.fallbackCatalog
                }
                await loadScriptLibrary(apiClient: apiClient)
                await loadCapabilityCatalog(apiClient: apiClient)
            } else {
                do {
                    let catalogResponse: WorkflowNodeCatalogResponse = try await apiClient.request(APIEndpoint.workflowNodeCatalog)
                    catalog = catalogResponse.nodeTypes
                } catch {
                    catalog = Self.fallbackCatalog
                    statusMessage = "节点库暂时离线，已使用内置定义"
                }
                await loadScriptLibrary(apiClient: apiClient)
                await loadCapabilityCatalog(apiClient: apiClient)
                graph = Self.newGraph
                name = "新建投资监控"
            }
        } catch {
            catalog = Self.fallbackCatalog
            errorMessage = error.localizedDescription
            if graph.nodes.isEmpty { graph = initialTask == nil ? Self.newGraph : .empty }
        }
    }

    func selectMode(_ mode: AutomationEditorMode) {
        guard !isSaving else { return }
        editorMode = mode
        errorMessage = nil
        statusMessage = nil
        if mode == .workflow, graph.nodes.isEmpty { graph = Self.newGraph }
        if mode == .prompt, promptText.isEmpty,
           let promptNode = graph.nodes.first(where: { $0.type == "prompt" }) {
            promptText = stringData(promptNode, key: "text")
        }
    }

    func applyTemplate(_ template: AutomationPromptTemplate?) {
        selectedTemplateID = template?.id
        guard let template else { return }
        name = template.name
        description = template.description
        promptText = template.prompt
        promptTaskType = template.taskType
        errorMessage = nil
        statusMessage = "已应用“\(template.title)”模板"
    }

    func updatePlanType(_ value: String) {
        planType = value
        if value == "manual" {
            scheduleType = "none"
            scheduleValue = ""
        } else if value == "once" {
            scheduleType = "daily"
            if scheduleValue.isEmpty { scheduleValue = "18:00" }
        } else if scheduleType == "none" {
            scheduleType = "daily"
            scheduleValue = "18:00"
        }
    }

    func updateScheduleType(_ value: String) {
        scheduleType = value
        switch value {
        case "daily": if scheduleValue.isEmpty || scheduleValue.contains("*") { scheduleValue = "18:00" }
        case "interval": if scheduleValue.isEmpty || scheduleValue.contains("*") { scheduleValue = "30m" }
        case "cron": if scheduleValue.isEmpty || !scheduleValue.contains("*") { scheduleValue = "0 8 * * *" }
        default: break
        }
    }

    func nodeSpec(_ type: String) -> WorkflowNodeSpec? { catalog[type] }

    func script(for node: WorkflowNode) -> WorkflowScript? {
        let key = stringData(node, key: "scriptKey")
        return scripts.first(where: { $0.scriptKey == key })
    }

    func scripts(for node: WorkflowNode) -> [WorkflowScript] {
        let current = stringData(node, key: "scriptKey")
        return scripts.filter { script in
            guard !script.internalScript else { return script.scriptKey == current }
            return node.type != "watch" || script.watchVisible || script.scriptKey == current
        }
        .sorted {
            if $0.outputs.isEmpty != $1.outputs.isEmpty { return !$0.outputs.isEmpty }
            return $0.displayTitle.localizedStandardCompare($1.displayTitle) == .orderedAscending
        }
    }

    func capability(for node: WorkflowNode) -> WorkflowCapability? {
        let selectedKey = stringData(node, key: "capabilityKey")
        if !selectedKey.isEmpty, let match = capabilities.first(where: { $0.key == selectedKey }) { return match }
        if node.type == "data_factor" {
            let factorKey = stringData(node, key: "factorKey")
            return capabilities.first(where: { $0.kind == "factor" && $0.resolvedFactorKey == factorKey })
        }
        if node.type == "data_api" {
            let endpoint = stringData(node, key: "endpoint")
            let method = stringData(node, key: "method").uppercased()
            return capabilities.first(where: {
                $0.kind == "data_api" && $0.path == endpoint && ($0.method ?? "GET").uppercased() == (method.isEmpty ? "GET" : method)
            })
        }
        return nil
    }

    func capabilities(for node: WorkflowNode) -> [WorkflowCapability] {
        let kind = node.type == "data_factor" ? "factor" : "data_api"
        let current = capability(for: node)?.key
        return capabilities
            .filter { $0.kind == kind && ($0.isCanvasVisible || $0.key == current) }
            .sorted {
                if $0.status == "active" && $1.status != "active" { return true }
                if $0.status != "active" && $1.status == "active" { return false }
                return $0.displayTitle.localizedStandardCompare($1.displayTitle) == .orderedAscending
            }
    }

    func chooseCapability(nodeID: String, capabilityKey: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }),
              let capability = capabilities.first(where: { $0.key == capabilityKey }) else { return }
        recordGraphMutation()
        graph.nodes[index].data["capabilityKey"] = .string(capability.key)
        graph.nodes[index].data["capabilityStamp"] = .string(capability.stamp)
        if capability.kind == "data_api" {
            graph.nodes[index].data["apiKey"] = .string(capability.key)
            graph.nodes[index].data["apiLabel"] = .string(capability.displayTitle)
            graph.nodes[index].data["endpoint"] = .string(capability.path ?? "")
            graph.nodes[index].data["method"] = .string(capability.method ?? "GET")
            if graph.nodes[index].data["params"]?.objectValue == nil {
                graph.nodes[index].data["params"] = .object([:])
            }
        } else if capability.kind == "factor" {
            graph.nodes[index].data["factorKey"] = .string(capability.resolvedFactorKey)
            graph.nodes[index].data["factorLabel"] = .string(capability.displayTitle)
            if stringData(graph.nodes[index], key: "symbol").isEmpty, let firstSymbol {
                graph.nodes[index].data["symbol"] = .string(firstSymbol)
            }
            if stringData(graph.nodes[index], key: "window").isEmpty, let window = capability.windows.first {
                graph.nodes[index].data["window"] = .string(window)
            }
            graph.nodes[index].data.removeValue(forKey: "condition")
        }
        statusMessage = "已选择“\(capability.displayTitle)”"
    }

    func factorScreeningEnabled(_ node: WorkflowNode) -> Bool {
        node.data["condition"]?.objectValue != nil
    }

    func setFactorScreeningEnabled(nodeID: String, enabled: Bool) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        if factorScreeningEnabled(graph.nodes[index]) == enabled { return }
        recordGraphMutation()
        if enabled {
            let capability = capability(for: graph.nodes[index])
            let op = capability?.ops.first ?? "gte"
            graph.nodes[index].data["condition"] = .object(["op": .string(op), "value": .number(0)])
        } else {
            graph.nodes[index].data.removeValue(forKey: "condition")
        }
    }

    func factorConditionValue(_ node: WorkflowNode, key: String) -> String {
        node.data["condition"]?.objectValue?[key]?.stringValue ?? ""
    }

    func canDraftPrompt(for node: WorkflowNode) -> Bool {
        node.type == "prompt" && !promptDraftUpstream(for: node.id).isEmpty && draftingPromptNodeID == nil
    }

    func draftPrompt(nodeID: String, apiClient: APIClient, preview: Bool) async {
        guard graph.nodes.contains(where: { $0.id == nodeID && $0.type == "prompt" }) else { return }
        let upstream = promptDraftUpstream(for: nodeID)
        guard !upstream.isEmpty else {
            errorMessage = "请先把产品、指标、脚本或因子节点连接到 Harness"
            return
        }
        draftingPromptNodeID = nodeID
        errorMessage = nil
        statusMessage = nil
        defer { draftingPromptNodeID = nil }

        do {
            let draft: String
            if preview {
                let types = upstream.compactMap { $0["type"]?.stringValue }
                let symbol = upstream.first(where: { $0["type"]?.stringValue == "product" })?["symbol"]?.stringValue ?? firstSymbol ?? "监控标的"
                draft = "请根据上游\(types.count)个节点的数据监控\(symbol)，核对指标条件、当前读数和数据时间；只报告材料中的事实，查不到标注“未核实”，禁止编造。输出简洁的 Markdown 结论，全文不超过300字。"
            } else {
                let response: AutomationPromptDraftResponse = try await apiClient.request(
                    APIEndpoint.automationPromptDraft,
                    method: .post,
                    body: AutomationPromptDraftRequest(
                        taskID: task?.id,
                        nodeID: nodeID,
                        context: AutomationPromptDraftContext(upstream: upstream),
                        locale: "zh"
                    ),
                    timeout: 35
                )
                draft = response.draft.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            guard !draft.isEmpty else { throw APIError.decoding("提示词草稿为空") }
            guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID && $0.type == "prompt" }) else { return }
            recordGraphMutation()
            graph.nodes[index].data["text"] = .string(draft)
            statusMessage = "已根据上游节点生成 Harness 指令，可继续编辑"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func setFactorConditionValue(nodeID: String, key: String, value: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        var condition = graph.nodes[index].data["condition"]?.objectValue ?? [:]
        let json: JSONValue = key == "value" ? (Double(value).map(JSONValue.number) ?? .string(value)) : .string(value)
        if condition[key] == json { return }
        recordGraphMutation()
        condition[key] = json
        graph.nodes[index].data["condition"] = .object(condition)
    }

    func chooseScript(nodeID: String, scriptKey: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }),
              let script = scripts.first(where: { $0.scriptKey == scriptKey }) else { return }
        recordGraphMutation()
        graph.nodes[index].data["scriptKey"] = .string(script.scriptKey)
        graph.nodes[index].data["scriptLabel"] = .string(script.title)
        graph.nodes[index].data["scriptLabelEn"] = .string(script.titleEn)
        var params: [String: JSONValue] = [:]
        for parameter in script.parameters {
            if let value = parameter.defaultValue {
                params[parameter.key] = value
            } else if parameter.format == "security", let symbol = firstSymbol {
                params[parameter.key] = .string(symbol)
            } else if let option = parameter.options.first, parameter.required {
                params[parameter.key] = option.value
            }
        }
        graph.nodes[index].data["params"] = .object(params)
        if graph.nodes[index].type == "watch", let output = preferredOutput(in: script) {
            let op = defaultOperator(for: output)
            graph.nodes[index].data["field"] = .string(output.path)
            graph.nodes[index].data["op"] = .string(op)
            if op != "truthy" { graph.nodes[index].data["value"] = output.example ?? .string("") }
        }
        statusMessage = "已选择“\(script.displayTitle)”"
    }

    func parameterValue(node: WorkflowNode, key: String) -> JSONValue? {
        node.data["params"]?.objectValue?[key]
    }

    func setParameter(nodeID: String, key: String, value: JSONValue?) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        var params = graph.nodes[index].data["params"]?.objectValue ?? [:]
        if params[key] == value { return }
        recordGraphMutation()
        if let value { params[key] = value } else { params.removeValue(forKey: key) }
        graph.nodes[index].data["params"] = .object(params)
    }

    func conditionFields(for node: WorkflowNode) -> [WorkflowScriptOutput] {
        if let script = script(for: node) { return script.outputs.filter { $0.role != "meta" } }
        var queue = graph.edges.filter { $0.target == node.id }.map(\.source)
        var visited: Set<String> = []
        while let current = queue.first {
            queue.removeFirst()
            guard visited.insert(current).inserted,
                  let source = graph.nodes.first(where: { $0.id == current }) else { continue }
            if let script = script(for: source) { return script.outputs.filter { $0.role != "meta" } }
            queue.append(contentsOf: graph.edges.filter { $0.target == current }.map(\.source))
        }
        return []
    }

    func selectConditionField(nodeID: String, path: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        let field = conditionFields(for: graph.nodes[index]).first(where: { $0.path == path })
        recordGraphMutation()
        graph.nodes[index].data["field"] = .string(path)
        if let field {
            let op = defaultOperator(for: field)
            graph.nodes[index].data["op"] = .string(op)
            if op == "truthy" {
                graph.nodes[index].data.removeValue(forKey: "value")
            } else if field.role == "state", let example = field.example {
                graph.nodes[index].data["value"] = example
            }
        }
    }

    func canAddNode(_ type: String) -> Bool {
        guard let spec = catalog[type], spec.palette else { return false }
        return !spec.singleton || !graph.nodes.contains(where: { $0.type == type })
    }

    func addNode(_ type: String) {
        guard canAddNode(type) else { return }
        recordGraphMutation()
        let node = WorkflowNode(
            id: "wf-\(UUID().uuidString.lowercased())",
            type: type,
            position: nextAvailableNodePosition(),
            data: defaultData(for: type)
        )
        graph.nodes.append(node)
        selectedNodeID = node.id
        statusMessage = "已添加\(nodeTitle(type))"
    }

    private func nextAvailableNodePosition() -> WorkflowPoint {
        let nodeSize = CGSize(width: 184, height: 86)
        let horizontalStep: CGFloat = 220
        let verticalStep: CGFloat = 130
        let origin = CGPoint(x: 40, y: 40)
        let occupied = graph.nodes.map { node in
            CGRect(
                x: CGFloat(node.position.x),
                y: CGFloat(node.position.y),
                width: nodeSize.width,
                height: nodeSize.height
            ).insetBy(dx: -14, dy: -14)
        }

        for row in 0 ..< 100 {
            for column in 0 ..< 3 {
                let candidate = CGRect(
                    x: origin.x + CGFloat(column) * horizontalStep,
                    y: origin.y + CGFloat(row) * verticalStep,
                    width: nodeSize.width,
                    height: nodeSize.height
                )
                if occupied.allSatisfy({ !$0.intersects(candidate) }) {
                    return WorkflowPoint(x: candidate.minX, y: candidate.minY)
                }
            }
        }

        return WorkflowPoint(x: origin.x, y: origin.y + 100 * verticalStep)
    }

    func selectNode(_ id: String?) {
        selectedNodeID = id
    }

    func moveNode(_ id: String, to point: WorkflowPoint) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == id }) else { return }
        // Workflow coordinates describe an unbounded plane. Clamping them to the
        // top-left quadrant made imported/dragged nodes above or left of zero
        // impossible to bring back into view.
        graph.nodes[index].position = point
    }

    func beginNodeMove() {
        recordGraphMutation()
    }

    func deleteSelectedNode() {
        guard let selectedNodeID else { return }
        recordGraphMutation()
        graph.nodes.removeAll { $0.id == selectedNodeID }
        graph.edges.removeAll { $0.source == selectedNodeID || $0.target == selectedNodeID }
        self.selectedNodeID = nil
    }

    func stringData(_ node: WorkflowNode, key: String) -> String {
        node.data[key]?.stringValue ?? ""
    }

    func boolData(_ node: WorkflowNode, key: String, default fallback: Bool = false) -> Bool {
        node.data[key]?.boolValue ?? fallback
    }

    func setStringData(nodeID: String, key: String, value: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        guard graph.nodes[index].data[key] != .string(value) else { return }
        recordGraphMutation()
        graph.nodes[index].data[key] = .string(value)
    }

    func indicatorFields(_ node: WorkflowNode) -> [WorkflowIndicatorField] {
        let sourceID = graph.edges.first { $0.target == node.id }?.source
        let product = graph.nodes.first { $0.id == sourceID && $0.type == "product" }
        return WorkflowIndicatorCatalog.fields(for: product.map { stringData($0, key: "symbol") })
    }

    func selectIndicatorField(nodeID: String, path: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }),
              let field = WorkflowIndicatorCatalog.field(path) else { return }
        recordGraphMutation()
        graph.nodes[index].data["field"] = .string(path)
        graph.nodes[index].data["op"] = .string(field.isNumber ? "gte" : "eq")
        graph.nodes[index].data["value"] = .string(field.options.first?.value ?? "")
        graph.nodes[index].data.removeValue(forKey: "value2")
    }

    func setIndicatorOperator(nodeID: String, op: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        recordGraphMutation()
        graph.nodes[index].data["op"] = .string(op)
        if !["between", "not_between"].contains(op) { graph.nodes[index].data.removeValue(forKey: "value2") }
    }

    func setIndicatorValue(nodeID: String, key: String, text: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        let field = WorkflowIndicatorCatalog.field(stringData(graph.nodes[index], key: "field"))
        let value: JSONValue
        // Keep intermediate input ("1.", "-0", "1e-") editable instead of
        // normalizing it away before the next keystroke arrives.
        let trimmed = text.trimmingCharacters(in: .whitespaces).lowercased()
        let incomplete = trimmed.hasSuffix(".") || ["-", "+", "-0", "+0"].contains(trimmed)
            || trimmed.hasSuffix("e") || trimmed.hasSuffix("e-") || trimmed.hasSuffix("e+")
        if field?.isNumber == true, !incomplete, let number = Double(text), number.isFinite { value = .number(number) }
        else { value = .string(text) }
        guard graph.nodes[index].data[key] != value else { return }
        recordGraphMutation()
        graph.nodes[index].data[key] = value
    }

    func indicatorValidation(_ node: WorkflowNode) -> String? {
        guard let field = WorkflowIndicatorCatalog.field(stringData(node, key: "field")) else { return nil }
        guard indicatorFields(node).contains(where: { $0.path == field.path }) else { return "\(field.label)不适用于当前产品，请重新选择指标" }
        let op = stringData(node, key: "op")
        guard field.operators.contains(op) else { return "请为\(field.label)选择有效的比较条件" }
        if field.isNumber {
            guard let value = node.data["value"]?.numberValue, value.isFinite else { return "请填写\(field.label)的数值阈值" }
            if ["between", "not_between"].contains(op) {
                guard let upper = node.data["value2"]?.numberValue, upper.isFinite, value <= upper else { return "区间上限必须大于或等于下限" }
            }
        } else if !field.options.isEmpty {
            guard field.options.contains(where: { $0.value == stringData(node, key: "value") }) else { return "请为\(field.label)选择目标状态" }
        } else if stringData(node, key: "value").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "请填写目标值" }
        return nil
    }

    func indicatorSummary(_ node: WorkflowNode) -> String {
        let path = stringData(node, key: "field")
        let field = WorkflowIndicatorCatalog.field(path)
        let raw = stringData(node, key: "value")
        let value = field?.options.first { $0.value == raw }?.label ?? (raw.isEmpty ? "待设置" : raw)
        let op = stringData(node, key: "op")
        let upper = ["between", "not_between"].contains(op) ? " ～ \(stringData(node, key: "value2"))" : ""
        return "\(field?.label ?? path) \(WorkflowIndicatorCatalog.operatorTitle(op)) \(value)\(upper) \(field?.unit ?? "")".trimmingCharacters(in: .whitespaces)
    }

    func setNumberData(nodeID: String, key: String, value: String) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        let number = Double(value)
        let json: JSONValue = number.flatMap { $0.isFinite ? .number($0) : nil } ?? .string(value)
        guard graph.nodes[index].data[key] != json else { return }
        recordGraphMutation()
        graph.nodes[index].data[key] = json
    }

    func triggerValidation(_ node: WorkflowNode) -> String? {
        guard let interval = node.data["intervalSec"]?.numberValue, interval.isFinite,
              interval.rounded(.towardZero) == interval, interval >= 60 else { return "检查间隔须为不少于 60 秒的整数" }
        guard let limit = node.data["dailyLimit"]?.numberValue, limit.isFinite,
              limit.rounded(.towardZero) == limit, (0 ... 100).contains(limit) else { return "每日通知上限须为 0–100 的整数（0 表示不限）" }
        if let raw = node.data["cooldownSec"] {
            guard let cooldown = raw.numberValue, cooldown.isFinite, cooldown.rounded(.towardZero) == cooldown, cooldown >= 0 else {
                return "通知冷却时间须为非负整数秒"
            }
        }
        return nil
    }

    func setOptionalNumberData(nodeID: String, key: String, text: String) {
        guard text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            setNumberData(nodeID: nodeID, key: key, value: text)
            return
        }
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }), graph.nodes[index].data[key] != nil else { return }
        recordGraphMutation()
        graph.nodes[index].data.removeValue(forKey: key)
    }

    /// Preserve editable partial decimals on screen, but send the Web contract's numeric JSON types.
    private var graphForSaving: WorkflowGraph {
        var result = graph
        for index in result.nodes.indices where result.nodes[index].type == "indicator" {
            guard WorkflowIndicatorCatalog.field(stringData(result.nodes[index], key: "field"))?.isNumber == true else { continue }
            for key in ["value", "value2"] {
                if let number = result.nodes[index].data[key]?.numberValue, number.isFinite {
                    result.nodes[index].data[key] = .number(number)
                }
            }
        }
        return result
    }

    func setBoolData(nodeID: String, key: String, value: Bool) {
        guard let index = graph.nodes.firstIndex(where: { $0.id == nodeID }) else { return }
        guard graph.nodes[index].data[key] != .bool(value) else { return }
        recordGraphMutation()
        graph.nodes[index].data[key] = .bool(value)
    }

    func validTargets(from source: WorkflowNode, excludingEdgeID: String? = nil) -> [WorkflowNode] {
        guard let sourceSpec = catalog[source.type] else { return [] }
        let displayTypes = ["product", "indicator", "trigger"]
        if displayTypes.contains(source.type), graph.edges.contains(where: { $0.id != excludingEdgeID && $0.source == source.id }) { return [] }
        return graph.nodes.filter { target in
            guard target.id != source.id,
                  let targetSpec = catalog[target.type],
                  targetSpec.acceptsFrom.contains(source.type),
                  !graph.edges.contains(where: {
                      $0.id != excludingEdgeID && $0.source == source.id && $0.target == target.id
                  })
            else { return false }
            if displayTypes.contains(target.type), graph.edges.contains(where: { $0.id != excludingEdgeID && $0.target == target.id }) { return false }
            return !Set(sourceSpec.ports.outputs).intersection(targetSpec.ports.inputs).isEmpty
        }
    }

    func connect(_ sourceID: String, to targetID: String) {
        guard let source = graph.nodes.first(where: { $0.id == sourceID }),
              let target = graph.nodes.first(where: { $0.id == targetID }),
              validTargets(from: source).contains(where: { $0.id == targetID }),
              let sourceSpec = catalog[source.type],
              let targetSpec = catalog[target.type],
              let port = sourceSpec.ports.outputs.first(where: { targetSpec.ports.inputs.contains($0) })
        else { return }
        recordGraphMutation()
        let edge = WorkflowEdge(
            id: "edge-\(UUID().uuidString.lowercased())",
            source: sourceID,
            target: targetID,
            sourceHandle: port,
            targetHandle: port
        )
        graph.edges.append(edge)
        if hasCycle {
            graph.edges.removeAll { $0.id == edge.id }
            errorMessage = "该连线会产生循环，已取消"
        }
    }

    func removeEdge(_ edgeID: String) {
        guard graph.edges.contains(where: { $0.id == edgeID }) else { return }
        recordGraphMutation()
        graph.edges.removeAll { $0.id == edgeID }
    }

    func reconnectEdge(_ edgeID: String, to targetID: String) {
        guard let edgeIndex = graph.edges.firstIndex(where: { $0.id == edgeID }) else { return }
        let original = graph.edges[edgeIndex]
        guard original.target != targetID,
              let source = graph.nodes.first(where: { $0.id == original.source }),
              let target = graph.nodes.first(where: { $0.id == targetID }),
              validTargets(from: source, excludingEdgeID: edgeID).contains(where: { $0.id == targetID }),
              let sourceSpec = catalog[source.type],
              let targetSpec = catalog[target.type],
              let port = sourceSpec.ports.outputs.first(where: { targetSpec.ports.inputs.contains($0) })
        else { return }

        recordGraphMutation()
        graph.edges[edgeIndex] = WorkflowEdge(
            id: original.id,
            source: original.source,
            target: targetID,
            sourceHandle: port,
            targetHandle: port
        )
        if hasCycle {
            graph.edges[edgeIndex] = original
            errorMessage = "该连线会产生循环，已恢复原连线"
        }
    }

    func undoGraphChange() {
        guard let previous = undoStack.popLast() else { return }
        redoStack.append(graph)
        graph = previous
        if let selectedNodeID, !graph.nodes.contains(where: { $0.id == selectedNodeID }) {
            self.selectedNodeID = nil
        }
        statusMessage = "已撤销工作流更改"
    }

    func redoGraphChange() {
        guard let next = redoStack.popLast() else { return }
        undoStack.append(graph)
        graph = next
        if let selectedNodeID, !graph.nodes.contains(where: { $0.id == selectedNodeID }) {
            self.selectedNodeID = nil
        }
        statusMessage = "已重做工作流更改"
    }

    private func recordGraphMutation() {
        if undoStack.last != graph { undoStack.append(graph) }
        if undoStack.count > 60 { undoStack.removeFirst(undoStack.count - 60) }
        redoStack.removeAll()
    }

    func save(apiClient: APIClient, preview: Bool) async -> Bool {
        if presentValidationIssue() { return false }

        isSaving = true
        errorMessage = nil
        statusMessage = nil
        defer { isSaving = false }

        var params = baseParams
        if editorMode == .workflow {
            params["workflow"] = graphForSaving.jsonValue
        } else {
            params.removeValue(forKey: "workflow")
        }
        let symbols = symbolsText
            .split(whereSeparator: { $0 == "," || $0 == "，" || $0.isNewline })
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        let workflowNotifyChannel = graph.nodes.reversed().first(where: { $0.type == "notify" })
            .flatMap { stringData($0, key: "channel") }
        let resolvedPrompt = editorMode == .workflow ? assembledPrompt : promptText.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedNotifyChannel = editorMode == .workflow ? workflowNotifyChannel : notifyChannel
        let schedule = resolvedSchedule
        let resolvedName = name.trimmingCharacters(in: .whitespacesAndNewlines)

        if preview {
            if editorMode == .workflow { graph = graphForSaving }
            baseParams = params
            statusMessage = "预览草稿已保存"
            savedDraft = currentDraft
            return true
        }

        do {
            let response: AutomationTask
            if editorMode == .workflow, let task {
                response = try await apiClient.request(
                    APIEndpoint.automation(task.id),
                    method: .patch,
                    body: AutomationWorkflowPatchRequest(
                        name: resolvedName,
                        description: description,
                        taskType: "workflow",
                        scheduleType: schedule.type,
                        scheduleValue: schedule.value,
                        planType: schedule.plan,
                        symbols: symbols,
                        enabled: enabled,
                        timezone: timezone,
                        prompt: resolvedPrompt,
                        notifyChannel: resolvedNotifyChannel?.isEmpty == false ? resolvedNotifyChannel : nil,
                        params: params
                    )
                )
            } else if editorMode == .workflow {
                response = try await apiClient.request(
                    APIEndpoint.automations,
                    method: .post,
                    body: AutomationWorkflowCreateRequest(
                        name: resolvedName,
                        description: description,
                        taskType: "workflow",
                        source: "workflow",
                        scheduleType: schedule.type,
                        scheduleValue: schedule.value,
                        planType: schedule.plan,
                        symbols: symbols,
                        enabled: enabled,
                        timezone: timezone,
                        prompt: resolvedPrompt,
                        notifyChannel: resolvedNotifyChannel?.isEmpty == false ? resolvedNotifyChannel : nil,
                        params: params
                    )
                )
            } else if let task {
                response = try await apiClient.request(
                    APIEndpoint.automation(task.id),
                    method: .patch,
                    body: AutomationPromptPatchRequest(
                        name: resolvedName,
                        description: description,
                        taskType: promptTaskType,
                        scheduleType: schedule.type,
                        scheduleValue: schedule.value,
                        planType: schedule.plan,
                        symbols: symbols,
                        enabled: enabled,
                        timezone: timezone,
                        prompt: resolvedPrompt,
                        notifyChannel: nullableChannel(resolvedNotifyChannel),
                        params: params
                    )
                )
            } else {
                response = try await apiClient.request(
                    APIEndpoint.automations,
                    method: .post,
                    body: AutomationPromptCreateRequest(
                        name: resolvedName,
                        description: description,
                        taskType: promptTaskType,
                        source: selectedTemplateID == nil ? "custom" : "template",
                        scheduleType: schedule.type,
                        scheduleValue: schedule.value,
                        planType: schedule.plan,
                        symbols: symbols,
                        enabled: enabled,
                        timezone: timezone,
                        prompt: resolvedPrompt,
                        notifyChannel: nullableChannel(resolvedNotifyChannel),
                        params: params.isEmpty ? nil : params
                    )
                )
            }
            self.task = response
            baseParams = response.params ?? params
            if editorMode == .workflow { graph = WorkflowGraph.decode(from: baseParams["workflow"]) ?? graphForSaving }
            statusMessage = "\(modeTitle)已保存 · v\(response.definitionVersion ?? 1)"
            savedDraft = currentDraft
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func run(apiClient: APIClient, preview: Bool) async {
        guard !hasUnsavedChanges else {
            errorMessage = "有未保存的更改，请先保存再运行，避免执行旧版本。"
            return
        }
        guard let task else {
            errorMessage = "请先保存工作流"
            return
        }
        isRunning = true
        errorMessage = nil
        defer { isRunning = false }
        if preview {
            statusMessage = "预览执行已启动，可在“执行结果”中查看"
            return
        }
        do {
            let response: AutomationRunStartResponse = try await apiClient.request(
                APIEndpoint.automationRun(task.id),
                method: .post
            )
            statusMessage = response.message
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func nodeTitle(_ type: String) -> String {
        if let label = catalog[type]?.label, !label.isEmpty { return label }
        return Self.nodeMetadata[type]?.title ?? type
    }

    func nodeHint(_ type: String) -> String { Self.nodeMetadata[type]?.hint ?? "工作流节点" }

    func nodeIcon(_ type: String) -> String { Self.nodeMetadata[type]?.icon ?? "square.grid.2x2" }

    func nodeSummary(_ node: WorkflowNode) -> String {
        switch node.type {
        case "product": return stringData(node, key: "symbol").isEmpty ? "选择产品" : stringData(node, key: "symbol")
        case "indicator":
            return indicatorSummary(node)
        case "trigger":
            let interval = stringData(node, key: "intervalSec")
            let limit = stringData(node, key: "dailyLimit")
            return "每 \(interval.isEmpty ? "300" : interval) 秒 · 每日 \(limit.isEmpty ? "3" : limit) 次"
        case "prompt": return stringData(node, key: "text").isEmpty ? "定义 AI 怎么汇报" : stringData(node, key: "text")
        case "output": return stringData(node, key: "format").capitalized
        case "notify": return channelTitle(stringData(node, key: "channel"))
        case "data_api": return stringData(node, key: "apiLabel").isEmpty ? "选择数据接口" : stringData(node, key: "apiLabel")
        case "data_factor": return stringData(node, key: "factorLabel").isEmpty ? "选择量化因子" : stringData(node, key: "factorLabel")
        case "data_script": return script(for: node)?.displayTitle ?? (stringData(node, key: "scriptKey").isEmpty ? "选择计算脚本" : stringData(node, key: "scriptKey"))
        case "watch": return script(for: node)?.displayTitle ?? (stringData(node, key: "scriptKey").isEmpty ? "持续监听指标" : stringData(node, key: "scriptKey"))
        default: return nodeHint(node.type)
        }
    }

    private func hydrateMetadata(_ task: AutomationTask?) {
        guard let task else { return }
        self.task = task
        name = task.name
        description = task.description ?? ""
        symbolsText = (task.symbols ?? []).joined(separator: ", ")
        scheduleType = task.scheduleType
        scheduleValue = task.scheduleValue
        planType = task.planType ?? (task.scheduleType == "none" ? "manual" : "repeat")
        timezone = task.timezone ?? "Asia/Shanghai"
        enabled = task.enabled
        editorMode = task.taskType.lowercased() == "workflow" || WorkflowGraph.decode(from: task.params?["workflow"]) != nil ? .workflow : .prompt
        promptText = task.prompt ?? ""
        promptTaskType = editorMode == .prompt ? task.taskType : "CUSTOM"
        notifyChannel = task.notifyChannel ?? ""
        baseParams = task.params ?? [:]
    }

    private func loadScriptLibrary(apiClient: APIClient) async {
        do {
            let response: WorkflowScriptLibraryResponse = try await apiClient.request(APIEndpoint.workflowScriptLibrary)
            scripts = response.scripts
            scriptLibraryUnavailable = false
        } catch {
            scripts = []
            scriptLibraryUnavailable = true
        }
    }

    private func promptDraftUpstream(for targetID: String) -> [[String: JSONValue]] {
        var queue = graph.edges.filter { $0.target == targetID }.map(\.source)
        var ancestorIDs: Set<String> = []
        while let current = queue.first {
            queue.removeFirst()
            guard ancestorIDs.insert(current).inserted else { continue }
            queue.append(contentsOf: graph.edges.filter { $0.target == current }.map(\.source))
        }
        return graph.nodes.compactMap { node in
            guard ancestorIDs.contains(node.id), node.type != "prompt", node.type != "output", node.type != "notify" else { return nil }
            var payload = node.data
            payload["type"] = .string(node.type)
            return payload
        }
    }

    private func loadCapabilityCatalog(apiClient: APIClient) async {
        var loaded: [WorkflowCapability] = []
        var failed = false
        for kind in ["data_api", "factor"] {
            do {
                let response: WorkflowCapabilityCatalogResponse = try await apiClient.request(APIEndpoint.workflowCapabilityCatalog(kind: kind))
                loaded.append(contentsOf: response.items)
            } catch {
                failed = true
            }
        }
        capabilities = loaded
        capabilityCatalogUnavailable = failed && loaded.isEmpty
    }

    private var firstSymbol: String? {
        let metadataSymbol = symbolsText
            .split(whereSeparator: { $0 == "," || $0 == "，" || $0.isNewline })
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .first(where: { !$0.isEmpty })
        if let metadataSymbol { return metadataSymbol }
        return graph.nodes
            .first(where: { $0.type == "product" })
            .flatMap { stringData($0, key: "symbol") }
            .flatMap { $0.isEmpty ? nil : $0 }
    }

    private func preferredOutput(in script: WorkflowScript) -> WorkflowScriptOutput? {
        script.outputs.first(where: { $0.role == "threshold" })
            ?? script.outputs.first(where: { $0.role == "state" })
            ?? script.outputs.first(where: { $0.role != "meta" })
    }

    private func defaultOperator(for output: WorkflowScriptOutput) -> String {
        if output.role == "state" { return "eq" }
        switch output.type {
        case "number", "integer": return "lte"
        case "bool", "boolean": return "truthy"
        case "string": return "contains"
        default: return "eq"
        }
    }

    private var resolvedSchedule: (type: String, value: String, plan: String) {
        if planType == "manual" { return ("none", "", "manual") }
        if planType == "once" {
            return ("daily", scheduleValue.isEmpty ? "18:00" : scheduleValue, "once")
        }
        let type = scheduleType == "none" ? "daily" : scheduleType
        let fallback = type == "cron" ? "0 8 * * *" : (type == "interval" ? "30m" : "18:00")
        return (type, scheduleValue.isEmpty ? fallback : scheduleValue, "repeat")
    }

    private func nullableChannel(_ value: String?) -> JSONValue {
        guard let value, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return .null }
        return .string(value)
    }

    private var assembledPrompt: String {
        var sections: [String] = []
        graph.nodes.filter { $0.type == "prompt" }.forEach { node in
            let value = stringData(node, key: "text").trimmingCharacters(in: .whitespacesAndNewlines)
            if !value.isEmpty { sections.append(value) }
        }
        graph.nodes.filter { $0.type == "output" }.forEach { node in
            let format = stringData(node, key: "format").isEmpty ? "markdown" : stringData(node, key: "format")
            sections.append("Output format: \(format)")
        }
        return sections.joined(separator: "\n\n")
    }

    private var hasCycle: Bool {
        let ids = Set(graph.nodes.map(\.id))
        var outgoing = Dictionary(uniqueKeysWithValues: ids.map { ($0, [String]()) })
        for edge in graph.edges where ids.contains(edge.source) && ids.contains(edge.target) {
            outgoing[edge.source, default: []].append(edge.target)
        }
        var visiting: Set<String> = []
        var visited: Set<String> = []
        func visit(_ id: String) -> Bool {
            if visiting.contains(id) { return true }
            if visited.contains(id) { return false }
            visiting.insert(id)
            for next in outgoing[id, default: []] where visit(next) { return true }
            visiting.remove(id)
            visited.insert(id)
            return false
        }
        return ids.contains(where: visit)
    }

    private func defaultData(for type: String) -> [String: JSONValue] {
        switch type {
        case "product": return ["symbol": .string(symbolsText.components(separatedBy: ",").first?.trimmingCharacters(in: .whitespaces) ?? "")]
        case "indicator": return ["field": .string("boll_pos"), "op": .string("eq"), "value": .string("lower")]
        case "trigger": return ["intervalSec": .number(300), "dailyLimit": .number(3), "offHours": .bool(false), "cooldownSec": .number(1800)]
        case "prompt": return ["text": .string("请根据上游数据输出简洁、可核对的投资监控结论。")]
        case "output": return ["format": .string("markdown"), "supplement": .string("")]
        case "notify": return ["channel": .string("dingtalk")]
        case "data_api": return ["apiKey": .string(""), "apiLabel": .string(""), "endpoint": .string(""), "method": .string("GET"), "params": .object([:])]
        case "data_factor": return ["factorKey": .string(""), "factorLabel": .string(""), "symbol": .string(firstSymbol ?? "")]
        case "data_script": return ["scriptKey": .string(""), "params": .object([:])]
        case "watch": return ["scriptKey": .string(""), "intervalSec": .number(300), "dailyLimit": .number(3), "action": .string("trigger_run")]
        default: return [:]
        }
    }

    private func channelTitle(_ value: String) -> String {
        ["wechat": "微信", "feishu": "飞书", "dingtalk": "钉钉", "email": "邮件", "qq": "QQ", "telegram": "Telegram"][value] ?? (value.isEmpty ? "选择通知渠道" : value)
    }

    private static let nodeMetadata: [String: (title: String, hint: String, icon: String)] = [
        "product": ("产品", "选一只产品来监控", "diamond"),
        "indicator": ("指标", "选指标、设条件", "slider.horizontal.3"),
        "trigger": ("触发", "设检查频率", "clock"),
        "data_api": ("数据接口", "取行情、估值、财报数据", "arrow.left.arrow.right"),
        "data_factor": ("数据因子", "取因子数据", "function"),
        "data_script": ("计算引擎", "用脚本算出指标", "command"),
        "watch": ("监听器", "盯住指标，命中就提醒", "scope"),
        "prompt": ("Harness", "定义 AI 怎么汇报", "pencil"),
        "output": ("输出", "生成 Markdown 或 HTML 报告", "doc.text"),
        "notify": ("通知", "推送到已配置渠道", "bell"),
        "gate": ("判定闸门", "仅在条件成立时放行", "switch.2"),
        "branch": ("分支", "按条件选择路径", "arrow.triangle.branch"),
    ]

    private static let fallbackCatalog: [String: WorkflowNodeSpec] = {
        func spec(_ category: String, _ singleton: Bool, _ palette: Bool, _ inputs: [String], _ outputs: [String], _ accepts: [String], label: String? = nil) -> WorkflowNodeSpec {
            WorkflowNodeSpec(label: label, labelEn: nil, category: category, singleton: singleton, palette: palette, ports: WorkflowNodePorts(inputs: inputs, outputs: outputs), acceptsFrom: accepts)
        }
        return [
            "prompt": spec("harness", true, true, ["dataset", "factor"], ["text"], ["data_api", "data_factor", "data_script", "gate", "watch", "branch", "trigger"]),
            "data_api": spec("material", false, true, [], ["dataset"], []),
            "data_factor": spec("material", false, true, [], ["factor"], []),
            "data_script": spec("sentinel", false, true, ["dataset"], ["dataset"], ["data_script", "gate", "watch"]),
            "gate": spec("sentinel", false, false, ["dataset", "factor"], ["dataset", "text"], ["data_script", "gate", "data_api", "data_factor"]),
            "watch": spec("sentinel", false, true, ["dataset"], ["dataset", "text"], []),
            "branch": spec("harness", false, false, ["dataset", "factor"], ["dataset", "text"], ["data_script", "gate", "watch", "data_api", "data_factor"]),
            "output": spec("sink", true, true, ["text"], ["report"], ["prompt"]),
            "notify": spec("sink", false, true, ["text", "report"], [], ["prompt", "output", "gate", "watch"]),
            "product": spec("material", false, true, [], ["dataset"], [], label: "产品"),
            "indicator": spec("material", false, true, ["dataset"], ["dataset"], ["product"], label: "指标"),
            "trigger": spec("material", false, true, ["dataset"], ["dataset"], ["indicator"], label: "触发"),
        ]
    }()

    private static let newGraph = WorkflowGraph(
        version: 1,
        mode: "workflow",
        graphSchemaVersion: 2,
        inputs: [:],
        nodes: [
            WorkflowNode(id: "wf-prompt", type: "prompt", position: WorkflowPoint(x: 250, y: 160), data: ["text": .string("")]),
        ],
        edges: []
    )

    private static let previewGraph = WorkflowGraph(
        version: 1,
        mode: "workflow",
        graphSchemaVersion: 2,
        inputs: [:],
        nodes: [
            WorkflowNode(id: "wf-product", type: "product", position: WorkflowPoint(x: 30, y: 38), data: ["symbol": .string("03330.HK")]),
            WorkflowNode(id: "wf-indicator", type: "indicator", position: WorkflowPoint(x: 210, y: 116), data: ["field": .string("boll_pos"), "op": .string("eq"), "value": .string("lower")]),
            WorkflowNode(id: "wf-trigger", type: "trigger", position: WorkflowPoint(x: 30, y: 245), data: ["intervalSec": .number(60), "dailyLimit": .number(3), "offHours": .bool(false)]),
            WorkflowNode(id: "wf-prompt", type: "prompt", position: WorkflowPoint(x: 215, y: 340), data: ["text": .string("监控对象、03330.HK。指标条件命中时核对当前读数并输出结论。")]),
            WorkflowNode(id: "wf-output", type: "output", position: WorkflowPoint(x: 400, y: 252), data: ["format": .string("markdown"), "supplement": .string("")]),
            WorkflowNode(id: "wf-notify", type: "notify", position: WorkflowPoint(x: 535, y: 400), data: ["channel": .string("dingtalk")]),
        ],
        edges: [
            WorkflowEdge(id: "edge-product-indicator", source: "wf-product", target: "wf-indicator", sourceHandle: "dataset", targetHandle: "dataset"),
            WorkflowEdge(id: "edge-indicator-trigger", source: "wf-indicator", target: "wf-trigger", sourceHandle: "dataset", targetHandle: "dataset"),
            WorkflowEdge(id: "edge-trigger-prompt", source: "wf-trigger", target: "wf-prompt", sourceHandle: "dataset", targetHandle: "dataset"),
            WorkflowEdge(id: "edge-prompt-output", source: "wf-prompt", target: "wf-output", sourceHandle: "text", targetHandle: "text"),
            WorkflowEdge(id: "edge-output-notify", source: "wf-output", target: "wf-notify", sourceHandle: "report", targetHandle: "report"),
        ]
    )

    private static let previewScripts = [
        WorkflowScript(
            scriptKey: "market_quote",
            title: "实时行情",
            titleEn: "Live quote",
            description: "查询单标的实时价格、涨跌额与涨跌幅。",
            paramsSchema: .object([
                "type": .string("object"),
                "required": .array([.string("symbol")]),
                "properties": .object([
                    "symbol": .object(["type": .string("string"), "title": .string("证券代码"), "format": .string("security")]),
                    "market": .object(["type": .string("string"), "title": .string("市场"), "enum": .array([.string("A"), .string("HK"), .string("US")]), "enumNames": .array([.string("A股"), .string("港股"), .string("美股")])]),
                ]),
            ]),
            outputs: [
                WorkflowScriptOutput(path: "last", type: "number", label: "最新价", unit: "报价币种", example: .number(12.46)),
                WorkflowScriptOutput(path: "prev_close", type: "number", label: "昨收价", unit: "报价币种", example: .number(12.61), role: "base"),
                WorkflowScriptOutput(path: "change_percent", type: "number", label: "涨跌幅", unit: "%", example: .number(-1.19)),
            ]
        ),
        WorkflowScript(
            scriptKey: "tech_snapshot",
            title: "技术指标快照",
            titleEn: "Technical snapshot",
            description: "覆盖均线、量能、MACD、KDJ、RSI 与 BOLL。",
            paramsSchema: .object([
                "type": .string("object"),
                "required": .array([.string("symbol")]),
                "properties": .object([
                    "symbol": .object(["type": .string("string"), "title": .string("证券代码"), "format": .string("security")]),
                    "days": .object(["type": .string("integer"), "title": .string("交易日数"), "default": .number(120)]),
                ]),
            ]),
            outputs: [
                WorkflowScriptOutput(path: "last", type: "number", label: "最新价", unit: "报价币种", example: .number(12.46)),
                WorkflowScriptOutput(path: "ma20", type: "number", label: "二十日均线", unit: "报价币种", example: .number(12.72), role: "base"),
                WorkflowScriptOutput(path: "boll_pos", type: "string", label: "布林位置", example: .string("lower"), role: "state"),
            ]
        ),
        WorkflowScript(
            scriptKey: "metals_snapshot",
            title: "贵金属指标快照",
            titleEn: "Precious metals snapshot",
            description: "读取伦敦金银、金银比、沪伦价差与 ETF 持仓。",
            paramsSchema: .object([
                "type": .string("object"),
                "required": .array([.string("symbol")]),
                "properties": .object([
                    "symbol": .object(["type": .string("string"), "title": .string("金属品种"), "enum": .array([.string("XAUUSD"), .string("XAGUSD")]), "enumNames": .array([.string("伦敦金"), .string("伦敦银")])]),
                ]),
            ]),
            outputs: [
                WorkflowScriptOutput(path: "xau_usd", type: "number", label: "伦敦金现价", unit: "USD/oz", example: .number(4_149.74)),
                WorkflowScriptOutput(path: "xau_change_percent", type: "number", label: "伦敦金涨跌幅", unit: "%", example: .number(-0.77)),
                WorkflowScriptOutput(path: "gsr", type: "number", label: "实时金银比", unit: "倍", example: .number(69.03)),
            ]
        ),
    ]

    private static let previewCapabilities = [
        WorkflowCapability(
            key: "data_api:GET:/api/v1/realtime/quotes",
            kind: "data_api",
            title: "实时行情批量查询",
            path: "/api/v1/realtime/quotes",
            method: "GET",
            freshness: "T+0",
            source: "fin-data",
            tags: ["quotes", "realtime"]
        ),
        WorkflowCapability(
            key: "data_api:GET:/api/v1/stock/daily",
            kind: "data_api",
            title: "股票历史行情",
            path: "/api/v1/stock/daily",
            method: "GET",
            freshness: "T+1",
            source: "fin-data",
            tags: ["stock", "history"]
        ),
        WorkflowCapability(
            key: "factor:rsi",
            kind: "factor",
            title: "RSI 相对强弱指标",
            factorKey: "rsi",
            screenable: false,
            category: "technical",
            freshness: "T+1",
            source: "factor_catalog",
            windows: ["14d"],
            units: [""] ,
            outputFields: [WorkflowScriptOutput(path: "rsi", type: "number", label: "RSI")]
        ),
        WorkflowCapability(
            key: "factor:volume_ratio",
            kind: "factor",
            title: "量比",
            factorKey: "volume_ratio",
            screenable: true,
            category: "market",
            freshness: "T+0",
            source: "screen_spec",
            ops: ["gte", "lte"],
            windows: ["1d"],
            units: ["倍"],
            outputFields: [WorkflowScriptOutput(path: "volume_ratio", type: "number", label: "量比", unit: "倍")]
        ),
        WorkflowCapability(
            key: "factor:roe_ttm",
            kind: "factor",
            title: "ROE（TTM）",
            factorKey: "roe_ttm",
            screenable: true,
            category: "fundamental",
            freshness: "T+1",
            source: "factor_catalog",
            ops: ["gte", "lte"],
            windows: ["quarterly"],
            units: ["%"],
            outputFields: [WorkflowScriptOutput(path: "roe_ttm", type: "number", label: "ROE", unit: "%")]
        ),
    ]
}
