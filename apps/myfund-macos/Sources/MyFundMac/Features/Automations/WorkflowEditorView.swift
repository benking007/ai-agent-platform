import SwiftUI

struct WorkflowEditorView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model: WorkflowEditorViewModel
    @State private var confirmSave = false
    @State private var confirmRun = false
    @State private var confirmDiscard = false

    init(task: AutomationTask?) {
        _model = StateObject(wrappedValue: WorkflowEditorViewModel(task: task))
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()

            if model.isLoading {
                LoadingOverlay(title: "正在读取自动化定义…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if model.editorMode == .prompt {
                PromptAutomationEditor(model: model) { confirmRun = true }
            } else {
                HStack(spacing: 0) {
                    WorkflowCanvasView(model: model) { confirmRun = true }
                    Divider()
                    WorkflowEditorSidebar(model: model)
                        .frame(width: 292)
                }
            }

            if let error = model.errorMessage {
                HStack(spacing: 9) {
                    Image(systemName: "exclamationmark.triangle.fill")
                    Text(error).lineLimit(2)
                    Spacer()
                    Button { model.errorMessage = nil } label: { Image(systemName: "xmark") }
                        .buttonStyle(.plain)
                }
                .font(.caption)
                .foregroundStyle(MyFundPalette.marketUp)
                .padding(.horizontal, 18)
                .frame(minHeight: 38)
                .background(MyFundPalette.marketUp.opacity(0.06))
            } else if let message = model.statusMessage {
                HStack(spacing: 9) {
                    Image(systemName: "checkmark.circle.fill")
                    Text(message)
                    Spacer()
                }
                .font(.caption)
                .foregroundStyle(MyFundPalette.success)
                .padding(.horizontal, 18)
                .frame(height: 36)
                .background(MyFundPalette.success.opacity(0.06))
            }
        }
        .frame(minWidth: 1040, idealWidth: 1160, minHeight: 680, idealHeight: 750)
        .background(MyFundPalette.appBackground)
        .interactiveDismissDisabled(model.requiresDiscardConfirmation || model.isSaving || model.isRunning)
        .alert("放弃未保存的更改？", isPresented: $confirmDiscard) {
            Button("继续编辑", role: .cancel) {}
            Button("放弃更改", role: .destructive) { dismiss() }
        } message: {
            Text("当前修改尚未保存，退出后将无法恢复。")
        }
        .task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        .onChange(of: model.validationMessage) { _, _ in model.refreshPresentedValidationIssue() }
        .task(id: model.statusMessage) {
            guard let message = model.statusMessage else { return }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            if model.statusMessage == message { model.statusMessage = nil }
        }
        .alert(model.isNew ? "创建自动化？" : "保存\(model.modeTitle)更改？", isPresented: $confirmSave) {
            Button("取消", role: .cancel) {}
            Button(model.isNew ? "创建" : "保存") {
                Task { _ = await model.save(apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: {
            Text(model.saveConfirmationMessage)
        }
        .alert("立即执行该自动化？", isPresented: $confirmRun) {
            Button("取消", role: .cancel) {}
            Button("执行") {
                Task { await model.run(apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: {
            Text("执行会调用已配置的数据与 Agent，可能消耗点数；本次仅运行一次。")
        }
    }

    private var header: some View {
        HStack(spacing: 18) {
            HStack(spacing: 6) {
                modeButton(.workflow, title: "用工作流创建", icon: "point.3.connected.trianglepath.dotted")
                modeButton(.prompt, title: "用提示词创建", icon: "text.cursor")
                Text(model.isNew ? "新建自动化" : "编辑自动化")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .padding(.leading, 4)
                if !model.isNew && model.hasUnsavedChanges {
                    Text("未保存").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                }
            }

            Spacer()

            if model.isSaving {
                ProgressView().controlSize(.small)
            }
            Button("取消") {
                if model.requiresDiscardConfirmation { confirmDiscard = true }
                else { dismiss() }
            }
                .buttonStyle(SecondaryActionButtonStyle())
                .disabled(model.isSaving || model.isRunning)
            Button(model.isNew ? "创建" : "保存") {
                if !model.presentValidationIssue() { confirmSave = true }
            }
            .buttonStyle(PrimaryActionButtonStyle())
            .disabled(model.isSaving || model.isRunning || model.isLoading)
        }
        .padding(.horizontal, 20)
        .frame(height: 62)
        .background(MyFundPalette.surface)
    }

    private func modeButton(_ mode: AutomationEditorMode, title: String, icon: String) -> some View {
        let selected = model.editorMode == mode
        return Button {
            model.selectMode(mode)
        } label: {
            Label(title, systemImage: icon)
                .font(.system(size: 12.5, weight: selected ? .semibold : .medium))
                .foregroundStyle(selected ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .padding(.horizontal, 13)
                .frame(height: 34)
                .background(selected ? MyFundPalette.action : Color.clear, in: Capsule())
        }
        .buttonStyle(.plain)
        .disabled(model.isSaving)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

private struct PromptAutomationEditor: View {
    @ObservedObject var model: WorkflowEditorViewModel
    let requestRun: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    HStack(alignment: .top, spacing: 16) {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("任务提示词")
                                .font(.system(size: 25, weight: .semibold))
                            Text("告诉 myfund 要做什么、如何核验数据，以及最终交付什么。")
                                .font(.system(size: 13))
                                .foregroundStyle(MyFundPalette.secondaryText)
                        }
                        Spacer()
                        Button {
                            requestRun()
                        } label: {
                            HStack(spacing: 7) {
                                if model.isRunning { ProgressView().controlSize(.mini) }
                                else { Image(systemName: "play.fill") }
                                Text("运行")
                            }
                        }
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(!model.canRun)
                        .help(model.isNew ? "请先保存自动化" : (model.hasUnsavedChanges ? "请先保存更改再运行" : "手动执行一次"))
                    }

                    VStack(alignment: .leading, spacing: 11) {
                        HStack {
                            VStack(alignment: .leading, spacing: 3) {
                                Text("从模板开始")
                                    .font(.system(size: 13.5, weight: .semibold))
                                Text("模板只填充草稿，所有内容仍可自由修改。")
                                    .font(.caption)
                                    .foregroundStyle(MyFundPalette.tertiaryText)
                            }
                            Spacer()
                            if model.selectedTemplateID != nil {
                                Button("清除选择") { model.applyTemplate(nil) }
                                    .buttonStyle(.plain)
                                    .font(.caption)
                                    .foregroundStyle(MyFundPalette.secondaryText)
                            }
                        }

                        HStack(spacing: 10) {
                            ForEach(WorkflowEditorViewModel.promptTemplates) { template in
                                PromptTemplateCard(
                                    template: template,
                                    selected: model.selectedTemplateID == template.id,
                                    action: { model.applyTemplate(template) }
                                )
                            }
                        }
                    }
                    .padding(16)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }

                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Label("指令正文", systemImage: "text.alignleft")
                                .font(.system(size: 13.5, weight: .semibold))
                            Spacer()
                            Text("\(model.promptText.count) 字")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }

                        TextEditor(text: $model.promptText)
                            .font(.system(size: 14.5))
                            .lineSpacing(5)
                            .scrollContentBackground(.hidden)
                            .padding(14)
                            .frame(minHeight: 330)
                            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                            .overlay {
                                RoundedRectangle(cornerRadius: 11)
                                    .stroke(model.promptText.isEmpty ? MyFundPalette.separator : Color.primary.opacity(0.15))
                            }
                            .overlay(alignment: .topLeading) {
                                if model.promptText.isEmpty {
                                    Text("例如：每天收盘后检查我的自选股，找出放量突破 20 日新高的标的……")
                                        .font(.system(size: 14))
                                        .foregroundStyle(MyFundPalette.tertiaryText)
                                        .padding(.horizontal, 19)
                                        .padding(.vertical, 21)
                                        .allowsHitTesting(false)
                                }
                            }

                        HStack(spacing: 16) {
                            Label("写清数据时间与口径", systemImage: "checkmark.circle")
                            Label("区分事实与判断", systemImage: "checkmark.circle")
                            Label("约定输出格式", systemImage: "checkmark.circle")
                        }
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    .padding(18)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
                }
                .padding(28)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(MyFundPalette.appBackground)

            Divider()
            PromptAutomationSidebar(model: model)
                .frame(width: 292)
        }
    }
}

private struct PromptTemplateCard: View {
    let template: AutomationPromptTemplate
    let selected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text(template.title)
                        .font(.system(size: 12.5, weight: .semibold))
                        .lineLimit(1)
                    Spacer()
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(selected ? MyFundPalette.success : MyFundPalette.tertiaryText)
                }
                Text(template.subtitle)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(2)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(12)
            .frame(maxWidth: .infinity, minHeight: 70, alignment: .topLeading)
            .background(selected ? MyFundPalette.action.opacity(0.06) : MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
            .overlay {
                RoundedRectangle(cornerRadius: 9)
                    .stroke(selected ? MyFundPalette.action.opacity(0.55) : Color.clear)
            }
        }
        .buttonStyle(.plain)
    }
}

private struct PromptAutomationSidebar: View {
    @ObservedObject var model: WorkflowEditorViewModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 5) {
                    Text("任务设置")
                        .font(MyFundTypography.cardTitle)
                    Text("名称、执行计划与通知会和提示词一起保存。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }

                editorField("名称", text: $model.name, prompt: "自动化名称")
                editorField("说明", text: $model.description, prompt: "这项任务解决什么问题")
                WorkflowSecurityField(title: "标的", value: $model.symbolsText, multiple: true)

                Divider()

                VStack(alignment: .leading, spacing: 10) {
                    Label("执行计划", systemImage: "calendar.badge.clock")
                        .font(.system(size: 13.5, weight: .semibold))

                    Text("执行方式")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    Picker("", selection: planBinding) {
                        Text("不自动执行").tag("manual")
                        Text("重复执行").tag("repeat")
                        Text("单次执行").tag("once")
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)

                    if model.planType == "repeat" {
                        Picker("频率", selection: scheduleTypeBinding) {
                            Text("每天").tag("daily")
                            Text("按间隔").tag("interval")
                            Text("Cron").tag("cron")
                        }
                        .pickerStyle(.menu)
                    }

                    if model.planType != "manual" {
                        editorField(scheduleValueTitle, text: $model.scheduleValue, prompt: scheduleValuePrompt)
                    }

                    Text(model.scheduleSummary)
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 7)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
                }

                Divider()

                VStack(alignment: .leading, spacing: 10) {
                    Label("通知与区域", systemImage: "bell")
                        .font(.system(size: 13.5, weight: .semibold))
                    Picker("通知渠道", selection: $model.notifyChannel) {
                        Text("不通知").tag("")
                        Text("微信").tag("wechat")
                        Text("飞书").tag("feishu")
                        Text("钉钉").tag("dingtalk")
                        Text("邮件").tag("email")
                        Text("QQ").tag("qq")
                        Text("Telegram").tag("telegram")
                    }
                    Picker("时区", selection: $model.timezone) {
                        Text("Asia/Shanghai").tag("Asia/Shanghai")
                        Text("Asia/Hong_Kong").tag("Asia/Hong_Kong")
                        Text("America/New_York").tag("America/New_York")
                    }
                }

                Divider()

                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("启用任务")
                            .font(.system(size: 12.5, weight: .semibold))
                        Text(model.enabled ? "保存后参与调度" : "仅保存配置")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    Toggle("", isOn: $model.enabled)
                        .labelsHidden()
                        .toggleStyle(.switch)
                        .tint(MyFundPalette.action)
                        .controlSize(.mini)
                }
            }
            .padding(17)
        }
        .background(MyFundPalette.surface)
    }

    private var planBinding: Binding<String> {
        Binding(get: { model.planType }, set: { model.updatePlanType($0) })
    }

    private var scheduleTypeBinding: Binding<String> {
        Binding(get: { model.scheduleType }, set: { model.updateScheduleType($0) })
    }

    private var scheduleValueTitle: String {
        if model.planType == "once" || model.scheduleType == "daily" { return "执行时间" }
        if model.scheduleType == "interval" { return "执行间隔" }
        return "Cron 表达式"
    }

    private var scheduleValuePrompt: String {
        if model.planType == "once" || model.scheduleType == "daily" { return "18:00" }
        if model.scheduleType == "interval" { return "30m / 1h" }
        return "0 8 * * *"
    }

    private func editorField(_ label: String, text: Binding<String>, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: text)
                .textFieldStyle(.plain)
                .font(.system(size: 12))
                .padding(.horizontal, 9)
                .frame(height: 31)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
        }
    }
}

