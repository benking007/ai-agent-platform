import SwiftUI

enum AppSection: String, CaseIterable, Identifiable, Hashable {
    case chat
    case watchlist
    case automations
    case skillHubs
    case artifacts
    case settings

    var id: String { rawValue }

    var title: String {
        switch self {
        case .chat: "新任务"
        case .watchlist: "我的持仓"
        case .automations: "自动化"
        case .skillHubs: "SkillHubs"
        case .artifacts: "产物"
        case .settings: "设置"
        }
    }

    var systemImage: String {
        switch self {
        case .chat: "square.and.pencil"
        case .watchlist: "list.bullet"
        case .automations: "clock"
        case .skillHubs: "cpu"
        case .artifacts: "doc.text"
        case .settings: "gearshape"
        }
    }
}

struct AppShellView: View {
    @EnvironmentObject private var environment: AppEnvironment
    @EnvironmentObject private var authSession: AuthSession
    @StateObject private var chatModel = ChatViewModel()
    @StateObject private var sidebarModel = SidebarViewModel()
    @State private var selection: AppSection? = .chat
    @State private var columnVisibility: NavigationSplitViewVisibility = .all
    @State private var accountSection: AccountSection?
    @State private var renamingSession: ChatSessionSummary?
    @State private var pendingDeleteSession: ChatSessionSummary?
    @State private var isSearchPresented = false
    @State private var hoveredSessionID: String?
    @State private var accountMenuHovered = false
    @State private var showingAccountMenu = false
    @State private var settingsInitialTab: SettingsFoundationView.Tab = .notifications
    @State private var pendingArtifactPath: String?

