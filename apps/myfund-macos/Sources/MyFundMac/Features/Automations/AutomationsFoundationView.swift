import AppKit
import SwiftUI

struct AutomationsFoundationView: View {
    enum Tab: Hashable { case tasks, runs }

    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = AutomationsViewModel()
    @State private var tab: Tab = .tasks
    @State private var selectedTask: AutomationTask?
    @State private var selectedRun: AutomationRun?
    @State private var pendingRunTask: AutomationTask?
    @State private var pendingCancelTask: AutomationTask?
    @State private var pendingDeleteTask: AutomationTask?
    @State private var pendingDeleteRun: AutomationRun?
    @State private var editorPresentation: WorkflowEditorPresentation?
    let onOpenArtifact: (String) -> Void

    init(onOpenArtifact: @escaping (String) -> Void = { _ in }) {
        self.onOpenArtifact = onOpenArtifact
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                PageHeader(title: "自动化", subtitle: "让 myfund 按计划执行任务，并把结果推送到你的通知渠道。") {
                    Button { editorPresentation = WorkflowEditorPresentation(task: nil) } label: {
                        Label("新建自动化", systemImage: "plus")
                    }
                        .buttonStyle(PrimaryActionButtonStyle())
                }

                PillSegment(options: [(.tasks, "自动化"), (.runs, "执行结果")], selection: $tab)
                if let error = model.errorMessage { ErrorBanner(message: error) }
                if let message = model.statusMessage {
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

                if model.isLoading && model.tasks.isEmpty {
                    LoadingOverlay(title: "正在读取自动化任务…")
                        .frame(maxWidth: .infinity, minHeight: 360)
                } else if tab == .runs {
                    if let stats = model.stats {
                        AutomationStatsStrip(stats: stats)
                    }
                    AutomationRunsPanel(
                        runs: model.runs,
                        total: model.totalRuns,
                        canLoadMore: model.canLoadMoreRuns,
                        isLoadingMore: model.isLoadingMore,
                        openTask: { selectedRun = $0 },
                        deleteRun: { pendingDeleteRun = $0 },
                        loadMore: {
                            Task {
                                await model.loadMoreRuns(
                                    apiClient: environment.apiClient,
                                    preview: environment.isPreview
                                )
                            }
                        }
                    )
                } else if model.tasks.isEmpty {
                    ContentUnavailableView {
                        Label("还没有自动化", systemImage: "clock.badge.plus")
                    } description: {
                        Text("创建一个市场监控、定时扫描或报告任务。")
                    } actions: {
                        Button("新建自动化") { editorPresentation = WorkflowEditorPresentation(task: nil) }
                            .buttonStyle(PrimaryActionButtonStyle())
                    }
                    .frame(maxWidth: .infinity, minHeight: 400)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
                } else {
                    if !model.building.isEmpty { automationGroup("构建中", tasks: model.building) }
                    if !model.active.isEmpty { automationGroup("检测中", tasks: model.active) }
                    if !model.paused.isEmpty { automationGroup("已暂停", tasks: model.paused) }
                }
            }
            .frame(maxWidth: MyFundLayout.pageContentWidth, alignment: .leading)
            .padding(.horizontal, MyFundLayout.pageHorizontalGutter)
            .padding(.top, 30)
            .padding(.bottom, 36)
            .frame(maxWidth: .infinity, alignment: .top)
        }
        .navigationTitle("自动化")
        .task(id: model.statusMessage) {
            guard let message = model.statusMessage else { return }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            if model.statusMessage == message { model.statusMessage = nil }
        }
        .task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        .task(id: model.tasks.filter(\.isExecuting).map(\.id)) {
            guard !environment.isPreview, model.tasks.contains(where: \.isExecuting) else { return }
            while !Task.isCancelled, model.tasks.contains(where: \.isExecuting) {
                try? await Task.sleep(for: .seconds(8))
                guard !Task.isCancelled else { return }
                await model.load(apiClient: environment.apiClient, preview: false)
            }
        }
        .sheet(item: $selectedTask) { task in
            AutomationDetailSheet(
                task: task,
                openEditor: {
                    editorPresentation = WorkflowEditorPresentation(task: task)
                },
                requestRun: {
                    selectedTask = nil
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { pendingRunTask = task }
                },
                requestCancel: {
                    selectedTask = nil
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { pendingCancelTask = task }
                }
            )
                .environmentObject(environment)
        }
        .sheet(item: $selectedRun, onDismiss: {
            Task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        }) { run in
            AutomationRunDetailSheet(
                run: run,
                onOpenArtifact: { path in
                    selectedRun = nil
                    onOpenArtifact(path)
                },
                onDelete: { run in
                    selectedRun = nil
                    pendingDeleteRun = run
                }
            )
                .environmentObject(environment)
        }
        .sheet(item: $editorPresentation, onDismiss: {
            Task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        }) { presentation in
            WorkflowEditorView(task: presentation.task)
                .environmentObject(environment)
        }
        .alert("立即执行自动化？", isPresented: runConfirmationBinding, presenting: pendingRunTask) { task in
            Button("取消", role: .cancel) { pendingRunTask = nil }
            Button("执行") {
                pendingRunTask = nil
                Task {
                    if await model.run(task, apiClient: environment.apiClient, preview: environment.isPreview) {
                        tab = .runs
                    }
                }
            }
        } message: { task in
            Text("将立即运行“\(task.name)”。执行可能调用市场数据与 Agent，并消耗点数。")
        }
        .alert("停止正在执行的任务？", isPresented: cancelConfirmationBinding, presenting: pendingCancelTask) { task in
            Button("继续执行", role: .cancel) { pendingCancelTask = nil }
            Button("请求停止", role: .destructive) {
                pendingCancelTask = nil
                Task { await model.cancel(task, apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: { task in
            Text("将向服务端请求停止“\(task.name)”。任务可能需要短暂时间完成当前步骤后退出。")
        }
        .alert("删除自动化？", isPresented: deleteConfirmationBinding, presenting: pendingDeleteTask) { task in
            Button("取消", role: .cancel) { pendingDeleteTask = nil }
            Button("删除", role: .destructive) {
                pendingDeleteTask = nil
                Task { await model.delete(task, apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: { task in
            Text("将永久删除“\(task.name)”的任务定义。已生成的产物仍会保留在产物页。")
        }
        .alert("删除执行记录？", isPresented: deleteRunConfirmationBinding, presenting: pendingDeleteRun) { run in
            Button("取消", role: .cancel) { pendingDeleteRun = nil }
            Button("删除", role: .destructive) {
                pendingDeleteRun = nil
                Task { await model.deleteRun(run, apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: { run in
            Text("将删除运行 #\(run.id) 的执行记录。任务本身及已生成的产物不会被删除。")
        }
    }

    private var runConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingRunTask != nil },
            set: { if !$0 { pendingRunTask = nil } }
        )
    }

    private var deleteConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingDeleteTask != nil },
            set: { if !$0 { pendingDeleteTask = nil } }
        )
    }

    private var cancelConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingCancelTask != nil },
            set: { if !$0 { pendingCancelTask = nil } }
        )
    }

    private var deleteRunConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingDeleteRun != nil },
            set: { if !$0 { pendingDeleteRun = nil } }
        )
    }

    private func automationGroup(_ title: String, tasks: [AutomationTask]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MyFundPalette.secondaryText)
                Text("\(tasks.count)")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(MyFundPalette.secondarySurface, in: Capsule())
            }

            LazyVGrid(columns: [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)], spacing: 14) {
                ForEach(tasks) { task in
                    AutomationCard(
                        task: task,
                        openDetail: { selectedTask = task },
                        openEditor: {
                            editorPresentation = WorkflowEditorPresentation(task: task)
                        },
                        run: { pendingRunTask = task },
                        cancel: { pendingCancelTask = task },
                        toggleEnabled: {
                            Task { await model.toggleEnabled(task, apiClient: environment.apiClient, preview: environment.isPreview) }
                        },
                        delete: { pendingDeleteTask = task },
                        isMutating: model.mutatingTaskIDs.contains(task.id)
                    )
                }
            }
        }
    }

}