private struct WorkflowCanvasView: View {
    @ObservedObject var model: WorkflowEditorViewModel
    let requestRun: () -> Void
    @State private var zoom: CGFloat = 1
    @State private var panOffset: CGSize = .zero
    @State private var panOrigin: CGSize?
    @State private var connectionDraft: WorkflowConnectionDraft?
    @State private var selectedEdgeID: String?
    @State private var magnificationOrigin: WorkflowMagnificationOrigin?
    @State private var isMovingNode = false
    @FocusState private var canvasFocused: Bool

    private let nodeSize = CGSize(width: 184, height: 86)
    private let coordinateSpaceName = "workflow-canvas-viewport"

    var body: some View {
        GeometryReader { proxy in
            ZStack(alignment: .topLeading) {
                InfiniteWorkflowGrid(zoom: zoom, panOffset: panOffset)
                    .contentShape(Rectangle())
                    .gesture(canvasPanGesture())
                    .onTapGesture { clearSelection() }

                WorkflowEdgeCanvas(
                    nodes: model.graph.nodes,
                    edges: model.graph.edges,
                    viewportSize: proxy.size,
                    zoom: zoom,
                    panOffset: panOffset,
                    selectedEdgeID: selectedEdgeID,
                    connectionDraft: connectionDraft
                )
                .allowsHitTesting(false)

                ForEach(model.graph.edges) { edge in
                    if connectionDraft?.replacingEdgeID != edge.id,
                       let endpoints = edgeEndpoints(edge) {
                        WorkflowEdgeHitTarget(
                            start: worldPointToViewport(endpoints.start),
                            end: worldPointToViewport(endpoints.end),
                            selected: selectedEdgeID == edge.id,
                            select: {
                                selectedEdgeID = edge.id
                                model.selectNode(nil)
                                canvasFocused = true
                            },
                            delete: { deleteEdge(edge.id) }
                        )
                    }
                }

                ForEach(model.graph.nodes) { node in
                    let screenOrigin = worldPointToViewport(CGPoint(x: node.position.x, y: node.position.y))
                    WorkflowNodeCard(
                        node: node,
                        title: model.nodeTitle(node.type),
                        summary: model.nodeSummary(node),
                        icon: model.nodeIcon(node.type),
                        selected: model.selectedNodeID == node.id,
                        validation: model.nodeValidation(node),
                        scale: zoom,
                        canStartConnection: !model.validTargets(from: node).isEmpty,
                        connectionCandidate: connectionTargetIDs.contains(node.id),
                        connectionHovered: connectionDraft?.targetID == node.id,
                        beginMove: {
                            isMovingNode = true
                            selectedEdgeID = nil
                            model.beginNodeMove()
                        },
                        endMove: { isMovingNode = false },
                        move: { model.moveNode(node.id, to: $0) },
                        select: {
                            if let sourceID = connectionDraft?.sourceID, connectionTargetIDs.contains(node.id) {
                                finishConnection(from: sourceID, viewportPoint: worldPointToViewport(CGPoint(x: node.position.x, y: node.position.y + nodeSize.height / 2)))
                                return
                            }
                            selectedEdgeID = nil
                            model.selectNode(node.id)
                            canvasFocused = true
                            if !isMovingNode { revealNode(node.id, in: proxy.size) }
                        },
                        connectionChanged: { point in
                            updateConnection(from: node.id, viewportPoint: point)
                        },
                        connectionEnded: { point in
                            finishConnection(from: node.id, viewportPoint: point)
                        },
                        connectionTapped: { tapPort(node) }
                    )
                    .scaleEffect(zoom, anchor: .topLeading)
                    .offset(x: screenOrigin.x, y: screenOrigin.y)
                }

                if let selectedEdge = selectedEdge,
                   let endpoints = edgeEndpoints(selectedEdge) {
                    selectedEdgeOverlay(
                        selectedEdge,
                        start: worldPointToViewport(endpoints.start),
                        end: worldPointToViewport(endpoints.end)
                    )
                }

                if model.graph.nodes.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "point.3.connected.trianglepath.dotted")
                            .font(.system(size: 28, weight: .light))
                        Text("从右侧节点库添加节点，开始设计工作流")
                            .font(.system(size: 13, weight: .medium))
                    }
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .frame(width: proxy.size.width, height: 440)
                    .allowsHitTesting(false)
                }
            }
            .coordinateSpace(name: coordinateSpaceName)
            .clipped()
            .background(MyFundPalette.appBackground)
            .background {
                WorkflowCanvasScrollCapture { delta, point, zooming in
                    guard connectionDraft == nil, !isMovingNode else { return }
                    if zooming {
                        let next = viewport.zoomed(to: zoom * exp(delta.height * 0.01), at: point)
                        zoom = next.zoom
                        panOffset = next.offset
                    } else {
                        panOffset.width += delta.width
                        panOffset.height += delta.height
                    }
                }
            }
            .focusable()
            .focusEffectDisabled()
            .focused($canvasFocused)
            .onDeleteCommand {
                if let selectedEdgeID { deleteEdge(selectedEdgeID) }
                else if model.selectedNodeID != nil { model.deleteSelectedNode() }
            }
            .onKeyPress(.escape) {
                guard connectionDraft != nil || selectedEdgeID != nil else { return .ignored }
                connectionDraft = nil
                selectedEdgeID = nil
                return .handled
            }
            .onKeyPress(keys: [.upArrow, .downArrow, .leftArrow, .rightArrow], phases: [.down, .repeat]) { press in
                guard canvasFocused, press.modifiers.isEmpty, connectionDraft == nil else { return .ignored }
                switch press.key {
                case .upArrow: panOffset.height += 80
                case .downArrow: panOffset.height -= 80
                case .leftArrow: panOffset.width += 80
                case .rightArrow: panOffset.width -= 80
                default: return .ignored
                }
                return .handled
            }
            .simultaneousGesture(magnificationGesture(viewportSize: proxy.size))
            .onAppear {
                DispatchQueue.main.async { fitGraph(in: proxy.size, animated: false) }
            }
            .onChange(of: model.graph.edges) { _, edges in
                if let selectedEdgeID, !edges.contains(where: { $0.id == selectedEdgeID }) {
                    self.selectedEdgeID = nil
                }
            }
            .onChange(of: model.selectedNodeID) { _, nodeID in
                guard let nodeID, !isMovingNode, connectionDraft == nil else { return }
                selectedEdgeID = nil
                revealNode(nodeID, in: proxy.size)
            }
            .overlay(alignment: .topTrailing) {
                Button {
                    requestRun()
                } label: {
                    HStack(spacing: 7) {
                        if model.isRunning { ProgressView().controlSize(.mini) }
                        else { Image(systemName: "play.fill") }
                        Text("运行")
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(!model.canRun)
                .padding(16)
                .help(model.isNew ? "请先保存工作流" : (model.hasUnsavedChanges ? "请先保存更改再运行" : "手动执行一次"))
            }
            .overlay(alignment: .bottomLeading) {
                HStack(spacing: 0) {
                    canvasControl("arrow.uturn.backward", disabled: !model.canUndo, help: "撤销（⌘Z）") {
                        model.undoGraphChange()
                    }
                    .keyboardShortcut("z", modifiers: .command)
                    canvasControl("arrow.uturn.forward", disabled: !model.canRedo, help: "重做（⇧⌘Z）") {
                        model.redoGraphChange()
                    }
                    .keyboardShortcut("z", modifiers: [.command, .shift])
                    Divider().frame(height: 26)
                    canvasControl("plus.magnifyingglass", help: "放大") {
                        setZoom(min(3, zoom + 0.1), viewportSize: proxy.size)
                    }
                    Divider().frame(height: 26)
                    canvasControl("minus.magnifyingglass", help: "缩小") {
                        setZoom(max(0.05, zoom - 0.1), viewportSize: proxy.size)
                    }
                    Divider().frame(height: 26)
                    canvasControl("arrow.up.left.and.arrow.down.right", help: "显示全部节点") {
                        fitGraph(in: proxy.size, animated: true)
                    }
                    Menu {
                        Button("向上移动视口") { panOffset.height += 120 }
                        Button("向下移动视口") { panOffset.height -= 120 }
                        Button("向左移动视口") { panOffset.width += 120 }
                        Button("向右移动视口") { panOffset.width -= 120 }
                    } label: {
                        Image(systemName: "arrow.up.and.down.and.arrow.left.and.right")
                            .font(.system(size: 12, weight: .medium))
                            .frame(width: 28, height: 28)
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    .help("移动画布：拖动空白区域、滚轮或方向键")
                    .accessibilityLabel("移动画布")
                    Button { setZoom(1, viewportSize: proxy.size) } label: {
                        Text("\(Int((zoom * 100).rounded()))%")
                            .font(.system(size: 11, weight: .regular, design: .monospaced))
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .frame(width: 46, height: 28)
                    }
                    .buttonStyle(.plain)
                    .help("恢复 100% 缩放")
                    .accessibilityLabel("恢复 100% 缩放，当前 \(Int((zoom * 100).rounded()))%")
                    if connectionDraft != nil {
                        Text("点击绿色节点连接 · Esc 取消")
                            .font(.caption).foregroundStyle(MyFundPalette.secondaryText).padding(.horizontal, 9)
                    } else if let selectedEdge {
                        Divider().frame(height: 26)
                        Label("拖动蓝色端点可重连", systemImage: "point.topleft.down.to.point.bottomright.curvepath")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .padding(.horizontal, 9)
                        if let source = model.graph.nodes.first(where: { $0.id == selectedEdge.source }) {
                            Menu("改连到…") {
                                ForEach(model.validTargets(from: source, excludingEdgeID: selectedEdge.id).filter { $0.id != selectedEdge.target }) { target in
                                    Button("\(model.nodeTitle(target.type))：\(model.nodeSummary(target))") {
                                        model.reconnectEdge(selectedEdge.id, to: target.id)
                                        connectionDraft = nil
                                    }
                                }
                            }
                            .menuStyle(.borderlessButton)
                            .fixedSize()
                            .disabled(model.validTargets(from: source, excludingEdgeID: selectedEdge.id).allSatisfy { $0.id == selectedEdge.target })
                            .help("选择新目标，保留连线身份；支持撤销")
                        }
                        canvasControl("trash", help: "删除已选连线（Delete）") {
                            deleteEdge(selectedEdge.id)
                        }
                    }
                }
                .padding(4)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 9))
                .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                .padding(16)
            }
        }
    }

    private var connectionTargetIDs: Set<String> {
        guard let sourceID = connectionDraft?.sourceID,
              let source = model.graph.nodes.first(where: { $0.id == sourceID })
        else { return [] }
        return Set(model.validTargets(from: source, excludingEdgeID: connectionDraft?.replacingEdgeID).map(\.id))
    }

    private var selectedEdge: WorkflowEdge? {
        guard let selectedEdgeID else { return nil }
        return model.graph.edges.first(where: { $0.id == selectedEdgeID })
    }

    private func canvasPanGesture() -> some Gesture {
        DragGesture(minimumDistance: 2, coordinateSpace: .named(coordinateSpaceName))
            .onChanged { value in
                if panOrigin == nil { panOrigin = panOffset }
                guard let origin = panOrigin else { return }
                panOffset = CGSize(
                    width: origin.width + value.translation.width,
                    height: origin.height + value.translation.height
                )
            }
            .onEnded { _ in panOrigin = nil }
    }

    private func magnificationGesture(viewportSize: CGSize) -> some Gesture {
        MagnifyGesture(minimumScaleDelta: 0.005)
            .onChanged { value in
                if magnificationOrigin == nil {
                    let anchor = CGPoint(
                        x: value.startAnchor.x * viewportSize.width,
                        y: value.startAnchor.y * viewportSize.height
                    )
                    magnificationOrigin = WorkflowMagnificationOrigin(
                        zoom: zoom,
                        panOffset: panOffset,
                        anchor: anchor,
                        worldAnchor: viewportPointToWorld(anchor)
                    )
                }
                guard let origin = magnificationOrigin else { return }
                let newZoom = min(3, max(0.05, origin.zoom * value.magnification))
                zoom = newZoom
                panOffset = CGSize(
                    width: origin.anchor.x - origin.worldAnchor.x * newZoom,
                    height: origin.anchor.y - origin.worldAnchor.y * newZoom
                )
            }
            .onEnded { _ in magnificationOrigin = nil }
    }

    private func setZoom(_ newZoom: CGFloat, viewportSize: CGSize) {
        let center = CGPoint(x: viewportSize.width / 2, y: viewportSize.height / 2)
        let next = viewport.zoomed(to: newZoom, at: center)
        zoom = next.zoom
        panOffset = next.offset
    }

    private var viewport: WorkflowViewport { WorkflowViewport(zoom: zoom, offset: panOffset) }

    private func viewportPointToWorld(_ point: CGPoint) -> CGPoint {
        viewport.worldPoint(point)
    }

    private func worldPointToViewport(_ point: CGPoint) -> CGPoint {
        viewport.screenPoint(point)
    }

    private func updateConnection(from sourceID: String, viewportPoint: CGPoint) {
        guard model.graph.nodes.contains(where: { $0.id == sourceID }) else {
            connectionDraft = nil
            return
        }
        model.selectNode(sourceID)
        let point = viewportPointToWorld(viewportPoint)
        connectionDraft = WorkflowConnectionDraft(
            sourceID: sourceID,
            current: point,
            targetID: connectionTarget(at: point, from: sourceID, excludingEdgeID: nil),
            replacingEdgeID: nil
        )
    }

    private func tapPort(_ node: WorkflowNode) {
        canvasFocused = true
        if connectionDraft?.sourceID == node.id { connectionDraft = nil; return }
        if let existing = model.graph.edges.first(where: { $0.source == node.id }), model.validTargets(from: node).isEmpty {
            selectedEdgeID = existing.id
            model.selectNode(nil)
            return
        }
        guard !model.validTargets(from: node).isEmpty else { return }
        selectedEdgeID = nil
        updateConnection(from: node.id, viewportPoint: worldPointToViewport(CGPoint(x: node.position.x + nodeSize.width, y: node.position.y + nodeSize.height / 2)))
    }

    private func finishConnection(from sourceID: String, viewportPoint: CGPoint) {
        if let edgeID = connectionDraft?.replacingEdgeID,
           let edge = model.graph.edges.first(where: { $0.id == edgeID }) {
            finishReconnection(edge: edge, viewportPoint: viewportPoint)
            return
        }
        updateConnection(from: sourceID, viewportPoint: viewportPoint)
        if let draft = connectionDraft, let targetID = draft.targetID {
            if let edgeID = draft.replacingEdgeID {
                model.reconnectEdge(edgeID, to: targetID)
                selectedEdgeID = edgeID
            } else {
                model.connect(sourceID, to: targetID)
                model.selectNode(targetID)
            }
        }
        connectionDraft = nil
    }

    private func updateReconnection(edge: WorkflowEdge, viewportPoint: CGPoint) {
        guard model.graph.edges.contains(where: { $0.id == edge.id }) else { return }
        let point = viewportPointToWorld(viewportPoint)
        connectionDraft = WorkflowConnectionDraft(
            sourceID: edge.source,
            current: point,
            targetID: connectionTarget(at: point, from: edge.source, excludingEdgeID: edge.id),
            replacingEdgeID: edge.id
        )
    }

    private func finishReconnection(edge: WorkflowEdge, viewportPoint: CGPoint) {
        updateReconnection(edge: edge, viewportPoint: viewportPoint)
        if let targetID = connectionDraft?.targetID {
            model.reconnectEdge(edge.id, to: targetID)
        }
        connectionDraft = nil
        selectedEdgeID = edge.id
    }

    private func connectionTarget(at point: CGPoint, from sourceID: String, excludingEdgeID: String?) -> String? {
        guard let source = model.graph.nodes.first(where: { $0.id == sourceID }) else { return nil }
        let targets = model.validTargets(from: source, excludingEdgeID: excludingEdgeID)

        let portDistances: [(id: String, distance: CGFloat)] = targets.map { node in
            let inputX = CGFloat(node.position.x)
            let inputY = CGFloat(node.position.y) + nodeSize.height / 2
            let deltaX = point.x - inputX
            let deltaY = point.y - inputY
            return (node.id, (deltaX * deltaX + deltaY * deltaY).squareRoot())
        }
        if let nearestPort = portDistances
            .filter({ $0.distance <= max(34, 44 / max(zoom, 0.3)) })
            .min(by: { $0.distance < $1.distance }) {
            return nearestPort.0
        }

        return targets.first { node in
            CGRect(
                x: CGFloat(node.position.x) - 10,
                y: CGFloat(node.position.y) - 8,
                width: nodeSize.width + 20,
                height: nodeSize.height + 16
            ).contains(point)
        }?.id
    }

    private func edgeEndpoints(_ edge: WorkflowEdge) -> (start: CGPoint, end: CGPoint)? {
        guard let source = model.graph.nodes.first(where: { $0.id == edge.source }),
              let target = model.graph.nodes.first(where: { $0.id == edge.target })
        else { return nil }
        return (
            CGPoint(x: source.position.x + nodeSize.width, y: source.position.y + nodeSize.height / 2),
            CGPoint(x: target.position.x, y: target.position.y + nodeSize.height / 2)
        )
    }

    @ViewBuilder
    private func selectedEdgeOverlay(
        _ edge: WorkflowEdge,
        start: CGPoint,
        end: CGPoint
    ) -> some View {
        Circle()
            .fill(MyFundPalette.systemBlue)
            .overlay(Circle().stroke(MyFundPalette.surface, lineWidth: 2))
            .frame(width: 12, height: 12)
            .position(start)
            .allowsHitTesting(false)

        ZStack {
            Circle()
                .fill(MyFundPalette.surface)
                .overlay(Circle().stroke(MyFundPalette.systemBlue, lineWidth: 2))
                .frame(width: 15, height: 15)
        }
        .frame(width: 44, height: 44)
        .contentShape(Rectangle())
        .position(end)
        .highPriorityGesture(
            DragGesture(minimumDistance: 0, coordinateSpace: .named(coordinateSpaceName))
                .onChanged { updateReconnection(edge: edge, viewportPoint: $0.location) }
                .onEnded { finishReconnection(edge: edge, viewportPoint: $0.location) }
        )
        .help("拖动此端点重新连接")
        .onTapGesture { updateReconnection(edge: edge, viewportPoint: end) }
        .accessibilityElement()
        .accessibilityLabel("重新连接已选连线")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { updateReconnection(edge: edge, viewportPoint: end) }
    }

    private func deleteEdge(_ edgeID: String) {
        model.removeEdge(edgeID)
        selectedEdgeID = nil
        connectionDraft = nil
    }

    private func clearSelection() {
        connectionDraft = nil
        selectedEdgeID = nil
        model.selectNode(nil)
        canvasFocused = true
    }

    private func fitGraph(in viewportSize: CGSize, animated: Bool) {
        let fitted = WorkflowViewport.fitted(nodes: model.graph.nodes, in: viewportSize)
        let update = {
            zoom = fitted.zoom
            panOffset = fitted.offset
        }
        if animated { withAnimation(.easeInOut(duration: 0.22), update) }
        else { update() }
    }

    private func revealNode(_ nodeID: String, in viewportSize: CGSize) {
        guard let node = model.graph.nodes.first(where: { $0.id == nodeID }) else { return }
        let next = viewport.revealing(node, in: viewportSize)
        guard next != viewport else { return }
        withAnimation(.easeInOut(duration: 0.2)) {
            zoom = next.zoom
            panOffset = next.offset
        }
    }

    private func canvasControl(
        _ image: String,
        disabled: Bool = false,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: image)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(MyFundPalette.secondaryText)
                .frame(width: 28, height: 28)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .opacity(disabled ? 0.35 : 1)
        .help(help)
        .accessibilityLabel(help)
    }
}

