import Foundation

struct NotificationChannelItem: Identifiable, Equatable {
    let platform: String
    let title: String
    let systemImage: String
    let description: String
    let actionTitle: String
    var channel: NotificationChannel?

    var id: String { platform }
    var isConfigured: Bool {
        guard let channel else { return false }
        let meta = channel.configMeta
        switch platform {
        case "email":
            return meta.hasAuthCode && meta.recipientCount > 0 && meta.smtpHost?.isEmpty == false
        case "feishu":
            if meta.mode == "app_oauth" {
                return meta.hasAppID && meta.hasAppSecret && !channel.bindings.isEmpty
            }
            return meta.hasWebhook
        case "dingtalk":
            return meta.hasWebhook
        case "telegram":
            return meta.hasBotToken && meta.hasChatID
        case "qq":
            return !channel.bindings.isEmpty || meta.hasGroupOpenID || meta.hasUserOpenID
        case "wechat":
            return !channel.bindings.isEmpty || meta.bound == true
        default:
            return true
        }
    }
    var isEnabled: Bool { channel?.enabled == true }
    var isDefault: Bool { channel?.isDefault == true }

    var bindingSummary: String? {
        if let binding = channel?.bindings.first {
            let displayName = binding.displayName?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if !displayName.isEmpty { return displayName }
            let platformUserID = binding.platformUserID?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if !platformUserID.isEmpty { return platformUserID }
        }
        guard let meta = channel?.configMeta else { return nil }
        return [meta.fromAddress, meta.botUsername.map { "@\($0)" }, meta.appID, meta.smtpHost]
            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .first(where: { !$0.isEmpty })
    }

    var supportsNativeConfiguration: Bool {
        ["wechat", "feishu", "dingtalk", "email", "qq", "telegram"].contains(platform)
    }
}

struct ChannelConfigurationDraft: Equatable {
    let platform: String
    var mode: String
    var webhookURL: String
    var secret: String
    var smtpHost: String
    var smtpPort: String
    var useSSL: Bool
    var fromAddress: String
    var authCode: String
    var recipients: String
    var appID: String
    var appSecret: String
    var botToken: String

    init(item: NotificationChannelItem) {
        platform = item.platform
        let meta = item.channel?.configMeta ?? .empty
        mode = meta.mode ?? "webhook"
        webhookURL = ""
        secret = ""
        smtpHost = meta.smtpHost ?? ""
        smtpPort = meta.smtpPort.map(String.init) ?? "465"
        useSSL = meta.useSSL ?? true
        fromAddress = meta.fromAddress ?? ""
        authCode = ""
        recipients = item.channel?.bindings
            .compactMap(\.platformUserID)
            .filter { !$0.isEmpty }
            .joined(separator: "\n") ?? ""
        appID = meta.appID ?? ""
        appSecret = ""
        botToken = ""
    }