private struct WorkflowEditorPresentation: Identifiable {
    let id = UUID()
    let task: AutomationTask?
}

private struct AutomationStatsStrip: View {
    let stats: AutomationStatsResponse

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("今日运行概览")
                    .font(.system(size: 13.5, weight: .semibold))
                Text(stats.date)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MyFundPalette.tertiaryText)
                Spacer()
                Text("成功率 \(successRateText)")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(stats.successRate == nil ? MyFundPalette.tertiaryText : MyFundPalette.success)
            }

            HStack(spacing: 10) {
                statCard("任务总数", value: stats.taskTotal, image: "square.stack.3d.up", color: MyFundPalette.systemBlue)
                statCard("成功 / 部分", value: stats.successfulCount, image: "checkmark.circle", color: MyFundPalette.success)
                statCard("失败", value: stats.todayFailed, image: "xmark.octagon", color: MyFundPalette.marketUp)
                statCard("运行中", value: stats.todayRunning, image: "arrow.triangle.2.circlepath", color: MyFundPalette.warning)
            }
        }
        .padding(15)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
    }

    private var successRateText: String {
        guard let rate = stats.successRate else { return "—" }
        return "\(Int((rate * 100).rounded()))%"
    }

    private func statCard(_ title: String, value: Int, image: String, color: Color) -> some View {
        HStack(spacing: 10) {
            Image(systemName: image)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(color)
                .frame(width: 30, height: 30)
                .background(color.opacity(0.09), in: RoundedRectangle(cornerRadius: 8))
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                Text("\(value)")
                    .font(.system(size: 18, weight: .bold))
            }
            Spacer()
        }
        .padding(.horizontal, 12)
        .frame(maxWidth: .infinity, minHeight: 54)
        .background(MyFundPalette.secondarySurface.opacity(0.54), in: RoundedRectangle(cornerRadius: 10))
    }
}

