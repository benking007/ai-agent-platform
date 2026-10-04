import SwiftUI

struct SkillHubsFoundationView: View {
    private enum Tab: Hashable { case home, tasks }

    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = SkillHubsViewModel()
    @State private var tab: Tab = .home
    @State private var selectedInstallID = ""
    let onOpenPairing: () -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                PageHeader(
                    title: "SkillHubs",
                    subtitle: tab == .home ? "在你的常用 Agent 中植入 myfund，让它为你的 Agent 服务。" : "查看外部 Agent 创建的只读监控任务。"
                ) {
                    if tab == .tasks {
                        Button("刷新", systemImage: "arrow.clockwise") {
                            Task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
                        }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(model.isLoading)
                    }
                }

                PillSegment(options: [(.home, "首页"), (.tasks, "来自 Agent 的任务")], selection: $tab)

                if let error = model.errorMessage {
                    ErrorBanner(message: error)
                }

                switch tab {
                case .home:
                    introduction
                case .tasks:
                    tasksPanel
                }
            }
            .frame(maxWidth: MyFundLayout.pageContentWidth, alignment: .leading)
            .padding(.horizontal, MyFundLayout.pageHorizontalGutter)
            .padding(.top, 30)
            .padding(.bottom, 40)
            .frame(maxWidth: .infinity, alignment: .top)
        }
        .navigationTitle("SkillHubs")
        .task(id: tab) {
            guard tab == .tasks else { return }
            await model.load(apiClient: environment.apiClient, preview: environment.isPreview)
        }
        .sheet(item: $model.selectedTask) { task in
            SkillHubTaskDetailSheet(task: task)
        }
    }

    private var introduction: some View {
        VStack(spacing: 28) {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 260, maximum: 420), spacing: 18)], spacing: 18) {
                SkillHubStepCard(
                    step: 1,
                    systemImage: "storefront",
                    title: "从 SkillPay 选择 Skill",
                    description: "在货架上按商品单独订阅。"
                )
                SkillHubStepCard(
                    step: 2,
                    systemImage: "bubble.left.and.bubble.right",
                    title: "发给你的 Agent",
                    description: "把选好的技能发给你的 Agent，如 WorkBuddy、Codex 等。"
                )
                SkillHubStepCard(
                    step: 3,
                    systemImage: "arrow.up.right.square",
                    title: "在第三方 Agent 使用 myfund",
                    description: "在对话里让助手调用 myfund、创建任务。"
                )
            }

            SurfaceCard {
                HStack(spacing: 20) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 15, style: .continuous)
                            .fill(MyFundPalette.action)
                        Image(systemName: "cpu")
                            .font(.system(size: 25, weight: .medium))
                            .foregroundStyle(MyFundPalette.actionForeground)
                    }
                    .frame(width: 58, height: 58)

                    VStack(alignment: .leading, spacing: 5) {
                        Text("让你的 Agent 获得投资分析能力")
                            .font(MyFundTypography.sectionTitle)
                        Text("完成订阅和配对后，外部 Agent 创建的监控会同步显示在这里。")
                            .font(MyFundTypography.secondary)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }

                    Spacer(minLength: 16)

                    HStack(spacing: 10) {
                        Button("获取配对码", action: onOpenPairing)
                            .buttonStyle(SecondaryActionButtonStyle())
                        Link(destination: URL(string: "https://skillpay.alipay.com/public/myfund")!) {
                            Label("进入 Skill 商店", systemImage: "arrow.up.right")
                        }
                        .buttonStyle(PrimaryActionButtonStyle())
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var tasksPanel: some View {
        if model.isLoading && model.tasks.isEmpty {
            LoadingOverlay(title: "正在读取 Agent 任务…")
                .frame(maxWidth: .infinity, minHeight: 360)
        } else if model.tasks.isEmpty {
            emptyTasksPanel
        } else {
            VStack(alignment: .leading, spacing: 20) {
                HStack {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("已同步 \(model.tasks.count) 个任务")
                            .font(.system(size: 15, weight: .semibold))
                        Text("渠道任务仅可查看，编辑和删除请回原 Agent 对话操作。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    if model.installs.count > 1 {
                        Picker("设备", selection: $selectedInstallID) {
                            Text("全部设备").tag("")
                            ForEach(model.installs) { install in
                                Text("\(install.displayName) · \(install.installMasked)").tag(install.installMasked)
                            }
                        }
                        .frame(width: 260)
                    }
                }

                taskGroup(title: "检测中", tasks: visibleTasks.filter { !$0.isPaused })
                taskGroup(title: "已暂停", tasks: visibleTasks.filter(\.isPaused))
            }
        }
    }

    private var visibleTasks: [SkillHubTask] {
        model.tasks(for: selectedInstallID.isEmpty ? nil : selectedInstallID)
    }

    @ViewBuilder
    private func taskGroup(title: String, tasks: [SkillHubTask]) -> some View {
        if !tasks.isEmpty {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 8) {
                    Text(title).font(.system(size: 14, weight: .semibold))
                    Text("\(tasks.count)")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .padding(.horizontal, 7)
                        .frame(height: 21)
                        .background(MyFundPalette.secondarySurface, in: Capsule())
                }

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 410, maximum: 720), spacing: 16)], spacing: 16) {
                    ForEach(tasks) { task in
                        SkillHubTaskCard(
                            task: task,
                            isLoadingDetail: model.loadingDetailID == task.channel.watchID
                        ) {
                            Task {
                                await model.openDetail(task, apiClient: environment.apiClient, preview: environment.isPreview)
                            }
                        }
                    }
                }
            }
        }
    }

    private var emptyTasksPanel: some View {
        SurfaceCard {
            VStack(spacing: 16) {
                Image(systemName: emptyStateIcon)
                    .font(.system(size: 30, weight: .light))
                    .foregroundStyle(MyFundPalette.secondaryText)
                Text(emptyStateTitle)
                    .font(MyFundTypography.sectionTitle)
                Text(emptyStateDescription)
                    .font(MyFundTypography.secondary)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .multilineTextAlignment(.center)

                if model.emptyState == .unclaimed {
                    Button("获取配对码", action: onOpenPairing)
                        .buttonStyle(PrimaryActionButtonStyle())
                } else if model.emptyState == .noTask {
                    Text("create …")
                        .font(.system(.body, design: .monospaced).weight(.medium))
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                } else {
                    Button("查看接入方式") { tab = .home }
                        .buttonStyle(PrimaryActionButtonStyle())
                }
            }
            .frame(maxWidth: .infinity, minHeight: 300)
        }
    }

    private var emptyStateTitle: String {
        switch model.emptyState {
        case .unclaimed: "有设备尚未绑定到本站内账号"
        case .noTask: "这个 Agent 还没有创建任务"
        default: "还没有来自 Agent 的任务"
        }
    }

    private var emptyStateDescription: String {
        switch model.emptyState {
        case .unclaimed: "前往设置生成配对码，将外部 Agent 安装绑定到当前账户。"
        case .noTask: "请在原 Agent 对话中创建监控任务，完成后会自动同步到这里。"
        default: "订阅 Skill、发送给你的 Agent，并在对话中创建第一项任务。"
        }
    }

    private var emptyStateIcon: String {
        switch model.emptyState {
        case .unclaimed: "link.badge.plus"
        case .noTask: "tray"
        default: "cpu"
        }
    }
}