    var recipientList: [String] {
        recipients
            .components(separatedBy: CharacterSet(charactersIn: ",;\n"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    var validationMessage: String? {
        switch platform {
        case "email":
            guard !smtpHost.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "请填写 SMTP 服务器" }
            guard let port = Int(smtpPort), (1 ... 65_535).contains(port) else { return "SMTP 端口须为 1–65535" }
            guard Self.looksLikeEmail(fromAddress) else { return "请填写有效的发件邮箱" }
            guard !authCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "请重新填写 SMTP 授权码" }
            guard !recipientList.isEmpty, recipientList.allSatisfy(Self.looksLikeEmail) else { return "请填写有效的收件邮箱，每行一个" }
        case "feishu" where mode == "app_oauth":
            guard !appID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "请填写飞书 App ID" }
            guard !appSecret.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "请重新填写 App Secret" }
        case "feishu", "dingtalk":
            let trimmed = webhookURL.trimmingCharacters(in: .whitespacesAndNewlines)
            guard let url = URL(string: trimmed), url.scheme?.lowercased() == "https", url.host != nil else {
                return "Webhook URL 须为有效的 https:// 地址"
            }
        case "telegram":
            guard !botToken.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return "请填写 Bot Token" }
        case "wechat", "qq":
            break
        default:
            return "该渠道暂不支持原生配置"
        }
        return nil
    }

    var config: [String: JSONValue] {
        switch platform {
        case "email":
            return [
                "smtpHost": .string(smtpHost.trimmingCharacters(in: .whitespacesAndNewlines)),
                "smtpPort": .number(Double(Int(smtpPort) ?? 465)),
                "useSSL": .bool(useSSL),
                "fromAddr": .string(fromAddress.trimmingCharacters(in: .whitespacesAndNewlines)),
                "authCode": .string(authCode.trimmingCharacters(in: .whitespacesAndNewlines)),
                "recipients": .array(recipientList.map(JSONValue.string)),
            ]
        case "feishu" where mode == "app_oauth":
            return [
                "mode": .string("app_oauth"),
                "appId": .string(appID.trimmingCharacters(in: .whitespacesAndNewlines)),
                "appSecret": .string(appSecret.trimmingCharacters(in: .whitespacesAndNewlines)),
            ]
        case "feishu", "dingtalk":
            var value: [String: JSONValue] = [
                "mode": .string("webhook"),
                "webhookUrl": .string(webhookURL.trimmingCharacters(in: .whitespacesAndNewlines)),
            ]
            let trimmedSecret = secret.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmedSecret.isEmpty { value["secret"] = .string(trimmedSecret) }
            return value
        default:
            return [:]
        }
    }

    private static func looksLikeEmail(_ raw: String) -> Bool {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let at = value.firstIndex(of: "@"), at != value.startIndex else { return false }
        let domain = value[value.index(after: at)...]
        return domain.contains(".") && !domain.hasSuffix(".")
    }
}

struct ChannelConnectionState: Equatable {
    let channelID: Int
    var status: String
    var deepLink: String?
    var qrDataURL: String?
    var redirectURI: String?
    var displayName: String?
    var message: String?

    var isConnected: Bool { ["confirmed", "bound"].contains(status) }
    var isTerminal: Bool { isConnected || ["error", "expired", "denied"].contains(status) }
    var shouldPoll: Bool { !isTerminal && ["wait", "ready", "pending"].contains(status) }
}

@MainActor
final class SettingsViewModel: ObservableObject {
    @Published private(set) var items: [NotificationChannelItem]
    @Published private(set) var isLoading = false
    @Published private(set) var updatingPlatforms: Set<String> = []
    @Published private(set) var testingPlatforms: Set<String> = []
    @Published private(set) var savingPlatforms: Set<String> = []
    @Published private(set) var defaultingPlatforms: Set<String> = []
    @Published private(set) var connectionState: ChannelConnectionState?
    @Published private(set) var isSavingPersona = false
    @Published private(set) var isSavingAppearance = false
    @Published private(set) var shares: [ShareSummary] = []
    @Published private(set) var isLoadingShares = false
    @Published private(set) var closingShareTokens: Set<String> = []
    @Published private(set) var claimCode: ChannelClaimCode?
    @Published private(set) var claimGeneratedAt: Date?
    @Published private(set) var isGeneratingClaimCode = false
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    init() {
        items = SettingsViewModel.catalog
    }