private struct AutomationRunsPanel: View {
    let runs: [AutomationRun]
    let total: Int
    let canLoadMore: Bool
    let isLoadingMore: Bool
    let openTask: (AutomationRun) -> Void
    let deleteRun: (AutomationRun) -> Void
    let loadMore: () -> Void
    @State private var filter: AutomationRunFilter = .all

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("最近执行")
                    .font(.system(size: 14, weight: .semibold))
                Text("\(total)")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(MyFundPalette.secondarySurface, in: Capsule())
                Spacer()
                Menu {
                    Picker("状态筛选", selection: $filter) {
                        ForEach(AutomationRunFilter.allCases) { option in
                            Text(option.title).tag(option)
                        }
                    }
                } label: {
                    Label(filter.title, systemImage: "line.3.horizontal.decrease")
                }
                .menuStyle(.borderlessButton)
                .fixedSize()
                Text("已加载 \(runs.count) / \(total)")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }

            if filteredRuns.isEmpty {
                ContentUnavailableView {
                    Label(filter == .all ? "暂无执行结果" : "没有符合筛选的记录", systemImage: "list.bullet.clipboard")
                } description: {
                    Text(filter == .all ? "自动化运行后，结果、产物和质量评估会出现在这里。" : "试试切换到其他运行状态。")
                }
                .frame(maxWidth: .infinity, minHeight: 360)
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
            } else {
                VStack(spacing: 0) {
                    HStack(spacing: 16) {
                        tableHeading("任务", width: nil)
                        tableHeading("开始时间", width: 150)
                        tableHeading("状态", width: 92)
                        tableHeading("结果与产物", width: 230)
                        tableHeading("质量", width: 72)
                        Color.clear.frame(width: 26)
                    }
                    .padding(.horizontal, 18)
                    .frame(height: 44)
                    .background(MyFundPalette.secondarySurface.opacity(0.58))

                    ForEach(Array(filteredRuns.enumerated()), id: \.element.id) { index, run in
                        AutomationRunRow(run: run, openTask: { openTask(run) }, deleteRun: { deleteRun(run) })
                        if index < filteredRuns.count - 1 { Divider().padding(.leading, 18) }
                    }
                }
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
                .clipShape(RoundedRectangle(cornerRadius: 13, style: .continuous))
            }

            if canLoadMore {
                HStack {
                    Spacer()
                    Button {
                        loadMore()
                    } label: {
                        if isLoadingMore {
                            ProgressView().controlSize(.small)
                        } else {
                            Label("加载更多", systemImage: "chevron.down")
                        }
                    }
                    .buttonStyle(SecondaryActionButtonStyle())
                    .disabled(isLoadingMore)
                    Spacer()
                }
            }
        }
    }

    private var filteredRuns: [AutomationRun] {
        runs.filter(filter.matches)
    }

    private func tableHeading(_ title: String, width: CGFloat?) -> some View {
        Text(title)
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(MyFundPalette.tertiaryText)
            .frame(maxWidth: width == nil ? .infinity : nil, alignment: .leading)
            .frame(width: width, alignment: .leading)
    }
}

private enum AutomationRunFilter: String, CaseIterable, Identifiable {
    case all
    case finished
    case attention
    case running
    case failed

    var id: String { rawValue }

    var title: String {
        switch self {
        case .all: return "全部状态"
        case .finished: return "已完成"
        case .attention: return "待处理"
        case .running: return "运行中"
        case .failed: return "失败"
        }
    }

    func matches(_ run: AutomationRun) -> Bool {
        switch self {
        case .all:
            return true
        case .finished:
            return ["success", "partial", "completed"].contains(run.status)
        case .attention:
            return ["waiting_user", "waiting_proposal", "needs_input", "clarification"].contains(run.status)
        case .running:
            return ["running", "executing", "cancelling"].contains(run.status)
        case .failed:
            return ["failed", "error"].contains(run.status)
        }
    }
}

private struct AutomationRunRow: View {
    let run: AutomationRun
    let openTask: () -> Void
    let deleteRun: () -> Void
    @State private var hovering = false

