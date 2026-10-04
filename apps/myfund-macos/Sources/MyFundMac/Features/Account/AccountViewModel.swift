import Foundation

@MainActor
final class AccountViewModel: ObservableObject {
    @Published var displayName = ""
    @Published var avatarText = ""
    @Published var avatarColor = "#111111"
    @Published var avatarType = "text"
    @Published private(set) var avatarImageData: Data?
    @Published private(set) var isAvatarUploading = false
    @Published var timezone = "Asia/Shanghai"
    @Published var language = "zh"
    @Published var oldPassword = ""
    @Published var newPassword = ""
    @Published var confirmedPassword = ""
    @Published private(set) var hasPassword = true
    @Published private(set) var isPasswordSaving = false
    @Published var requiresReauthentication = false
    @Published var pendingEmail = ""
    @Published var emailVerificationCode = ""
    @Published private(set) var emailChangeStep = 1
    @Published private(set) var isEmailChanging = false
    @Published private(set) var summary: PointsSummary?
    @Published private(set) var transactions: [PointsTransaction] = []
    @Published private(set) var billingTransactions: [PointsTransaction] = []
    @Published private(set) var totalTransactions = 0
    @Published private(set) var transactionPage = 1
    @Published private(set) var transactionPageSize = 20
    @Published private(set) var isTransactionLoading = false
    @Published var transactionType = ""
    @Published var transactionDateFrom = ""
    @Published var transactionDateTo = ""
    @Published var transactionMinPoints = ""
    @Published var transactionMaxPoints = ""
    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    private var sourceProfile: UserProfile?

    var currentEmail: String { sourceProfile?.email ?? "" }

    func load(currentProfile: UserProfile?, apiClient: APIClient, preview: Bool) async {
        guard !isLoading else { return }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }

        if preview {
            let profile = currentProfile ?? .preview
            apply(profile)
            if profile.avatarType == "image" {
                avatarImageData = try? await apiClient.download(Self.avatarPath(for: profile))
            }
            summary = PointsSummary(balance: 4_547, totalGranted: 135_000, totalConsumed: 130_453, rechargeTotal: 15_000)
            transactions = Self.previewTransactions
            billingTransactions = Self.previewTransactions.filter { ["grant", "admin_adjust"].contains($0.type) && $0.delta > 0 }
            totalTransactions = transactions.count
            return
        }

