import AppKit
import CoreImage
import CoreImage.CIFilterBuiltins
import SwiftUI

struct SettingsFoundationView: View {
    enum Tab: Hashable { case notifications, persona, appearance, shares, pairing }

    @EnvironmentObject private var environment: AppEnvironment
    @EnvironmentObject private var authSession: AuthSession
    @StateObject private var model = SettingsViewModel()
    @State private var tab: Tab
    @State private var showingPersonaEditor = false
    @State private var personaDraft = ""
    @State private var pendingShareClosure: ShareSummary?
    @State private var showingRegenerateConfirmation = false
    @State private var copiedClaimCode = false
    @State private var configuringItem: NotificationChannelItem?
    @State private var configurationDraft: ChannelConfigurationDraft?
    @AppStorage(AppAppearance.storageKey) private var appearanceRawValue = AppAppearance.system.rawValue

    init(initialTab: Tab = .notifications) {
        _tab = State(initialValue: initialTab)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                PageHeader(title: "设置", subtitle: "配置任务结果的推送渠道与 Agent 人设。") {
                    EmptyView()
                }

                PillSegment(
                    options: [
                        (.notifications, "消息通知"),
                        (.persona, "Agent 人设"),
                        (.appearance, "外观"),
                        (.shares, "管理我的分享"),
                        (.pairing, "配对码"),
                    ],
                    selection: $tab
                )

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

                switch tab {
                case .notifications:
                    notifications
                case .persona:
                    persona
                case .appearance:
                    appearancePanel
                case .shares:
                    sharesPanel
                case .pairing:
                    pairingPanel
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 30)
            .padding(.bottom, 36)
        }
        .navigationTitle("设置")
        .task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        .onChange(of: tab) { _, value in
            guard value == .shares else { return }
            Task { await model.loadShares(apiClient: environment.apiClient, preview: environment.isPreview) }
        }
        .sheet(isPresented: $showingPersonaEditor) {
            PersonaEditorSheet(
                text: $personaDraft,
                isSaving: model.isSavingPersona,
                onCancel: { showingPersonaEditor = false },
                onSave: {
                    guard let profile = authSession.user else { return }
                    Task {
                        if let updated = await model.savePersona(
                            personaDraft,
                            profile: profile,
                            apiClient: environment.apiClient,
                            preview: environment.isPreview
                        ) {
                            authSession.applyProfile(updated)
                            showingPersonaEditor = false
                        }
                    }
                }
            )
        }
        .sheet(item: $configuringItem, onDismiss: {
            configurationDraft = nil
            model.clearConnectionState()
        }) { item in
            if let draft = Binding($configurationDraft) {
                ChannelConfigurationSheet(
                    item: item,
                    draft: draft,
                    isSaving: model.savingPlatforms.contains(item.platform),
                    connection: model.connectionState,
                    errorMessage: model.errorMessage,
                    onCancel: { configuringItem = nil },
                    onSave: {
                        Task {
                            let saved = await model.saveConfiguration(
                                draft.wrappedValue,
                                for: item,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                            let requiresConnection = ["wechat", "qq", "telegram"].contains(item.platform)
                                || (item.platform == "feishu" && draft.wrappedValue.mode == "app_oauth")
                            if saved, !requiresConnection {
                                configuringItem = nil
                            }
                        }
                    },
                    onCheckConnection: {
                        Task {
                            await model.checkConnection(
                                platform: item.platform,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    }
                )
            }
        }
        .alert("关闭分享链接？", isPresented: shareClosureBinding, presenting: pendingShareClosure) { share in
            Button("取消", role: .cancel) { pendingShareClosure = nil }
            Button("关闭分享", role: .destructive) {
                pendingShareClosure = nil
                Task {
                    await model.closeShare(
                        share,
                        apiClient: environment.apiClient,
                        preview: environment.isPreview
                    )
                }
            }
        } message: { share in
            Text("关闭“\(share.title)”后，现有公开链接将立即失效，且不能重新开启。")
        }
        .alert("重新生成配对码？", isPresented: $showingRegenerateConfirmation) {
            Button("取消", role: .cancel) {}
            Button("重新生成") {
                Task {
                    await model.generateClaimCode(apiClient: environment.apiClient, preview: environment.isPreview)
                }
            }
        } message: {
            Text("旧配对码会立即失效。尚未完成配对的设备需要使用新码。")
        }
    }

    private var shareClosureBinding: Binding<Bool> {
        Binding(
            get: { pendingShareClosure != nil },
            set: { if !$0 { pendingShareClosure = nil } }
        )
    }

    @ViewBuilder
    private var notifications: some View {
        if model.isLoading && model.items.allSatisfy({ !$0.isConfigured }) {
            LoadingOverlay(title: "正在读取通知渠道…")
                .frame(maxWidth: .infinity, minHeight: 360)
        } else {
            LazyVGrid(
                columns: [GridItem(.adaptive(minimum: 420, maximum: 720), spacing: 16)],
                spacing: 16
            ) {
                ForEach(model.items) { item in
                    NotificationChannelCard(
                        item: item,
                        isUpdating: model.updatingPlatforms.contains(item.platform),
                        isTesting: model.testingPlatforms.contains(item.platform),
                        isDefaulting: model.defaultingPlatforms.contains(item.platform),
                        setEnabled: { enabled in
                            Task {
                                await model.setEnabled(
                                    enabled,
                                    for: item,
                                    apiClient: environment.apiClient,
                                    preview: environment.isPreview
                                )
                            }
                        },
                        test: {
                            Task {
                                await model.test(
                                    item,
                                    apiClient: environment.apiClient,
                                    preview: environment.isPreview
                                )
                            }
                        },
                        setDefault: {
                            Task {
                                await model.setDefault(
                                    item,
                                    apiClient: environment.apiClient,
                                    preview: environment.isPreview
                                )
                            }
                        },
                        configure: {
                            configurationDraft = ChannelConfigurationDraft(item: item)
                            configuringItem = item
                        }
                    )
                }
            }
        }
    }

    private var persona: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 12) {
                    Image(systemName: "person.crop.circle.badge.sparkles")
                        .font(.system(size: 21))
                        .foregroundStyle(MyFundPalette.actionForeground)
                        .frame(width: 42, height: 42)
                        .background(MyFundPalette.action, in: Circle())
                    VStack(alignment: .leading, spacing: 3) {
                        Text("MyFund Agent")
                            .font(MyFundTypography.cardTitle)
                        Text("影响新任务的表达方式和分析侧重。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                }

                VStack(alignment: .leading, spacing: 7) {
                    Text("当前人设")
                        .font(.system(size: 12, weight: .semibold))
                    Text(authSession.user?.preferences?.agentPersona?.isEmpty == false
                         ? authSession.user!.preferences!.agentPersona!
                         : "专业、克制，先给结论，再展开数据与风险。")
                        .font(.system(size: 13))
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .padding(15)
                        .frame(maxWidth: .infinity, minHeight: 80, alignment: .topLeading)
                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 10))
                }

                HStack {
                    Label(authSession.user?.preferences?.timezone ?? "Asia/Shanghai", systemImage: "globe.asia.australia")
                    Spacer()
                    Button("编辑人设") {
                        personaDraft = authSession.user?.preferences?.agentPersona ?? "专业、克制，先给结论，再展开数据与风险。"
                        showingPersonaEditor = true
                    }
                        .buttonStyle(SecondaryActionButtonStyle())
                }
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
            }
        }
        .frame(maxWidth: 820)
    }

    private var appearancePanel: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 20) {
                VStack(alignment: .leading, spacing: 5) {
                    Text("应用外观")
                        .font(MyFundTypography.sectionTitle)
                    Text("选择会立即应用到所有窗口，并同步到你的 MyFund 账户。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }

                HStack(spacing: 12) {
                    ForEach(AppAppearance.allCases) { appearance in
                        appearanceChoice(appearance)
                    }
                }

                Divider()

                HStack(spacing: 9) {
                    Image(systemName: "sparkles")
                    Text("图表、卡片、Markdown 与工作流画布会随外观自动调整对比度。")
                    Spacer()
                    if model.isSavingAppearance {
                        ProgressView().controlSize(.small)
                    }
                }
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
            }
        }
        .frame(maxWidth: 820)
    }

    private func appearanceChoice(_ appearance: AppAppearance) -> some View {
        let selected = appearanceRawValue == appearance.rawValue
        return Button {
            guard !model.isSavingAppearance else { return }
            appearanceRawValue = appearance.rawValue
            guard let profile = authSession.user else { return }
            Task {
                if let updated = await model.saveAppearance(
                    appearance,
                    profile: profile,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                ) {
                    authSession.applyProfile(updated)
                }
            }
        } label: {
            VStack(alignment: .leading, spacing: 13) {
                HStack {
                    Image(systemName: appearance.systemImage)
                        .font(.system(size: 20, weight: .medium))
                    Spacer()
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(selected ? MyFundPalette.systemBlue : MyFundPalette.tertiaryText)
                }
                Text(appearance.title)
                    .font(.system(size: 14, weight: .semibold))
                Text(appearance.subtitle)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            .padding(16)
            .frame(maxWidth: .infinity, minHeight: 116, alignment: .topLeading)
            .background(selected ? MyFundPalette.selectedSurface : MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 11))
            .overlay {
                RoundedRectangle(cornerRadius: 11)
                    .stroke(selected ? MyFundPalette.systemBlue.opacity(0.7) : MyFundPalette.separator, lineWidth: selected ? 1.5 : 1)
            }
        }
        .buttonStyle(.plain)
        .disabled(model.isSavingAppearance)
        .accessibilityLabel(appearance.title)
        .accessibilityValue(selected ? "已选择" : "未选择")
    }

    @ViewBuilder
    private var sharesPanel: some View {
        if model.isLoadingShares && model.shares.isEmpty {
            LoadingOverlay(title: "正在读取分享记录…")
                .frame(maxWidth: .infinity, minHeight: 390)
        } else if model.shares.isEmpty {
            ContentUnavailableView {
                Label("还没有分享记录", systemImage: "square.and.arrow.up")
            } description: {
                Text("从对话中创建分享后，可以在这里查看和关闭公开链接。")
            }
            .frame(maxWidth: .infinity, minHeight: 390)
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
            .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        } else {
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    VStack(alignment: .leading, spacing: 5) {
                        Text("我的分享").font(MyFundTypography.sectionTitle)
                        Text("管理已公开的对话链接；关闭后链接会立即失效。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    Button {
                        Task { await model.loadShares(apiClient: environment.apiClient, preview: environment.isPreview) }
                    } label: { Image(systemName: "arrow.clockwise") }
                        .buttonStyle(.borderless)
                }
                .padding(20)
                Divider()

                ForEach(model.shares) { share in
                    HStack(spacing: 14) {
                        Image(systemName: share.isActive ? "link.circle.fill" : "xmark.circle")
                            .font(.system(size: 20))
                            .foregroundStyle(share.isActive ? MyFundPalette.systemBlue : MyFundPalette.tertiaryText)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(share.title.isEmpty ? "未命名分享" : share.title)
                                .font(.system(size: 13.5, weight: .semibold))
                            Text("创建于 \(share.createdAt) · \(share.messageCount) 条消息")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                        Spacer()
                        StatusPill(
                            title: share.isActive ? "分享中" : "已关闭",
                            color: share.isActive ? MyFundPalette.success : MyFundPalette.secondaryText
                        )
                        if share.isActive, let url = URL(string: "https://myfund.work/share/\(share.token)") {
                            Link("打开", destination: url)
                                .font(.system(size: 12.5, weight: .medium))
                            Button(model.closingShareTokens.contains(share.token) ? "关闭中…" : "关闭") {
                                pendingShareClosure = share
                            }
                            .buttonStyle(SecondaryActionButtonStyle())
                            .disabled(model.closingShareTokens.contains(share.token))
                        }
                    }
                    .padding(.horizontal, 20)
                    .frame(minHeight: 72)
                    if share.id != model.shares.last?.id { Divider().padding(.leading, 54) }
                }
            }
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
            .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        }
    }

    private var pairingPanel: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 20) {
                HStack(spacing: 13) {
                    Image(systemName: "link.badge.plus")
                        .font(.system(size: 19, weight: .semibold))
                        .foregroundStyle(MyFundPalette.actionForeground)
                        .frame(width: 42, height: 42)
                        .background(MyFundPalette.action, in: Circle())
                    VStack(alignment: .leading, spacing: 4) {
                        Text("设备配对码").font(MyFundTypography.sectionTitle)
                        Text("将 myfund 渠道安装安全关联到当前账户。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                }

                if let claim = model.claimCode, let generatedAt = model.claimGeneratedAt {
                    TimelineView(.periodic(from: .now, by: 1)) { context in
                        let seconds = max(0, claim.expiresIn - Int(context.date.timeIntervalSince(generatedAt)))
                        VStack(spacing: 10) {
                            Text(claim.code)
                                .font(.system(size: 38, weight: .bold, design: .monospaced))
                                .tracking(9)
                                .textSelection(.enabled)
                            Text(seconds > 0 ? "剩余 \(seconds / 60):\(String(format: "%02d", seconds % 60))" : "配对码已过期")
                                .font(.system(size: 12.5, weight: .medium, design: .monospaced))
                                .foregroundStyle(seconds > 0 ? MyFundPalette.secondaryText : Color.red)
                        }
                        .padding(22)
                        .frame(maxWidth: .infinity)
                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 12))
                    }
                } else {
                    VStack(spacing: 8) {
                        Image(systemName: "number.square")
                            .font(.system(size: 27, weight: .light))
                        Text("尚未生成配对码")
                            .font(.system(size: 13, weight: .medium))
                        Text("配对码有效期 10 分钟，只能用于一个渠道安装。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .frame(maxWidth: .infinity, minHeight: 130)
                }

                HStack(spacing: 10) {
                    Button(model.isGeneratingClaimCode ? "生成中…" : model.claimCode == nil ? "生成配对码" : "重新生成") {
                        if model.claimCode == nil {
                            Task { await model.generateClaimCode(apiClient: environment.apiClient, preview: environment.isPreview) }
                        } else {
                            showingRegenerateConfirmation = true
                        }
                    }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(model.isGeneratingClaimCode)

                    if let code = model.claimCode?.code {
                        Button(copiedClaimCode ? "已复制" : "复制配对码") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(code, forType: .string)
                            copiedClaimCode = true
                        }
                        .buttonStyle(SecondaryActionButtonStyle())
                    }
                }

                Divider()
                VStack(alignment: .leading, spacing: 8) {
                    Text("使用方式").font(.system(size: 13.5, weight: .bold))
                    Text("在待配对的渠道安装中输入：")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    Text("claim --code <六位配对码>")
                        .font(.system(size: 12.5, design: .monospaced))
                        .padding(.horizontal, 12)
                        .frame(height: 38)
                        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                    Text("重新生成会立即撤销旧码；配对成功后，渠道任务将归属当前账户。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
            }
        }
        .frame(maxWidth: 760)
    }
}

private struct PersonaEditorSheet: View {
    @Binding var text: String
    let isSaving: Bool
    let onCancel: () -> Void
    let onSave: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    Text("编辑 Agent 人设")
                        .font(MyFundTypography.sheetTitle)
                    Text("这段说明会影响新任务的表达方式、分析侧重和风险提示。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button(action: onCancel) {
                    Image(systemName: "xmark").frame(width: 30, height: 30)
                }
                .buttonStyle(.plain)
                .foregroundStyle(MyFundPalette.secondaryText)
                .accessibilityLabel("关闭")
            }
            .padding(24)
            .background(MyFundPalette.surface)

            Divider()

            VStack(alignment: .leading, spacing: 12) {
                TextEditor(text: $text)
                    .font(.system(size: 13.5))
                    .scrollContentBackground(.hidden)
                    .padding(12)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 10))
                    .overlay { RoundedRectangle(cornerRadius: 10).stroke(MyFundPalette.separator) }
                HStack {
                    Label("可描述语气、报告结构、关注指标和风险偏好", systemImage: "info.circle")
                    Spacer()
                    Text("\(text.count) / 2000")
                }
                .font(.caption)
                .foregroundStyle(text.count > 2_000 ? Color.red : MyFundPalette.tertiaryText)
            }
            .padding(24)

            Divider()
            HStack {
                Button("恢复建议") {
                    text = "专业、克制，先给结论，再展开数据、证据和风险；明确区分事实与判断。"
                }
                .buttonStyle(.borderless)
                Spacer()
                Button("取消", action: onCancel)
                    .buttonStyle(SecondaryActionButtonStyle())
                Button(isSaving ? "正在保存…" : "保存", action: onSave)
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSaving || text.count > 2_000)
            }
            .padding(.horizontal, 24)
            .frame(height: 70)
            .background(MyFundPalette.surface)
        }
        .frame(width: 620, height: 470)
        .background(MyFundPalette.appBackground)
    }
}