    var body: some View {
        NavigationSplitView(columnVisibility: $columnVisibility) {
            sidebar
                .navigationSplitViewColumnWidth(min: 218, ideal: 246, max: 286)
        } detail: {
            GeometryReader { proxy in
                let compact = columnVisibility == .detailOnly
                HStack(spacing: 0) {
                    if compact {
                        compactSidebar
                            .frame(width: 62, height: proxy.size.height, alignment: .top)
                            .transition(.move(edge: .leading).combined(with: .opacity))
                    }

                    detail
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                        .clipped()
                        .background(MyFundPalette.appBackground)
                }
                .frame(width: proxy.size.width, height: proxy.size.height, alignment: .topLeading)
            }
            .background(MyFundPalette.appBackground)
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundNewTask)) { _ in
            chatModel.reset()
            selection = .chat
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundSearch)) { _ in
            isSearchPresented = true
            Task {
                await sidebarModel.load(apiClient: environment.apiClient, preview: environment.isPreview)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundToggleSidebar)) { _ in
            withAnimation(.easeInOut(duration: 0.18)) {
                columnVisibility = columnVisibility == .detailOnly ? .all : .detailOnly
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundNavigate)) { notification in
            guard let rawValue = notification.object as? String,
                  let section = AppSection(rawValue: rawValue) else { return }
            navigate(to: section)
        }
        .toolbar {
            ToolbarItemGroup(placement: .primaryAction) {
                Button {
                    NotificationCenter.default.post(name: .myFundSearch, object: nil)
                } label: {
                    Label("搜索", systemImage: "magnifyingglass")
                }
                .help("全局搜索（⌘K）")

                Button {
                    chatModel.reset()
                    selection = .chat
                } label: {
                    Label("新任务", systemImage: "square.and.pencil")
                }
                .buttonStyle(.borderedProminent)
                .tint(.primary)
            }
        }
        .task {
            await sidebarModel.load(apiClient: environment.apiClient, preview: environment.isPreview)
        }
        .onChange(of: chatModel.isRunning) { wasRunning, isRunning in
            guard wasRunning, !isRunning else { return }
            Task {
                await sidebarModel.load(apiClient: environment.apiClient, preview: environment.isPreview)
            }
        }
        .onChange(of: selection) { _, _ in
            showingAccountMenu = false
        }
        .sheet(item: $accountSection) { section in
            AccountFoundationView(initialSection: section)
                .environmentObject(environment)
                .environmentObject(authSession)
        }
        .sheet(isPresented: $isSearchPresented) {
            GlobalSearchSheet(model: sidebarModel) { section in
                isSearchPresented = false
                if section == .chat { chatModel.reset() }
                if section == .settings { settingsInitialTab = .notifications }
                if section == .artifacts { pendingArtifactPath = nil }
                selection = section
            } onOpenSession: { session in
                isSearchPresented = false
                openSession(session)
            }
        }
        .sheet(item: $renamingSession) { session in
            SessionRenameSheet(initialName: session.name ?? session.title) { name in
                await sidebarModel.rename(
                    session,
                    name: name,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
            }
        }
        .alert("删除会话？", isPresented: deleteSessionConfirmationBinding, presenting: pendingDeleteSession) { session in
            Button("取消", role: .cancel) { pendingDeleteSession = nil }
            Button("删除", role: .destructive) {
                pendingDeleteSession = nil
                Task {
                    if await sidebarModel.delete(session, apiClient: environment.apiClient, preview: environment.isPreview),
                       chatModel.sessionID == session.id {
                        chatModel.reset()
                        selection = .chat
                    }
                }
            }
        } message: { session in
            Text("“\(session.name ?? session.title)”的消息历史将被永久删除，此操作不可恢复。")
        }
        .alert("会话操作失败", isPresented: sidebarErrorBinding) {
            Button("好") { sidebarModel.errorMessage = nil }
        } message: {
            Text(sidebarModel.errorMessage ?? "请稍后重试")
        }
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            MyFundSidebarBrandHeader {
                NotificationCenter.default.post(name: .myFundSearch, object: nil)
            }

            VStack(spacing: 5) {
                ForEach(AppSection.allCases) { section in
                    SidebarNavigationButton(
                        title: section.title,
                        systemImage: section.systemImage,
                        selected: selection == section,
                        badge: section == .skillHubs ? "new" : nil
                    ) {
                        if section == .chat { chatModel.reset() }
                        if section == .settings { settingsInitialTab = .notifications }
                        if section == .artifacts { pendingArtifactPath = nil }
                        selection = section
                    }
                }
            }
            .padding(.horizontal, 12)

            Divider().padding(.horizontal, 16).padding(.vertical, 16)

            VStack(alignment: .leading, spacing: 6) {
                Text("最近")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .padding(.horizontal, 10)
                    .padding(.bottom, 2)

                if sidebarModel.isLoading && sidebarModel.sessions.isEmpty {
                    ProgressView().controlSize(.mini).padding(.horizontal, 10).frame(height: 34)
                } else if sidebarModel.sessions.isEmpty {
                    Text("暂无任务")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .padding(.horizontal, 10)
                        .frame(height: 34)
                } else {
                    ForEach(sidebarModel.sessions.prefix(8)) { session in
                        HStack(spacing: 0) {
                            Button {
                                openSession(session)
                            } label: {
                                RecentTaskRow(title: session.name ?? session.title, state: recentState(session.status), pinned: session.isPinned)
                            }
                            .buttonStyle(.plain)

                            Menu {
                                Button(session.isPinned ? "取消置顶" : "置顶", systemImage: session.isPinned ? "pin.slash" : "pin") {
                                    Task { await sidebarModel.togglePin(session, apiClient: environment.apiClient, preview: environment.isPreview) }
                                }
                                Button("重命名", systemImage: "pencil") { renamingSession = session }
                                Button("归档", systemImage: "archivebox") {
                                    Task {
                                        await sidebarModel.archive(session, apiClient: environment.apiClient, preview: environment.isPreview)
                                        if chatModel.sessionID == session.id { chatModel.reset() }
                                    }
                                }
                                Divider()
                                Button("删除", systemImage: "trash", role: .destructive) { pendingDeleteSession = session }
                            } label: {
                                Image(systemName: "ellipsis")
                                    .font(.system(size: 11, weight: .semibold))
                                    .frame(width: 24, height: 28)
                            }
                            .menuStyle(.borderlessButton)
                            .opacity(
                                hoveredSessionID == session.id
                                    || (selection == .chat && chatModel.sessionID == session.id)
                                    ? 1 : 0.28
                            )
                            .disabled(sidebarModel.mutatingSessionIDs.contains(session.id))
                        }
                        .contentShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                        .background(
                            selection == .chat && chatModel.sessionID == session.id
                                ? MyFundPalette.selectedSurface
                                : hoveredSessionID == session.id ? MyFundPalette.secondarySurface : Color.clear,
                            in: RoundedRectangle(cornerRadius: 7, style: .continuous)
                        )
                        .animation(.easeOut(duration: 0.12), value: hoveredSessionID == session.id)
                        .onHover { hovering in
                            hoveredSessionID = hovering ? session.id : (hoveredSessionID == session.id ? nil : hoveredSessionID)
                        }
                    }
                }
            }
            .padding(.horizontal, 12)

            Spacer(minLength: 12)

            Divider()
            Button {
                showingAccountMenu.toggle()
            } label: {
                HStack(spacing: 10) {
                    UserAvatarView(profile: authSession.user, size: 34)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(authSession.user?.resolvedDisplayName ?? "myfund")
                            .font(.subheadline.weight(.semibold))
                        if let balance = authSession.user?.balance {
                            Text("\(balance.formatted()) 点")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.secondaryText)
                        }
                    }
                    Spacer()
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.caption2)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                .contentShape(Rectangle())
                .padding(.horizontal, 8)
                .frame(maxWidth: .infinity, minHeight: 50)
                .background(
                    accountMenuHovered ? MyFundPalette.secondarySurface : Color.clear,
                    in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                )
            }
            .buttonStyle(.plain)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 8)
            .padding(.vertical, 7)
            .onHover { accountMenuHovered = $0 }
            .popover(isPresented: $showingAccountMenu, arrowEdge: .bottom) {
                accountPopover
            }
        }
        .background(MyFundPalette.sidebarBackground)
    }

    /// macOS removes the split-view sidebar entirely in `detailOnly` mode.
    /// Keep a narrow application rail inside the detail column so primary
    /// navigation never disappears when the user collapses the full sidebar.
    private var compactSidebar: some View {
        VStack(spacing: 0) {
            CompactSidebarNavigationButton(
                title: "全局搜索",
                systemImage: "magnifyingglass",
                selected: false,
                showsBadge: false
            ) {
                NotificationCenter.default.post(name: .myFundSearch, object: nil)
            }
            .padding(.top, 10)
            .padding(.bottom, 8)

            Divider()
                .padding(.horizontal, 10)
                .padding(.bottom, 9)

            VStack(spacing: 6) {
                ForEach(AppSection.allCases) { section in
                    CompactSidebarNavigationButton(
                        title: section.title,
                        systemImage: section.systemImage,
                        selected: selection == section,
                        showsBadge: section == .skillHubs
                    ) {
                        navigate(to: section)
                    }
                }
            }

            Spacer(minLength: 12)

            Divider()
                .padding(.horizontal, 10)

            Button {
                showingAccountMenu.toggle()
            } label: {
                UserAvatarView(profile: authSession.user, size: 32)
                    .frame(width: 40, height: 40)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help(authSession.user?.resolvedDisplayName ?? "账户")
            .overlay(alignment: .leading) {
                if accountMenuHovered {
                    CompactSidebarTooltip(title: "账户")
                        .offset(x: 48)
                }
            }
            .onHover { accountMenuHovered = $0 }
            .padding(.vertical, 9)
            .popover(isPresented: $showingAccountMenu, arrowEdge: .leading) {
                accountPopover
            }
        }
        .frame(width: 62)
        .frame(maxHeight: .infinity)
        .zIndex(20)
        .background(MyFundPalette.sidebarBackground)
        .overlay(alignment: .trailing) {
            Rectangle()
                .fill(MyFundPalette.separator)
                .frame(width: 1)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("紧凑侧栏")
    }

    private var accountPopover: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                UserAvatarView(profile: authSession.user, size: 34)
                VStack(alignment: .leading, spacing: 2) {
                    Text(authSession.user?.resolvedDisplayName ?? "myfund")
                        .font(.system(size: 13, weight: .semibold))
                    if let email = authSession.user?.email {
                        Text(email)
                            .font(.caption2)
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .lineLimit(1)
                    }
                }
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 6)

            Divider()

            accountAction("账户", systemImage: "person.crop.circle") {
                showingAccountMenu = false
                accountSection = .profile
            }
            accountAction("点数", systemImage: "sparkles") {
                showingAccountMenu = false
                accountSection = .points
            }
            accountAction("设置", systemImage: "gearshape") {
                showingAccountMenu = false
                settingsInitialTab = .notifications
                selection = .settings
            }

            Divider()

            accountAction("退出登录", systemImage: "rectangle.portrait.and.arrow.right", destructive: true) {
                showingAccountMenu = false
                authSession.signOut()
            }
        }
        .padding(8)
        .frame(width: 226)
    }

    private func accountAction(
        _ title: String,
        systemImage: String,
        destructive: Bool = false,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Label(title, systemImage: systemImage)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(destructive ? MyFundPalette.marketUp : Color.primary)
                .frame(maxWidth: .infinity, minHeight: 30, alignment: .leading)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.horizontal, 8)
    }

    @ViewBuilder
    private var detail: some View {
        switch selection ?? .chat {
        case .chat:
            ChatHomeView(model: chatModel) { artifact in
                pendingArtifactPath = artifact.markdownPath ?? artifact.htmlPath
                selection = .artifacts
            }
        case .watchlist:
            WatchlistFoundationView()
        case .automations:
            AutomationsFoundationView { path in
                pendingArtifactPath = path
                selection = .artifacts
            }
        case .skillHubs:
            SkillHubsFoundationView {
                settingsInitialTab = .pairing
                selection = .settings
            }
        case .artifacts:
            ArtifactsFoundationView(initialPath: pendingArtifactPath)
        case .settings:
            SettingsFoundationView(initialTab: settingsInitialTab)
        }
    }

    private func recentState(_ status: String?) -> RecentTaskRow.State {
        switch status {
        case "running", "pending": .running
        case "failed", "stopped": .failed
        default: .complete
        }
    }

    private func openSession(_ session: ChatSessionSummary) {
        selection = .chat
        Task {
            await chatModel.loadSession(
                session.id,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
        }
    }

    private func navigate(to section: AppSection) {
        if section == .chat { chatModel.reset() }
        if section == .settings { settingsInitialTab = .notifications }
        if section == .artifacts { pendingArtifactPath = nil }
        selection = section
    }

    private var deleteSessionConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingDeleteSession != nil },
            set: { if !$0 { pendingDeleteSession = nil } }
        )
    }

    private var sidebarErrorBinding: Binding<Bool> {
        Binding(
            get: { sidebarModel.errorMessage != nil },
            set: { if !$0 { sidebarModel.errorMessage = nil } }
        )
    }
}