        do {
            async let profileRequest: UserProfile = apiClient.request(APIEndpoint.currentUser)
            async let pointsRequest: PointsSummary = apiClient.request(APIEndpoint.userPoints)
            async let billingRequest: PointsTransactionsResponse = apiClient.request(
                APIEndpoint.pointTransactions(page: 1, pageSize: 100)
            )
            async let historyRequest: PointsTransactionsResponse = apiClient.request(
                APIEndpoint.pointTransactions(page: 1, pageSize: transactionPageSize)
            )
            let (profile, points, billing, history) = try await (
                profileRequest,
                pointsRequest,
                billingRequest,
                historyRequest
            )
            apply(profile)
            summary = points
            transactions = history.items
            billingTransactions = billing.items.filter { ["grant", "admin_adjust"].contains($0.type) && $0.delta > 0 }
            totalTransactions = history.total
            transactionPage = history.page
            transactionPageSize = history.pageSize
        } catch {
            if let currentProfile { apply(currentProfile) }
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func save(apiClient: APIClient, preview: Bool) async -> UserProfile? {
        guard !isSaving, let sourceProfile else { return nil }
        let normalizedName = displayName.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedAvatar = avatarText.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedTimezone = timezone.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalizedName.isEmpty, avatarType == "image" || !normalizedAvatar.isEmpty else {
            errorMessage = "称呼和文字头像不能为空"
            return nil
        }
        guard normalizedTimezone.contains("/") else {
            errorMessage = "请选择有效时区"
            return nil
        }

        isSaving = true
        errorMessage = nil
        statusMessage = nil
        defer { isSaving = false }

        let request = UserProfilePatchRequest(
            displayName: normalizedName,
            avatarType: avatarType,
            avatarText: String(normalizedAvatar.prefix(2)).uppercased(),
            avatarColor: avatarColor,
            preferences: UserPreferencesPatch(
                theme: sourceProfile.preferences?.theme,
                language: language,
                timezone: normalizedTimezone,
                agentPersona: sourceProfile.preferences?.agentPersona
            )
        )

        if preview {
            let updated = UserProfile(
                id: sourceProfile.id,
                username: sourceProfile.username,
                email: sourceProfile.email,
                hasPassword: sourceProfile.hasPassword,
                role: sourceProfile.role,
                balance: sourceProfile.balance,
                displayName: request.displayName,
                avatarType: request.avatarType,
                avatarText: request.avatarText,
                avatarColor: request.avatarColor,
                avatarURL: avatarType == "image" ? sourceProfile.avatarURL : nil,
                avatarFileQS: avatarType == "image" ? sourceProfile.avatarFileQS : nil,
                googleSub: sourceProfile.googleSub,
                preferences: UserPreferences(
                    theme: sourceProfile.preferences?.theme,
                    language: language,
                    timezone: normalizedTimezone,
                    agentPersona: sourceProfile.preferences?.agentPersona
                )
            )
            apply(updated)
            statusMessage = "个人资料已保存"
            return updated
        }

        do {
            let updated: UserProfile = try await apiClient.request(
                APIEndpoint.currentUser,
                method: .patch,
                body: request
            )
            apply(updated)
            statusMessage = "个人资料已保存"
            return updated
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    @discardableResult
    func saveTimezone(apiClient: APIClient, preview: Bool) async -> UserProfile? {
        guard let updated = await save(apiClient: apiClient, preview: preview) else { return nil }
        statusMessage = "显示时区已保存"
        return updated
    }

    @discardableResult
    func saveLanguage(apiClient: APIClient, preview: Bool) async -> UserProfile? {
        guard ["zh", "en"].contains(language) else {
            errorMessage = "不支持的语言选项"
            return nil
        }
        guard let updated = await save(apiClient: apiClient, preview: preview) else { return nil }
        statusMessage = "语言偏好已保存"
        return updated
    }

    @discardableResult
    func uploadAvatar(fileURL: URL, apiClient: APIClient, preview: Bool) async -> UserProfile? {
        guard !isAvatarUploading, let sourceProfile else { return nil }
        isAvatarUploading = true
        errorMessage = nil
        statusMessage = nil
        defer { isAvatarUploading = false }

        if preview {
            do {
                let data = try Data(contentsOf: fileURL)
                guard !data.isEmpty, data.count <= 5 * 1024 * 1024 else {
                    errorMessage = "头像文件为空或超过 5MB 上限"
                    return nil
                }
                avatarImageData = data
                avatarType = "image"
                let updated = UserProfile(
                    id: sourceProfile.id,
                    username: sourceProfile.username,
                    email: sourceProfile.email,
                    hasPassword: sourceProfile.hasPassword,
                    role: sourceProfile.role,
                    balance: sourceProfile.balance,
                    displayName: sourceProfile.displayName,
                    avatarType: "image",
                    avatarText: sourceProfile.avatarText,
                    avatarColor: sourceProfile.avatarColor,
                    avatarURL: "user/avatar",
                    avatarFileQS: sourceProfile.avatarFileQS,
                    googleSub: sourceProfile.googleSub,
                    preferences: sourceProfile.preferences
                )
                apply(updated)
                statusMessage = "图片头像已更新"
                return updated
            } catch {
                errorMessage = "无法读取所选头像"
                return nil
            }
        }

        do {
            let response = try await apiClient.uploadAvatar(fileURL: fileURL)
            guard response.ok else {
                errorMessage = "头像上传失败"
                return nil
            }
            let updated: UserProfile = try await apiClient.request(APIEndpoint.currentUser)
            apply(updated)
            avatarImageData = try? await apiClient.download(Self.avatarPath(for: updated))
            statusMessage = "图片头像已更新"
            return updated
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    @discardableResult
    func updatePassword(apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isPasswordSaving else { return false }
        if hasPassword && oldPassword.isEmpty {
            errorMessage = "请输入当前密码"
            return false
        }
        guard !newPassword.isEmpty, !confirmedPassword.isEmpty else {
            errorMessage = "请完整填写新密码与确认密码"
            return false
        }
        guard newPassword.count >= 8,
              newPassword.range(of: #"[A-Za-z]"#, options: .regularExpression) != nil,
              newPassword.range(of: #"\d"#, options: .regularExpression) != nil
        else {
            errorMessage = "新密码至少 8 位，且须同时包含字母与数字"
            return false
        }
        guard newPassword == confirmedPassword else {
            errorMessage = "两次输入的新密码不一致"
            return false
        }

        let passwordPreviouslyExisted = hasPassword
        isPasswordSaving = true
        errorMessage = nil
        statusMessage = nil
        defer { isPasswordSaving = false }

        if preview {
            oldPassword = ""
            newPassword = ""
            confirmedPassword = ""
            hasPassword = true
            requiresReauthentication = passwordPreviouslyExisted
            statusMessage = passwordPreviouslyExisted ? "密码已更新" : "密码已设置"
            return true
        }

        do {
            let request = PasswordUpdateRequest(
                oldPassword: passwordPreviouslyExisted ? oldPassword : nil,
                newPassword: newPassword
            )
            let response: OperationOKResponse = try await apiClient.request(
                APIEndpoint.userPassword,
                method: .put,
                body: request
            )
            guard response.ok else {
                errorMessage = "密码更新失败"
                return false
            }
            oldPassword = ""
            newPassword = ""
            confirmedPassword = ""
            hasPassword = true
            requiresReauthentication = passwordPreviouslyExisted
            statusMessage = passwordPreviouslyExisted ? "密码已更新" : "密码已设置"
            return true
        } catch {
            oldPassword = ""
            errorMessage = error.localizedDescription
            return false
        }
    }

    func beginEmailChange() {
        pendingEmail = ""
        emailVerificationCode = ""
        emailChangeStep = 1
        errorMessage = nil
        statusMessage = nil
    }

    func returnToEmailEntry() {
        emailVerificationCode = ""
        emailChangeStep = 1
        errorMessage = nil
    }

    @discardableResult
    func requestEmailChange(
        captchaID: String,
        captchaText: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard !isEmailChanging else { return false }
        let email = pendingEmail.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let normalizedCaptcha = captchaText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard AuthInputValidator.isValidEmail(email) else {
            errorMessage = "请输入有效的新邮箱地址"
            return false
        }
        guard email.caseInsensitiveCompare(currentEmail) != .orderedSame else {
            errorMessage = "新邮箱不能与当前邮箱相同"
            return false
        }
        guard !captchaID.isEmpty, !normalizedCaptcha.isEmpty else {
            errorMessage = "请输入图形验证码"
            return false
        }

        isEmailChanging = true
        errorMessage = nil
        statusMessage = nil
        defer { isEmailChanging = false }

        if preview {
            pendingEmail = email
            emailChangeStep = 2
            return true
        }

        do {
            let response: EmailCodeResponse = try await apiClient.request(
                APIEndpoint.userEmailRequest,
                method: .post,
                body: EmailChangeRequest(
                    email: email,
                    captchaID: captchaID,
                    captchaText: normalizedCaptcha
                )
            )
            guard response.sent else {
                errorMessage = "邮箱验证码发送失败"
                return false
            }
            pendingEmail = email
            emailChangeStep = 2
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func verifyEmailChange(apiClient: APIClient, preview: Bool) async -> UserProfile? {
        guard !isEmailChanging, let sourceProfile else { return nil }
        let email = pendingEmail.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let code = AuthInputValidator.normalizedCode(emailVerificationCode)
        guard (6...8).contains(code.count) else {
            errorMessage = "请输入 6–8 位邮箱验证码"
            return nil
        }

        isEmailChanging = true
        errorMessage = nil
        statusMessage = nil
        defer { isEmailChanging = false }

        if preview {
            let updated = sourceProfile.replacingEmail(email)
            apply(updated)
            emailVerificationCode = ""
            emailChangeStep = 1
            statusMessage = "登录邮箱已更新"
            return updated
        }

        do {
            let response: EmailChangeVerifyResponse = try await apiClient.request(
                APIEndpoint.userEmailVerify,
                method: .post,
                body: EmailChangeVerifyRequest(email: email, code: code)
            )
            guard response.ok else {
                errorMessage = "邮箱验证失败"
                return nil
            }
            let updated: UserProfile = try await apiClient.request(APIEndpoint.currentUser)
            apply(updated)
            emailVerificationCode = ""
            emailChangeStep = 1
            statusMessage = "登录邮箱已更新"
            return updated
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    var consumptionTransactions: [PointsTransaction] {
        transactions
    }

    var transactionPageCount: Int {
        max(1, Int(ceil(Double(totalTransactions) / Double(max(1, transactionPageSize)))))
    }

    func queryTransactions(page: Int = 1, apiClient: APIClient, preview: Bool) async {
        guard !isTransactionLoading else { return }
        let normalizedFrom = transactionDateFrom.trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedTo = transactionDateTo.trimmingCharacters(in: .whitespacesAndNewlines)
        guard normalizedFrom.isEmpty || Self.isISODate(normalizedFrom),
              normalizedTo.isEmpty || Self.isISODate(normalizedTo)
        else {
            errorMessage = "日期请使用 YYYY-MM-DD 格式"
            return
        }
        guard normalizedFrom.isEmpty || normalizedTo.isEmpty || normalizedFrom <= normalizedTo else {
            errorMessage = "开始日期不能晚于结束日期"
            return
        }
        let minPoints = parsePoints(transactionMinPoints)
        let maxPoints = parsePoints(transactionMaxPoints)
        guard minPoints.valid, maxPoints.valid else {
            errorMessage = "点数范围请输入非负整数"
            return
        }
        guard minPoints.value == nil || maxPoints.value == nil || minPoints.value! <= maxPoints.value! else {
            errorMessage = "最小点数不能大于最大点数"
            return
        }

        isTransactionLoading = true
        errorMessage = nil
        defer { isTransactionLoading = false }
        let requestedPage = max(1, page)
        if preview {
            let filtered = Self.previewTransactions.filter { item in
                (transactionType.isEmpty || item.type == transactionType)
                    && (normalizedFrom.isEmpty || String(item.createdAt.prefix(10)) >= normalizedFrom)
                    && (normalizedTo.isEmpty || String(item.createdAt.prefix(10)) <= normalizedTo)
                    && (minPoints.value == nil || abs(item.delta) >= minPoints.value!)
                    && (maxPoints.value == nil || abs(item.delta) <= maxPoints.value!)
            }
            totalTransactions = filtered.count
            transactionPage = 1
            transactions = filtered
            return
        }

        do {
            let response: PointsTransactionsResponse = try await apiClient.request(
                APIEndpoint.pointTransactions(
                    type: transactionType.isEmpty ? nil : transactionType,
                    dateFrom: normalizedFrom.isEmpty ? nil : normalizedFrom,
                    dateTo: normalizedTo.isEmpty ? nil : normalizedTo,
                    minPoints: minPoints.value,
                    maxPoints: maxPoints.value,
                    page: requestedPage,
                    pageSize: transactionPageSize
                )
            )
            transactions = response.items
            totalTransactions = response.total
            transactionPage = response.page
            transactionPageSize = response.pageSize
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private func parsePoints(_ input: String) -> (valid: Bool, value: Int?) {
        let normalized = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { return (true, nil) }
        guard let value = Int(normalized), value >= 0 else { return (false, nil) }
        return (true, value)
    }

    private static func isISODate(_ value: String) -> Bool {
        value.range(of: #"^\d{4}-\d{2}-\d{2}$"#, options: .regularExpression) != nil
    }

    private func apply(_ profile: UserProfile) {
        sourceProfile = profile
        displayName = profile.resolvedDisplayName
        avatarText = profile.resolvedAvatarText
        avatarColor = profile.avatarColor ?? "#111111"
        avatarType = profile.avatarType == "image" ? "image" : "text"
        timezone = profile.preferences?.timezone ?? "Asia/Shanghai"
        language = profile.preferences?.language == "en" ? "en" : "zh"
        hasPassword = profile.hasPassword ?? true
    }

    private static func avatarPath(for profile: UserProfile) -> String {
        guard let query = profile.avatarFileQS, !query.isEmpty else { return APIEndpoint.userAvatar }
        return "\(APIEndpoint.userAvatar)?\(query)"
    }

    private static let previewTransactions = [
        PointsTransaction(id: 1, delta: -129, type: "consume", modelKey: "flash", tokensInput: 177_708, tokensOutput: 14_646, points: 129, referenceID: "chat-preview", note: "深度研究任务", createdAt: "2026-10-01 15:12"),
        PointsTransaction(id: 2, delta: -36, type: "consume", modelKey: "flash", tokensInput: 38_220, tokensOutput: 5_110, points: 36, referenceID: "automation-preview", note: "自动化执行", createdAt: "2026-10-01 10:30"),
        PointsTransaction(id: 3, delta: 15_000, type: "grant", modelKey: nil, tokensInput: nil, tokensOutput: nil, points: 15_000, referenceID: "recharge-preview", note: "充值入账", createdAt: "2026-09-28 09:18"),
    ]
}

private extension UserProfile {
    func replacingEmail(_ email: String) -> UserProfile {
        UserProfile(
            id: id,
            username: username,
            email: email,
            hasPassword: hasPassword,
            role: role,
            balance: balance,
            displayName: displayName,
            avatarType: avatarType,
            avatarText: avatarText,
            avatarColor: avatarColor,
            avatarURL: avatarURL,
            avatarFileQS: avatarFileQS,
            googleSub: googleSub,
            preferences: preferences
        )
    }
}

enum RechargeCheckout {
    static let tiers = [25, 50, 100]
    static let pointsPerYuan = 200

    static func points(for yuan: Int) -> Int { yuan * pointsPerYuan }

    static func url(username: String, yuan: Int) -> URL? {
        var components = URLComponents(string: "https://by.1234500000.com/myfund/10171SZfcSHmZJUq")
        components?.queryItems = [
            URLQueryItem(name: "gid", value: "20096"),
            URLQueryItem(name: "money", value: String(yuan)),
            URLQueryItem(name: "ex", value: username),
        ]
        return components?.url
    }
}