private struct WorkflowConnectionDraft {
    let sourceID: String
    let current: CGPoint
    let targetID: String?
    let replacingEdgeID: String?
}

private struct WorkflowMagnificationOrigin {
    let zoom: CGFloat
    let panOffset: CGSize
    let anchor: CGPoint
    let worldAnchor: CGPoint
}

private struct InfiniteWorkflowGrid: View {
    let zoom: CGFloat
    let panOffset: CGSize

    var body: some View {
        Canvas { context, size in
            let spacing = max(10, 20 * zoom)
            let originX = panOffset.width.truncatingRemainder(dividingBy: spacing)
            let originY = panOffset.height.truncatingRemainder(dividingBy: spacing)
            let dotSize = max(1, 1.25 * min(zoom, 1))
            let dotColor = Color.primary.opacity(0.08)

            for x in stride(from: originX, through: size.width + spacing, by: spacing) {
                for y in stride(from: originY, through: size.height + spacing, by: spacing) {
                    context.fill(
                        Path(ellipseIn: CGRect(x: x, y: y, width: dotSize, height: dotSize)),
                        with: .color(dotColor)
                    )
                }
            }
        }
    }
}

private struct WorkflowEdgeCanvas: View {
    let nodes: [WorkflowNode]
    let edges: [WorkflowEdge]
    let viewportSize: CGSize
    let zoom: CGFloat
    let panOffset: CGSize
    let selectedEdgeID: String?
    let connectionDraft: WorkflowConnectionDraft?