    var body: some View {
        HStack(spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text(run.taskName ?? "任务 #\(run.taskID ?? 0)")
                    .font(.system(size: 13.5, weight: .semibold))
                    .lineLimit(1)
                Text(triggerText)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            VStack(alignment: .leading, spacing: 3) {
                Text(compactDate(run.startedAt ?? run.createdAt))
                    .font(.system(size: 12.5, design: .monospaced))
                if let finishedAt = run.finishedAt {
                    Text("完成 \(compactTime(finishedAt))")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            .frame(width: 150, alignment: .leading)

            StatusPill(title: status.title, color: status.color)
                .frame(width: 92, alignment: .leading)

            VStack(alignment: .leading, spacing: 4) {
                if let pending = run.pending {
                    Label(pending.question, systemImage: "questionmark.bubble")
                        .foregroundStyle(MyFundPalette.warning)
                } else if let proposal = run.proposal, run.status == "waiting_proposal" {
                    Label(proposal.name, systemImage: "wand.and.stars")
                        .foregroundStyle(MyFundPalette.warning)
                } else if let error = run.error, !error.isEmpty {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(MyFundPalette.marketUp)
                } else if let warning = run.warning, !warning.isEmpty {
                    Label(warning, systemImage: "exclamationmark.circle")
                        .foregroundStyle(MyFundPalette.warning)
                } else if let name = run.outputName {
                    Label(name, systemImage: "doc.text")
                        .foregroundStyle(.primary)
                } else {
                    Text("尚未生成产物")
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            .font(.system(size: 11.5))
            .lineLimit(2)
            .frame(width: 230, alignment: .leading)

            if let band = run.reportQualityBand {
                Text(band)
                    .font(.system(size: 12, weight: .bold))
                    .frame(width: 28, height: 28)
                    .background(qualityColor.opacity(0.12), in: Circle())
                    .foregroundStyle(qualityColor)
                    .frame(width: 72, alignment: .leading)
            } else {
                Text("—")
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .frame(width: 72, alignment: .leading)
            }

            Button(action: openTask) { Image(systemName: "chevron.right") }
                .buttonStyle(.plain)
                .foregroundStyle(hovering ? Color.primary : MyFundPalette.tertiaryText)
                .frame(width: 26)
                .offset(x: hovering ? 2 : 0)
                .help("查看任务详情")
        }
        .padding(.horizontal, 18)
        .frame(minHeight: 72)
        .contentShape(Rectangle())
        .background(hovering ? MyFundPalette.secondarySurface.opacity(0.58) : Color.clear)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
        .onTapGesture(perform: openTask)
        .contextMenu {
            Button("查看详情", systemImage: "doc.text.magnifyingglass", action: openTask)
            Divider()
            Button("删除执行记录", systemImage: "trash", role: .destructive, action: deleteRun)
        }
    }

    private var status: (title: String, color: Color) {
        switch run.status {
        case "success", "completed", "done": return ("已完成", MyFundPalette.success)
        case "running", "executing": return ("执行中", MyFundPalette.systemBlue)
        case "waiting_user", "pending": return ("待确认", MyFundPalette.warning)
        case "waiting_proposal": return ("待批准", MyFundPalette.warning)
        case "failed", "error": return ("失败", MyFundPalette.marketUp)
        default: return (run.status, MyFundPalette.secondaryText)
        }
    }

    private var triggerText: String {
        switch run.trigger {
        case "scheduler", "cron": return "计划调度"
        case "manual": return "手动执行"
        case "poll": return "持续监听"
        default: return run.trigger ?? "自动执行"
        }
    }

    private var qualityColor: Color {
        switch run.reportQualityBand?.uppercased() {
        case "A": MyFundPalette.success
        case "B": MyFundPalette.systemBlue
        case "C": MyFundPalette.warning
        default: MyFundPalette.secondaryText
        }
    }

    private func compactDate(_ value: String?) -> String {
        guard let value, !value.isEmpty else { return "—" }
        return value.replacingOccurrences(of: "T", with: " ").split(separator: "+").first.map(String.init) ?? value
    }

    private func compactTime(_ value: String) -> String {
        let normalized = value.replacingOccurrences(of: "T", with: " ")
        return normalized.split(separator: " ").last.map { String($0.prefix(8)) } ?? value
    }
}

private struct AutomationCard: View {
    let task: AutomationTask
    let openDetail: () -> Void
    let openEditor: () -> Void
    let run: () -> Void
    let cancel: () -> Void
    let toggleEnabled: () -> Void
    let delete: () -> Void
    let isMutating: Bool
    @State private var hovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 10) {
                Text(task.name).font(MyFundTypography.cardTitle).lineLimit(1)
                Spacer()
                StatusPill(title: statusTitle, color: statusColor)
            }

            Text(task.description?.isEmpty == false ? task.description! : "暂无描述")
                .font(.system(size: 13))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineLimit(2)
                .frame(maxWidth: .infinity, minHeight: 39, alignment: .topLeading)

            HStack(spacing: 7) {
                Image(systemName: task.scheduleType == "none" ? "hand.raised" : "calendar.badge.clock")
                Text(scheduleText)
                if let channel = task.notifyChannel {
                    Text("·")
                    Text(channelName(channel))
                }
            }
            .font(.system(size: 11.5))
            .foregroundStyle(MyFundPalette.tertiaryText)

            Divider()

            HStack(spacing: 15) {
                Button("调度器", action: openEditor)
                Button("详情", action: openDetail)
                Button("编辑", action: openEditor)
                if task.isExecuting {
                    Button("停止", action: cancel)
                        .foregroundStyle(MyFundPalette.marketUp)
                        .disabled(isMutating)
                        .help("请求停止当前执行")
                } else {
                    Button("执行", action: run)
                        .disabled(task.isBuilding || isMutating)
                        .help(task.isBuilding ? "构建完成后可执行" : "立即执行一次")
                }
                Button(task.isPaused ? "启用" : "暂停", action: toggleEnabled)
                    .disabled(task.isBuilding || task.isExecuting || isMutating)
                    .help(task.isPaused ? "恢复计划调度" : "暂停计划调度")
                Button("删除", action: delete)
                    .disabled(task.isBuilding || task.isExecuting || isMutating)
                    .help("删除自动化")
                Spacer(minLength: 0)
            }
            .font(.system(size: 11.5))
            .buttonStyle(.plain)
            .foregroundStyle(MyFundPalette.secondaryText)
        }
        .padding(18)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .stroke(
                    hovering ? MyFundPalette.systemBlue.opacity(0.30) : MyFundPalette.separator,
                    lineWidth: 1
                )
        }
        .shadow(color: .black.opacity(hovering ? 0.07 : 0.025), radius: hovering ? 11 : 3, y: hovering ? 5 : 1)
        .scaleEffect(hovering ? 1.003 : 1)
        .contentShape(Rectangle())
        .animation(.easeOut(duration: 0.15), value: hovering)
        .onHover { hovering = $0 }
        .onTapGesture(perform: openDetail)
    }