private struct ChannelConfigurationSheet: View {
    let item: NotificationChannelItem
    @Binding var draft: ChannelConfigurationDraft
    let isSaving: Bool
    let connection: ChannelConnectionState?
    let errorMessage: String?
    let onCancel: () -> Void
    let onSave: () -> Void
    let onCheckConnection: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 13) {
                Image(systemName: item.systemImage)
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 42, height: 42)
                    .background(MyFundPalette.action, in: Circle())
                VStack(alignment: .leading, spacing: 3) {
                    Text("\(item.title)配置")
                        .font(MyFundTypography.sheetTitle)
                    Text(headerSubtitle)
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button(action: onCancel) {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .background(MyFundPalette.secondarySurface, in: Circle())
            }
            .padding(.horizontal, 24)
            .frame(height: 82)
            .background(MyFundPalette.surface)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if item.channel != nil, !["wechat", "qq"].contains(item.platform) {
                        securityNotice
                    }

                    switch item.platform {
                    case "email": emailFields
                    case "feishu": feishuFields
                    case "dingtalk": webhookFields(showMode: false)
                    case "telegram": telegramFields
                    case "wechat", "qq": scanFields
                    default: EmptyView()
                    }

                    if let errorMessage, !errorMessage.isEmpty {
                        ErrorBanner(message: errorMessage)
                    }

                    if let connection, connection.channelID == (item.channel?.id ?? connection.channelID) {
                        connectionPanel(connection)
                    }
                }
                .padding(24)
            }

            Divider()
            HStack {
                if let validation = draft.validationMessage {
                    Label(validation, systemImage: "info.circle")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .lineLimit(1)
                }
                Spacer()
                Button("取消", action: onCancel)
                    .buttonStyle(SecondaryActionButtonStyle())
                    .disabled(isSaving)
                Button(saveTitle, action: onSave)
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSaving || draft.validationMessage != nil)
            }
            .padding(.horizontal, 24)
            .frame(height: 72)
            .background(MyFundPalette.surface)
        }
        .frame(width: 680, height: sheetHeight)
        .background(MyFundPalette.appBackground)
        .task(id: pollingTaskID) {
            guard let connection, connection.shouldPoll else { return }
            for _ in 0..<60 {
                do {
                    try await Task.sleep(nanoseconds: 2_000_000_000)
                } catch {
                    return
                }
                guard !Task.isCancelled else { return }
                onCheckConnection()
            }
        }
    }

    private var headerSubtitle: String {
        switch item.platform {
        case "wechat": "通过微信扫码，把自动化结果安全推送到当前会话。"
        case "email": "SMTP 凭据仅用于发送通知，密钥不会在界面中回显。"
        case "feishu": "支持群机器人 Webhook 或飞书自建应用授权。"
        case "dingtalk": "填写群自定义机器人的 Webhook 与可选加签密钥。"
        case "qq": "使用手机 QQ 扫码连接机器人，无需手动复制应用凭据。"
        case "telegram": "验证 Bot Token 后，向机器人发送 /start 完成会话识别。"
        default: item.description
        }
    }

    private var saveTitle: String {
        if isSaving { return "处理中…" }
        if ["wechat", "qq"].contains(item.platform) { return connection == nil ? "生成二维码" : "重新生成二维码" }
        if item.platform == "telegram" { return "验证并连接" }
        if item.platform == "feishu", draft.mode == "app_oauth" { return "保存并授权" }
        return "保存配置"
    }

    private var sheetHeight: CGFloat {
        item.platform == "email" ? 720 : 650
    }

    private var pollingTaskID: String {
        guard let connection else { return "none" }
        return "\(connection.channelID):\(connection.shouldPoll ? "poll" : connection.status)"
    }

    private var securityNotice: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "lock.shield")
                .foregroundStyle(MyFundPalette.secondaryText)
                .padding(.top, 1)
            Text("服务端不会回传已保存的密钥。更新配置时，请重新填写授权码、签名密钥或 Token；留空不会代表原密钥。")
                .font(.system(size: 12.5))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineSpacing(3)
        }
        .padding(13)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 10))
    }

    private var emailFields: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack(alignment: .top, spacing: 14) {
                ConfigurationField(title: "SMTP 服务器", hint: "例如 smtp.qq.com", text: $draft.smtpHost)
                ConfigurationField(title: "端口", hint: "465", text: $draft.smtpPort)
                    .frame(width: 150)
            }
            Toggle("使用 SSL 加密连接", isOn: $draft.useSSL)
                .toggleStyle(.switch)
                .tint(MyFundPalette.action)
                .font(.system(size: 13, weight: .medium))
            ConfigurationField(title: "发件邮箱", hint: "name@example.com", text: $draft.fromAddress)
            ConfigurationSecureField(title: "SMTP 授权码", hint: "请重新填写邮箱授权码", text: $draft.authCode)
            VStack(alignment: .leading, spacing: 7) {
                Text("收件邮箱")
                    .font(.system(size: 12, weight: .semibold))
                TextEditor(text: $draft.recipients)
                    .font(.system(size: 13))
                    .scrollContentBackground(.hidden)
                    .padding(9)
                    .frame(minHeight: 92)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                    .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
                Text("每行一个地址，也可用逗号或分号分隔。")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
    }

    private var feishuFields: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 8) {
                Text("连接方式")
                    .font(.system(size: 12, weight: .semibold))
                Picker("连接方式", selection: $draft.mode) {
                    Text("群机器人 Webhook").tag("webhook")
                    Text("自建应用授权").tag("app_oauth")
                }
                .labelsHidden()
                .pickerStyle(.segmented)
            }
            if draft.mode == "app_oauth" {
                ConfigurationField(title: "App ID", hint: "cli_xxxxxxxxx", text: $draft.appID)
                ConfigurationSecureField(title: "App Secret", hint: "请重新填写 App Secret", text: $draft.appSecret)
                Text("保存后将生成飞书授权地址。开放平台的重定向 URL 需与服务端显示的地址一致。")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
            } else {
                webhookFields(showMode: false)
            }
        }
    }

    private func webhookFields(showMode: Bool) -> some View {
        VStack(alignment: .leading, spacing: 15) {
            ConfigurationField(
                title: "Webhook URL",
                hint: item.platform == "dingtalk"
                    ? "https://oapi.dingtalk.com/robot/send?access_token=…"
                    : "https://open.feishu.cn/open-apis/bot/v2/hook/…",
                text: $draft.webhookURL
            )
            ConfigurationSecureField(title: "加签密钥（可选）", hint: "SEC…", text: $draft.secret)
            Text("仅允许公网 http(s) 地址；内网、本机地址和内嵌用户名密码会被服务端拒绝。")
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
        }
    }

    private var telegramFields: some View {
        VStack(alignment: .leading, spacing: 14) {
            ConfigurationSecureField(title: "Bot Token", hint: "123456789:AA…", text: $draft.botToken)
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "1.circle.fill")
                Text("在 Telegram 中通过 @BotFather 创建机器人并复制 Token。")
            }
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "2.circle.fill")
                Text("点击“验证并连接”，再打开机器人发送 /start。")
            }
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: "3.circle.fill")
                Text("返回此窗口检查连接状态，识别到会话后即可测试推送。")
            }
            .padding(.bottom, 2)
        }
        .font(.system(size: 12.5))
        .foregroundStyle(MyFundPalette.secondaryText)
    }

    private var scanFields: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack(alignment: .top, spacing: 11) {
                Image(systemName: "qrcode.viewfinder")
                    .font(.system(size: 24, weight: .medium))
                    .foregroundStyle(MyFundPalette.action)
                    .frame(width: 44, height: 44)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 10))
                VStack(alignment: .leading, spacing: 5) {
                    Text("扫码连接\(item.title)")
                        .font(.system(size: 14, weight: .bold))
                    Text(item.platform == "wechat"
                         ? "二维码同时用于建立机器人会话；扫码后请在手机上确认。"
                         : "扫码后可当场创建或选择 QQ 机器人，凭据由服务端安全保存。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .lineSpacing(3)
                }
            }
            Text("二维码有时效。过期后可直接重新生成，不会影响其他通知渠道。")
                .font(.caption)
                .foregroundStyle(MyFundPalette.tertiaryText)
        }
        .padding(15)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.secondarySurface.opacity(0.65), in: RoundedRectangle(cornerRadius: 11))
    }

    private func connectionPanel(_ state: ChannelConnectionState) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label(connectionTitle(state.status), systemImage: connectionIcon(state.status))
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(connectionColor(state.status))
                Spacer()
                if let displayName = state.displayName, !displayName.isEmpty {
                    Text(displayName)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
            }
            if let image = connectionQRCode(state) {
                HStack {
                    Spacer()
                    Image(nsImage: image)
                    .interpolation(.none)
                    .resizable()
                    .frame(width: 156, height: 156)
                    .padding(8)
                    .background(.white, in: RoundedRectangle(cornerRadius: 10))
                    Spacer()
                }
            }
            if let message = state.message {
                Text(message)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            if let redirectURI = state.redirectURI, !redirectURI.isEmpty {
                Text("回调地址：\(redirectURI)")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .textSelection(.enabled)
            }
            HStack(spacing: 10) {
                if let raw = state.deepLink, let url = URL(string: raw) {
                    Button(connectionButtonTitle, action: {
                        NSWorkspace.shared.open(url)
                    })
                    .buttonStyle(PrimaryActionButtonStyle())
                }
                if !["confirmed", "bound"].contains(state.status) {
                    Button(isSaving ? "检查中…" : "检查连接状态", action: onCheckConnection)
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(isSaving)
                }
                if state.shouldPoll {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.mini)
                        Text("自动检测中")
                    }
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                }
            }
        }
        .padding(15)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(connectionColor(state.status).opacity(0.07), in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(connectionColor(state.status).opacity(0.18)) }
    }

    private var connectionButtonTitle: String {
        switch item.platform {
        case "telegram": "打开 Telegram"
        case "feishu": "打开飞书授权"
        default: "在浏览器中打开二维码地址"
        }
    }

    private func connectionTitle(_ status: String) -> String {
        switch status {
        case "confirmed", "bound": "连接成功"
        case "error", "expired", "denied": "连接失败"
        default: "等待完成连接"
        }
    }

    private func connectionIcon(_ status: String) -> String {
        ["confirmed", "bound"].contains(status) ? "checkmark.circle.fill" : "arrow.triangle.2.circlepath"
    }

    private func connectionColor(_ status: String) -> Color {
        if ["confirmed", "bound"].contains(status) { return MyFundPalette.success }
        if ["error", "expired", "denied"].contains(status) { return MyFundPalette.marketUp }
        return MyFundPalette.warning
    }

    private func connectionQRCode(_ state: ChannelConnectionState) -> NSImage? {
        if let dataURL = state.qrDataURL, let image = image(from: dataURL) { return image }
        guard let deepLink = state.deepLink, !deepLink.isEmpty else { return nil }
        return ChannelQRCodeRenderer.image(payload: deepLink)
    }

    private func image(from dataURL: String) -> NSImage? {
        guard let comma = dataURL.firstIndex(of: ",") else { return nil }
        let encoded = String(dataURL[dataURL.index(after: comma)...])
        guard let data = Data(base64Encoded: encoded) else { return nil }
        return NSImage(data: data)
    }
}