private struct GlobalSearchSheet: View {
    @ObservedObject var model: SidebarViewModel
    let onOpenSection: (AppSection) -> Void
    let onOpenSession: (ChatSessionSummary) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var selectedResult: GlobalSearchResultID?
    @FocusState private var queryFocused: Bool

    private var matchingSections: [AppSection] {
        let normalized = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { return AppSection.allCases }
        return AppSection.allCases.filter { section in
            ([section.title] + section.searchAliases).contains {
                $0.localizedCaseInsensitiveContains(normalized)
            }
        }
    }

    private var matchingSessions: [ChatSessionSummary] {
        model.matchingSessions(query: query)
    }

    private var resultIDs: [GlobalSearchResultID] {
        matchingSections.map(GlobalSearchResultID.section)
            + matchingSessions.map { GlobalSearchResultID.session($0.id) }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 17, weight: .medium))
                    .foregroundStyle(MyFundPalette.secondaryText)
                TextField("搜索功能、会话或关键词", text: $query)
                    .textFieldStyle(.plain)
                    .font(.system(size: 17))
                    .focused($queryFocused)
                if !query.isEmpty {
                    Button {
                        query = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("清除搜索")
                }
                Text("esc")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .padding(.horizontal, 7)
                    .frame(height: 22)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 5))
            }
            .padding(.horizontal, 20)
            .frame(height: 62)

            Divider()

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        if !matchingSections.isEmpty {
                            SearchResultGroupTitle(title: "快捷入口", count: matchingSections.count)
                            ForEach(matchingSections) { section in
                                let resultID = GlobalSearchResultID.section(section)
                                Button {
                                    onOpenSection(section)
                                } label: {
                                    GlobalSearchRow(
                                        systemImage: section.systemImage,
                                        title: section.title,
                                        subtitle: section.searchSubtitle,
                                        trailing: "打开",
                                        selected: selectedResult == resultID
                                    )
                                }
                                .buttonStyle(.plain)
                                .id(resultID)
                                .onHover { hovering in
                                    if hovering { selectedResult = resultID }
                                }
                            }
                        }

                        if !matchingSessions.isEmpty {
                            SearchResultGroupTitle(title: query.isEmpty ? "最近会话" : "匹配会话", count: matchingSessions.count)
                                .padding(.top, matchingSections.isEmpty ? 0 : 10)
                            ForEach(matchingSessions) { session in
                                let resultID = GlobalSearchResultID.session(session.id)
                                Button {
                                    onOpenSession(session)
                                } label: {
                                    GlobalSearchRow(
                                        systemImage: session.isPinned ? "pin.fill" : "bubble.left",
                                        title: session.name ?? session.title,
                                        subtitle: session.lastMessagePreview ?? session.updatedAt ?? "打开分析会话",
                                        trailing: session.status == "running" ? "进行中" : nil,
                                        selected: selectedResult == resultID
                                    )
                                }
                                .buttonStyle(.plain)
                                .id(resultID)
                                .onHover { hovering in
                                    if hovering { selectedResult = resultID }
                                }
                            }
                        }

                        if matchingSections.isEmpty && matchingSessions.isEmpty {
                            ContentUnavailableView(
                                "没有找到结果",
                                systemImage: "magnifyingglass",
                                description: Text("试试股票名称、会话标题或功能名称。")
                            )
                            .frame(maxWidth: .infinity, minHeight: 260)
                        }
                    }
                    .padding(14)
                }
                .onChange(of: selectedResult) { _, value in
                    guard let value else { return }
                    withAnimation(.easeOut(duration: 0.12)) {
                        proxy.scrollTo(value, anchor: .center)
                    }
                }
            }
        }
        .frame(width: 650, height: 540)
        .background(MyFundPalette.appBackground)
        .onAppear {
            queryFocused = true
            selectedResult = resultIDs.first
        }
        .onChange(of: query) { _, _ in
            selectedResult = resultIDs.first
        }
        .onKeyPress(.downArrow) {
            moveSelection(by: 1)
            return .handled
        }
        .onKeyPress(.upArrow) {
            moveSelection(by: -1)
            return .handled
        }
        .onKeyPress(.return) {
            openSelectedResult()
            return .handled
        }
        .onExitCommand { dismiss() }
    }

    private func moveSelection(by offset: Int) {
        guard !resultIDs.isEmpty else {
            selectedResult = nil
            return
        }
        guard let selectedResult,
              let currentIndex = resultIDs.firstIndex(of: selectedResult) else {
            self.selectedResult = resultIDs.first
            return
        }
        let nextIndex = min(max(currentIndex + offset, 0), resultIDs.count - 1)
        self.selectedResult = resultIDs[nextIndex]
    }

    private func openSelectedResult() {
        guard let selectedResult else { return }
        switch selectedResult {
        case .section(let section):
            onOpenSection(section)
        case .session(let id):
            guard let session = matchingSessions.first(where: { $0.id == id }) else { return }
            onOpenSession(session)
        }
    }
}