    private var statusTitle: String {
        if task.isBuilding { return "构建中" }
        if task.isExecuting { return "执行中" }
        return task.isPaused ? "已暂停" : "检测中"
    }

    private var statusColor: Color {
        if task.isBuilding || task.isExecuting { return MyFundPalette.systemBlue }
        return task.isPaused ? MyFundPalette.secondaryText : .primary
    }

    private var scheduleText: String {
        switch task.scheduleType {
        case "none": return "不自动执行"
        case "daily": return "每天 \(task.scheduleValue) · \(task.timezone ?? "Asia/Shanghai")"
        case "cron": return "cron \(task.scheduleValue) · \(task.timezone ?? "Asia/Shanghai")"
        case "interval": return "每 \(task.scheduleValue)"
        default: return task.scheduleValue.isEmpty ? "未设置计划" : task.scheduleValue
        }
    }

    private func channelName(_ value: String) -> String {
        ["wechat": "微信", "feishu": "飞书", "dingtalk": "钉钉", "email": "邮件", "qq": "QQ", "telegram": "Telegram"][value] ?? value
    }
}

private struct AutomationDetailSheet: View {
    private enum DetailTab: String, CaseIterable, Identifiable {
        case overview = "概览"
        case monitor = "监控"
        case package = "任务包"