    private let nodeWidth: CGFloat = 184
    private let nodeHeight: CGFloat = 86

    var body: some View {
        Canvas { context, size in
            let byID = Dictionary(uniqueKeysWithValues: nodes.map { ($0.id, $0) })
            for edge in edges {
                if edge.id == connectionDraft?.replacingEdgeID { continue }
                guard let source = byID[edge.source], let target = byID[edge.target] else { continue }
                let start = viewportPoint(CGPoint(x: source.position.x + nodeWidth, y: source.position.y + nodeHeight / 2))
                let end = viewportPoint(CGPoint(x: target.position.x, y: target.position.y + nodeHeight / 2))
                let path = connectionPath(from: start, to: end)
                let selected = edge.id == selectedEdgeID
                context.stroke(
                    path,
                    with: .color(selected ? MyFundPalette.systemBlue : Color.primary.opacity(0.3)),
                    style: StrokeStyle(lineWidth: selected ? 3 : 1.7, lineCap: .round)
                )
            }

            if let connectionDraft,
               let source = byID[connectionDraft.sourceID] {
                let start = viewportPoint(CGPoint(x: source.position.x + nodeWidth, y: source.position.y + nodeHeight / 2))
                let worldEnd = connectionDraft.targetID
                    .flatMap { byID[$0] }
                    .map { CGPoint(x: $0.position.x, y: $0.position.y + nodeHeight / 2) }
                    ?? connectionDraft.current
                let end = viewportPoint(worldEnd)
                context.stroke(
                    connectionPath(from: start, to: end),
                    with: .color(connectionDraft.targetID == nil ? MyFundPalette.systemBlue : MyFundPalette.success),
                    style: StrokeStyle(lineWidth: 2.2, lineCap: .round, dash: connectionDraft.targetID == nil ? [6, 4] : [])
                )
            }
        }
        .frame(width: viewportSize.width, height: viewportSize.height)
    }

    private func viewportPoint(_ worldPoint: CGPoint) -> CGPoint {
        CGPoint(
            x: worldPoint.x * zoom + panOffset.width,
            y: worldPoint.y * zoom + panOffset.height
        )
    }
}

private struct WorkflowEdgeHitTarget: View {
    let start: CGPoint
    let end: CGPoint
    let selected: Bool
    let select: () -> Void
    let delete: () -> Void

    var body: some View {
        WorkflowConnectionShape(start: start, end: end)
            .stroke(Color.primary.opacity(0.001), style: StrokeStyle(lineWidth: 18, lineCap: .round))
            .contentShape(
                WorkflowConnectionShape(start: start, end: end)
                    .stroke(lineWidth: 20)
            )
            .onTapGesture(perform: select)
            .contextMenu {
                Button("选中连线", action: select)
                Divider()
                Button("删除连线", role: .destructive, action: delete)
            }
            .help(selected ? "已选中：拖动端点重连，按 Delete 删除" : "点击选中连线")
    }
}

private struct WorkflowConnectionShape: Shape {
    let start: CGPoint
    let end: CGPoint

    func path(in rect: CGRect) -> Path {
        connectionPath(from: start, to: end)
    }
}

private func connectionPath(from start: CGPoint, to end: CGPoint) -> Path {
    let horizontalDistance = abs(end.x - start.x)
    let bend = max(38, horizontalDistance * 0.42)
    var path = Path()
    path.move(to: start)
    path.addCurve(
        to: end,
        control1: CGPoint(x: start.x + bend, y: start.y),
        control2: CGPoint(x: end.x - bend, y: end.y)
    )
    return path
}