private enum GlobalSearchResultID: Hashable {
    case section(AppSection)
    case session(String)
}

private struct SearchResultGroupTitle: View {
    let title: String
    let count: Int

    var body: some View {
        HStack(spacing: 7) {
            Text(title)
            Text("\(count)")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(MyFundPalette.tertiaryText)
                .padding(.horizontal, 6)
                .frame(height: 18)
                .background(MyFundPalette.secondarySurface, in: Capsule())
        }
        .font(.caption.weight(.semibold))
        .foregroundStyle(MyFundPalette.secondaryText)
        .padding(.horizontal, 8)
        .padding(.top, 2)
        .padding(.bottom, 3)
    }
}

private struct GlobalSearchRow: View {
    let systemImage: String
    let title: String
    let subtitle: String
    let trailing: String?
    let selected: Bool

    var body: some View {
        HStack(spacing: 13) {
            Image(systemName: systemImage)
                .font(.system(size: 14, weight: .medium))
                .frame(width: 34, height: 34)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .lineLimit(1)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(1)
            }
            Spacer()
            if let trailing {
                Text(trailing)
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            Image(systemName: "arrow.up.right")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(MyFundPalette.tertiaryText)
        }
        .padding(.horizontal, 11)
        .frame(height: 54)
        .contentShape(Rectangle())
        .background(selected ? MyFundPalette.selectedSurface : Color.clear, in: RoundedRectangle(cornerRadius: 10))
        .overlay {
            if selected {
                RoundedRectangle(cornerRadius: 10)
                    .stroke(MyFundPalette.separator.opacity(0.7), lineWidth: 1)
            }
        }
    }
}