private extension SkillHubTask {
    var isPaused: Bool { !enabled || status == "paused" }
}

private struct SkillHubStepCard: View {
    let step: Int
    let systemImage: String
    let title: String
    let description: String

    var body: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    Text("\(step)")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(MyFundPalette.actionForeground)
                        .frame(width: 29, height: 29)
                        .background(MyFundPalette.action, in: Circle())
                    Spacer()
                    Image(systemName: systemImage)
                        .font(.system(size: 25, weight: .light))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                VStack(alignment: .leading, spacing: 7) {
                    Text(title).font(MyFundTypography.cardTitle)
                    Text(description)
                        .font(MyFundTypography.secondary)
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 128, alignment: .topLeading)
        }
    }
}

private struct SkillHubTaskCard: View {
    let task: SkillHubTask
    let isLoadingDetail: Bool
    let onDetail: () -> Void

    var body: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(task.name).font(MyFundTypography.cardTitle).lineLimit(2)
                        Text(task.description ?? "由外部 Agent 创建")
                            .font(MyFundTypography.secondary)
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .lineLimit(2)
                    }
                    Spacer(minLength: 12)
                    SkillHubStatusBadge(paused: task.isPaused)
                }

                Divider()

                LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], alignment: .leading, spacing: 11) {
                    SkillHubField(label: "监控对象", value: task.symbols.joined(separator: ", ") + " · " + (task.channel.market ?? "—"))
                    SkillHubField(label: "检查频率", value: intervalText(task.channel.intervalSeconds))
                    SkillHubField(label: "指标条件", value: task.channel.conditionText)
                    SkillHubField(label: "来源设备", value: task.channel.install.displayName)
                }

                HStack {
                    Label("来自 Agent", systemImage: "cpu")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    Spacer()
                    Button(isLoadingDetail ? "加载中…" : "详情", action: onDetail)
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(isLoadingDetail)
                }
            }
        }
    }
}