private struct WorkflowNodeCard: View {
    let node: WorkflowNode
    let title: String
    let summary: String
    let icon: String
    let selected: Bool
    let validation: String?
    let scale: CGFloat
    let canStartConnection: Bool
    let connectionCandidate: Bool
    let connectionHovered: Bool
    let beginMove: () -> Void
    let endMove: () -> Void
    let move: (WorkflowPoint) -> Void
    let select: () -> Void
    let connectionChanged: (CGPoint) -> Void
    let connectionEnded: (CGPoint) -> Void
    let connectionTapped: () -> Void
    @State private var dragOrigin: WorkflowPoint?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 7) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .semibold))
                Text(title)
                    .font(.system(size: 13, weight: .medium))
                    .lineLimit(1)
                Spacer()
                Button(action: select) {
                    Image(systemName: "pencil")
                        .font(.system(size: 9, weight: .medium))
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
                .help("编辑\(title)")
                .accessibilityLabel("编辑\(title)")
                Circle()
                    .fill(validation == nil ? MyFundPalette.success : MyFundPalette.warning)
                    .frame(width: 7, height: 7)
                    .help(validation ?? "配置已通过本地校验，不代表已运行")
            }
            Text(summary.isEmpty ? "待配置" : summary)
                .font(.system(size: 12, weight: .regular))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(12)
        .frame(width: 184, height: 86, alignment: .topLeading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 10)
                .stroke(selected ? MyFundPalette.action : MyFundPalette.separator, lineWidth: selected ? 2 : 1)
        }
        .shadow(color: .black.opacity(0.06), radius: 5, y: 2)
        .overlay(alignment: .leading) {
            ZStack(alignment: .leading) {
                Circle()
                    .fill(connectionHovered ? MyFundPalette.success : MyFundPalette.surface)
                    .overlay {
                        Circle().stroke(
                            connectionCandidate ? MyFundPalette.success : Color.primary.opacity(0.4),
                            lineWidth: connectionCandidate ? 2 : 1
                        )
                    }
                    .frame(width: connectionHovered ? 14 : 10, height: connectionHovered ? 14 : 10)
                    .offset(x: connectionHovered ? -7 : -5)
            }
            .frame(width: 44 / max(scale, 0.6), height: 44 / max(scale, 0.6), alignment: .leading)
            .contentShape(Rectangle())
            .onTapGesture { if connectionCandidate { select() } }
            .allowsHitTesting(connectionCandidate && scale >= 0.6)
            .accessibilityElement()
            .accessibilityAddTraits(.isButton)
            .accessibilityLabel("连接到\(title)")
            .accessibilityAction { if connectionCandidate { select() } }
            .accessibilityHidden(!connectionCandidate || scale < 0.6)
            .animation(.easeOut(duration: 0.12), value: connectionHovered)
        }
        .overlay(alignment: .trailing) {
            ZStack(alignment: .trailing) {
                Circle()
                    .fill(canStartConnection ? Color.mint : MyFundPalette.tertiaryText)
                    .overlay(Circle().stroke(MyFundPalette.surface, lineWidth: 2))
                    .frame(width: canStartConnection ? 14 : 12, height: canStartConnection ? 14 : 12)
                    .offset(x: canStartConnection ? 7 : 6)
            }
            // Keep a screen-space 44pt hit target inside the card. The visual
            // circle sits on the card edge, but no longer depends on hit-testing
            // outside the parent's bounds.
            .frame(width: 44 / max(scale, 0.6), height: 44 / max(scale, 0.6), alignment: .trailing)
            .contentShape(Rectangle())
            .allowsHitTesting(scale >= 0.6)
            // The node body also owns a drag gesture. Give the port explicit
            // precedence so a connection drag can never turn into a node move.
            .highPriorityGesture(
                DragGesture(minimumDistance: 0, coordinateSpace: .named("workflow-canvas-viewport"))
                    .onChanged { value in if canStartConnection, hypot(value.translation.width, value.translation.height) >= 3 { connectionChanged(value.location) } }
                    .onEnded { value in
                        if hypot(value.translation.width, value.translation.height) < 3 { connectionTapped() }
                        else if canStartConnection { connectionEnded(value.location) }
                    }
            )
            .help(canStartConnection ? "拖到后续节点连接；也可点击端口，再点击目标节点" : "点击查看已有连线，可拖动蓝色端点重连")
            .accessibilityElement()
            .accessibilityLabel("从\(title)拖出连线")
            .accessibilityAddTraits(.isButton)
            .accessibilityAction { connectionTapped() }
            .accessibilityHidden(scale < 0.6)
        }
        .contentShape(Rectangle())
        .onTapGesture(perform: select)
        .gesture(
            DragGesture(minimumDistance: 3, coordinateSpace: .named("workflow-canvas-viewport"))
                .onChanged { value in
                    if dragOrigin == nil {
                        dragOrigin = node.position
                        beginMove()
                        select()
                    }
                    guard let origin = dragOrigin else { return }
                    move(WorkflowPoint(
                        x: origin.x + value.translation.width / max(scale, 0.01),
                        y: origin.y + value.translation.height / max(scale, 0.01)
                    ))
                }
                .onEnded { _ in dragOrigin = nil; endMove() }
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(title) \(summary)")
        .accessibilityAction { select() }
        .help(validation ?? summary)
    }
}

private struct WorkflowEditorSidebar: View {
    @ObservedObject var model: WorkflowEditorViewModel
    @State private var taskSettingsExpanded = true

    private let groups: [(String, [String])] = [
        ("监控三步", ["product", "indicator", "trigger"]),
        ("取数据", ["data_api", "data_factor"]),
        ("计算与监听", ["data_script", "gate", "watch"]),
        ("智能处理", ["prompt", "branch"]),
        ("结果输出", ["output", "notify"]),
    ]

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    DisclosureGroup(isExpanded: $taskSettingsExpanded) {
                        taskBasics.padding(.top, 10)
                    } label: {
                        HStack {
                            Text("任务设置").font(.system(size: 14, weight: .medium))
                            if !taskSettingsExpanded {
                                Spacer()
                                Text(model.name).font(.caption).foregroundStyle(MyFundPalette.secondaryText).lineLimit(1)
                            }
                        }
                    }
                    Divider()

                    if let node = model.selectedNode {
                        WorkflowNodeInspector(model: model, node: node)
                            .id("selected-node-inspector")
                        Divider()
                    }

                    VStack(alignment: .leading, spacing: 5) {
                        Text("节点库")
                            .font(.system(size: 14, weight: .medium))
                        Text("点击节点即可添加到画布")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }

                    ForEach(groups, id: \.0) { group in
                        let types = group.1.filter { model.nodeSpec($0)?.palette == true }
                        if !types.isEmpty {
                            VStack(alignment: .leading, spacing: 8) {
                                Text(group.0)
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(MyFundPalette.secondaryText)
                                ForEach(types, id: \.self) { type in
                                    Button { model.addNode(type) } label: {
                                        HStack(spacing: 11) {
                                            Image(systemName: model.nodeIcon(type))
                                                .font(.system(size: 15, weight: .medium))
                                                .frame(width: 25)
                                            VStack(alignment: .leading, spacing: 3) {
                                                Text(model.nodeTitle(type))
                                                    .font(.system(size: 12.5, weight: .semibold))
                                                Text(model.nodeHint(type))
                                                    .font(.caption)
                                                    .foregroundStyle(MyFundPalette.secondaryText)
                                                    .lineLimit(1)
                                            }
                                            Spacer()
                                            Image(systemName: "plus")
                                                .font(.system(size: 10, weight: .bold))
                                                .foregroundStyle(MyFundPalette.tertiaryText)
                                        }
                                        .padding(.horizontal, 12)
                                        .frame(height: 55)
                                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(!model.canAddNode(type))
                                    .opacity(model.canAddNode(type) ? 1 : 0.45)
                                }
                            }
                        }
                    }
                }
                .padding(16)
            }
            .onChange(of: model.selectedNodeID) { _, selected in
                guard selected != nil else { return }
                taskSettingsExpanded = false
                withAnimation(.easeOut(duration: 0.18)) {
                    proxy.scrollTo("selected-node-inspector", anchor: .top)
                }
            }
        }
        .background(MyFundPalette.surface)
    }

    private var taskBasics: some View {
        VStack(alignment: .leading, spacing: 10) {
            labeledField("名称", text: $model.name, prompt: "自动化名称")
            labeledField("说明", text: $model.description, prompt: "任务目标")
            WorkflowSecurityField(title: "标的", value: $model.symbolsText, multiple: true)
            HStack {
                Text("启用任务").font(.system(size: 11.5, weight: .medium))
                Spacer()
                Toggle("", isOn: $model.enabled)
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .tint(MyFundPalette.action)
                    .controlSize(.mini)
            }

            Divider().padding(.vertical, 2)

            Label("执行计划", systemImage: "calendar.badge.clock")
                .font(.system(size: 12.5, weight: .semibold))
            Text("执行方式")
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(MyFundPalette.secondaryText)
            Picker("", selection: planBinding) {
                Text("不自动执行").tag("manual")
                Text("重复执行").tag("repeat")
                Text("单次执行").tag("once")
            }
            .labelsHidden()
            .pickerStyle(.segmented)

            if model.planType == "repeat" {
                Picker("频率", selection: scheduleTypeBinding) {
                    Text("每天").tag("daily")
                    Text("按间隔").tag("interval")
                    Text("Cron").tag("cron")
                }
                .pickerStyle(.menu)
            }

            if model.planType != "manual" {
                labeledField(scheduleValueTitle, text: $model.scheduleValue, prompt: scheduleValuePrompt)
            }

            Picker("时区", selection: $model.timezone) {
                Text("Asia/Shanghai").tag("Asia/Shanghai")
                Text("Asia/Hong_Kong").tag("Asia/Hong_Kong")
                Text("America/New_York").tag("America/New_York")
            }

            Text(model.scheduleSummary)
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
                .padding(.horizontal, 9)
                .padding(.vertical, 7)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
        }
    }

    private var planBinding: Binding<String> {
        Binding(get: { model.planType }, set: { model.updatePlanType($0) })
    }

    private var scheduleTypeBinding: Binding<String> {
        Binding(get: { model.scheduleType }, set: { model.updateScheduleType($0) })
    }

    private var scheduleValueTitle: String {
        if model.planType == "once" || model.scheduleType == "daily" { return "执行时间" }
        if model.scheduleType == "interval" { return "执行间隔" }
        return "Cron 表达式"
    }

    private var scheduleValuePrompt: String {
        if model.planType == "once" || model.scheduleType == "daily" { return "18:00" }
        if model.scheduleType == "interval" { return "30m / 1h" }
        return "0 8 * * *"
    }

    private func labeledField(_ label: String, text: Binding<String>, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: text)
                .textFieldStyle(.plain)
                .font(.system(size: 12))
                .padding(.horizontal, 9)
                .frame(height: 31)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
        }
    }
}