    func load(apiClient: APIClient, preview: Bool) async {
        if preview {
            items = Self.previewItems
            return
        }

        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            let channels: [NotificationChannel] = try await apiClient.request(APIEndpoint.channels)
            merge(channels)
        } catch {
            items = Self.catalog
            errorMessage = error.localizedDescription
        }
    }

    func setEnabled(_ enabled: Bool, for item: NotificationChannelItem, apiClient: APIClient, preview: Bool) async {
        guard let channel = item.channel else { return }
        guard !updatingPlatforms.contains(item.platform) else { return }

        updatingPlatforms.insert(item.platform)
        errorMessage = nil
        statusMessage = nil
        defer { updatingPlatforms.remove(item.platform) }

        if preview {
            replaceChannel(
                NotificationChannel(
                    id: channel.id,
                    platform: channel.platform,
                    enabled: enabled,
                    isDefault: channel.isDefault,
                    bindings: channel.bindings,
                    configMeta: channel.configMeta
                )
            )
            statusMessage = "\(item.title)通知已\(enabled ? "开启" : "关闭")"
            return
        }

        do {
            let response: NotificationChannel = try await apiClient.request(
                APIEndpoint.channel(channel.id),
                method: .patch,
                body: ChannelPatchRequest(enabled: enabled)
            )
            replaceChannel(response)
            statusMessage = "\(item.title)通知已\(enabled ? "开启" : "关闭")"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func test(_ item: NotificationChannelItem, apiClient: APIClient, preview: Bool) async {
        guard let channel = item.channel, !testingPlatforms.contains(item.platform) else { return }
        testingPlatforms.insert(item.platform)
        errorMessage = nil
        statusMessage = nil
        defer { testingPlatforms.remove(item.platform) }

        if preview {
            statusMessage = "\(item.title)测试消息已发送"
            return
        }
        do {
            let _: JSONValue = try await apiClient.request(
                APIEndpoint.channelTest(channel.id),
                method: .post,
                body: [String: String]()
            )
            statusMessage = "\(item.title)测试消息已发送"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func setDefault(_ item: NotificationChannelItem, apiClient: APIClient, preview: Bool) async {
        guard let channel = item.channel, item.isConfigured, item.isEnabled, !item.isDefault else { return }
        guard !defaultingPlatforms.contains(item.platform) else { return }
        defaultingPlatforms.insert(item.platform)
        errorMessage = nil
        statusMessage = nil
        defer { defaultingPlatforms.remove(item.platform) }

        if preview {
            applyDefaultChannel(channel)
            statusMessage = "已将\(item.title)设为默认通知渠道"
            return
        }

        do {
            let response: NotificationChannel = try await apiClient.request(
                APIEndpoint.channel(channel.id),
                method: .patch,
                body: ChannelDefaultPatchRequest(isDefault: true)
            )
            applyDefaultChannel(response)
            statusMessage = "已将\(item.title)设为默认通知渠道"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func saveConfiguration(
        _ draft: ChannelConfigurationDraft,
        for item: NotificationChannelItem,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard draft.platform == item.platform else {
            errorMessage = "渠道配置与当前项目不匹配"
            return false
        }
        if let validationMessage = draft.validationMessage {
            errorMessage = validationMessage
            return false
        }
        guard !savingPlatforms.contains(item.platform) else { return false }
        savingPlatforms.insert(item.platform)
        errorMessage = nil
        statusMessage = nil
        connectionState = nil
        defer { savingPlatforms.remove(item.platform) }

        if ["wechat", "qq"].contains(item.platform) {
            return await startScanConnection(for: item, apiClient: apiClient, preview: preview)
        }

        if preview {
            let channel = previewChannel(for: draft, existing: item.channel)
            replaceChannel(channel)
            if item.platform == "telegram" {
                connectionState = ChannelConnectionState(
                    channelID: channel.id,
                    status: "wait",
                    deepLink: "https://t.me/myfund_preview_bot",
                    qrDataURL: nil,
                    redirectURI: nil,
                    displayName: "@myfund_preview_bot",
                    message: "请在 Telegram 中打开机器人并发送 /start"
                )
                statusMessage = "Bot Token 已验证，等待识别会话"
            } else if item.platform == "feishu", draft.mode == "app_oauth" {
                connectionState = ChannelConnectionState(
                    channelID: channel.id,
                    status: "ready",
                    deepLink: "https://accounts.feishu.cn/open-apis/authen/v1/index",
                    qrDataURL: nil,
                    redirectURI: "https://myfund.work/api/channels/feishu/callback",
                    displayName: nil,
                    message: "等待飞书授权"
                )
                statusMessage = "应用凭据已保存，请继续完成飞书授权"
            } else {
                statusMessage = "\(item.title)配置已保存"
            }
            return true
        }

        do {
            let channel: NotificationChannel
            if item.platform == "telegram" {
                channel = try await ensureChannel(item, config: [:], apiClient: apiClient)
                let response: TelegramConnectStartResponse = try await apiClient.request(
                    APIEndpoint.telegramConnectStart(channel.id),
                    method: .post,
                    body: TelegramConnectStartRequest(botToken: draft.botToken.trimmingCharacters(in: .whitespacesAndNewlines))
                )
                connectionState = ChannelConnectionState(
                    channelID: channel.id,
                    status: "wait",
                    deepLink: response.deepLink,
                    qrDataURL: nil,
                    redirectURI: nil,
                    displayName: response.botUsername.isEmpty ? nil : "@\(response.botUsername)",
                    message: "请打开机器人并发送 /start，随后检查连接状态"
                )
                await reloadChannels(apiClient: apiClient)
                statusMessage = "Bot Token 已验证，等待识别会话"
                return true
            }

            channel = try await ensureChannel(item, config: draft.config, apiClient: apiClient)
            replaceChannel(channel)
            if item.platform == "feishu", draft.mode == "app_oauth" {
                let response: ChannelBindStartResponse = try await apiClient.request(
                    APIEndpoint.channelBindStart(channel.id),
                    method: .post,
                    body: [String: String]()
                )
                connectionState = ChannelConnectionState(
                    channelID: channel.id,
                    status: "ready",
                    deepLink: response.authorizeURL,
                    qrDataURL: response.qrDataURL,
                    redirectURI: response.redirectURI,
                    displayName: nil,
                    message: "请扫码或打开授权地址完成飞书绑定"
                )
                statusMessage = "应用凭据已保存，请继续完成飞书授权"
            } else {
                statusMessage = "\(item.title)配置已保存"
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func checkConnection(platform: String, apiClient: APIClient, preview: Bool) async {
        guard var state = connectionState, !savingPlatforms.contains(platform) else { return }
        savingPlatforms.insert(platform)
        errorMessage = nil
        defer { savingPlatforms.remove(platform) }

        if preview {
            state.status = platform == "feishu" ? "bound" : "confirmed"
            state.displayName = platform == "telegram" ? "myfund-preview" : "预览用户"
            state.message = "连接成功"
            connectionState = state
            if let index = items.firstIndex(where: { $0.platform == platform }),
               let current = items[index].channel {
                let binding = NotificationBinding(id: 900 + current.id, platformUserID: "preview-user", displayName: state.displayName)
                let meta = platform == "telegram"
                    ? NotificationChannelConfigMeta(botUsername: "myfund_preview_bot", hasBotToken: true, chatID: "10001", hasChatID: true, supported: true)
                    : current.configMeta
                replaceChannel(NotificationChannel(
                    id: current.id,
                    platform: current.platform,
                    enabled: current.enabled,
                    isDefault: current.isDefault,
                    bindings: [binding],
                    configMeta: meta
                ))
            }
            statusMessage = "\(platformTitle(platform))连接成功"
            return
        }

        do {
            let endpoint: String
            switch platform {
            case "telegram": endpoint = APIEndpoint.telegramConnectStatus(state.channelID)
            case "qq": endpoint = APIEndpoint.qqConnectStatus(state.channelID)
            default: endpoint = APIEndpoint.channelBindStatus(state.channelID)
            }
            let response: ChannelConnectionStatusResponse = try await apiClient.request(endpoint)
            state.status = response.status
            state.displayName = response.displayName ?? state.displayName
            state.message = response.message ?? (response.status == "wait" || response.status == "ready" ? "仍在等待连接" : nil)
            connectionState = state
            if ["confirmed", "bound"].contains(response.status) {
                await reloadChannels(apiClient: apiClient)
                statusMessage = "\(platformTitle(platform))连接成功"
            } else if response.status == "error" {
                errorMessage = response.message ?? "连接失败，请检查配置后重试"
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func clearConnectionState() {
        connectionState = nil
    }

    func loadShares(apiClient: APIClient, preview: Bool) async {
        guard !isLoadingShares else { return }
        isLoadingShares = true
        errorMessage = nil
        defer { isLoadingShares = false }
        if preview {
            shares = [
                ShareSummary(token: "preview-market-report", title: "十年国庆节外盘表现", status: "active", createdAt: "2026-10-01 15:42", messageCount: 4),
                ShareSummary(token: "preview-gold-analysis", title: "黄金与美债相关性", status: "closed", createdAt: "2026-09-28 11:06", messageCount: 6),
            ]
            return
        }
        do {
            let response: [ShareSummary] = try await apiClient.request(APIEndpoint.shares)
            shares = response
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func closeShare(_ share: ShareSummary, apiClient: APIClient, preview: Bool) async {
        guard share.isActive, !closingShareTokens.contains(share.token) else { return }
        closingShareTokens.insert(share.token)
        errorMessage = nil
        statusMessage = nil
        defer { closingShareTokens.remove(share.token) }

        do {
            if !preview {
                let _: JSONValue = try await apiClient.request(
                    APIEndpoint.closeShare(share.token),
                    method: .post,
                    body: [String: String]()
                )
            }
            if let index = shares.firstIndex(where: { $0.token == share.token }) {
                shares[index] = ShareSummary(
                    token: share.token,
                    title: share.title,
                    status: "closed",
                    createdAt: share.createdAt,
                    messageCount: share.messageCount
                )
            }
            statusMessage = "分享链接已关闭"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func generateClaimCode(apiClient: APIClient, preview: Bool) async {
        guard !isGeneratingClaimCode else { return }
        isGeneratingClaimCode = true
        errorMessage = nil
        statusMessage = nil
        claimCode = nil
        claimGeneratedAt = nil
        defer { isGeneratingClaimCode = false }

        if preview {
            claimCode = ChannelClaimCode(code: "428106", expiresAt: "2026-10-01T19:30:00Z", expiresIn: 600)
            claimGeneratedAt = Date()
            statusMessage = "配对码已生成，有效期 10 分钟"
            return
        }
        do {
            let response: ChannelClaimEnvelope = try await apiClient.request(
                APIEndpoint.channelClaimCode,
                method: .post,
                body: [String: String]()
            )
            guard response.code == "ok", response.data.code.count == 6 else {
                throw APIError.decoding("配对码响应格式无效")
            }
            claimCode = response.data
            claimGeneratedAt = Date()
            statusMessage = "配对码已生成，有效期 10 分钟"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func savePersona(
        _ value: String,
        profile: UserProfile,
        apiClient: APIClient,
        preview: Bool
    ) async -> UserProfile? {
        guard !isSavingPersona else { return nil }
        let persona = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard persona.count <= 2_000 else {
            errorMessage = "Agent 人设不能超过 2000 个字符"
            return nil
        }
        isSavingPersona = true
        errorMessage = nil
        statusMessage = nil
        defer { isSavingPersona = false }

        let request = UserProfilePatchRequest(
            displayName: profile.resolvedDisplayName,
            avatarType: profile.avatarType ?? "text",
            avatarText: profile.resolvedAvatarText,
            avatarColor: profile.avatarColor ?? "#111111",
            preferences: UserPreferencesPatch(
                theme: profile.preferences?.theme,
                language: profile.preferences?.language,
                timezone: profile.preferences?.timezone,
                agentPersona: persona.isEmpty ? nil : persona
            )
        )

        if preview {
            let updated = UserProfile(
                id: profile.id,
                username: profile.username,
                email: profile.email,
                hasPassword: profile.hasPassword,
                role: profile.role,
                balance: profile.balance,
                displayName: profile.displayName,
                avatarType: profile.avatarType,
                avatarText: profile.avatarText,
                avatarColor: profile.avatarColor,
                avatarURL: profile.avatarURL,
                avatarFileQS: profile.avatarFileQS,
                googleSub: profile.googleSub,
                preferences: UserPreferences(
                    theme: profile.preferences?.theme,
                    language: profile.preferences?.language,
                    timezone: profile.preferences?.timezone,
                    agentPersona: persona.isEmpty ? nil : persona
                )
            )
            statusMessage = "Agent 人设已保存"
            return updated
        }

        do {
            let updated: UserProfile = try await apiClient.request(
                APIEndpoint.currentUser,
                method: .patch,
                body: request
            )
            statusMessage = "Agent 人设已保存"
            return updated
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    @discardableResult
    func saveAppearance(
        _ appearance: AppAppearance,
        profile: UserProfile,
        apiClient: APIClient,
        preview: Bool
    ) async -> UserProfile? {
        guard !isSavingAppearance else { return nil }
        isSavingAppearance = true
        errorMessage = nil
        statusMessage = nil
        defer { isSavingAppearance = false }

        let accountTheme = appearance.accountTheme(preserving: profile.preferences?.theme)
        let preferences = UserPreferencesPatch(
            theme: accountTheme,
            language: profile.preferences?.language,
            timezone: profile.preferences?.timezone,
            agentPersona: profile.preferences?.agentPersona
        )
        let request = UserProfilePatchRequest(
            displayName: profile.resolvedDisplayName,
            avatarType: profile.avatarType ?? "text",
            avatarText: profile.resolvedAvatarText,
            avatarColor: profile.avatarColor ?? "#111111",
            preferences: preferences
        )

        if preview {
            let updated = UserProfile(
                id: profile.id,
                username: profile.username,
                email: profile.email,
                hasPassword: profile.hasPassword,
                role: profile.role,
                balance: profile.balance,
                displayName: profile.displayName,
                avatarType: profile.avatarType,
                avatarText: profile.avatarText,
                avatarColor: profile.avatarColor,
                avatarURL: profile.avatarURL,
                avatarFileQS: profile.avatarFileQS,
                googleSub: profile.googleSub,
                preferences: UserPreferences(
                    theme: accountTheme,
                    language: profile.preferences?.language,
                    timezone: profile.preferences?.timezone,
                    agentPersona: profile.preferences?.agentPersona
                )
            )
            statusMessage = appearance == .system ? "已跟随系统外观" : "外观偏好已保存"
            return updated
        }

        do {
            let updated: UserProfile = try await apiClient.request(
                APIEndpoint.currentUser,
                method: .patch,
                body: request
            )
            statusMessage = appearance == .system ? "已跟随系统外观" : "外观偏好已保存"
            return updated
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    private func merge(_ channels: [NotificationChannel]) {
        let byPlatform = Dictionary(uniqueKeysWithValues: channels.map { ($0.platform, $0) })
        items = Self.catalog.map { item in
            var updated = item
            updated.channel = byPlatform[item.platform]
            return updated
        }
    }

    private func replaceChannel(_ channel: NotificationChannel) {
        guard let index = items.firstIndex(where: { $0.platform == channel.platform }) else { return }
        items[index].channel = channel
    }

    private func applyDefaultChannel(_ channel: NotificationChannel) {
        for index in items.indices {
            guard let current = items[index].channel else { continue }
            items[index].channel = NotificationChannel(
                id: current.id,
                platform: current.platform,
                enabled: current.enabled,
                isDefault: current.id == channel.id,
                bindings: current.bindings,
                configMeta: current.configMeta
            )
        }
        replaceChannel(NotificationChannel(
            id: channel.id,
            platform: channel.platform,
            enabled: channel.enabled,
            isDefault: true,
            bindings: channel.bindings,
            configMeta: channel.configMeta
        ))
    }

    private func ensureChannel(
        _ item: NotificationChannelItem,
        config: [String: JSONValue],
        apiClient: APIClient
    ) async throws -> NotificationChannel {
        if let channel = item.channel {
            return try await apiClient.request(
                APIEndpoint.channel(channel.id),
                method: .patch,
                body: ChannelConfigurationPatchRequest(config: config)
            )
        }
        return try await apiClient.request(
            APIEndpoint.channels,
            method: .post,
            body: ChannelCreateRequest(platform: item.platform, config: config)
        )
    }

    private func startScanConnection(
        for item: NotificationChannelItem,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        if preview {
            let channel = item.channel ?? NotificationChannel(
                id: (items.map(\.channel?.id).compactMap { $0 }.max() ?? 0) + 1,
                platform: item.platform,
                enabled: true,
                isDefault: false,
                bindings: [],
                configMeta: NotificationChannelConfigMeta(supported: true)
            )
            replaceChannel(channel)
            connectionState = ChannelConnectionState(
                channelID: channel.id,
                status: "wait",
                deepLink: item.platform == "qq" ? "https://q.qq.com/qqbot/openclaw/preview" : "https://ilinkai.weixin.qq.com/preview",
                qrDataURL: nil,
                redirectURI: nil,
                displayName: nil,
                message: "请使用手机\(item.title)扫码，并在手机上确认连接"
            )
            statusMessage = "\(item.title)二维码已生成"
            return true
        }

        do {
            let channel: NotificationChannel
            if let existing = item.channel {
                channel = existing
            } else {
                channel = try await apiClient.request(
                    APIEndpoint.channels,
                    method: .post,
                    body: ChannelCreateRequest(platform: item.platform, config: [:])
                )
                replaceChannel(channel)
            }
            let endpoint = item.platform == "qq"
                ? APIEndpoint.qqConnectStart(channel.id)
                : APIEndpoint.channelBindStart(channel.id)
            let response: ChannelScanStartResponse = try await apiClient.request(
                endpoint,
                method: .post,
                body: [String: String]()
            )
            connectionState = ChannelConnectionState(
                channelID: channel.id,
                status: "wait",
                deepLink: response.qrURL,
                qrDataURL: response.qrDataURL,
                redirectURI: nil,
                displayName: nil,
                message: "请使用手机\(item.title)扫码，并在手机上确认连接"
            )
            statusMessage = "\(item.title)二维码已生成"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    private func platformTitle(_ platform: String) -> String {
        switch platform {
        case "wechat": "微信"
        case "feishu": "飞书"
        case "qq": "QQ"
        case "telegram": "Telegram"
        default: platform
        }
    }

    private func reloadChannels(apiClient: APIClient) async {
        do {
            let channels: [NotificationChannel] = try await apiClient.request(APIEndpoint.channels)
            merge(channels)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func previewChannel(
        for draft: ChannelConfigurationDraft,
        existing: NotificationChannel?
    ) -> NotificationChannel {
        let id = existing?.id ?? ((items.map(\.channel?.id).compactMap { $0 }.max() ?? 0) + 1)
        let meta: NotificationChannelConfigMeta
        let bindings: [NotificationBinding]
        switch draft.platform {
        case "email":
            meta = NotificationChannelConfigMeta(
                recipientCount: draft.recipientList.count,
                hasAuthCode: true,
                smtpHost: draft.smtpHost,
                smtpPort: Int(draft.smtpPort),
                useSSL: draft.useSSL,
                fromAddress: draft.fromAddress
            )
            bindings = draft.recipientList.enumerated().map {
                NotificationBinding(id: id * 100 + $0.offset, platformUserID: $0.element, displayName: $0.element)
            }
        case "feishu":
            meta = NotificationChannelConfigMeta(
                mode: draft.mode,
                hasWebhook: draft.mode == "webhook",
                hasSecret: !draft.secret.isEmpty,
                appID: draft.appID,
                hasAppID: draft.mode == "app_oauth",
                hasAppSecret: draft.mode == "app_oauth"
            )
            bindings = draft.mode == "app_oauth" ? [] : existing?.bindings ?? []
        case "dingtalk":
            meta = NotificationChannelConfigMeta(mode: "webhook", hasWebhook: true, hasSecret: !draft.secret.isEmpty)
            bindings = existing?.bindings ?? []
        case "telegram":
            meta = NotificationChannelConfigMeta(botUsername: "myfund_preview_bot", hasBotToken: true, supported: true)
            bindings = []
        default:
            meta = existing?.configMeta ?? .empty
            bindings = existing?.bindings ?? []
        }
        return NotificationChannel(
            id: id,
            platform: draft.platform,
            enabled: existing?.enabled ?? true,
            isDefault: existing?.isDefault ?? false,
            bindings: bindings,
            configMeta: meta
        )
    }

    private static let catalog = [
        NotificationChannelItem(
            platform: "wechat",
            title: "微信",
            systemImage: "message",
            description: "微信机器人有 30 分钟活跃窗口；长时间无互动时，发一句话即可恢复推送。",
            actionTitle: "扫码连接"
        ),
        NotificationChannelItem(
            platform: "feishu",
            title: "飞书",
            systemImage: "paperplane",
            description: "使用应用 AppID / AppSecret 或 Webhook 接收自动化结果。",
            actionTitle: "修改配置"
        ),
        NotificationChannelItem(
            platform: "dingtalk",
            title: "钉钉",
            systemImage: "bolt",
            description: "在钉钉群中添加自定义机器人，使用 Webhook 及签名密钥推送。",
            actionTitle: "修改配置"
        ),
        NotificationChannelItem(
            platform: "email",
            title: "邮件",
            systemImage: "envelope",
            description: "配置 SMTP 授权码和收件地址，支持常见邮箱。",
            actionTitle: "修改配置"
        ),
        NotificationChannelItem(
            platform: "qq",
            title: "QQ",
            systemImage: "bubble.left.and.bubble.right",
            description: "扫码连接 QQ 机器人，或手动配置群 openid。",
            actionTitle: "扫码连接"
        ),
        NotificationChannelItem(
            platform: "telegram",
            title: "Telegram",
            systemImage: "paperplane.fill",
            description: "使用 @BotFather 创建机器人，连接后自动识别会话。",
            actionTitle: "连接 Telegram"
        ),
    ]

    private static let previewItems: [NotificationChannelItem] = catalog.enumerated().map { index, item in
        var item = item
        let meta: NotificationChannelConfigMeta
        switch item.platform {
        case "email":
            meta = NotificationChannelConfigMeta(
                recipientCount: 1,
                hasAuthCode: true,
                smtpHost: "smtp.qq.com",
                smtpPort: 465,
                useSSL: true,
                fromAddress: "ben.wangzj@gmail.com"
            )
        case "feishu":
            meta = NotificationChannelConfigMeta(mode: "webhook", hasWebhook: true, hasSecret: true)
        case "dingtalk":
            meta = NotificationChannelConfigMeta(mode: "webhook", hasWebhook: true, hasSecret: true)
        case "telegram":
            meta = NotificationChannelConfigMeta(
                botUsername: "myfund_preview_bot",
                hasBotToken: true,
                chatID: "10001",
                hasChatID: true,
                supported: true
            )
        case "qq":
            meta = NotificationChannelConfigMeta(supported: true, hasUserOpenID: true)
        case "wechat":
            meta = NotificationChannelConfigMeta(supported: true, bound: true)
        default:
            meta = .empty
        }
        item.channel = NotificationChannel(
            id: index + 1,
            platform: item.platform,
            enabled: true,
            isDefault: item.platform == "dingtalk",
            bindings: [
                NotificationBinding(
                    id: index + 20,
                    platformUserID: "myfund-user",
                    displayName: item.platform == "email" ? "ben.wangzj@gmail.com" : "benking"
                ),
            ],
            configMeta: meta
        )
        return item
    }
}