private extension AppSection {
    var searchAliases: [String] {
        switch self {
        case .chat: ["聊天", "分析", "报告", "研究"]
        case .watchlist: ["自选", "股票", "基金", "持仓"]
        case .automations: ["任务", "定时", "监控", "工作流"]
        case .skillHubs: ["Skill", "Agent", "技能", "设备", "外部任务"]
        case .artifacts: ["文档", "报告", "知识图谱"]
        case .settings: ["通知", "渠道", "人设", "外观", "主题", "分享", "配对"]
        }
    }

    var searchSubtitle: String {
        switch self {
        case .chat: "创建新的投资研究任务"
        case .watchlist: "查看自选股票、基金和真实持仓"
        case .automations: "管理定时任务、监控和执行记录"
        case .skillHubs: "连接外部 Agent 并查看同步任务"
        case .artifacts: "查看分析文档与知识图谱"
        case .settings: "配置通知渠道、Agent 人设、外观与分享"
        }
    }
}

private struct SidebarNavigationButton: View {
    let title: String
    let systemImage: String
    let selected: Bool
    var badge: String? = nil
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: systemImage)
                    .font(.system(size: 15, weight: .medium))
                    .frame(width: 18)
                Text(title)
                    .font(selected ? MyFundTypography.bodyEmphasis : MyFundTypography.bodyMedium)
                if let badge {
                    Text(badge)
                        .font(.system(size: 8.5, weight: .bold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 6)
                        .frame(height: 17)
                        .background(Color.red.opacity(0.88), in: Capsule())
                }
                Spacer()
            }
            .padding(.horizontal, 12)
            .frame(height: 40)
            .contentShape(Rectangle())
            .background(
                selected ? MyFundPalette.selectedSurface : hovering ? MyFundPalette.secondarySurface : Color.clear,
                in: RoundedRectangle(cornerRadius: 9, style: .continuous)
            )
        }
        .buttonStyle(.plain)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