private struct WorkflowNodeInspector: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: WorkflowEditorViewModel
    let node: WorkflowNode
    @State private var showingCapabilityPicker = false
    @State private var showingIndicatorPicker = false

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            HStack {
                Label(model.nodeTitle(node.type), systemImage: model.nodeIcon(node.type))
                    .font(.system(size: 13.5, weight: .medium))
                Spacer()
                Button(role: .destructive) { model.deleteSelectedNode() } label: {
                    Image(systemName: "trash")
                }
                .buttonStyle(.plain)
                .help("删除节点")
            }

            inspectorFields

            if let issue = model.nodeValidation(node),
               !(node.type == "indicator" && model.indicatorValidation(node) != nil),
               !(node.type == "trigger" && model.triggerValidation(node) != nil) {
                Label(issue, systemImage: "exclamationmark.circle")
                    .font(.caption).foregroundStyle(MyFundPalette.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !model.validTargets(from: node).isEmpty {
                Menu {
                    ForEach(model.validTargets(from: node)) { target in
                        Button("\(model.nodeTitle(target.type)) · \(model.nodeSummary(target))") {
                            model.connect(node.id, to: target.id)
                        }
                    }
                } label: {
                    Label("连接到…", systemImage: "point.topleft.down.to.point.bottomright.curvepath")
                        .frame(maxWidth: .infinity)
                }
                .menuStyle(.borderlessButton)
                .padding(.horizontal, 10)
                .frame(height: 32)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
            }

            let outgoing = model.graph.edges.filter { $0.source == node.id }
            if !outgoing.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("已连接")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    ForEach(outgoing) { edge in
                        HStack {
                            Text(model.graph.nodes.first(where: { $0.id == edge.target }).map { model.nodeTitle($0.type) } ?? edge.target)
                                .font(.caption)
                            Spacer()
                            Button { model.removeEdge(edge.id) } label: { Image(systemName: "xmark") }
                                .buttonStyle(.plain)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var inspectorFields: some View {
        switch node.type {
        case "product":
            WorkflowSecurityField(title: "产品代码", value: stringBinding("symbol"))
                .id(node.id)
        case "indicator":
            indicatorEditor
        case "trigger":
            numberField("检查间隔（秒）", key: "intervalSec", prompt: "300")
            numberField("每日通知上限", key: "dailyLimit", prompt: "3")
            Text("最短检查间隔 60 秒；每日上限 0 表示不限。")
                .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            Toggle("非交易时段检查", isOn: boolBinding("offHours"))
                .font(.system(size: 11.5))
                .toggleStyle(.switch)
                .tint(MyFundPalette.action)
                .controlSize(.mini)
            DisclosureGroup("通知冷却时间") {
                VStack(alignment: .leading, spacing: 6) {
                    TextField("使用默认值（可留空）", text: Binding(
                        get: { model.stringData(node, key: "cooldownSec") },
                        set: { model.setOptionalNumberData(nodeID: node.id, key: "cooldownSec", text: $0) }
                    ))
                    .textFieldStyle(.plain).font(.system(size: 12)).padding(9)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                    Text("单位：秒，0 表示每次命中都可通知。")
                        .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            if let error = model.triggerValidation(node) {
                Label(error, systemImage: "exclamationmark.circle").font(.caption).foregroundStyle(MyFundPalette.warning)
            }
        case "prompt":
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text("Harness 指令").font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                    Spacer()
                    Text("\(model.stringData(node, key: "text").count) 字")
                        .font(.caption2.monospacedDigit()).foregroundStyle(MyFundPalette.tertiaryText)
                }
                TextEditor(text: stringBinding("text"))
                    .font(.system(size: 11.5))
                    .scrollContentBackground(.hidden)
                    .padding(7)
                    .frame(minHeight: 90)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                HStack(spacing: 8) {
                    Button {
                        Task {
                            await model.draftPrompt(
                                nodeID: node.id,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    } label: {
                        HStack(spacing: 6) {
                            if model.draftingPromptNodeID == node.id { ProgressView().controlSize(.mini) }
                            else { Image(systemName: "sparkles") }
                            Text(model.stringData(node, key: "text").isEmpty ? "AI 生成指令" : "AI 重新生成")
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(SecondaryActionButtonStyle())
                    .disabled(!model.canDraftPrompt(for: node))
                    .help("根据已连接的上游节点生成可编辑提示词，可能消耗点数")
                }
                if !model.canDraftPrompt(for: node), model.draftingPromptNodeID == nil {
                    Text("连接上游数据节点后，可由 AI 根据完整上下文生成指令。")
                        .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
        case "output":
            Picker("输出格式", selection: stringBinding("format")) {
                Text("Markdown").tag("markdown")
                Text("HTML").tag("html")
            }
            .pickerStyle(.segmented)
            field("补充要求", key: "supplement", prompt: "可选")
        case "notify":
            Picker("通知渠道", selection: stringBinding("channel")) {
                Text("微信").tag("wechat")
                Text("飞书").tag("feishu")
                Text("钉钉").tag("dingtalk")
                Text("邮件").tag("email")
                Text("QQ").tag("qq")
            }
        case "data_api":
            capabilityConfiguration
            if model.capability(for: node) != nil {
                Text("请求参数会从任务标的与运行上下文中自动绑定。")
                    .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            }
        case "data_factor":
            capabilityConfiguration
            if let capability = model.capability(for: node) {
                field("证券代码", key: "symbol", prompt: "03330.HK")
                if !capability.windows.isEmpty {
                    Picker("统计窗口", selection: stringBinding("window")) {
                        ForEach(capability.windows, id: \.self) { Text($0).tag($0) }
                    }
                } else {
                    field("统计窗口", key: "window", prompt: "可选")
                }
                if capability.screenable {
                    Toggle("作为全市场筛选条件", isOn: factorScreeningBinding)
                        .font(.system(size: 11.5)).toggleStyle(.switch).tint(MyFundPalette.action).controlSize(.mini)
                    if model.factorScreeningEnabled(node) {
                        Picker("条件", selection: factorConditionBinding("op")) {
                            ForEach(capability.ops.isEmpty ? ["gte", "lte"] : capability.ops, id: \.self) { op in
                                Text(factorOperatorTitle(op)).tag(op)
                            }
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("阈值" + (capability.unitLabel.isEmpty ? "" : "（\(capability.unitLabel)）"))
                                .font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                            TextField("输入筛选阈值", text: factorConditionBinding("value"))
                                .textFieldStyle(.plain).font(.system(size: 11.5, design: .monospaced))
                                .padding(.horizontal, 8).frame(height: 30)
                                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
                        }
                    }
                }
            }
        case "data_script":
            scriptConfiguration
            numberField("超时（秒）", key: "timeoutSec", prompt: "60")
            field("用途说明", key: "note", prompt: "可选")
        case "watch":
            scriptConfiguration
            conditionConfiguration
            numberField("检查间隔（秒）", key: "intervalSec", prompt: "300")
            numberField("冷却时间（秒）", key: "cooldownSec", prompt: "1800")
            numberField("每日通知上限", key: "dailyLimit", prompt: "3")
            Picker("命中动作", selection: stringBinding("action")) {
                Text("触发任务").tag("trigger_run")
                Text("仅发通知").tag("notify")
            }
            Toggle("非交易时段检查", isOn: boolBinding("offHours"))
                .font(.system(size: 11.5))
                .toggleStyle(.switch)
                .tint(MyFundPalette.action)
                .controlSize(.mini)
        case "gate":
            conditionConfiguration
        default:
            Text("该节点由模板或服务端管理。")
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
        }
    }

    @ViewBuilder
    private var capabilityConfiguration: some View {
        if model.capabilityCatalogUnavailable {
            Label("能力目录暂时不可用，可保留现有配置", systemImage: "wifi.exclamationmark")
                .font(.caption).foregroundStyle(MyFundPalette.warning)
            if node.type == "data_api" {
                field("接口名称", key: "apiLabel", prompt: "行情快照")
                field("接口路径", key: "endpoint", prompt: "/api/v1/realtime/quotes")
            } else {
                field("因子 Key", key: "factorKey", prompt: "momentum_20d")
            }
        } else {
            VStack(alignment: .leading, spacing: 4) {
                Text(node.type == "data_api" ? "数据接口" : "数据因子")
                    .font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                Button {
                    showingCapabilityPicker = true
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: node.type == "data_api" ? "arrow.left.arrow.right" : "function")
                            .foregroundStyle(MyFundPalette.secondaryText)
                        Text(model.capability(for: node)?.displayTitle ?? (node.type == "data_api" ? "选择后端接口…" : "选择量化因子…"))
                            .foregroundStyle(model.capability(for: node) == nil ? MyFundPalette.tertiaryText : Color.primary)
                            .lineLimit(1)
                        Spacer()
                        Image(systemName: "magnifyingglass")
                            .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    .font(.system(size: 11.5))
                    .padding(.horizontal, 9)
                    .frame(maxWidth: .infinity, minHeight: 31)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
                }
                .buttonStyle(.plain)
                .sheet(isPresented: $showingCapabilityPicker) {
                    WorkflowCapabilityPicker(
                        capabilities: model.capabilities(for: node),
                        selectedKey: model.capability(for: node)?.key,
                        kind: node.type == "data_api" ? .dataAPI : .factor
                    ) { key in
                        model.chooseCapability(nodeID: node.id, capabilityKey: key)
                        showingCapabilityPicker = false
                    }
                }
            }

            if let capability = model.capability(for: node) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 6) {
                        if node.type == "data_api" {
                            Text(capability.method ?? "GET")
                                .font(.caption2.weight(.bold)).foregroundStyle(.white)
                                .padding(.horizontal, 6).padding(.vertical, 2)
                                .background(MyFundPalette.systemBlue, in: Capsule())
                        }
                        Text(node.type == "data_api" ? (capability.path ?? capability.key) : capability.resolvedFactorKey)
                            .font(.caption.monospaced()).foregroundStyle(MyFundPalette.systemBlue)
                            .lineLimit(2)
                        Spacer(minLength: 4)
                        if capability.screenable {
                            Text("可筛选").font(.caption2.weight(.semibold))
                                .padding(.horizontal, 6).padding(.vertical, 2)
                                .background(MyFundPalette.success.opacity(0.12), in: Capsule())
                        }
                    }
                    HStack(spacing: 8) {
                        Label(capability.source.isEmpty ? "myfund" : capability.source, systemImage: "shippingbox")
                        if !capability.freshness.isEmpty { Label(capability.freshness, systemImage: "clock") }
                        if !capability.category.isEmpty { Text(capability.category) }
                    }
                    .font(.caption2).foregroundStyle(MyFundPalette.secondaryText)
                    if !capability.tags.isEmpty {
                        Text(capability.tags.prefix(4).joined(separator: " · "))
                            .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    if !capability.outputFields.isEmpty {
                        HStack(spacing: 5) {
                            Text("输出").font(.caption2.weight(.semibold)).foregroundStyle(MyFundPalette.secondaryText)
                            ForEach(capability.outputFields.prefix(4)) { output in
                                Text(output.label)
                                    .font(.caption2).padding(.horizontal, 6).padding(.vertical, 2)
                                    .background(MyFundPalette.secondarySurface, in: Capsule())
                            }
                        }
                    }
                }
                .padding(9)
                .background(MyFundPalette.systemBlue.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
            } else if model.capabilities(for: node).isEmpty {
                Text("当前没有可用能力。").font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
    }

    @ViewBuilder
    private var scriptConfiguration: some View {
        if model.scriptLibraryUnavailable {
            Label("脚本库暂时不可用，可保留现有 Key", systemImage: "wifi.exclamationmark")
                .font(.caption)
                .foregroundStyle(MyFundPalette.warning)
            field("脚本 Key", key: "scriptKey", prompt: "market_quote")
        } else {
            VStack(alignment: .leading, spacing: 4) {
                Text("数据脚本").font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                Picker("数据脚本", selection: scriptSelection) {
                    Text("选择后端脚本…").tag("")
                    ForEach(model.scripts(for: node)) { script in
                        Text(script.displayTitle).tag(script.scriptKey)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            if let script = model.script(for: node) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Text(script.scriptKey).font(.caption.monospaced()).foregroundStyle(MyFundPalette.systemBlue)
                        Spacer()
                        Text(script.source == "library" ? "自定义" : "内置")
                            .font(.caption2.weight(.semibold))
                            .padding(.horizontal, 6).padding(.vertical, 2)
                            .background(MyFundPalette.secondarySurface, in: Capsule())
                    }
                    if !script.description.isEmpty {
                        Text(script.description).font(.caption).foregroundStyle(MyFundPalette.secondaryText).fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(9)
                .background(MyFundPalette.systemBlue.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))

                ForEach(script.parameters) { parameter in
                    scriptParameter(parameter)
                }

                if !script.outputs.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("输出字段 · \(script.outputs.count)")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(MyFundPalette.secondaryText)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 5) {
                                ForEach(script.outputs.prefix(8)) { output in
                                    Text(output.label)
                                        .font(.caption2)
                                        .padding(.horizontal, 7).padding(.vertical, 4)
                                        .background(MyFundPalette.secondarySurface, in: Capsule())
                                        .help([output.path, output.unit].filter { !$0.isEmpty }.joined(separator: " · "))
                                }
                            }
                        }
                        if script.outputs.count > 8 {
                            Text("另有 \(script.outputs.count - 8) 个字段")
                                .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                        }
                    }
                }
            } else if model.scripts.isEmpty {
                Text("当前没有可用脚本。")
                    .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
    }

    @ViewBuilder
    private var conditionConfiguration: some View {
        let fields = model.conditionFields(for: node)
        VStack(alignment: .leading, spacing: 4) {
            Text("判断字段").font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
            if fields.isEmpty {
                TextField("例如 last", text: stringBinding("field"))
                    .textFieldStyle(.plain).font(.system(size: 11.5, design: .monospaced))
                    .padding(.horizontal, 8).frame(height: 30)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
                Text("选择脚本或连接上游计算节点后，将显示可用字段。")
                    .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            } else {
                Picker("判断字段", selection: conditionFieldSelection) {
                    Text("选择输出字段…").tag("")
                    ForEach(fields) { output in
                        Text(output.unit.isEmpty ? output.label : "\(output.label) · \(output.unit)").tag(output.path)
                    }
                }
                .labelsHidden().pickerStyle(.menu)
            }
        }
        Picker("比较方式", selection: stringBinding("op")) {
            Text("等于").tag("eq")
            Text("不等于").tag("ne")
            Text("大于").tag("gt")
            Text("大于等于").tag("gte")
            Text("小于").tag("lt")
            Text("小于等于").tag("lte")
            Text("包含").tag("contains")
            Text("为真").tag("truthy")
        }
        if model.stringData(node, key: "op") != "truthy" {
            field("目标值", key: "value", prompt: "输入阈值或状态")
        }
    }

    private var indicatorField: WorkflowIndicatorField? {
        WorkflowIndicatorCatalog.field(model.stringData(node, key: "field"))
    }

    private var indicatorGroup: String {
        let fields = model.indicatorFields(node)
        return fields.first(where: { $0.path == model.stringData(node, key: "field") })?.group ?? fields.first?.group ?? "price"
    }

    @ViewBuilder
    private var indicatorEditor: some View {
        let fields = model.indicatorFields(node)
        let groups = WorkflowIndicatorCatalog.groups(in: fields)
        Button { showingIndicatorPicker = true } label: {
            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass")
                Text("搜索全部指标…")
                Spacer()
                Text("\(fields.count)").foregroundStyle(MyFundPalette.tertiaryText)
            }
            .font(.system(size: 12)).padding(10)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
        }
        .buttonStyle(.plain)
        .popover(isPresented: $showingIndicatorPicker) {
            WorkflowIndicatorPicker(fields: fields, selectedPath: model.stringData(node, key: "field")) { path in
                model.selectIndicatorField(nodeID: node.id, path: path)
                showingIndicatorPicker = false
            }
        }
        .onChange(of: node.id) { _, _ in showingIndicatorPicker = false }
        Picker("指标分类", selection: Binding(
            get: { indicatorGroup },
            set: { group in if let field = fields.first(where: { $0.group == group }) { model.selectIndicatorField(nodeID: node.id, path: field.path) } }
        )) {
            ForEach(groups, id: \.self) { group in Text(WorkflowIndicatorCatalog.groupTitle(group)).tag(group) }
        }.pickerStyle(.menu)

        Picker("指标", selection: Binding(
            get: { model.stringData(node, key: "field") },
            set: { model.selectIndicatorField(nodeID: node.id, path: $0) }
        )) {
            if !fields.contains(where: { $0.path == model.stringData(node, key: "field") }) {
                Text("原配置：\(indicatorField?.label ?? model.stringData(node, key: "field"))").tag(model.stringData(node, key: "field"))
            }
            ForEach(fields.filter { $0.group == indicatorGroup }) { field in Text(field.label).tag(field.path) }
        }.pickerStyle(.menu)

        if let field = indicatorField {
            let op = model.stringData(node, key: "op")
            Picker("比较条件", selection: Binding(
                get: { model.stringData(node, key: "op") },
                set: { model.setIndicatorOperator(nodeID: node.id, op: $0) }
            )) {
                if !field.operators.contains(op) { Text("原条件（需调整）：\(op)").tag(op) }
                ForEach(field.operators, id: \.self) { Text(WorkflowIndicatorCatalog.operatorTitle($0)).tag($0) }
            }.pickerStyle(.menu)

            if !field.options.isEmpty {
                Picker("目标状态", selection: stringBinding("value")) {
                    if !field.options.contains(where: { $0.value == model.stringData(node, key: "value") }) {
                        Text("请选择目标状态").tag(model.stringData(node, key: "value"))
                    }
                    ForEach(field.options) { Text($0.label).tag($0.value) }
                }.pickerStyle(.menu)
            } else if field.isNumber {
                indicatorValueField(["between", "not_between"].contains(op) ? "区间下限" : "阈值", key: "value")
                if ["between", "not_between"].contains(op) { indicatorValueField("区间上限", key: "value2") }
                if !field.unit.isEmpty { Text("单位：\(field.unit)").font(.caption).foregroundStyle(MyFundPalette.tertiaryText) }
            } else {
                self.field("目标文本", key: "value", prompt: "请输入\(field.label)")
            }
            if let error = model.indicatorValidation(node) {
                Label(error, systemImage: "exclamationmark.circle").font(.caption).foregroundStyle(MyFundPalette.warning)
            }
        } else {
            Text("原配置的自定义指标已保留；选择上方指标即可改用可视化编辑。")
                .font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            DisclosureGroup("兼容配置") {
                field("指标字段", key: "field", prompt: "原指标字段")
                field("运算符", key: "op", prompt: "原比较条件")
                field("目标值", key: "value", prompt: "原目标值")
            }
        }
        Text(model.indicatorSummary(node))
            .font(.system(size: 12, weight: .regular)).lineSpacing(4)
            .padding(12).frame(maxWidth: .infinity, alignment: .leading)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
    }

    private func indicatorValueField(_ title: String, key: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            TextField("请输入数值", text: Binding(
                get: { model.stringData(node, key: key) },
                set: { model.setIndicatorValue(nodeID: node.id, key: key, text: $0) }
            ))
            .textFieldStyle(.plain).font(.system(size: 13)).padding(10)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
        }
    }

    @ViewBuilder
    private func scriptParameter(_ parameter: WorkflowScriptParameter) -> some View {
        if ["symbol", "symbols", "ts_code", "code", "stock_code", "codes"].contains(parameter.key.lowercased()),
           parameter.type == "string" {
            WorkflowSecurityField(title: parameter.title, value: parameterText(parameter), multiple: ["symbols", "codes"].contains(parameter.key.lowercased()))
                .id("\(node.id)-\(parameter.key)")
        } else if !parameter.options.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text(parameter.title + (parameter.required ? " *" : ""))
                    .font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                Picker(parameter.title, selection: parameterSelection(parameter)) {
                    if !parameter.required { Text("不设置").tag("") }
                    ForEach(parameter.options) { option in Text(option.label).tag(option.id) }
                }
                .labelsHidden().pickerStyle(.menu)
            }
        } else if parameter.type == "boolean" || parameter.type == "bool" {
            Toggle(parameter.title, isOn: parameterBool(parameter))
                .font(.system(size: 11.5)).toggleStyle(.switch).tint(MyFundPalette.action).controlSize(.mini)
        } else {
            VStack(alignment: .leading, spacing: 4) {
                Text(parameter.title + (parameter.required ? " *" : ""))
                    .font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                TextField(parameter.description.isEmpty ? parameter.key : parameter.description, text: parameterText(parameter))
                    .textFieldStyle(.plain)
                    .font(.system(size: 11.5, design: parameter.type == "integer" || parameter.type == "number" ? .monospaced : .default))
                    .padding(.horizontal, 8).frame(height: 30)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
            }
        }
    }

    private var scriptSelection: Binding<String> {
        Binding(
            get: { model.selectedNode.map { model.stringData($0, key: "scriptKey") } ?? "" },
            set: { if !$0.isEmpty { model.chooseScript(nodeID: node.id, scriptKey: $0) } }
        )
    }

    private var factorScreeningBinding: Binding<Bool> {
        Binding(
            get: { model.factorScreeningEnabled(node) },
            set: { model.setFactorScreeningEnabled(nodeID: node.id, enabled: $0) }
        )
    }

    private func factorConditionBinding(_ key: String) -> Binding<String> {
        Binding(
            get: { model.factorConditionValue(node, key: key) },
            set: { model.setFactorConditionValue(nodeID: node.id, key: key, value: $0) }
        )
    }

    private func factorOperatorTitle(_ op: String) -> String {
        ["eq": "等于", "ne": "不等于", "gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于", "between": "介于", "in": "属于"][op] ?? op
    }

    private var conditionFieldSelection: Binding<String> {
        Binding(
            get: { model.selectedNode.map { model.stringData($0, key: "field") } ?? "" },
            set: { model.selectConditionField(nodeID: node.id, path: $0) }
        )
    }

    private func parameterSelection(_ parameter: WorkflowScriptParameter) -> Binding<String> {
        Binding(
            get: { model.parameterValue(node: node, key: parameter.key)?.stringValue ?? "" },
            set: { value in
                model.setParameter(
                    nodeID: node.id,
                    key: parameter.key,
                    value: parameter.options.first(where: { $0.id == value })?.value
                )
            }
        )
    }

    private func parameterText(_ parameter: WorkflowScriptParameter) -> Binding<String> {
        Binding(
            get: { model.parameterValue(node: node, key: parameter.key)?.stringValue ?? "" },
            set: { value in
                let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
                let json: JSONValue?
                if trimmed.isEmpty { json = nil }
                else if parameter.type == "integer" || parameter.type == "number" { json = Double(trimmed).map(JSONValue.number) ?? .string(value) }
                else { json = .string(value) }
                model.setParameter(nodeID: node.id, key: parameter.key, value: json)
            }
        )
    }

    private func parameterBool(_ parameter: WorkflowScriptParameter) -> Binding<Bool> {
        Binding(
            get: { model.parameterValue(node: node, key: parameter.key)?.boolValue ?? false },
            set: { model.setParameter(nodeID: node.id, key: parameter.key, value: .bool($0)) }
        )
    }

    private func field(_ title: String, key: String, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: stringBinding(key))
                .textFieldStyle(.plain)
                .font(.system(size: 11.5))
                .padding(.horizontal, 8)
                .frame(height: 30)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
        }
    }

    private func numberField(_ title: String, key: String, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: numberBinding(key))
                .textFieldStyle(.plain)
                .font(.system(size: 11.5, design: .monospaced))
                .padding(.horizontal, 8)
                .frame(height: 30)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
        }
    }

    private func stringBinding(_ key: String) -> Binding<String> {
        Binding(
            get: { model.selectedNode.map { model.stringData($0, key: key) } ?? "" },
            set: { model.setStringData(nodeID: node.id, key: key, value: $0) }
        )
    }

    private func numberBinding(_ key: String) -> Binding<String> {
        Binding(
            get: { model.selectedNode.map { model.stringData($0, key: key) } ?? "" },
            set: { model.setNumberData(nodeID: node.id, key: key, value: $0) }
        )
    }

    private func boolBinding(_ key: String) -> Binding<Bool> {
        Binding(
            get: { model.selectedNode.map { model.boolData($0, key: key) } ?? false },
            set: { model.setBoolData(nodeID: node.id, key: key, value: $0) }
        )
    }
}