enum ChannelQRCodeRenderer {
    static func image(payload: String) -> NSImage? {
        guard !payload.isEmpty else { return nil }
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(payload.utf8)
        filter.correctionLevel = "M"
        guard let output = filter.outputImage?.transformed(by: CGAffineTransform(scaleX: 9, y: 9)) else {
            return nil
        }
        let representation = NSCIImageRep(ciImage: output)
        let image = NSImage(size: representation.size)
        image.addRepresentation(representation)
        return image
    }
}

private struct ConfigurationField: View {
    let title: String
    let hint: String
    @Binding var text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.system(size: 12, weight: .semibold))
            TextField(hint, text: $text)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .padding(.horizontal, 11)
                .frame(height: 38)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct ConfigurationSecureField: View {
    let title: String
    let hint: String
    @Binding var text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.system(size: 12, weight: .semibold))
            SecureField(hint, text: $text)
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .padding(.horizontal, 11)
                .frame(height: 38)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
        }
    }
}

private struct NotificationChannelCard: View {
    let item: NotificationChannelItem
    let isUpdating: Bool
    let isTesting: Bool
    let isDefaulting: Bool
    let setEnabled: (Bool) -> Void
    let test: () -> Void
    let setDefault: () -> Void
    let configure: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: item.systemImage)
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .frame(width: 40, height: 40)
                    .background(MyFundPalette.action, in: Circle())

                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 7) {
                        Text(item.title)
                            .font(MyFundTypography.cardTitle)
                        if item.isDefault {
                            Text("默认")
                                .font(.caption2.weight(.bold))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .foregroundStyle(MyFundPalette.actionForeground)
                                .background(MyFundPalette.action, in: Capsule())
                        }
                    }
                    if let binding = item.bindingSummary {
                        Text(binding)
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .lineLimit(1)
                    }
                }
                Spacer()
                StatusPill(
                    title: item.isConfigured ? "绑定成功" : "未配置",
                    color: item.isConfigured ? MyFundPalette.success : MyFundPalette.secondaryText
                )
            }

            Text(item.description)
                .font(.system(size: 12.5))
                .foregroundStyle(MyFundPalette.secondaryText)
                .lineSpacing(3)
                .lineLimit(3)
                .frame(maxWidth: .infinity, minHeight: 56, alignment: .topLeading)

            Group {
                if item.isConfigured {
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 9) { configuredActions }
                        VStack(alignment: .leading, spacing: 9) { configuredActions }
                    }
                } else if item.supportsNativeConfiguration {
                    Button(item.actionTitle, action: configure)
                        .buttonStyle(PrimaryActionButtonStyle())
                } else if let url = URL(string: "https://myfund.work/settings") {
                    Link("前往网页完成首次绑定", destination: url)
                        .font(.system(size: 12.5, weight: .medium))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Divider()

            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text("接收消息通知")
                        .font(.system(size: 12.5, weight: .semibold))
                    Text(item.isConfigured ? "自动化任务完成后可推送" : "请先完成渠道配置")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
                Spacer()
                if isUpdating {
                    ProgressView().controlSize(.small)
                } else {
                    Toggle("", isOn: Binding(
                        get: { item.isEnabled },
                        set: { newValue in setEnabled(newValue) }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .tint(MyFundPalette.action)
                    .controlSize(.small)
                    .disabled(!item.isConfigured)
                    .accessibilityLabel("\(item.title)接收消息通知")
                }
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, minHeight: 250, alignment: .topLeading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        .shadow(color: .black.opacity(0.025), radius: 3, y: 1)
    }

    @ViewBuilder
    private var configuredActions: some View {
        Button(isTesting ? "测试中…" : "发送测试消息", action: test)
            .buttonStyle(SecondaryActionButtonStyle())
            .disabled(isTesting)
        if item.supportsNativeConfiguration {
            Button("管理配置", action: configure)
                .buttonStyle(.borderless)
                .font(.system(size: 12.5, weight: .medium))
        } else if let url = URL(string: "https://myfund.work/settings") {
            Link("管理配置", destination: url)
                .font(.system(size: 12.5, weight: .medium))
        }
        if item.isEnabled, !item.isDefault {
            Button(isDefaulting ? "设置中…" : "设为默认", action: setDefault)
                .buttonStyle(.borderless)
                .font(.system(size: 12.5, weight: .medium))
                .disabled(isDefaulting)
        }
    }
}