private struct SkillHubStatusBadge: View {
    let paused: Bool

    var body: some View {
        Text(paused ? "已暂停" : "检测中")
            .font(.caption2.weight(.semibold))
            .foregroundStyle(paused ? MyFundPalette.secondaryText : MyFundPalette.actionForeground)
            .padding(.horizontal, 9)
            .frame(height: 24)
            .background(paused ? MyFundPalette.secondarySurface : MyFundPalette.action, in: Capsule())
    }
}

private struct SkillHubField: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            Text(value).font(.caption).lineLimit(2)
        }
    }
}

private struct SkillHubTaskDetailSheet: View {
    @Environment(\.dismiss) private var dismiss
    let task: SkillHubTask

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 9) {
                        Text(task.name).font(MyFundTypography.sheetTitle)
                        SkillHubStatusBadge(paused: task.isPaused)
                    }
                    Text(task.description ?? "由外部 Agent 创建")
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark").frame(width: 30, height: 30)
                }
                .buttonStyle(.plain)
            }

            SurfaceCard {
                Grid(alignment: .leading, horizontalSpacing: 24, verticalSpacing: 13) {
                    detailRow("监控对象", task.symbols.joined(separator: ", ") + " · " + (task.channel.market ?? "—"))
                    detailRow("指标条件", task.channel.conditionText)
                    detailRow("检查频率", intervalText(task.channel.intervalSeconds))
                    detailRow("通知渠道", notificationName(task.channel.notifyType ?? task.notifyChannel))
                    detailRow("来源设备", "\(task.channel.install.displayName) · \(task.channel.install.installMasked)")
                    detailRow("上次检查", task.channel.lastCheckedAt ?? "—")
                    detailRow("上次命中", task.channel.lastHitAt ?? "—")
                    detailRow("累计命中", "\(task.channel.hitCount) 次")
                    detailRow("今日通知", "\(task.channel.notifyCountToday) 次")
                    detailRow("设备额度", "\(task.channel.quota.used) / \(task.channel.quota.limit)")
                    detailRow("任务编号", task.channel.watchID)
                    detailRow("创建时间", task.channel.createdAt ?? "—")
                }
            }

            HStack(alignment: .top, spacing: 11) {
                Image(systemName: "lock.fill").foregroundStyle(MyFundPalette.secondaryText)
                VStack(alignment: .leading, spacing: 5) {
                    Text("这是只读渠道任务").font(.subheadline.weight(.semibold))
                    Text("编辑、暂停或删除请回到创建它的 Agent 对话中操作，可使用 `list --json` 查看原始任务。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
            }
            .padding(14)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 10))

            HStack {
                Spacer()
                Button("完成") { dismiss() }.buttonStyle(PrimaryActionButtonStyle())
            }
        }
        .padding(24)
        .frame(width: 650)
        .background(MyFundPalette.appBackground)
    }

    @ViewBuilder
    private func detailRow(_ label: String, _ value: String) -> some View {
        GridRow {
            Text(label)
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
                .frame(width: 78, alignment: .leading)
            Text(value).font(.subheadline).textSelection(.enabled)
        }
    }
}

private func intervalText(_ seconds: Int) -> String {
    guard seconds > 0 else { return "—" }
    if seconds.isMultiple(of: 3_600) { return "每 \(seconds / 3_600) 小时" }
    if seconds.isMultiple(of: 60) { return "每 \(seconds / 60) 分钟" }
    return "每 \(seconds) 秒"
}

private func notificationName(_ raw: String?) -> String {
    switch raw {
    case "dingtalk": "钉钉"
    case "feishu": "飞书"
    case "qq": "QQ"
    default: "—"
    }
}