private struct WorkflowCapabilityPicker: View {
    enum Kind {
        case dataAPI
        case factor

        var title: String { self == .dataAPI ? "选择数据接口" : "选择数据因子" }
        var subtitle: String { self == .dataAPI ? "搜索 fin-data 中允许在工作流运行的数据接口。" : "搜索后端因子目录，可筛选因子会额外标记。" }
        var placeholder: String { self == .dataAPI ? "搜索名称、路径或标签" : "搜索名称、因子 Key 或分类" }
    }

    @Environment(\.dismiss) private var dismiss
    let capabilities: [WorkflowCapability]
    let selectedKey: String?
    let kind: Kind
    let select: (String) -> Void
    @State private var query = ""

    private var filtered: [WorkflowCapability] {
        let keyword = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !keyword.isEmpty else { return capabilities }
        return capabilities.filter { capability in
            [
                capability.displayTitle,
                capability.key,
                capability.path ?? "",
                capability.category,
                capability.source,
                capability.tags.joined(separator: " "),
            ]
            .joined(separator: " ")
            .lowercased()
            .contains(keyword)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(kind.title).font(MyFundTypography.sheetTitle)
                    Text(kind.subtitle).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button("完成") { dismiss() }
                    .buttonStyle(SecondaryActionButtonStyle())
            }
            .padding(20)

            Divider()

            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(MyFundPalette.tertiaryText)
                TextField(kind.placeholder, text: $query)
                    .textFieldStyle(.plain)
                if !query.isEmpty {
                    Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.plain).foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            .padding(.horizontal, 11)
            .frame(height: 38)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
            .padding(16)

            HStack {
                Text("可用 \(filtered.count) 项")
                Spacer()
                if let selectedKey, let selected = capabilities.first(where: { $0.key == selectedKey }) {
                    Text("当前：\(selected.displayTitle)").lineLimit(1)
                }
            }
            .font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            .padding(.horizontal, 18).padding(.bottom, 8)

            Divider()

            if filtered.isEmpty {
                ContentUnavailableView("未找到匹配项", systemImage: "magnifyingglass", description: Text("试试其他名称、Key 或分类。"))
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        ForEach(filtered) { capability in
                            capabilityRow(capability)
                        }
                    }
                    .padding(16)
                }
            }
        }
        .frame(width: 620, height: 540)
        .background(MyFundPalette.appBackground)
    }

    private func capabilityRow(_ capability: WorkflowCapability) -> some View {
        let selected = capability.key == selectedKey
        return Button {
            select(capability.key)
        } label: {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 9)
                        .fill(selected ? MyFundPalette.action : MyFundPalette.secondarySurface)
                    Image(systemName: kind == .dataAPI ? "arrow.left.arrow.right" : "function")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(selected ? MyFundPalette.actionForeground : Color.primary)
                }
                .frame(width: 36, height: 36)

                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 7) {
                        Text(capability.displayTitle).font(.system(size: 13, weight: .semibold))
                        if kind == .dataAPI {
                            Text(capability.method ?? "GET")
                                .font(.caption2.weight(.bold)).foregroundStyle(MyFundPalette.systemBlue)
                        } else if capability.screenable {
                            Text("可筛选")
                                .font(.caption2.weight(.semibold)).foregroundStyle(MyFundPalette.success)
                        }
                    }
                    Text(kind == .dataAPI ? (capability.path ?? capability.key) : capability.resolvedFactorKey)
                        .font(.caption.monospaced())
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .lineLimit(1)
                    HStack(spacing: 8) {
                        Text(capability.source.isEmpty ? "myfund" : capability.source)
                        if !capability.freshness.isEmpty { Text(capability.freshness) }
                        if !capability.category.isEmpty { Text(capability.category) }
                        if !capability.tags.isEmpty { Text(capability.tags.prefix(2).joined(separator: " · ")) }
                    }
                    .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                }

                Spacer(minLength: 8)
                if selected {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 17)).foregroundStyle(MyFundPalette.success)
                } else {
                    Image(systemName: "chevron.right")
                        .font(.caption.weight(.semibold)).foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            .padding(12)
            .background(selected ? MyFundPalette.systemBlue.opacity(0.06) : MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 11))
            .overlay { RoundedRectangle(cornerRadius: 11).stroke(selected ? MyFundPalette.systemBlue.opacity(0.35) : MyFundPalette.separator) }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}