private struct CompactSidebarNavigationButton: View {
    let title: String
    let systemImage: String
    let selected: Bool
    let showsBadge: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Image(systemName: systemImage)
                .font(.system(size: 16, weight: selected ? .semibold : .medium))
                .foregroundStyle(selected ? Color.primary : MyFundPalette.secondaryText)
                .frame(width: 40, height: 40)
                .background(
                    selected ? MyFundPalette.selectedSurface : hovering ? MyFundPalette.secondarySurface : Color.clear,
                    in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                )
                .overlay(alignment: .topTrailing) {
                    if showsBadge {
                        Circle()
                            .fill(Color.red.opacity(0.9))
                            .frame(width: 7, height: 7)
                            .overlay(Circle().stroke(MyFundPalette.sidebarBackground, lineWidth: 1.5))
                            .offset(x: -4, y: 4)
                    }
                }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(title)
        .accessibilityLabel(title)
        .overlay(alignment: .leading) {
            if hovering {
                CompactSidebarTooltip(title: title)
                    .offset(x: 48)
            }
        }
        .zIndex(hovering ? 30 : 0)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

private struct CompactSidebarTooltip: View {
    let title: String

    var body: some View {
        Text(title)
            .font(MyFundTypography.metadataEmphasis)
            .foregroundStyle(Color.white)
            .fixedSize(horizontal: true, vertical: true)
            .padding(.horizontal, 9)
            .frame(height: 27)
            .background(Color.black.opacity(0.86), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
            .overlay(alignment: .leading) {
                UnevenRoundedRectangle(
                    topLeadingRadius: 1,
                    bottomLeadingRadius: 1,
                    bottomTrailingRadius: 0,
                    topTrailingRadius: 0
                )
                .fill(Color.black.opacity(0.86))
                .frame(width: 7, height: 7)
                .rotationEffect(.degrees(45))
                .offset(x: -3.5)
            }
            .shadow(color: .black.opacity(0.18), radius: 5, y: 2)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

private struct RecentTaskRow: View {
    enum State { case complete, running, failed }
    let title: String
    let state: State
    let pinned: Bool

    var body: some View {
        HStack(spacing: 9) {
            Group {
                switch state {
                case .complete:
                    Image(systemName: "checkmark").foregroundStyle(MyFundPalette.success)
                case .running:
                    ProgressView().controlSize(.mini)
                case .failed:
                    Image(systemName: "minus").foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
            .font(.system(size: 10, weight: .bold))
            .frame(width: 12)
            Text(title)
                .font(MyFundTypography.body)
                .lineLimit(1)
            Spacer()
            if pinned {
                Image(systemName: "pin.fill")
                    .font(.system(size: 8))
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
        .padding(.horizontal, 10)
        .frame(height: 34)
        .contentShape(Rectangle())
    }
}

private struct SessionRenameSheet: View {
    @Environment(\.dismiss) private var dismiss
    let onSubmit: (String) async -> Bool
    @State private var name: String
    @State private var isSubmitting = false
    @State private var validationMessage: String?

    init(initialName: String, onSubmit: @escaping (String) async -> Bool) {
        self.onSubmit = onSubmit
        _name = State(initialValue: initialName)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack {
                VStack(alignment: .leading, spacing: 5) {
                    Text("重命名会话").font(MyFundTypography.sheetTitle)
                    Text("使最近任务更易检索和辨认。").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: { Image(systemName: "xmark").frame(width: 28, height: 28) }
                    .buttonStyle(.plain)
            }

            TextField("会话名称", text: $name)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .frame(height: 42)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                .onSubmit(submit)

            if let validationMessage { ErrorBanner(message: validationMessage) }

            HStack {
                Text("\(name.count) / 128").font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                Spacer()
                Button("取消") { dismiss() }.buttonStyle(SecondaryActionButtonStyle())
                Button(isSubmitting ? "正在保存…" : "保存") { submit() }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSubmitting)
            }
        }
        .padding(24)
        .frame(width: 470)
        .background(MyFundPalette.appBackground)
    }

    private func submit() {
        let normalized = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty, normalized.count <= 128 else {
            validationMessage = normalized.isEmpty ? "请输入会话名称" : "会话名称最多 128 个字符"
            return
        }
        validationMessage = nil
        isSubmitting = true
        Task {
            let succeeded = await onSubmit(normalized)
            isSubmitting = false
            if succeeded { dismiss() }
        }
    }
}