        var id: String { rawValue }
    }

    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = AutomationDetailViewModel()
    @State private var tab: DetailTab = .overview
    let task: AutomationTask
    let openEditor: () -> Void
    let requestRun: () -> Void
    let requestCancel: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text(displayTask.name)
                    .font(MyFundTypography.sheetTitle)
                    .lineLimit(1)
                StatusPill(title: statusTitle, color: statusColor)
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .foregroundStyle(MyFundPalette.secondaryText)
                .accessibilityLabel("关闭")
            }
            .padding(.horizontal, 28)
            .padding(.top, 20)
            .padding(.bottom, 14)

            Picker("详情页面", selection: $tab) {
                ForEach(DetailTab.allCases) { item in
                    Text(item.rawValue).tag(item)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 330)
            .padding(.bottom, 15)

            Divider()

            Group {
                switch tab {
                case .overview: overview
                case .monitor: monitor
                case .package: packageBrowser
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            Divider()
            HStack {
                Text("任务 #\(displayTask.id)")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
                Spacer()
                Button("关闭") { dismiss() }
                    .buttonStyle(SecondaryActionButtonStyle())
                if displayTask.isExecuting {
                    Button("停止任务") { requestCancel() }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .foregroundStyle(MyFundPalette.marketUp)
                } else {
                    Button("立即执行") { requestRun() }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(displayTask.isBuilding)
                }
                Button("编辑任务") {
                    dismiss()
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { openEditor() }
                }
                .buttonStyle(PrimaryActionButtonStyle())
            }
            .padding(.horizontal, 28)
            .padding(.vertical, 16)
        }
        .frame(width: 900, height: 720)
        .background(MyFundPalette.appBackground)
        .task(id: model.statusMessage) {
            guard let message = model.statusMessage else { return }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            if model.statusMessage == message { model.statusMessage = nil }
        }
        .task {
            await model.load(summary: task, apiClient: environment.apiClient, preview: environment.isPreview)
        }
    }

    private var displayTask: AutomationTask { model.task ?? task }

    private var overview: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                loadingAndMessages
                VStack(alignment: .leading, spacing: 12) {
                    Text(displayTask.description?.isEmpty == false ? displayTask.description! : "暂无描述")
                        .font(.system(size: 14))

                    if let prompt = displayTask.prompt, !prompt.isEmpty {
                        Text(prompt)
                            .font(.system(size: 12.5))
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .textSelection(.enabled)
                            .padding(16)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(MyFundPalette.secondarySurface.opacity(0.7), in: RoundedRectangle(cornerRadius: 10))
                    }
                }

                detailSection("执行计划") {
                    DetailGridRow(icon: "calendar.badge.clock", title: scheduleTitle, subtitle: displayTask.timezone ?? "Asia/Shanghai")
                    if let channel = displayTask.notifyChannel {
                        DetailGridRow(icon: "bell", title: "结果推送", subtitle: channelTitle(channel))
                    }
                    if let symbols = displayTask.symbols, !symbols.isEmpty {
                        DetailGridRow(icon: "chart.line.uptrend.xyaxis", title: "监控标的", subtitle: symbols.joined(separator: " · "))
                    }
                }

                detailSection("运行资源") {
                    DetailGridRow(icon: "scope", title: "历史命中", subtitle: model.signalsUnavailable ? "暂不可用" : "\(model.signalTotal) 条")
                    DetailGridRow(icon: "shippingbox", title: "任务包", subtitle: model.packageExists ? "\(model.packageFiles.count) 个文件" : "尚未生成")
                }

                versionsSection
            }
            .padding(28)
        }
    }

    private var monitor: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                loadingAndMessages
                HStack(alignment: .center, spacing: 14) {
                    ZStack {
                        Circle().fill(MyFundPalette.systemBlue.opacity(0.10))
                        Image(systemName: "scope").foregroundStyle(MyFundPalette.systemBlue)
                    }
                    .frame(width: 42, height: 42)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("监控试跑").font(MyFundTypography.cardTitle)
                        Text("用最新行情执行哨兵节点，不触发正式通知或任务。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    Button {
                        Task { await model.testWatch(apiClient: environment.apiClient, preview: environment.isPreview) }
                    } label: {
                        if model.isTestingWatch {
                            HStack(spacing: 7) { ProgressView().controlSize(.small); Text("试跑中") }
                        } else {
                            Label("试跑监控", systemImage: "play.fill")
                        }
                    }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(model.isTestingWatch || displayTask.taskType != "workflow")
                }
                .padding(18)
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
                .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }

                if let test = model.watchTest { watchTestSection(test) }

                VStack(alignment: .leading, spacing: 11) {
                    HStack {
                        Text("命中历史").font(.system(size: 13.5, weight: .bold))
                        if model.signalTotal > 0 {
                            Text("\(model.signalTotal)")
                                .font(.caption2.weight(.bold))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(MyFundPalette.secondarySurface, in: Capsule())
                        }
                        Spacer()
                    }
                    if model.signalsUnavailable {
                        monitorEmpty(icon: "wifi.exclamationmark", title: "信号服务暂不可用", subtitle: "任务的其他信息仍可正常查看。")
                    } else if model.signals.isEmpty {
                        monitorEmpty(icon: "scope", title: "尚无命中记录", subtitle: "条件命中后，这里会保留时间、节点和执行动作。")
                    } else {
                        VStack(spacing: 0) {
                            ForEach(Array(model.signals.enumerated()), id: \.element.id) { index, signal in
                                signalRow(signal)
                                if index < model.signals.count - 1 { Divider().padding(.leading, 43) }
                            }
                        }
                        .padding(.horizontal, 16)
                        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
                        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
                    }
                }
            }
            .padding(28)
        }
    }

    private var packageBrowser: some View {
        VStack(spacing: 0) {
            loadingAndMessages.padding(.horizontal, 22).padding(.top, 16)
            if !model.packageExists {
                ContentUnavailableView {
                    Label("任务包尚未生成", systemImage: "shippingbox")
                } description: {
                    Text("构建完成后，可在这里检查脚本、配置与通知模板。")
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                HSplitView {
                    VStack(spacing: 0) {
                        HStack {
                            Text("文件").font(.system(size: 12.5, weight: .bold))
                            Spacer()
                            Text("\(model.packageFiles.count)")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                        .padding(.horizontal, 15)
                        .frame(height: 42)
                        Divider()
                        ScrollView {
                            LazyVStack(spacing: 3) {
                                ForEach(model.packageFiles) { entry in
                                    Button {
                                        Task { await model.openPackageFile(entry, apiClient: environment.apiClient, preview: environment.isPreview) }
                                    } label: {
                                        HStack(spacing: 10) {
                                            Image(systemName: fileIcon(entry.path))
                                                .font(.system(size: 13))
                                                .frame(width: 18)
                                                .foregroundStyle(fileColor(entry.path))
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(entry.name).font(.system(size: 12.5, weight: .medium)).lineLimit(1)
                                                Text(entry.directory).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText).lineLimit(1)
                                            }
                                            Spacer(minLength: 4)
                                            Text(byteCount(entry.size)).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                                        }
                                        .padding(.horizontal, 11)
                                        .frame(height: 48)
                                        .background(
                                            model.selectedPackagePath == entry.path ? MyFundPalette.selectedSurface : Color.clear,
                                            in: RoundedRectangle(cornerRadius: 7)
                                        )
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(7)
                        }
                    }
                    .frame(minWidth: 235, idealWidth: 270, maxWidth: 320)
                    .background(MyFundPalette.surface)

                    VStack(spacing: 0) {
                        HStack(spacing: 8) {
                            Image(systemName: "doc.text").foregroundStyle(MyFundPalette.tertiaryText)
                            Text(model.selectedPackagePath ?? "选择文件以预览")
                                .font(.system(size: 12, weight: .medium, design: .monospaced))
                                .lineLimit(1)
                            Spacer()
                            if let file = model.packageFile { Text(byteCount(file.size)).font(.caption).foregroundStyle(MyFundPalette.tertiaryText) }
                            if let path = model.selectedPackagePath {
                                Button {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(path, forType: .string)
                                } label: { Image(systemName: "doc.on.doc") }
                                    .buttonStyle(.plain)
                                    .help("复制路径")
                            }
                        }
                        .padding(.horizontal, 15)
                        .frame(height: 42)
                        .background(MyFundPalette.secondarySurface.opacity(0.55))
                        Divider()
                        if model.isLoadingPackageFile {
                            LoadingOverlay(title: "正在读取文件…").frame(maxWidth: .infinity, maxHeight: .infinity)
                        } else if let file = model.packageFile {
                            ScrollView([.horizontal, .vertical]) {
                                Text(file.content.isEmpty ? "（空文件）" : file.content)
                                    .font(.system(size: 12, design: .monospaced))
                                    .lineSpacing(3)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .topLeading)
                                    .padding(18)
                            }
                            .background(MyFundPalette.surface)
                        } else {
                            ContentUnavailableView("选择文件", systemImage: "doc.text.magnifyingglass", description: Text("任务包只读展示，不会修改线上脚本。"))
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                        }
                    }
                    .frame(minWidth: 480)
                }
                .padding(22)
            }
        }
    }

    @ViewBuilder private var loadingAndMessages: some View {
        if model.isLoading {
            HStack(spacing: 8) { ProgressView().controlSize(.small); Text("正在读取最新定义…") }
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
        }
        if let error = model.errorMessage { ErrorBanner(message: error) }
        if let message = model.statusMessage {
            Label(message, systemImage: "checkmark.circle.fill")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(MyFundPalette.success)
                .padding(.horizontal, 13)
                .frame(maxWidth: .infinity, minHeight: 38, alignment: .leading)
                .background(MyFundPalette.success.opacity(0.08), in: RoundedRectangle(cornerRadius: 9))
        }
    }

    private var versionsSection: some View {
        detailSection("版本历史") {
            if model.versions.isEmpty {
                Text("暂无版本记录").font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(model.versions.enumerated()), id: \.element.id) { index, version in
                        HStack(alignment: .top, spacing: 12) {
                            Text("v\(version.version)")
                                .font(.system(size: 12.5, weight: .bold, design: .monospaced))
                                .frame(width: 35, alignment: .leading)
                            VStack(alignment: .leading, spacing: 4) {
                                HStack(spacing: 7) {
                                    Text(version.changeNote ?? "版本更新").font(.system(size: 12.5, weight: .medium))
                                    if version.isCurrent {
                                        Text("当前").font(.caption2.weight(.semibold)).foregroundStyle(MyFundPalette.warning)
                                            .padding(.horizontal, 6).padding(.vertical, 2)
                                            .background(MyFundPalette.warning.opacity(0.10), in: Capsule())
                                    }
                                }
                                Text([version.createdAt, version.createdBy].compactMap { $0 }.joined(separator: " · "))
                                    .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                            }
                            Spacer()
                        }
                        .padding(.vertical, 11)
                        if index < model.versions.count - 1 { Divider() }
                    }
                }
            }
        }
    }

    private func watchTestSection(_ test: AutomationWatchTestResponse) -> some View {
        detailSection("本次试跑") {
            HStack(spacing: 10) {
                Image(systemName: test.hit ? "checkmark.circle.fill" : "minus.circle.fill")
                    .foregroundStyle(test.hit ? MyFundPalette.success : MyFundPalette.warning)
                Text(test.hit ? "条件命中" : "条件未命中").font(.system(size: 14, weight: .bold))
                Spacer()
                Text("\(test.results.count) 个节点").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            }
            ForEach(test.results) { result in
                HStack(alignment: .top, spacing: 11) {
                    Image(systemName: result.ok ? (result.hit == false ? "minus.circle" : "checkmark.circle") : "xmark.octagon")
                        .foregroundStyle(result.ok ? (result.hit == false ? MyFundPalette.warning : MyFundPalette.success) : MyFundPalette.marketUp)
                        .frame(width: 18)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(result.nodeID).font(.system(size: 12, weight: .semibold, design: .monospaced))
                        Text(result.reason).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    Text("\(result.durationMs.formatted(.number.precision(.fractionLength(0 ... 1)))) ms")
                        .font(.caption2.monospacedDigit()).foregroundStyle(MyFundPalette.tertiaryText)
                }
                .padding(.vertical, 4)
            }
            if !test.scriptFields.isEmpty {
                Divider().padding(.vertical, 2)
                Text("可用字段").font(.system(size: 12.5, weight: .bold))
                ForEach(test.scriptFields.keys.sorted(), id: \.self) { nodeID in
                    ForEach(test.scriptFields[nodeID] ?? []) { field in
                        HStack(spacing: 10) {
                            Text(field.path).font(.system(size: 11.5, weight: .medium, design: .monospaced)).frame(width: 170, alignment: .leading)
                            Text(field.type).font(.caption).foregroundStyle(MyFundPalette.systemBlue).frame(width: 60, alignment: .leading)
                            Text(field.example.isEmpty ? "—" : field.example).font(.caption).foregroundStyle(MyFundPalette.secondaryText).lineLimit(1)
                            Spacer()
                            Text(nodeID).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        }
    }

    private func signalRow(_ signal: AutomationSignal) -> some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack {
                Circle().fill(MyFundPalette.success.opacity(0.10))
                Image(systemName: "bolt.fill").font(.system(size: 10)).foregroundStyle(MyFundPalette.success)
            }
            .frame(width: 30, height: 30)
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    Text(signal.reason.isEmpty ? "监控条件已命中" : signal.reason).font(.system(size: 12.5, weight: .semibold))
                    Text(signal.action == "trigger_run" ? "触发任务" : "发送通知")
                        .font(.caption2.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
                        .padding(.horizontal, 6).padding(.vertical, 2).background(MyFundPalette.secondarySurface, in: Capsule())
                }
                Text("\(signal.nodeID) · \(signalTime(signal.firedAt))")
                    .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            }
            Spacer()
        }
        .padding(.vertical, 12)
    }

    private func monitorEmpty(icon: String, title: String, subtitle: String) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon).font(.system(size: 17)).foregroundStyle(MyFundPalette.tertiaryText).frame(width: 28)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.system(size: 12.5, weight: .semibold))
                Text(subtitle).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            }
            Spacer()
        }
        .padding(17)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func signalTime(_ timestamp: Double) -> String {
        guard timestamp > 0 else { return "时间未知" }
        return Date(timeIntervalSince1970: timestamp).formatted(date: .abbreviated, time: .shortened)
    }

    private func byteCount(_ size: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file)
    }

    private func fileIcon(_ path: String) -> String {
        switch (path as NSString).pathExtension.lowercased() {
        case "py": return "chevron.left.forwardslash.chevron.right"
        case "json": return "curlybraces"
        case "md": return "doc.richtext"
        default: return "doc.text"
        }
    }

    private func fileColor(_ path: String) -> Color {
        switch (path as NSString).pathExtension.lowercased() {
        case "py": return MyFundPalette.systemBlue
        case "json": return MyFundPalette.warning
        case "md": return MyFundPalette.success
        default: return MyFundPalette.secondaryText
        }
    }

    private var statusTitle: String {
        if displayTask.isBuilding { return "构建中" }
        if displayTask.isExecuting { return "执行中" }
        return displayTask.isPaused ? "已暂停" : "检测中"
    }

    private var statusColor: Color {
        if displayTask.isBuilding || displayTask.isExecuting { return MyFundPalette.systemBlue }
        return displayTask.isPaused ? MyFundPalette.secondaryText : MyFundPalette.success
    }

    private var scheduleTitle: String {
        switch displayTask.scheduleType {
        case "none": return "不自动执行"
        case "daily": return "每天 \(displayTask.scheduleValue)"
        case "cron": return "cron \(displayTask.scheduleValue)"
        case "interval": return "每 \(displayTask.scheduleValue)"
        default: return displayTask.scheduleValue.isEmpty ? "未设置计划" : displayTask.scheduleValue
        }
    }

    private func channelTitle(_ value: String) -> String {
        ["wechat": "微信", "feishu": "飞书", "dingtalk": "钉钉", "email": "邮件", "qq": "QQ", "telegram": "Telegram"][value] ?? value
    }

    private func detailSection<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 11) {
            Text(title).font(.system(size: 13.5, weight: .bold))
            VStack(alignment: .leading, spacing: 10) { content() }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
                .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
        }
    }
}

private struct DetailGridRow: View {
    let icon: String
    let title: String
    let subtitle: String

    var body: some View {
        HStack(spacing: 11) {
            Image(systemName: icon)
                .font(.system(size: 15))
                .frame(width: 24, height: 24)
                .foregroundStyle(MyFundPalette.secondaryText)
            Text(title).font(.system(size: 12.5, weight: .semibold))
            Spacer()
            Text(subtitle)
                .font(.system(size: 12.5))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineLimit(1)
        }
    }
}
