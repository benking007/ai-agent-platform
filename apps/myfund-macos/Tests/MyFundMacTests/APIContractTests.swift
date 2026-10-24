import XCTest
@testable import MyFundMac

private final class ChatMockURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (Int, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        do {
            let (status, data) = try XCTUnwrap(Self.handler)(request)
            let response = HTTPURLResponse(
                url: try XCTUnwrap(request.url),
                statusCode: status,
                httpVersion: "HTTP/1.1",
                headerFields: ["Content-Type": "application/json"]
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

private struct TestTokenStore: TokenStore {
    func readToken() throws -> String? { nil }
    func writeToken(_ token: String) throws {}
    func deleteToken() throws {}
}

private func capturedRequestBody(_ request: URLRequest) throws -> Data {
    if let body = request.httpBody { return body }
    guard let stream = request.httpBodyStream else {
        throw APIError.transport("URLProtocol 未暴露测试请求体")
    }
    stream.open()
    defer { stream.close() }
    var data = Data()
    var buffer = [UInt8](repeating: 0, count: 4_096)
    while stream.hasBytesAvailable {
        let count = stream.read(&buffer, maxLength: buffer.count)
        if count < 0 { throw stream.streamError ?? APIError.transport("无法读取测试请求体") }
        if count == 0 { break }
        data.append(buffer, count: count)
    }
    return data
}

final class APIContractTests: XCTestCase {
    func testCaptchaResponseMatchesProductionShape() throws {
        let data = Data(#"{"captcha_id":"abc123","captcha_image":"iVBORw0KGgo="}"#.utf8)
        let response = try JSONDecoder().decode(CaptchaResponse.self, from: data)

        XCTAssertEqual(response.captchaID, "abc123")
        XCTAssertEqual(response.captchaImage, "iVBORw0KGgo=")
    }

    func testLoginRequestUsesBackendFieldNames() throws {
        let request = LoginRequest(email: "user@example.com", password: "secret", captchaID: "cid", captchaText: "AB12")
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: String]
        )

        XCTAssertEqual(object["email_or_username"], "user@example.com")
        XCTAssertEqual(object["captcha_id"], "cid")
        XCTAssertEqual(object["captcha_text"], "AB12")
    }

    @MainActor
    func testExpiredSessionReturnsToLoginWithReason() async {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let session = AuthSession(
            apiClient: client,
            tokenStore: TestTokenStore(),
            previewUser: .preview
        )

        await session.expireSession(reason: "Token 已过期")

        XCTAssertEqual(session.phase, .signedOut)
        XCTAssertNil(session.user)
        XCTAssertEqual(session.errorMessage, "登录状态已失效：Token 已过期")
    }

#if DEBUG
    @MainActor
    func testDebugPreviewModeCanEnterWithoutPersistingCredentials() {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let environment = AppEnvironment(apiClient: client, tokenStore: TestTokenStore())

        environment.enterPreviewMode()

        XCTAssertTrue(environment.isPreview)
        XCTAssertEqual(environment.authSession.phase, .authenticated)
        XCTAssertEqual(environment.authSession.user?.resolvedDisplayName, UserProfile.preview.resolvedDisplayName)
    }
#endif

    func testRegistrationAndPasswordRecoveryContracts() throws {
        XCTAssertEqual(APIEndpoint.register, "auth/register")
        XCTAssertEqual(APIEndpoint.registerVerify, "auth/register/verify")
        XCTAssertEqual(APIEndpoint.forgotPassword, "auth/forgot")
        XCTAssertEqual(APIEndpoint.resetPassword, "auth/reset")
        XCTAssertEqual(APIEndpoint.loginCode, "auth/login/code")
        XCTAssertEqual(APIEndpoint.loginCodeVerify, "auth/login/code/verify")

        let registration = RegistrationRequest(
            email: "investor@example.com",
            password: "market123",
            passwordConfirm: "market123",
            captchaID: "captcha-1",
            captchaText: "ABCD",
            timezone: "Asia/Shanghai"
        )
        let registrationObject = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(registration)) as? [String: Any]
        )
        XCTAssertEqual(registrationObject["password_confirm"] as? String, "market123")
        XCTAssertEqual(registrationObject["captcha_id"] as? String, "captcha-1")
        XCTAssertEqual(registrationObject["timezone"] as? String, "Asia/Shanghai")

        let verification = RegistrationVerifyRequest(
            email: "investor@example.com",
            code: "12345678",
            registerToken: "register-token"
        )
        let verificationObject = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(verification)) as? [String: Any]
        )
        XCTAssertEqual(verificationObject["register_token"] as? String, "register-token")

        let reset = PasswordResetRequest(email: "investor@example.com", code: "87654321", newPassword: "newpass123")
        let resetObject = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(reset)) as? [String: Any]
        )
        XCTAssertEqual(resetObject["new_password"] as? String, "newpass123")
        XCTAssertTrue(AuthInputValidator.isValidEmail("investor@example.com"))
        XCTAssertFalse(AuthInputValidator.isValidEmail("investor@invalid"))
        XCTAssertTrue(AuthInputValidator.isValidPassword("market123"))
        XCTAssertFalse(AuthInputValidator.isValidPassword("onlyletters"))
        XCTAssertEqual(AuthInputValidator.normalizedCode("12a34-567890"), "12345678")
    }

    func testUserProfileToleratesOptionalFields() throws {
        let data = Data(#"{"id":15,"username":"ben.wangzj@gmail.com","email":"ben.wangzj@gmail.com","has_password":true,"balance":4547,"display_name":"benking","avatar_type":"text","avatar_text":"BE","preferences":{"theme":"light","language":"zh","timezone":"Asia/Shanghai"}}"#.utf8)
        let profile = try JSONDecoder().decode(UserProfile.self, from: data)

        XCTAssertEqual(profile.id, 15)
        XCTAssertEqual(profile.resolvedDisplayName, "benking")
        XCTAssertEqual(profile.resolvedAvatarText, "BE")
        XCTAssertEqual(profile.hasPassword, true)
        XCTAssertEqual(profile.preferences?.timezone, "Asia/Shanghai")
    }

    func testImageAvatarAndLinkedAccountContracts() throws {
        let profileData = Data(#"{"id":15,"username":"benking","avatar_type":"image","avatar_url":"/api/user/avatar","avatar_file_qs":"uid=15&exp=99&sig=abc&p=avatar","google_sub":"google-123","preferences":{}}"#.utf8)
        let profile = try JSONDecoder().decode(UserProfile.self, from: profileData)
        XCTAssertEqual(profile.avatarType, "image")
        XCTAssertEqual(profile.avatarFileQS, "uid=15&exp=99&sig=abc&p=avatar")
        XCTAssertEqual(profile.googleSub, "google-123")

        let uploadData = Data(#"{"ok":true,"avatar_url":"/api/user/avatar"}"#.utf8)
        let upload = try JSONDecoder().decode(AvatarUploadResponse.self, from: uploadData)
        XCTAssertTrue(upload.ok)
        XCTAssertEqual(upload.avatarURL, "/api/user/avatar")
        XCTAssertEqual(
            UserAvatarResource.url(for: profile)?.absoluteString,
            "https://myfund.work/api/user/avatar?uid=15&exp=99&sig=abc&p=avatar"
        )

        let textProfile = UserProfile(
            id: 1,
            username: "text-user",
            email: nil,
            hasPassword: true,
            role: "user",
            balance: 0,
            displayName: nil,
            avatarType: "text",
            avatarText: "TU",
            avatarColor: "#123456",
            avatarURL: nil,
            preferences: nil
        )
        XCTAssertNil(UserAvatarResource.url(for: textProfile))
    }

    func testAccountProfileAndPointsContracts() throws {
        let patch = UserProfilePatchRequest(
            displayName: "benking",
            avatarType: "text",
            avatarText: "BE",
            avatarColor: "#B42318",
            preferences: UserPreferencesPatch(
                theme: "light",
                language: "zh",
                timezone: "Asia/Shanghai",
                agentPersona: nil
            )
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: Any]
        )
        let preferences = try XCTUnwrap(object["preferences"] as? [String: Any])
        let summaryData = Data(#"{"balance":4547,"total_granted":135000,"total_consumed":130453,"recharge_total":15000}"#.utf8)
        let historyData = Data(#"{"items":[{"id":1,"delta":-129,"type":"consume","model_key":"flash","tokens_input":177708,"tokens_output":14646,"points":129,"ref_id":"chat-1","note":"研究任务","created_at":"2026-10-01 15:12"}],"total":1,"page":1,"page_size":50}"#.utf8)
        let summary = try JSONDecoder().decode(PointsSummary.self, from: summaryData)
        let history = try JSONDecoder().decode(PointsTransactionsResponse.self, from: historyData)

        XCTAssertEqual(object["display_name"] as? String, "benking")
        XCTAssertEqual(object["avatar_color"] as? String, "#B42318")
        XCTAssertEqual(preferences["timezone"] as? String, "Asia/Shanghai")
        XCTAssertEqual(summary.totalConsumed, 130_453)
        XCTAssertEqual(history.items.first?.tokensInput, 177_708)
        XCTAssertEqual(APIEndpoint.userPointTransactions, "user/points/transactions?page=1&page_size=50")
        XCTAssertEqual(APIEndpoint.userAvatar, "user/avatar")
        XCTAssertEqual(
            APIEndpoint.pointTransactions(type: "consume", dateFrom: "2026-09-01", minPoints: 10, page: 2, pageSize: 20),
            "user/points/transactions?type=consume&date_from=2026-09-01&min_points=10&page=2&page_size=20"
        )
    }

    func testRechargeCheckoutMatchesWebContract() throws {
        XCTAssertEqual(RechargeCheckout.tiers, [25, 50, 100])
        XCTAssertEqual(RechargeCheckout.points(for: 25), 5_000)
        let url = try XCTUnwrap(RechargeCheckout.url(username: "ben+mac@example.com", yuan: 50))
        let components = try XCTUnwrap(URLComponents(url: url, resolvingAgainstBaseURL: false))
        let query = Dictionary(uniqueKeysWithValues: (components.queryItems ?? []).compactMap { item in
            item.value.map { (item.name, $0) }
        })
        XCTAssertEqual(query["gid"], "20096")
        XCTAssertEqual(query["money"], "50")
        XCTAssertEqual(query["ex"], "ben+mac@example.com")
    }

    func testPasswordUpdateContractUsesBackendFields() throws {
        let request = PasswordUpdateRequest(oldPassword: "oldPass123", newPassword: "newPass456")
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: String]
        )
        let response = try JSONDecoder().decode(OperationOKResponse.self, from: Data(#"{"ok":true}"#.utf8))

        XCTAssertEqual(object["old_password"], "oldPass123")
        XCTAssertEqual(object["new_password"], "newPass456")
        XCTAssertTrue(response.ok)
        XCTAssertEqual(APIEndpoint.userPassword, "user/password")
    }

    func testEmailChangeContractUsesDedicatedEndpoints() throws {
        let request = EmailChangeRequest(
            email: "new@example.com",
            captchaID: "captcha-1",
            captchaText: "8K2P"
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: String]
        )
        let response = try JSONDecoder().decode(
            EmailChangeVerifyResponse.self,
            from: Data(#"{"ok":true,"email":"new@example.com"}"#.utf8)
        )

        XCTAssertEqual(object["email"], "new@example.com")
        XCTAssertEqual(object["captcha_id"], "captcha-1")
        XCTAssertEqual(object["captcha_text"], "8K2P")
        XCTAssertEqual(APIEndpoint.userEmailRequest, "user/email/request")
        XCTAssertEqual(APIEndpoint.userEmailVerify, "user/email/verify")
        XCTAssertTrue(response.ok)
        XCTAssertEqual(response.email, "new@example.com")
    }

    @MainActor
    func testPreviewEmailChangeValidationAndVerificationFlow() async {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AccountViewModel()
        await model.load(currentProfile: .preview, apiClient: client, preview: true)

        model.beginEmailChange()
        model.pendingEmail = model.currentEmail
        let sameEmail = await model.requestEmailChange(
            captchaID: "captcha-1",
            captchaText: "8K2P",
            apiClient: client,
            preview: true
        )
        XCTAssertFalse(sameEmail)
        XCTAssertEqual(model.emailChangeStep, 1)

        model.pendingEmail = "new@example.com"
        let sent = await model.requestEmailChange(
            captchaID: "captcha-1",
            captchaText: "8K2P",
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(sent)
        XCTAssertEqual(model.emailChangeStep, 2)

        model.emailVerificationCode = "12345678"
        let updated = await model.verifyEmailChange(apiClient: client, preview: true)
        XCTAssertEqual(updated?.email, "new@example.com")
        XCTAssertEqual(model.currentEmail, "new@example.com")
        XCTAssertEqual(model.statusMessage, "登录邮箱已更新")
    }

    @MainActor
    func testPreviewPasswordValidationAndUpdateFlow() async {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AccountViewModel()
        await model.load(currentProfile: .preview, apiClient: client, preview: true)

        model.oldPassword = "oldPass123"
        model.newPassword = "short"
        model.confirmedPassword = "short"
        let invalidResult = await model.updatePassword(apiClient: client, preview: true)
        XCTAssertFalse(invalidResult)
        XCTAssertTrue(model.errorMessage?.contains("至少 8 位") == true)

        model.newPassword = "newPass456"
        model.confirmedPassword = "newPass456"
        let validResult = await model.updatePassword(apiClient: client, preview: true)
        XCTAssertTrue(validResult)
        XCTAssertTrue(model.requiresReauthentication)
        XCTAssertTrue(model.newPassword.isEmpty)
    }

    @MainActor
    func testPreviewAccountLoadsAndSavesProfile() async {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AccountViewModel()

        await model.load(currentProfile: .preview, apiClient: client, preview: true)
        XCTAssertEqual(model.summary?.balance, 4_547)
        XCTAssertFalse(model.consumptionTransactions.isEmpty)

        model.displayName = "新的称呼"
        model.timezone = "Asia/Hong_Kong"
        let updated = await model.save(apiClient: client, preview: true)
        XCTAssertEqual(updated?.displayName, "新的称呼")
        XCTAssertEqual(updated?.preferences?.timezone, "Asia/Hong_Kong")
        XCTAssertEqual(model.statusMessage, "个人资料已保存")

        model.timezone = "Europe/London"
        let timezoneUpdated = await model.saveTimezone(apiClient: client, preview: true)
        XCTAssertEqual(timezoneUpdated?.preferences?.timezone, "Europe/London")
        XCTAssertEqual(model.statusMessage, "显示时区已保存")

        model.language = "en"
        let languageUpdated = await model.saveLanguage(apiClient: client, preview: true)
        XCTAssertEqual(languageUpdated?.preferences?.language, "en")
        XCTAssertEqual(model.statusMessage, "语言偏好已保存")
    }

    func testValidationErrorMessageExtraction() {
        let data = Data(#"{"detail":[{"msg":"字段不能为空"}]}"#.utf8)
        XCTAssertEqual(APIClient.errorMessage(from: data, status: 422), "字段不能为空")

        let nested = Data(#"{"detail":{"message":"Bot Token 无效或网络不通","sent":[]}}"#.utf8)
        XCTAssertEqual(APIClient.errorMessage(from: nested, status: 400), "Bot Token 无效或网络不通")
    }

    func testStableCoreEndpointPaths() {
        XCTAssertEqual(APIEndpoint.login, "auth/login")
        XCTAssertEqual(APIEndpoint.currentUser, "user/me")
        XCTAssertEqual(APIEndpoint.chatJob("job 1"), "chat/jobs/job%201")
    }

    func testReadOnlyFeatureEndpointPathsRemainRelative() {
        let quotes = APIEndpoint.watchlistQuotes(groupID: 7, types: ["stock", "hk"])
        let artifact = APIEndpoint.artifactRead("automation/黄金 报告.md")

        XCTAssertEqual(quotes, "watchlist/quotes?type=stock,hk&group_id=7")
        XCTAssertFalse(quotes.hasPrefix("/"))
        XCTAssertEqual(artifact, "artifacts/read?path=automation/%E9%BB%84%E9%87%91%20%E6%8A%A5%E5%91%8A.md")
        XCTAssertFalse(artifact.hasPrefix("/"))
    }

    func testWatchlistQuoteDecodesProductionFields() throws {
        let data = Data(#"{"updated_at":"2026-10-01T15:45:00+08:00","stale":false,"items":[{"id":1,"symbol":"00700","name":"腾讯控股","price":431,"change":-1,"change_pct":-0.23,"market_cap":3930000000000,"day_high":432.2,"day_low":424.4,"high_52w":683,"low_52w":411,"updated_at":"2026-10-01T15:45:00+08:00"}]}"#.utf8)
        let response = try JSONDecoder().decode(WatchlistQuotesResponse.self, from: data)

        XCTAssertFalse(response.stale)
        XCTAssertEqual(response.items.first?.symbol, "00700")
        XCTAssertEqual(response.items.first?.changePercent, -0.23)
        XCTAssertEqual(response.items.first?.high52Week, 683)
    }

    func testWatchlistWriteAndSearchContracts() throws {
        let request = WatchlistCreateRequest(
            symbol: "00700",
            name: "腾讯控股",
            type: "hk",
            market: "HK",
            exchange: "HKEX",
            groupID: 7
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )
        let itemData = Data(#"{"id":19,"symbol":"00700","name":"腾讯控股","type":"hk","market":"HK","exchange":"HKEX","group_id":7}"#.utf8)
        let item = try JSONDecoder().decode(WatchlistItem.self, from: itemData)

        XCTAssertEqual(object["group_id"] as? Int, 7)
        XCTAssertEqual(object["exchange"] as? String, "HKEX")
        XCTAssertEqual(item.groupID, 7)
        XCTAssertEqual(APIEndpoint.watchlistItem(19), "watchlist/19")
        XCTAssertEqual(APIEndpoint.localSearch("腾讯 控股", limit: 8), "search/local?q=%E8%85%BE%E8%AE%AF%20%E6%8E%A7%E8%82%A1&limit=8")
    }

    func testWatchlistGroupMutationContracts() throws {
        let create = WatchlistGroupCreateRequest(name: "长期持有")
        let patch = WatchlistGroupPatchRequest(name: nil, isDefault: true)
        let createObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(create)) as? [String: Any])
        let patchObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: Any])

        XCTAssertEqual(createObject["name"] as? String, "长期持有")
        XCTAssertEqual(patchObject["is_default"] as? Bool, true)
        XCTAssertEqual(APIEndpoint.watchlistGroup(12), "watchlist/groups/12")
    }

    @MainActor
    func testPreviewWatchlistGroupLifecycle() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)

        let created = await model.createGroup(name: "长期持有", apiClient: client, preview: true)
        XCTAssertTrue(created)
        XCTAssertEqual(model.groups.count, 2)
        XCTAssertEqual(model.groups.first(where: { $0.id == model.selectedGroupID })?.name, "长期持有")

        let renamed = await model.renameSelectedGroup(name: "核心持仓", apiClient: client, preview: true)
        XCTAssertTrue(renamed)
        await model.setSelectedGroupAsDefault(apiClient: client, preview: true)
        XCTAssertTrue(model.groups.first(where: { $0.id == model.selectedGroupID })?.isDefault == true)

        await model.switchGroup(1, apiClient: client, preview: true)
        let deleted = await model.deleteSelectedGroup(apiClient: client, preview: true)
        XCTAssertTrue(deleted)
        XCTAssertEqual(model.groups.count, 1)
        XCTAssertEqual(model.groups.first?.name, "核心持仓")
    }

    @MainActor
    func testPreviewWatchlistSearchAddAndRemoveFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)
        let initialCount = model.quotes.count

        await model.search("茅台", apiClient: client, preview: true)
        let result = try XCTUnwrap(model.searchResults.first)
        XCTAssertEqual(result.code, "600519")

        let addedSuccessfully = await model.add(result, apiClient: client, preview: true)
        XCTAssertTrue(addedSuccessfully)
        XCTAssertEqual(model.quotes.count, initialCount + 1)
        let added = try XCTUnwrap(model.quotes.first)
        XCTAssertEqual(added.symbol, "600519")

        let removedSuccessfully = await model.remove(added, apiClient: client, preview: true)
        XCTAssertTrue(removedSuccessfully)
        XCTAssertEqual(model.quotes.count, initialCount)
        XCTAssertTrue(model.statusMessage?.contains("移出自选") == true)
    }

    func testFundWatchlistAndHoldingContractsDecodeFlexibleNumbers() throws {
        let fundData = Data(#"{"updated_at":"2026-10-01 15:45","stale":false,"items":[{"id":4,"symbol":"110022","code":"110022","name":"易方达消费行业","group_id":1,"nav":"3.8912","nav_date":"2026-09-30","change":-0.0241,"change_pct":"-0.62","ret_3m":-2.18,"ret_6m":6.44,"ret_12m":21.07,"est":{"est_change_pct":"-0.18","est_time":"14:52","confidence":0.72,"disclaimer":"仅供参考"}}]}"#.utf8)
        let holdingsData = Data(#"{"items":[{"id":8,"asset_type":"fund","symbol":"110022","name":"易方达消费行业","market":"CN","currency":"CNY","quantity":"45000","cost_price":"3.42","cost_amount":"153900","status":"active"}]}"#.utf8)
        let quotesData = Data(#"{"items":{"110022":{"price":"3.8912","prev_close":"3.9153","change_pct":"-0.62","quote_time":"2026-09-30","source":"ifund","estimate_nav":"3.8842","estimate_change_pct":"-0.18","estimate_time":"14:52"}}}"#.utf8)
        let fxData = Data(#"{"USDCNY":"7.12","HKDCNY":0.915,"ts":"2026-10-01 15:45","source":"fin-data"}"#.utf8)

        let funds = try JSONDecoder().decode(FundWatchlistResponse.self, from: fundData)
        let holdings = try JSONDecoder().decode(HoldingsResponse.self, from: holdingsData)
        let quotes = try JSONDecoder().decode(HoldingQuotesResponse.self, from: quotesData)
        let fx = try JSONDecoder().decode(HoldingFXResponse.self, from: fxData)

        XCTAssertEqual(funds.items.first?.nav, 3.8912)
        XCTAssertEqual(funds.items.first?.estimate?.estimatedChangePercent, -0.18)
        XCTAssertEqual(holdings.items.first?.quantity, 45_000)
        XCTAssertEqual(quotes.items["110022"]?.estimateNAV, 3.8842)
        XCTAssertEqual(fx.usdCNY, 7.12)
        XCTAssertEqual(APIEndpoint.watchlistFunds(groupID: 7), "watchlist/funds?group_id=7")
        XCTAssertEqual(APIEndpoint.holding(8), "holdings/8")
    }

    func testHoldingMutationContractsUseBackendFields() throws {
        let create = HoldingCreateRequest(
            assetType: "hk",
            symbol: "00700",
            name: "腾讯控股",
            market: "HK",
            currency: "HKD",
            quantity: 500,
            costPrice: 382.4,
            account: "港股账户",
            note: "核心持仓"
        )
        let update = HoldingUpdateRequest(quantity: 520, costPrice: 380, account: "港股账户", note: nil)
        let createObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(create)) as? [String: Any])
        let updateObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(update)) as? [String: Any])

        XCTAssertEqual(createObject["asset_type"] as? String, "hk")
        XCTAssertEqual(createObject["cost_price"] as? Double, 382.4)
        XCTAssertEqual(updateObject["quantity"] as? Double, 520)
        XCTAssertEqual(updateObject["cost_price"] as? Double, 380)
    }

    func testGoldHoldingContractsMatchBackend() throws {
        let banksData = Data(#"{"banks":[{"code":"ICBC","name":"工商银行"},{"code":"CCB","name":"建设银行"}]}"#.utf8)
        let priceData = Data(#"{"price":"889.36","ts":"2026-10-01T15:45:00+08:00","source":"SGE AU(T+D)"}"#.utf8)
        let holdingData = Data(#"{"items":[{"id":25,"asset_type":"gold","gold_sub_type":"accumulated","symbol":"ICBC","name":"工商银行积存金","market":"CN","currency":"CNY","quantity":"120.8","cost_price":"735.6","cost_amount":"88860.48","bank_code":"ICBC","status":"active"}]}"#.utf8)
        let banks = try JSONDecoder().decode(GoldBanksResponse.self, from: banksData)
        let price = try JSONDecoder().decode(GoldPriceResponse.self, from: priceData)
        let holdings = try JSONDecoder().decode(HoldingsResponse.self, from: holdingData)

        XCTAssertEqual(banks.banks.first?.code, "ICBC")
        XCTAssertEqual(price.price, 889.36)
        XCTAssertEqual(holdings.items.first?.goldSubType, "accumulated")
        XCTAssertEqual(holdings.items.first?.bankCode, "ICBC")
        XCTAssertEqual(APIEndpoint.holdingGoldBanks, "holdings/gold-banks")
        XCTAssertEqual(APIEndpoint.holdingGoldPrice(subType: "physical"), "holdings/gold-price?sub=physical")

        let request = HoldingCreateRequest(
            assetType: "gold",
            goldSubType: "accumulated",
            symbol: "ICBC",
            name: "工商银行积存金",
            market: "CN",
            currency: "CNY",
            quantity: 120.8,
            costPrice: 735.6,
            bankCode: "ICBC",
            account: "黄金账户",
            note: nil
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertEqual(object["asset_type"] as? String, "gold")
        XCTAssertEqual(object["gold_sub_type"] as? String, "accumulated")
        XCTAssertEqual(object["bank_code"] as? String, "ICBC")
    }

    func testHoldingOCRContractDecodesFlexibleValuesAndDerivesCost() throws {
        let data = Data(#"{"items":[{"asset_type":"stock","symbol":"600519","name":"贵州茅台","quantity":"100","cost_price":null,"market_value":"154830","profit":"12830","currency":"CNY","bank_code":null},{"asset_type":"gold","gold_sub_type":"accumulated","symbol":"ICBC","name":"工商银行积存金","quantity":120.8,"cost_price":"735.6","market_value":"107437.69","profit":"18577.21","currency":"CNY","bank_code":"ICBC"}]}"#.utf8)
        let response = try JSONDecoder().decode(HoldingOCRResponse.self, from: data)
        XCTAssertEqual(response.items.count, 2)
        XCTAssertEqual(response.items[0].quantity, 100)
        XCTAssertEqual(response.items[1].bankCode, "ICBC")
        XCTAssertEqual(APIEndpoint.holdingOCR, "holdings/ocr")

        let stock = HoldingOCRDraft(item: response.items[0])
        let gold = HoldingOCRDraft(item: response.items[1])
        XCTAssertEqual(stock.derivedCostPrice, 1_420)
        XCTAssertEqual(gold.goldSubType, "accumulated")
        XCTAssertEqual(gold.derivedCostPrice, 735.6)
    }

    @MainActor
    func testPreviewFundAndHoldingFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)

        XCTAssertFalse(model.funds.isEmpty)
        XCTAssertFalse(model.holdings.isEmpty)
        XCTAssertEqual(model.holdingFX.usdCNY, 7.12)

        await model.search("易方达", type: "fund", apiClient: client, preview: true)
        let result = try XCTUnwrap(model.searchResults.first)
        XCTAssertEqual(result.type, "fund")
        let initialCount = model.funds.count
        let added = await model.addFund(result, apiClient: client, preview: true)
        XCTAssertTrue(added)
        XCTAssertEqual(model.funds.count, initialCount)

        let removable = try XCTUnwrap(model.funds.first)
        let removed = await model.removeFund(removable, apiClient: client, preview: true)
        XCTAssertTrue(removed)
        XCTAssertEqual(model.funds.count, initialCount - 1)
    }

    @MainActor
    func testPreviewHoldingCreateUpdateAndRemoveFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)
        let initialCount = model.holdings.count

        await model.search("兴业银锡", apiClient: client, preview: true)
        let security = try XCTUnwrap(model.searchResults.first)
        let created = await model.addHolding(
            security,
            quantity: 1_000,
            costPrice: 31.2,
            account: "A 股账户",
            note: "新建",
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(created)
        XCTAssertEqual(model.holdings.count, initialCount + 1)

        let holding = try XCTUnwrap(model.holdings.first)
        let updated = await model.updateHolding(
            holding,
            quantity: 1_200,
            costPrice: 30.8,
            account: "A 股账户",
            note: "已调整",
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(updated)
        XCTAssertEqual(model.holdings.first?.quantity, 1_200)
        XCTAssertEqual(model.holdings.first?.costAmount, 36_960)

        let removed = await model.removeHolding(try XCTUnwrap(model.holdings.first), apiClient: client, preview: true)
        XCTAssertTrue(removed)
        XCTAssertEqual(model.holdings.count, initialCount)
    }

    @MainActor
    func testPreviewGoldHoldingOptionsAndCreateFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)
        await model.loadGoldOptions(subType: "accumulated", apiClient: client, preview: true)
        XCTAssertEqual(model.goldBanks.first?.code, "ICBC")
        XCTAssertEqual(model.goldPrice?.price, 889.36)
        let initialCount = model.holdings.count

        let created = await model.addGoldHolding(
            subType: "physical",
            bankCode: nil,
            name: "纪念金条",
            quantity: 25,
            costPrice: 810,
            account: "保险箱",
            note: "长期持有",
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(created)
        XCTAssertEqual(model.holdings.count, initialCount + 1)
        XCTAssertEqual(model.holdings.first?.assetType, "gold")
        XCTAssertEqual(model.holdings.first?.goldSubType, "physical")
        XCTAssertEqual(model.holdings.first?.symbol, "AU9999")
        XCTAssertEqual(model.holdings.first?.name, "纪念金条")
        XCTAssertEqual(model.holdingQuotes["AU9999"]?.price, 889.36)
    }

    @MainActor
    func testPreviewHoldingOCRRecognizeEditAndSaveFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = WatchlistViewModel()
        await model.load(apiClient: client, preview: true)
        let initialCount = model.holdings.count
        let recognized = await model.recognizeHoldingsImage(
            fileURL: URL(fileURLWithPath: "/tmp/preview-holdings.png"),
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(recognized)
        XCTAssertEqual(model.ocrDrafts.count, 3)
        XCTAssertFalse(model.goldBanks.isEmpty)
        model.updateOCRDraft(0, keyPath: \.account, value: "截图导入")
        XCTAssertEqual(model.ocrDrafts[0].account, "截图导入")

        let saved = await model.saveOCRDrafts(apiClient: client, preview: true)
        XCTAssertTrue(saved)
        XCTAssertTrue(model.ocrDrafts.isEmpty)
        XCTAssertEqual(model.holdings.count, initialCount + 3)
        XCTAssertEqual(model.statusMessage, "已导入 3 条持仓")
    }

    func testAutomationTaskDecodesAndDerivesState() throws {
        let data = Data(#"{"id":8,"name":"监控黄金","description":"跌破阈值通知","task_type":"monitor","schedule_type":"cron","schedule_value":"0 18 * * *","plan_type":"repeat","enabled":false,"status":"paused","timezone":"Asia/Shanghai","executing":false,"notify_channel":"ding","created_at":"2026-09-30T10:00:00+08:00","symbols":["XAUUSD"],"prompt":"只报告客观读数","definition_version":3,"approved_at":"2026-09-30T10:02:00+08:00"}"#.utf8)
        let task = try JSONDecoder().decode(AutomationTask.self, from: data)

        XCTAssertEqual(task.scheduleValue, "0 18 * * *")
        XCTAssertEqual(task.notifyChannel, "ding")
        XCTAssertEqual(task.symbols, ["XAUUSD"])
        XCTAssertEqual(task.prompt, "只报告客观读数")
        XCTAssertEqual(task.planType, "repeat")
        XCTAssertEqual(task.definitionVersion, 3)
        XCTAssertTrue(task.isPaused)
        XCTAssertFalse(task.isExecuting)
    }

    func testSkillHubChannelTaskContractsDecodePublishedProjection() throws {
        let data = Data(#"{"items":[{"id":"ext:w_1","source":"channel","readonly":true,"name":"03330 价格低于 20","description":"由盯盘宝创建","symbols":["03330"],"schedule_type":"interval","schedule_value":"60s","enabled":true,"status":"active","notify_channel":"dingtalk","channel":{"watch_id":"w_1","market":"HK","condition_kind":"price_lte","condition_text":"价格低于 20","interval_sec":60,"notify_type":"dingtalk","last_checked_at":"2026-10-01 19:20:00","last_hit_at":null,"hit_count":2,"notify_count_today":1,"install":{"install_masked":"ins#abc123…","display_name":"Codex","status":"active"},"quota":{"used":1,"limit":10},"created_at":"2026-09-30 10:00:00"}}],"meta":{"unclaimed_installs":0,"claimed_installs":1}}"#.utf8)

        let response = try JSONDecoder().decode(SkillHubTasksResponse.self, from: data)
        let task = try XCTUnwrap(response.items.first)

        XCTAssertEqual(APIEndpoint.channelAutomations, "automations/channel")
        XCTAssertEqual(APIEndpoint.channelAutomation("watch one"), "automations/channel/watch%20one")
        XCTAssertEqual(task.id, "ext:w_1")
        XCTAssertTrue(task.readonly)
        XCTAssertEqual(task.channel.conditionKind, "price_lte")
        XCTAssertEqual(task.channel.install.displayName, "Codex")
        XCTAssertEqual(task.channel.quota, SkillHubQuota(used: 1, limit: 10))
        XCTAssertEqual(response.meta.claimedInstalls, 1)
    }

    @MainActor
    func testPreviewSkillHubsLoadsFiltersAndOpensDetail() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SkillHubsViewModel()

        await model.load(apiClient: client, preview: true)

        XCTAssertEqual(model.tasks.count, 2)
        XCTAssertEqual(model.emptyState, .none)
        XCTAssertEqual(model.installs.count, 2)
        let first = try XCTUnwrap(model.tasks.first)
        XCTAssertEqual(model.tasks(for: first.channel.install.installMasked).count, 1)

        await model.openDetail(first, apiClient: client, preview: true)
        XCTAssertEqual(model.selectedTask?.channel.watchID, first.channel.watchID)
    }

    func testAutomationRunsAndVersionsDecode() throws {
        let runsData = Data(#"{"runs":[{"id":1040,"task_id":4,"task_name":"监控 MINIMAX 股价","task_type":"workflow","status":"waiting_user","trigger":"poll","started_at":"2026-10-01 09:05:00","finished_at":null,"output_path":"automation/minimax.md","output_name":"minimax.md","error":null,"warning":null,"outcome_status":null,"publishable":false,"report_quality_score":null,"report_quality_band":null,"created_at":"2026-10-01 09:05:00","pending":{"question":"是否调整阈值？","choices":["调整","保持"],"allow_custom":true}}],"total":1}"#.utf8)
        let versionsData = Data(#"{"task_id":4,"current_version":2,"versions":[{"id":9,"version":2,"created_by":"user:15","change_note":"调整阈值","created_at":"2026-10-01 08:00:00","is_current":true}]}"#.utf8)

        let runs = try JSONDecoder().decode(AutomationRunsResponse.self, from: runsData)
        let versions = try JSONDecoder().decode(AutomationVersionsResponse.self, from: versionsData)

        XCTAssertEqual(runs.total, 1)
        XCTAssertEqual(runs.runs.first?.pending?.choices, ["调整", "保持"])
        XCTAssertEqual(runs.runs.first?.outputName, "minimax.md")
        XCTAssertEqual(versions.currentVersion, 2)
        XCTAssertTrue(versions.versions.first?.isCurrent == true)
    }

    func testAutomationPackageSignalsAndWatchTestContracts() throws {
        let tree = try JSONDecoder().decode(
            AutomationPackageTreeResponse.self,
            from: Data(#"{"exists":true,"files":[{"path":"scripts/check.py","size":4812,"type":"file"}]}"#.utf8)
        )
        let signalEnvelope = try JSONDecoder().decode(
            AutomationSignalsResponse.self,
            from: Data(#"{"signals":[{"id":31,"task_id":8,"node_id":"watch-boll","signal_key":"abc","fired_at":1791198720.5,"reason":"触及下轨","result":"{\"status\":\"sent\"}","action":"notify"}],"total":1,"limit":50,"offset":0,"states":[]}"#.utf8)
        )
        let testResult = try JSONDecoder().decode(
            AutomationWatchTestResponse.self,
            from: Data(#"{"hit":true,"results":[{"nodeId":"watch-boll","ok":true,"hit":true,"reason":"触及下轨","durationMs":8.7,"detail":{"current":"lower"}}],"materials":"market-data","scriptFields":{"watch-boll":[{"path":"price","type":"number","example":"12.46"}]}}"#.utf8)
        )

        XCTAssertTrue(tree.exists)
        XCTAssertEqual(tree.files.first?.name, "check.py")
        XCTAssertEqual(tree.files.first?.directory, "scripts")
        XCTAssertEqual(signalEnvelope.signals.first?.nodeID, "watch-boll")
        XCTAssertEqual(signalEnvelope.signals.first?.firedAt, 1_791_198_720.5)
        XCTAssertTrue(testResult.hit)
        XCTAssertEqual(testResult.results.first?.durationMs, 8.7)
        XCTAssertEqual(testResult.scriptFields["watch-boll"]?.first?.path, "price")
        XCTAssertEqual(APIEndpoint.automationSignals(8), "automations/8/signals?limit=50&offset=0")
        XCTAssertEqual(APIEndpoint.automationWatchTest(8), "automations/8/watch/test")
        XCTAssertEqual(APIEndpoint.automationPackageTree(8), "automations/8/package/tree")
        XCTAssertEqual(APIEndpoint.automationPackageFile(8, path: "scripts/check one.py"), "automations/8/package/file?path=scripts/check%20one.py")
    }

    @MainActor
    func testPreviewAutomationAdvancedDetailFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let list = AutomationsViewModel()
        await list.load(apiClient: client, preview: true)
        let task = try XCTUnwrap(list.tasks.first)
        let detail = AutomationDetailViewModel()

        await detail.load(summary: task, apiClient: client, preview: true)
        XCTAssertEqual(detail.signalTotal, 2)
        XCTAssertEqual(detail.packageFiles.count, 5)

        let package = try XCTUnwrap(detail.packageFiles.first(where: { $0.path == "README.md" }))
        await detail.openPackageFile(package, apiClient: client, preview: true)
        XCTAssertTrue(detail.packageFile?.content.contains("监控灵宝黄金") == true)

        await detail.testWatch(apiClient: client, preview: true)
        XCTAssertTrue(detail.watchTest?.hit == true)
        XCTAssertEqual(detail.watchTest?.scriptFields["market-data"]?.count, 3)
        XCTAssertEqual(detail.statusMessage, "试跑完成：当前条件已命中")
    }

    func testAutomationStatsDecodeAndSuccessRate() throws {
        let data = Data(#"{"date":"2026-10-01","type":null,"task_total":6,"today_success":3,"today_partial":1,"today_failed":1,"today_running":1,"by_type":[{"type":"workflow","display_name":"工作流","task_total":6,"today_success":3,"today_partial":1,"today_failed":1,"today_running":1}],"creator_quality_7d":{}}"#.utf8)
        let stats = try JSONDecoder().decode(AutomationStatsResponse.self, from: data)
        XCTAssertEqual(stats.taskTotal, 6)
        XCTAssertEqual(stats.successfulCount, 4)
        XCTAssertEqual(stats.successRate, 0.8)
        XCTAssertEqual(stats.byType.first?.displayName, "工作流")
    }

    func testAutomationRunDetailDecodesTraceAndArtifacts() throws {
        let data = Data(##"{"run":{"run_id":1042,"task_id":1,"task_name":"监控黄金","type":"workflow","status":"success","outcome_status":"success","report_quality_score":0.94,"report_quality_band":"A","error":"","warning":"","started_at":"2026-10-01 15:42:10","finished_at":"2026-10-01 15:42:28","created_at":"2026-10-01 15:42:10","output_path":"final/report.md","output_name":"report.md"},"workspace":{"exists":true},"orchestrator":{"input":{"task_prompt":"核对黄金价格","plan":{"steps":["取数","判断"]}},"output":{"verdict":{"status":"pass"},"finalization":{"action":"publish"}}},"gates":[{"pass":true}],"children":[{"child_id":"market-data","status":"success"}],"report":{"path":"final/report.md","exists":true,"excerpt":"# 结论"},"artifacts":[{"path":"final/report.md","size":4912,"source":"final_report"}]}"##.utf8)
        let detail = try JSONDecoder().decode(AutomationRunDetailResponse.self, from: data)

        XCTAssertEqual(detail.run.runID, 1042)
        XCTAssertEqual(detail.run.reportQualityBand, "A")
        XCTAssertEqual(detail.orchestrator.input.taskPrompt, "核对黄金价格")
        XCTAssertTrue(detail.orchestrator.input.plan.prettyPrinted.contains("取数"))
        XCTAssertEqual(detail.children.count, 1)
        XCTAssertEqual(detail.artifacts.first?.path, "final/report.md")
        XCTAssertTrue(detail.report.exists)

        let file = try JSONDecoder().decode(
            AutomationRunFile.self,
            from: Data(##"{"path":"final/report.md","content":"# 结论","size":8,"binary":false}"##.utf8)
        )
        XCTAssertEqual(file.content, "# 结论")
        XCTAssertFalse(file.binary)
        XCTAssertEqual(APIEndpoint.automationRunFile(1042, path: "final/report.md"), "automations/runs/1042/file?path=final/report.md")
    }

    func testNotificationChannelsDecodeAndPatchEncoding() throws {
        let data = Data(#"[{"id":2,"platform":"dingtalk","channel_type":"dingtalk","enabled":true,"is_default":true,"bindings":[{"id":6,"platform_user_id":"group-open-id","display_name":"投资群"}],"config_meta":{"configured":true}}]"#.utf8)
        let channels = try JSONDecoder().decode([NotificationChannel].self, from: data)
        let patch = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(ChannelPatchRequest(enabled: false))) as? [String: Bool]
        )

        XCTAssertEqual(channels.first?.platform, "dingtalk")
        XCTAssertEqual(channels.first?.bindings.first?.displayName, "投资群")
        XCTAssertTrue(channels.first?.isDefault == true)
        XCTAssertEqual(patch["enabled"], false)
    }

    func testNotificationChannelMetadataMatchesProductionKeys() throws {
        let data = Data(#"[{"id":8,"platform":"email","enabled":true,"is_default":false,"bindings":[{"id":21,"platform_user_id":"ops@example.com","display_name":"ops@example.com"}],"config_meta":{"recipient_count":1,"has_auth_code":true,"has_webhook":false,"smtp_host":"smtp.example.com","smtp_port":465,"use_ssl":true,"from_addr":"bot@example.com"}},{"id":9,"platform":"telegram","enabled":true,"is_default":false,"bindings":[],"config_meta":{"supported":true,"bot_username":"myfund_bot","has_bot_token":true,"chat_id":"10001","has_chat_id":true,"recipient_count":1}}]"#.utf8)
        let channels = try JSONDecoder().decode([NotificationChannel].self, from: data)

        XCTAssertEqual(channels[0].configMeta.smtpHost, "smtp.example.com")
        XCTAssertEqual(channels[0].configMeta.smtpPort, 465)
        XCTAssertEqual(channels[0].configMeta.fromAddress, "bot@example.com")
        XCTAssertTrue(channels[0].configMeta.hasAuthCode)
        XCTAssertEqual(channels[1].configMeta.botUsername, "myfund_bot")
        XCTAssertTrue(channels[1].configMeta.hasChatID)
    }

    func testNativeChannelDraftBuildsBackendConfiguration() throws {
        let item = NotificationChannelItem(
            platform: "email",
            title: "邮件",
            systemImage: "envelope",
            description: "",
            actionTitle: "修改配置"
        )
        var draft = ChannelConfigurationDraft(item: item)
        draft.smtpHost = "smtp.example.com"
        draft.smtpPort = "587"
        draft.useSSL = true
        draft.fromAddress = "bot@example.com"
        draft.authCode = "secret-code"
        draft.recipients = "one@example.com\ntwo@example.com"

        XCTAssertNil(draft.validationMessage)
        XCTAssertEqual(draft.recipientList, ["one@example.com", "two@example.com"])
        XCTAssertEqual(draft.config["smtpPort"], .number(587))
        XCTAssertEqual(draft.config["recipients"], .array([.string("one@example.com"), .string("two@example.com")]))

        let payload = ChannelCreateRequest(platform: item.platform, config: draft.config)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(payload)) as? [String: Any])
        let config = try XCTUnwrap(object["config"] as? [String: Any])
        XCTAssertEqual(object["platform"] as? String, "email")
        XCTAssertEqual(config["fromAddr"] as? String, "bot@example.com")
    }

    func testNativeChannelConfigurationEndpointContracts() throws {
        let telegram = TelegramConnectStartRequest(botToken: "123:token")
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(telegram)) as? [String: String])
        XCTAssertEqual(object["bot_token"], "123:token")
        XCTAssertEqual(APIEndpoint.channelBindStart(7), "channels/7/bind-start")
        XCTAssertEqual(APIEndpoint.channelBindStatus(7), "channels/7/bind-status")
        XCTAssertEqual(APIEndpoint.telegramConnectStart(9), "channels/9/telegram-connect/start")
        XCTAssertEqual(APIEndpoint.telegramConnectStatus(9), "channels/9/telegram-connect/status")
        XCTAssertEqual(APIEndpoint.qqConnectStart(11), "channels/11/qq-connect/start")
        XCTAssertEqual(APIEndpoint.qqConnectStatus(11), "channels/11/qq-connect/status")

        let defaultPatch = ChannelDefaultPatchRequest(isDefault: true)
        let patchObject = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(defaultPatch)) as? [String: Bool])
        XCTAssertEqual(patchObject["is_default"], true)
    }

    @MainActor
    func testPreviewNativeChannelConfigurationAndConnectionFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()
        await model.load(apiClient: client, preview: true)
        let telegram = try XCTUnwrap(model.items.first(where: { $0.platform == "telegram" }))
        var draft = ChannelConfigurationDraft(item: telegram)
        draft.botToken = "123456:preview-token"

        let saved = await model.saveConfiguration(draft, for: telegram, apiClient: client, preview: true)
        XCTAssertTrue(saved)
        XCTAssertEqual(model.connectionState?.status, "wait")

        await model.checkConnection(platform: "telegram", apiClient: client, preview: true)
        XCTAssertEqual(model.connectionState?.status, "confirmed")
        XCTAssertTrue(model.items.first(where: { $0.platform == "telegram" })?.isConfigured == true)
        XCTAssertEqual(model.statusMessage, "Telegram连接成功")
    }

    func testScanConnectionResponseDecodesBothWechatAndQQShapes() throws {
        let wechatData = Data(#"{"qr_url":"https://ilink.example/qr","qr_data_url":"data:image/png;base64,AAAA","session":"wechat-session"}"#.utf8)
        let qqData = Data(#"{"task_id":"qq-task","qr_url":"https://q.qq.com/connect"}"#.utf8)
        let wechat = try JSONDecoder().decode(ChannelScanStartResponse.self, from: wechatData)
        let qq = try JSONDecoder().decode(ChannelScanStartResponse.self, from: qqData)

        XCTAssertEqual(wechat.session, "wechat-session")
        XCTAssertTrue(wechat.qrDataURL?.hasPrefix("data:image/png") == true)
        XCTAssertEqual(qq.taskID, "qq-task")
        XCTAssertEqual(qq.qrURL, "https://q.qq.com/connect")
    }

    func testChannelConnectionPollingStateAndNativeQRFallback() throws {
        let waiting = ChannelConnectionState(
            channelID: 9,
            status: "wait",
            deepLink: "https://example.com/connect?id=preview",
            qrDataURL: nil,
            redirectURI: nil,
            displayName: nil,
            message: nil
        )
        var connected = waiting
        connected.status = "confirmed"
        var expired = waiting
        expired.status = "expired"

        XCTAssertTrue(waiting.shouldPoll)
        XCTAssertFalse(waiting.isTerminal)
        XCTAssertTrue(connected.isConnected)
        XCTAssertTrue(connected.isTerminal)
        XCTAssertFalse(connected.shouldPoll)
        XCTAssertTrue(expired.isTerminal)
        XCTAssertNotNil(ChannelQRCodeRenderer.image(payload: waiting.deepLink ?? ""))
        XCTAssertNil(ChannelQRCodeRenderer.image(payload: ""))
    }

    @MainActor
    func testPreviewWechatScanConnectionFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()
        await model.load(apiClient: client, preview: true)
        let wechat = try XCTUnwrap(model.items.first(where: { $0.platform == "wechat" }))
        let draft = ChannelConfigurationDraft(item: wechat)

        XCTAssertNil(draft.validationMessage)
        let saved = await model.saveConfiguration(draft, for: wechat, apiClient: client, preview: true)
        XCTAssertTrue(saved)
        XCTAssertEqual(model.connectionState?.status, "wait")
        XCTAssertTrue(model.connectionState?.deepLink?.contains("ilink") == true)

        await model.checkConnection(platform: "wechat", apiClient: client, preview: true)
        XCTAssertEqual(model.connectionState?.status, "confirmed")
        XCTAssertEqual(model.statusMessage, "微信连接成功")
    }

    @MainActor
    func testPreviewChannelCanBecomeExclusiveDefault() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()
        await model.load(apiClient: client, preview: true)
        let email = try XCTUnwrap(model.items.first(where: { $0.platform == "email" }))
        XCTAssertFalse(email.isDefault)

        await model.setDefault(email, apiClient: client, preview: true)

        XCTAssertTrue(model.items.first(where: { $0.platform == "email" })?.isDefault == true)
        XCTAssertFalse(model.items.first(where: { $0.platform == "dingtalk" })?.isDefault == true)
        XCTAssertEqual(model.items.filter(\.isDefault).count, 1)
    }

    func testPersonaPatchCanExplicitlyClearPersona() throws {
        let preferences = UserPreferencesPatch(
            theme: "light",
            language: "zh",
            timezone: "Asia/Shanghai",
            agentPersona: nil
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(preferences)) as? [String: Any]
        )

        XCTAssertTrue(object["agent_persona"] is NSNull)
        XCTAssertEqual(object["timezone"] as? String, "Asia/Shanghai")
        XCTAssertEqual(APIEndpoint.channelTest(7), "channels/7/test")
    }

    func testSharesAndChannelClaimContracts() throws {
        let sharesData = Data(#"[{"token":"share-one","title":"市场复盘","status":"active","created_at":"2026-10-01 15:42","message_count":4}]"#.utf8)
        let claimData = Data(#"{"code":"ok","data":{"code":"042810","expires_at":"2026-10-01T19:30:00Z","expires_in":600}}"#.utf8)
        let shares = try JSONDecoder().decode([ShareSummary].self, from: sharesData)
        let claim = try JSONDecoder().decode(ChannelClaimEnvelope.self, from: claimData)

        XCTAssertTrue(shares.first?.isActive == true)
        XCTAssertEqual(shares.first?.messageCount, 4)
        XCTAssertEqual(claim.data.code, "042810")
        XCTAssertEqual(claim.data.expiresIn, 600)
        XCTAssertEqual(APIEndpoint.closeShare("share one"), "shares/share%20one/close")
        XCTAssertEqual(APIEndpoint.channelClaimCode, "user/channel-claim-code")
    }

    @MainActor
    func testPreviewSharesCloseAndClaimCodeFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()

        await model.loadShares(apiClient: client, preview: true)
        let active = try XCTUnwrap(model.shares.first(where: \.isActive))
        await model.closeShare(active, apiClient: client, preview: true)
        XCTAssertFalse(model.shares.first(where: { $0.token == active.token })?.isActive ?? true)

        await model.generateClaimCode(apiClient: client, preview: true)
        XCTAssertEqual(model.claimCode?.code.count, 6)
        XCTAssertEqual(model.claimCode?.expiresIn, 600)
        XCTAssertNotNil(model.claimGeneratedAt)
    }

    @MainActor
    func testPreviewSettingsTestsChannelAndSavesPersona() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()
        await model.load(apiClient: client, preview: true)
        let channel = try XCTUnwrap(model.items.first)

        await model.test(channel, apiClient: client, preview: true)
        XCTAssertTrue(model.statusMessage?.contains("测试消息已发送") == true)

        let profile = UserProfile.preview
        let updated = await model.savePersona(
            "先给结论，再给证据",
            profile: profile,
            apiClient: client,
            preview: true
        )
        XCTAssertEqual(updated?.preferences?.agentPersona, "先给结论，再给证据")
        XCTAssertEqual(model.statusMessage, "Agent 人设已保存")
    }

    @MainActor
    func testPreviewSettingsSavesAppearanceWithoutLosingPreferences() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SettingsViewModel()
        let profile = UserProfile.preview

        let updated = await model.saveAppearance(
            .dark,
            profile: profile,
            apiClient: client,
            preview: true
        )

        XCTAssertEqual(updated?.preferences?.theme, "dark")
        XCTAssertEqual(updated?.preferences?.language, profile.preferences?.language)
        XCTAssertEqual(updated?.preferences?.timezone, profile.preferences?.timezone)
        XCTAssertEqual(updated?.preferences?.agentPersona, profile.preferences?.agentPersona)
        XCTAssertEqual(model.statusMessage, "外观偏好已保存")

        let systemUpdated = await model.saveAppearance(
            .system,
            profile: profile,
            apiClient: client,
            preview: true
        )
        XCTAssertEqual(systemUpdated?.preferences?.theme, "light")
        XCTAssertNotEqual(systemUpdated?.preferences?.theme, "system")
        XCTAssertEqual(model.statusMessage, "已跟随系统外观")
        XCTAssertNil(model.errorMessage)
    }

    @MainActor
    func testSystemAppearanceSendsConcreteThemeToAccountAPI() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )
        var submittedTheme: String?
        ChatMockURLProtocol.handler = { request in
            XCTAssertEqual(request.url?.path, "/api/user/me")
            XCTAssertEqual(request.httpMethod, "PATCH")
            let object = try XCTUnwrap(
                JSONSerialization.jsonObject(with: try capturedRequestBody(request)) as? [String: Any]
            )
            submittedTheme = (object["preferences"] as? [String: Any])?["theme"] as? String
            return (200, Data(##"{"id":15,"username":"ben.wangzj@gmail.com","email":"ben.wangzj@gmail.com","has_password":true,"balance":4547,"display_name":"benking","avatar_type":"text","avatar_text":"BE","avatar_color":"#C9271D","preferences":{"theme":"light","language":"zh","timezone":"Asia/Shanghai"}}"##.utf8))
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = SettingsViewModel()
        let updated = await model.saveAppearance(
            .system,
            profile: .preview,
            apiClient: client,
            preview: false
        )

        XCTAssertEqual(submittedTheme, "light")
        XCTAssertNotEqual(submittedTheme, "system")
        XCTAssertEqual(updated?.preferences?.theme, "light")
        XCTAssertEqual(model.statusMessage, "已跟随系统外观")
        XCTAssertNil(model.errorMessage)
    }

    func testAppAppearancePresentationContract() {
        XCTAssertEqual(AppAppearance.allCases.map(\.rawValue), ["system", "light", "dark"])
        XCTAssertNil(AppAppearance.system.colorScheme)
        XCTAssertEqual(AppAppearance.light.colorScheme, .light)
        XCTAssertEqual(AppAppearance.dark.colorScheme, .dark)
        XCTAssertEqual(AppAppearance.system.accountTheme(preserving: "dark"), "dark")
        XCTAssertEqual(AppAppearance.system.accountTheme(preserving: "system"), "light")
        XCTAssertEqual(AppAppearance.light.accountTheme(preserving: "dark"), "light")
    }

    func testAutomationAndChannelEndpointPathsRemainRelative() {
        XCTAssertEqual(APIEndpoint.automation(8), "automations/8")
        XCTAssertEqual(APIEndpoint.automationStats, "automations/stats?date=today")
        XCTAssertEqual(APIEndpoint.automationApprove(8), "automations/8/approve")
        XCTAssertEqual(APIEndpoint.automationReject(8), "automations/8/reject")
        XCTAssertEqual(APIEndpoint.automationVersions(8), "automations/8/versions")
        XCTAssertEqual(APIEndpoint.workflowNodeCatalog, "automations/workflow/node-catalog")
        XCTAssertEqual(APIEndpoint.automationRun(8), "automations/8/run")
        XCTAssertEqual(APIEndpoint.automationCancel(8), "automations/8/cancel")
        XCTAssertEqual(APIEndpoint.automationRunDetail(1042), "automations/runs/1042/detail")
        XCTAssertEqual(APIEndpoint.automationRunConfirm(1042), "automations/runs/1042/confirm")
        XCTAssertEqual(APIEndpoint.automationRunProposal(1042), "automations/runs/1042/proposal")
        XCTAssertEqual(APIEndpoint.automationRunRecord(1042), "automations/runs/1042")
        XCTAssertEqual(APIEndpoint.automationRunFeedback(1042), "automations/runs/1042/feedback")
        XCTAssertEqual(APIEndpoint.automationFeedback(8, limit: 5), "automations/8/feedback?limit=5")
        XCTAssertEqual(APIEndpoint.automationTaskSupplement(8), "automations/tasks/8/supplement")
        XCTAssertEqual(APIEndpoint.automationTaskFixScript(8), "automations/tasks/8/fix-script")
        XCTAssertEqual(APIEndpoint.automationRunFile(1042, path: "final/报告 1.md"), "automations/runs/1042/file?path=final/%E6%8A%A5%E5%91%8A%201.md")
        XCTAssertEqual(APIEndpoint.automationRuns(taskID: 8, limit: 20, offset: 40), "automations/runs?task_id=8&limit=20&offset=40")
        XCTAssertEqual(APIEndpoint.channel(3), "channels/3")
        XCTAssertFalse(APIEndpoint.automationRuns().hasPrefix("/"))
    }

    @MainActor
    func testPreviewAutomationRunConfirmationFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationRunDetailViewModel()
        let run = AutomationRun(
            id: 1040,
            taskID: 4,
            taskName: "监控 MINIMAX 股价",
            taskType: "workflow",
            status: "waiting_user",
            trigger: "poll",
            startedAt: nil,
            finishedAt: nil,
            outputPath: nil,
            outputName: nil,
            error: nil,
            warning: nil,
            outcomeStatus: nil,
            publishable: false,
            reportQualityScore: nil,
            reportQualityBand: nil,
            createdAt: nil,
            pending: AutomationRunPending(question: "是否调整阈值？", choices: ["调整", "保持"], allowsCustomAnswer: true)
        )

        let accepted = await model.confirm(run: run, answer: "调整", rerun: true, apiClient: client, preview: true)
        XCTAssertTrue(accepted)
        XCTAssertTrue(model.confirmationResolved)
        XCTAssertTrue(model.confirmationMessage?.contains("重新执行") == true)
    }

    @MainActor
    func testPreviewAutomationRunProposalFlow() async throws {
        let data = Data(#"{"runs":[{"id":1043,"task_id":4,"task_name":"趋势跟踪","task_type":"workflow","status":"waiting_proposal","trigger":"manual","proposal":{"name":"盯住 AAPL 发布会","task_type":"W1_WATCH_TIME","schedule_type":"daily","schedule_value":"04:30","description":"跟踪 Apple 事件","symbols":["AAPL"],"timezone":"Asia/Shanghai"},"proposal_status":null}],"total":1}"#.utf8)
        let response = try JSONDecoder().decode(AutomationRunsResponse.self, from: data)
        let run = try XCTUnwrap(response.runs.first)
        XCTAssertEqual(run.proposal?.symbols, ["AAPL"])
        XCTAssertEqual(run.proposal?.scheduleValue, "04:30")
        XCTAssertNil(run.proposalStatus)

        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationRunDetailViewModel()
        let applied = await model.resolveProposal(run: run, action: "apply", apiClient: client, preview: true)
        XCTAssertTrue(applied)
        XCTAssertTrue(model.proposalResolved)
        XCTAssertEqual(model.proposalMessage, "已采纳，任务已按提案更新")
    }

    @MainActor
    func testPreviewAutomationRecoveryActions() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationRunDetailViewModel()
        let run = AutomationRun(
            id: 1044,
            taskID: 8,
            taskName: "趋势扫描",
            taskType: "workflow",
            status: "waiting_user",
            trigger: "manual",
            startedAt: nil,
            finishedAt: nil,
            outputPath: nil,
            outputName: nil,
            error: nil,
            warning: "脚本参数与当前接口不匹配",
            outcomeStatus: nil,
            publishable: false,
            reportQualityScore: nil,
            reportQualityBand: nil,
            createdAt: nil,
            pending: AutomationRunPending(question: "请补充范围", choices: [], allowsCustomAnswer: true)
        )

        let supplemented = await model.supplement(run: run, content: "仅扫描我的自选股", rerun: true, apiClient: client, preview: true)
        XCTAssertTrue(supplemented)
        XCTAssertEqual(model.recoveryMessage, "已补充，任务重新运行中")
        let fixed = await model.fixScript(run: run, apiClient: client, preview: true)
        XCTAssertTrue(fixed)
        XCTAssertTrue(model.recoveryMessage?.contains("已修复") == true)

        let fixPayload = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(AutomationFixScriptRequest(runID: 1044))) as? [String: Int]
        )
        XCTAssertEqual(fixPayload["run_id"], 1044)
    }

    @MainActor
    func testPreviewAutomationRunDeletionFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationsViewModel()
        await model.load(apiClient: client, preview: true)
        let run = try XCTUnwrap(model.runs.first)
        let previousTotal = model.totalRuns
        XCTAssertFalse(model.canLoadMoreRuns)

        let deleted = await model.deleteRun(run, apiClient: client, preview: true)

        XCTAssertTrue(deleted)
        XCTAssertFalse(model.runs.contains(where: { $0.id == run.id }))
        XCTAssertEqual(model.totalRuns, previousTotal - 1)
        XCTAssertTrue(model.statusMessage?.contains("#\(run.id)") == true)
    }

    @MainActor
    func testAutomationFeedbackContractsAndPreviewSubmission() async throws {
        let data = Data(#"{"task_id":8,"recent":[{"id":3,"task_id":8,"run_id":1042,"helpful":true,"comment":"以后重点关注现金流","preferences":["以后重点关注现金流"],"created_at":"2026-10-01 21:00:00"}],"aggregate":{"total":1,"helpful_count":1,"unhelpful_count":0,"unrated_count":0,"helpful_rate":1.0},"feedback_preferences":["以后重点关注现金流"]}"#.utf8)
        let envelope = try JSONDecoder().decode(AutomationFeedbackEnvelope.self, from: data)
        XCTAssertEqual(envelope.recent.first?.runID, 1042)
        XCTAssertEqual(envelope.aggregate.helpfulRate, 1.0)

        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationRunDetailViewModel()
        let run = AutomationRun(
            id: 1042, taskID: 8, taskName: "现金流报告", taskType: "workflow", status: "success",
            trigger: "manual", startedAt: nil, finishedAt: nil, outputPath: nil, outputName: nil,
            error: nil, warning: nil, outcomeStatus: "success", publishable: true,
            reportQualityScore: 0.9, reportQualityBand: "A", createdAt: nil, pending: nil
        )
        let saved = await model.submitFeedback(
            run: run,
            helpful: true,
            comment: "以后重点关注现金流",
            apiClient: client,
            preview: true
        )
        XCTAssertTrue(saved)
        XCTAssertEqual(model.feedback?.helpful, true)
        XCTAssertEqual(model.feedback?.preferences, ["以后重点关注现金流"])
    }

    func testChatJobStatusDecodesAutomationProposalReference() throws {
        let data = Data(#"{"job_id":"job-1","session_id":"session-1","status":"done","events":[],"proposal_id":42,"proposal_status":"pending_approval"}"#.utf8)
        let status = try JSONDecoder().decode(ChatJobStatus.self, from: data)
        XCTAssertEqual(status.proposalID, 42)
        XCTAssertEqual(status.proposalStatus, "pending_approval")
    }

    func testWorkflowGraphAndCatalogDecode() throws {
        let taskData = Data(#"{"id":8,"name":"工作流","description":"","task_type":"workflow","schedule_type":"none","schedule_value":"","enabled":true,"status":"active","timezone":"Asia/Shanghai","executing":false,"notify_channel":"dingtalk","created_at":"2026-10-01","params":{"workflow":{"version":1,"graph_schema_version":2,"mode":"workflow","inputs":{},"nodes":[{"id":"product-1","type":"product","position":{"x":40,"y":50},"data":{"symbol":"03330.HK"}},{"id":"prompt-1","type":"prompt","position":{"x":260,"y":80},"data":{"text":"输出结论"}}],"edges":[{"id":"edge-1","source":"product-1","target":"prompt-1","sourceHandle":"dataset","targetHandle":"dataset"}]}}}"#.utf8)
        let catalogData = Data(#"{"schema_version":1,"graph":{"version":1,"mode":"workflow"},"node_types":{"product":{"label":"产品","labelEn":"Product","category":"material","singleton":false,"palette":true,"ports":{"inputs":[],"outputs":["dataset"]},"accepts_from":[]}}}"#.utf8)

        let task = try JSONDecoder().decode(AutomationTask.self, from: taskData)
        let graph = WorkflowGraph.decode(from: task.params?["workflow"])
        let catalog = try JSONDecoder().decode(WorkflowNodeCatalogResponse.self, from: catalogData)

        XCTAssertEqual(graph?.graphSchemaVersion, 2)
        XCTAssertEqual(graph?.nodes.first?.data["symbol"]?.stringValue, "03330.HK")
        XCTAssertEqual(graph?.edges.first?.sourceHandle, "dataset")
        XCTAssertEqual(catalog.nodeTypes["product"]?.label, "产品")
        XCTAssertEqual(catalog.nodeTypes["product"]?.ports.outputs, ["dataset"])
    }

    func testWorkflowScriptLibraryDecodesSchemasAndOutputs() throws {
        let data = Data(#"{"scripts":[{"scriptKey":"tech_snapshot","title":"技术指标快照","titleEn":"Technical snapshot","description":"覆盖技术指标","descriptionEn":"Technical indicators","paramsSchema":{"type":"object","required":["symbol"],"properties":{"symbol":{"type":"string","title":"证券代码","format":"security"},"days":{"type":"integer","title":"交易日数","default":120},"market":{"type":"string","title":"市场","enum":["A","HK"],"enumNames":["A股","港股"]}}},"source":"template","internal":false,"watchVisible":true,"outputs":[{"path":"last","type":"number","label":"最新价","labelEn":"Last price","unit":"元","example":12.46,"role":"threshold"}],"metadataMissing":false}]}"#.utf8)
        let response = try JSONDecoder().decode(WorkflowScriptLibraryResponse.self, from: data)
        let script = try XCTUnwrap(response.scripts.first)

        XCTAssertEqual(script.displayTitle, "技术指标快照")
        XCTAssertTrue(script.watchVisible)
        XCTAssertEqual(script.outputs.first?.example?.numberValue, 12.46)
        XCTAssertEqual(script.parameters.first(where: { $0.key == "symbol" })?.format, "security")
        XCTAssertTrue(script.parameters.first(where: { $0.key == "symbol" })?.required == true)
        XCTAssertEqual(script.parameters.first(where: { $0.key == "days" })?.defaultValue?.numberValue, 120)
        XCTAssertEqual(script.parameters.first(where: { $0.key == "market" })?.options.map(\.label), ["A股", "港股"])
        XCTAssertEqual(APIEndpoint.workflowScriptLibrary, "automations/script-library")
    }

    func testWorkflowCapabilityCatalogDecodesAPIAndFactorMetadata() throws {
        let data = Data(#"{"kind":"all","items":[{"key":"data_api:GET:/api/v1/realtime/quotes","kind":"data_api","version":"1.0.0","content_hash":"sha256:abc","title":{"zh":"实时行情"},"input_schema":{"type":"object"},"output_schema":{"fields":[]},"side_effect":"read","permission":"market:read","freshness":"T+0","source":"fin-data","status":"active","exposure":{"canvas":true},"stamp":"data_api:GET:/api/v1/realtime/quotes@1.0.0#sha256:abc","path":"/api/v1/realtime/quotes","method":"GET","allowlisted":true,"tags":["quote"]},{"key":"factor:volume_ratio","kind":"factor","version":"1.0.0","content_hash":"sha256:def","title":{"zh":"量比"},"input_schema":{"type":"object"},"output_schema":{"fields":[{"path":"volume_ratio","type":"number"}]},"side_effect":"read","permission":"market:read","freshness":"T+0","source":"screen_spec","status":"active","exposure":{"canvas":true},"stamp":"factor:volume_ratio@1.0.0#sha256:def","factorKey":"volume_ratio","screenable":true,"category":"market","coverage":"CN","ops":["gte","lte"],"windows":["1d"],"units":["倍"],"valueType":"number","unit_label":"倍"}]}"#.utf8)
        let response = try JSONDecoder().decode(WorkflowCapabilityCatalogResponse.self, from: data)

        XCTAssertEqual(response.items.count, 2)
        XCTAssertEqual(response.items[0].displayTitle, "实时行情")
        XCTAssertEqual(response.items[0].path, "/api/v1/realtime/quotes")
        XCTAssertTrue(response.items[0].isCanvasVisible)
        XCTAssertEqual(response.items[1].resolvedFactorKey, "volume_ratio")
        XCTAssertTrue(response.items[1].screenable)
        XCTAssertEqual(response.items[1].outputFields.first?.path, "volume_ratio")
        XCTAssertEqual(response.items[1].unitLabel, "倍")
        XCTAssertEqual(APIEndpoint.workflowCapabilityCatalog(kind: "factor"), "automations/workflow/capability-catalog?kind=factor")
    }

    func testAutomationPromptDraftRequestUsesPublishedContextShape() throws {
        let request = AutomationPromptDraftRequest(
            taskID: 42,
            nodeID: "wf-prompt",
            context: AutomationPromptDraftContext(upstream: [
                ["type": .string("product"), "symbol": .string("600519.SH")],
                ["type": .string("indicator"), "field": .string("last"), "op": .string("gte"), "value": .number(1_400)],
            ]),
            locale: "zh"
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        let context = try XCTUnwrap(object["context"] as? [String: Any])
        let upstream = try XCTUnwrap(context["upstream"] as? [[String: Any]])

        XCTAssertEqual(object["task_id"] as? Int, 42)
        XCTAssertEqual(object["node_id"] as? String, "wf-prompt")
        XCTAssertEqual(object["locale"] as? String, "zh")
        XCTAssertEqual(upstream.first?["symbol"] as? String, "600519.SH")
        XCTAssertEqual(APIEndpoint.automationPromptDraft, "automations/prompt-draft")
        XCTAssertEqual(try JSONDecoder().decode(AutomationPromptDraftResponse.self, from: Data(#"{"draft":"监控并汇报"}"#.utf8)).draft, "监控并汇报")
    }

    @MainActor
    func testPreviewHarnessPromptDraftUsesConnectedUpstreamAndSupportsUndo() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.load(apiClient: client, preview: true)
        let prompt = try XCTUnwrap(model.graph.nodes.first(where: { $0.type == "prompt" }))
        XCTAssertTrue(model.canDraftPrompt(for: prompt))

        await model.draftPrompt(nodeID: prompt.id, apiClient: client, preview: true)
        let drafted = try XCTUnwrap(model.graph.nodes.first(where: { $0.id == prompt.id }))
        XCTAssertTrue(model.stringData(drafted, key: "text").contains("03330.HK"))
        XCTAssertTrue(model.stringData(drafted, key: "text").contains("未核实"))
        XCTAssertEqual(model.statusMessage, "已根据上游节点生成 Harness 指令，可继续编辑")
        model.undoGraphChange()
        let restored = try XCTUnwrap(model.graph.nodes.first(where: { $0.id == prompt.id }))
        XCTAssertEqual(model.stringData(restored, key: "text"), model.stringData(prompt, key: "text"))
    }

    @MainActor
    func testPreviewWorkflowCapabilitySelectionHydratesRunnableNodeData() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.load(apiClient: client, preview: true)

        model.addNode("data_api")
        let apiID = try XCTUnwrap(model.selectedNodeID)
        model.chooseCapability(nodeID: apiID, capabilityKey: "data_api:GET:/api/v1/realtime/quotes")
        let apiNode = try XCTUnwrap(model.selectedNode)
        XCTAssertEqual(model.stringData(apiNode, key: "endpoint"), "/api/v1/realtime/quotes")
        XCTAssertEqual(model.stringData(apiNode, key: "method"), "GET")
        XCTAssertEqual(model.stringData(apiNode, key: "apiLabel"), "实时行情批量查询")

        model.addNode("data_factor")
        let factorID = try XCTUnwrap(model.selectedNodeID)
        model.chooseCapability(nodeID: factorID, capabilityKey: "factor:volume_ratio")
        let factorNode = try XCTUnwrap(model.selectedNode)
        XCTAssertEqual(model.stringData(factorNode, key: "factorKey"), "volume_ratio")
        XCTAssertEqual(model.stringData(factorNode, key: "symbol"), "03330.HK")
        XCTAssertEqual(model.stringData(factorNode, key: "window"), "1d")
        model.setFactorScreeningEnabled(nodeID: factorID, enabled: true)
        model.setFactorConditionValue(nodeID: factorID, key: "value", value: "1.5")
        XCTAssertEqual(model.factorConditionValue(try XCTUnwrap(model.selectedNode), key: "op"), "gte")
        XCTAssertEqual(model.factorConditionValue(try XCTUnwrap(model.selectedNode), key: "value"), "1.5")
    }

    @MainActor
    func testPreviewWorkflowScriptSelectionHydratesParamsAndCondition() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.load(apiClient: client, preview: true)

        model.addNode("watch")
        let nodeID = try XCTUnwrap(model.selectedNodeID)
        model.chooseScript(nodeID: nodeID, scriptKey: "tech_snapshot")
        let watch = try XCTUnwrap(model.selectedNode)

        XCTAssertEqual(model.script(for: watch)?.displayTitle, "技术指标快照")
        XCTAssertEqual(model.parameterValue(node: watch, key: "symbol")?.stringValue, "03330.HK")
        XCTAssertEqual(model.parameterValue(node: watch, key: "days")?.numberValue, 120)
        XCTAssertEqual(model.stringData(watch, key: "field"), "last")
        XCTAssertEqual(model.stringData(watch, key: "op"), "lte")
        XCTAssertEqual(model.conditionFields(for: watch).map(\.path), ["last", "ma20", "boll_pos"])

        model.selectConditionField(nodeID: nodeID, path: "boll_pos")
        XCTAssertEqual(model.selectedNode.map { model.stringData($0, key: "op") }, "eq")
        XCTAssertEqual(model.selectedNode.map { model.stringData($0, key: "value") }, "lower")
    }

    func testWorkflowPatchEncodesGraphInsideParams() throws {
        let graph = WorkflowGraph(
            version: 1,
            mode: "workflow",
            graphSchemaVersion: 2,
            inputs: [:],
            nodes: [WorkflowNode(id: "prompt-1", type: "prompt", position: WorkflowPoint(x: 20, y: 30), data: ["text": .string("监控结论")])],
            edges: []
        )
        let request = AutomationWorkflowPatchRequest(
            name: "监控任务",
            description: "",
            taskType: "workflow",
            scheduleType: "none",
            scheduleValue: "",
            planType: "manual",
            symbols: [],
            enabled: true,
            timezone: "Asia/Shanghai",
            prompt: "监控结论",
            notifyChannel: nil,
            params: ["workflow": graph.jsonValue]
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        let params = try XCTUnwrap(object["params"] as? [String: Any])
        let encodedGraph = try XCTUnwrap(params["workflow"] as? [String: Any])

        XCTAssertEqual(object["task_type"] as? String, "workflow")
        XCTAssertEqual(object["plan_type"] as? String, "manual")
        XCTAssertEqual(encodedGraph["graph_schema_version"] as? Int, 2)
        XCTAssertEqual((encodedGraph["nodes"] as? [[String: Any]])?.first?["type"] as? String, "prompt")
    }

    func testPromptPatchPreservesLegacyTaskTypeAndClearsChannel() throws {
        let request = AutomationPromptPatchRequest(
            name: "红K短波",
            description: "扫描自选池",
            taskType: "screen",
            scheduleType: "cron",
            scheduleValue: "30 10 * * 3",
            planType: "repeat",
            symbols: ["00700.HK"],
            enabled: true,
            timezone: "Asia/Shanghai",
            prompt: "只输出可核验的候选清单",
            notifyChannel: .null,
            params: ["lookback": .number(20)]
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        let params = try XCTUnwrap(object["params"] as? [String: Any])

        XCTAssertEqual(object["task_type"] as? String, "screen")
        XCTAssertEqual(object["schedule_type"] as? String, "cron")
        XCTAssertTrue(object["notify_channel"] is NSNull)
        XCTAssertEqual(params["lookback"] as? Double, 20)
        XCTAssertNil(params["workflow"])
    }

    @MainActor
    func testPreviewWorkflowEditorLoadsAndSavesDraft() async {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        await model.load(apiClient: client, preview: true)
        XCTAssertEqual(model.graph.nodes.count, 6)
        XCTAssertNil(model.validationMessage)

        model.addNode("data_api")
        XCTAssertEqual(model.graph.nodes.count, 7)
        let saved = await model.save(apiClient: client, preview: true)
        XCTAssertTrue(saved)
        XCTAssertEqual(model.statusMessage, "预览草稿已保存")
    }

    @MainActor
    func testWorkflowGraphUndoRedoCoversStructureAndMovement() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.load(apiClient: client, preview: true)
        let originalCount = model.graph.nodes.count

        model.addNode("data_api")
        XCTAssertEqual(model.graph.nodes.count, originalCount + 1)
        let added = try XCTUnwrap(model.graph.nodes.last)
        let addedRect = CGRect(x: added.position.x, y: added.position.y, width: 184, height: 86)
        for existing in model.graph.nodes.dropLast() {
            let occupied = CGRect(x: existing.position.x, y: existing.position.y, width: 184, height: 86)
                .insetBy(dx: -14, dy: -14)
            XCTAssertFalse(occupied.intersects(addedRect), "新增节点不应覆盖现有节点")
        }
        XCTAssertTrue(model.canUndo)
        model.undoGraphChange()
        XCTAssertEqual(model.graph.nodes.count, originalCount)
        XCTAssertTrue(model.canRedo)
        model.redoGraphChange()
        XCTAssertEqual(model.graph.nodes.count, originalCount + 1)

        let moved = try XCTUnwrap(model.graph.nodes.last)
        let originalPosition = moved.position
        model.beginNodeMove()
        model.moveNode(moved.id, to: WorkflowPoint(x: 612, y: 418))
        XCTAssertEqual(model.graph.nodes.last?.position, WorkflowPoint(x: 612, y: 418))
        model.undoGraphChange()
        XCTAssertEqual(model.graph.nodes.last?.position, originalPosition)
    }

    @MainActor
    func testWorkflowNodesCanMoveAcrossOriginAndEdgesCanReconnectOrDelete() async throws {
        let model = WorkflowEditorViewModel(task: nil)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.load(apiClient: client, preview: true)

        model.beginNodeMove()
        model.moveNode("wf-product", to: WorkflowPoint(x: -420, y: -260))
        XCTAssertEqual(
            model.graph.nodes.first(where: { $0.id == "wf-product" })?.position,
            WorkflowPoint(x: -420, y: -260),
            "无限画布应保留负坐标，不应把节点强制夹回左上象限"
        )

        model.addNode("trigger")
        let replacement = try XCTUnwrap(model.graph.nodes.last(where: { $0.type == "trigger" && $0.id != "wf-trigger" }))
        model.reconnectEdge("edge-indicator-trigger", to: replacement.id)
        XCTAssertEqual(
            model.graph.edges.first(where: { $0.id == "edge-indicator-trigger" })?.target,
            replacement.id
        )

        model.undoGraphChange()
        XCTAssertEqual(
            model.graph.edges.first(where: { $0.id == "edge-indicator-trigger" })?.target,
            "wf-trigger"
        )

        model.removeEdge("edge-indicator-trigger")
        XCTAssertFalse(model.graph.edges.contains(where: { $0.id == "edge-indicator-trigger" }))
        model.undoGraphChange()
        XCTAssertTrue(model.graph.edges.contains(where: { $0.id == "edge-indicator-trigger" }))
    }

    @MainActor
    func testPromptEditorHydratesLegacyTaskWithoutConvertingIt() async {
        let task = AutomationTask(
            id: 3,
            name: "红K短波·周三选股扫描",
            description: "输出候选清单",
            taskType: "screen",
            scheduleType: "cron",
            scheduleValue: "30 10 * * 3",
            planType: "repeat",
            enabled: true,
            status: "active",
            timezone: "Asia/Shanghai",
            executing: false,
            notifyChannel: "dingtalk",
            createdAt: nil,
            symbols: ["00700.HK"],
            prompt: "扫描自选池并输出前 8 只候选",
            params: ["lookback": .number(20)]
        )
        let model = WorkflowEditorViewModel(task: task)
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        XCTAssertEqual(model.editorMode, .prompt)
        XCTAssertEqual(model.promptTaskType, "screen")
        XCTAssertEqual(model.promptText, "扫描自选池并输出前 8 只候选")
        XCTAssertEqual(model.scheduleSummary, "cron 30 10 * * 3 · Asia/Shanghai")
        XCTAssertNil(model.validationMessage)

        await model.load(apiClient: client, preview: true)
        let saved = await model.save(apiClient: client, preview: true)
        XCTAssertTrue(saved)
        XCTAssertEqual(model.editorMode, .prompt)
        XCTAssertEqual(model.promptTaskType, "screen")
    }

    @MainActor
    func testPreviewAutomationRunAndDetailFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let automations = AutomationsViewModel()
        await automations.load(apiClient: client, preview: true)
        let task = try XCTUnwrap(automations.tasks.first)
        let previousCount = automations.runs.count

        let started = await automations.run(task, apiClient: client, preview: true)
        XCTAssertTrue(started)
        XCTAssertEqual(automations.runs.count, previousCount + 1)
        XCTAssertEqual(automations.runs.first?.status, "running")
        XCTAssertTrue(automations.tasks.first(where: { $0.id == task.id })?.isExecuting == true)
        XCTAssertTrue(automations.statusMessage?.contains(task.name) == true)

        let detailModel = AutomationRunDetailViewModel()
        let finishedRun = try XCTUnwrap(automations.runs.dropFirst().first)
        await detailModel.load(run: finishedRun, apiClient: client, preview: true)
        XCTAssertNotNil(detailModel.detail)
        XCTAssertFalse(detailModel.detail?.orchestrator.input.taskPrompt.isEmpty ?? true)
        if let path = detailModel.detail?.report.path, !path.isEmpty {
            await detailModel.preview(path: path, run: finishedRun, apiClient: client, preview: true)
            XCTAssertEqual(detailModel.previewFile?.path, path)
            XCTAssertFalse(detailModel.previewFile?.content.isEmpty ?? true)
        }
    }

    func testAutomationEnabledPatchContract() throws {
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(AutomationEnabledPatchRequest(enabled: false))) as? [String: Bool]
        )
        XCTAssertEqual(object["enabled"], false)
    }

    @MainActor
    func testPreviewAutomationToggleAndDeleteFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationsViewModel()
        await model.load(apiClient: client, preview: true)
        let initialCount = model.tasks.count
        let task = try XCTUnwrap(model.tasks.first)

        await model.toggleEnabled(task, apiClient: client, preview: true)
        let paused = try XCTUnwrap(model.tasks.first(where: { $0.id == task.id }))
        XCTAssertTrue(paused.isPaused)
        XCTAssertTrue(model.statusMessage?.contains("暂停") == true)

        let deleted = await model.delete(paused, apiClient: client, preview: true)
        XCTAssertTrue(deleted)
        XCTAssertEqual(model.tasks.count, initialCount - 1)
        XCTAssertFalse(model.tasks.contains(where: { $0.id == task.id }))
    }

    @MainActor
    func testPreviewAutomationCancellationFlow() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = AutomationsViewModel()
        await model.load(apiClient: client, preview: true)
        let executing = try XCTUnwrap(model.tasks.first(where: \.isExecuting))

        let cancelled = await model.cancel(executing, apiClient: client, preview: true)

        XCTAssertTrue(cancelled)
        XCTAssertFalse(try XCTUnwrap(model.tasks.first(where: { $0.id == executing.id })).isExecuting)
        XCTAssertEqual(model.statusMessage, "已请求停止“\(executing.name)”")
    }

    @MainActor
    func testEditorModeSwitchSeedsPromptAndScheduleDefaults() {
        let model = WorkflowEditorViewModel(task: nil)
        model.selectMode(.prompt)
        XCTAssertEqual(model.editorMode, .prompt)
        XCTAssertEqual(model.validationMessage, "请填写自动化名称")

        model.name = "提示词任务"
        model.applyTemplate(WorkflowEditorViewModel.promptTemplates[0])
        XCTAssertFalse(model.promptText.isEmpty)
        XCTAssertNil(model.validationMessage)

        model.updatePlanType("repeat")
        XCTAssertEqual(model.scheduleType, "daily")
        XCTAssertEqual(model.scheduleValue, "18:00")
        model.updateScheduleType("cron")
        XCTAssertEqual(model.scheduleValue, "0 8 * * *")
    }

    func testArtifactTreeAndDocumentDecode() throws {
        let treeData = Data(#"{"root":"/artifacts","children":[{"name":"报告.md","path":"automation/报告.md","type":"file","ext":"md","kind":"automation","size":120,"mtime":1759252580,"children":null}]}"#.utf8)
        let documentData = Data(##"{"name":"报告.md","ext":"md","size":120,"content":"# 标题","is_binary":false}"##.utf8)
        let tree = try JSONDecoder().decode(ArtifactTreeResponse.self, from: treeData)
        let document = try JSONDecoder().decode(ArtifactDocument.self, from: documentData)

        XCTAssertEqual(tree.children.first?.path, "automation/报告.md")
        XCTAssertFalse(try XCTUnwrap(tree.children.first).isDirectory)
        XCTAssertEqual(document.content, "# 标题")
        XCTAssertFalse(document.isBinary)

        let flexible = try JSONDecoder().decode(
            ArtifactDocument.self,
            from: Data(##"{"path":"automation/兼容报告.md","size":"18","content":"# 兼容内容"}"##.utf8)
        )
        XCTAssertEqual(flexible.name, "兼容报告.md")
        XCTAssertEqual(flexible.ext, "md")
        XCTAssertEqual(flexible.size, 18)
        XCTAssertFalse(flexible.isBinary)

        let wrapped = try JSONDecoder().decode(
            ArtifactDocument.self,
            from: Data(#"{"document":{"filename":"图表.png","extension":"png","size":24,"isBinary":true}}"#.utf8)
        )
        XCTAssertEqual(wrapped.name, "图表.png")
        XCTAssertTrue(wrapped.isBinary)
    }

    func testArtifactDownloadAndKnowledgeGraphContracts() throws {
        let graphData = Data(#"{"nodes":[{"id":1,"entity_type":"hk","name":"腾讯控股","code":"00700","watchlisted":true,"doc_count":12,"mention_total":36,"size":46},{"id":2,"entity_type":"industry","name":"互联网平台","code":null,"watchlisted":false,"doc_count":10,"mention_total":24,"size":40}],"links":[{"source_id":1,"target_id":2,"rel_type":"co_occur","weight":9}]}"#.utf8)
        let statsData = Data(#"{"doc_count":36,"entity_count":18,"edge_count":42,"last_extracted_at":"2026-10-01 15:45","documents_by_status":{"done":36}}"#.utf8)
        let graph = try JSONDecoder().decode(KnowledgeGraphResponse.self, from: graphData)
        let stats = try JSONDecoder().decode(KnowledgeStats.self, from: statsData)

        XCTAssertEqual(graph.nodes.first?.entityType, "hk")
        XCTAssertTrue(graph.nodes.first?.watchlisted == true)
        XCTAssertEqual(graph.links.first?.weight, 9)
        XCTAssertEqual(stats.documentsByStatus["done"], 36)
        XCTAssertEqual(APIEndpoint.artifactFile("自动化/报告 1.md"), "artifacts/file?path=%E8%87%AA%E5%8A%A8%E5%8C%96/%E6%8A%A5%E5%91%8A%201.md")
        XCTAssertEqual(APIEndpoint.knowledgeGraph(limit: 80, watchlisted: true), "knowledge/graph?limit=80&watchlisted=1")
    }

    func testKnowledgeEntityDetailAndFilterContracts() throws {
        let data = Data(#"{"id":1,"entity_type":"hk","name":"腾讯控股","code":"00700","watchlisted":true,"doc_count":12,"mention_total":36,"documents":[{"id":31,"title":"腾讯控股投资分析","rel_path":"15/artifacts/analysis/tencent.md","read_path":"analysis/tencent.md","doc_date":"2026-10-01","status":"done","updated_at":"2026-10-01 15:45"}],"related_entities":[{"id":2,"entity_type":"industry","name":"互联网平台","code":null,"watchlisted":false,"doc_count":10,"mention_total":24,"weight":9,"relation_note":"共同出现","relation_type":"co_occurrence"}]}"#.utf8)
        let detail = try JSONDecoder().decode(KnowledgeEntityDetail.self, from: data)
        XCTAssertEqual(detail.documents.first?.readPath, "analysis/tencent.md")
        XCTAssertEqual(detail.relatedEntities.first?.weight, 9)
        XCTAssertEqual(APIEndpoint.knowledgeEntity(7), "knowledge/entities/7")
        XCTAssertEqual(APIEndpoint.knowledgeReindex, "knowledge/reindex")
        XCTAssertEqual(
            APIEndpoint.knowledgeGraph(limit: 300, entityType: "industry", watchlisted: true, includeDocuments: true),
            "knowledge/graph?limit=300&entity_type=industry&watchlisted=1&include_docs=1"
        )
    }

    func testHTMLArtifactPreviewInjectsNativeSandboxPolicy() {
        let source = "<html><head><title>Report</title></head><body><script>alert(1)</script></body></html>"
        let secured = HTMLPreviewSandbox.document(for: source)
        XCTAssertTrue(secured.contains("Content-Security-Policy"))
        XCTAssertTrue(secured.contains("script-src 'none'"))
        XCTAssertTrue(secured.contains("connect-src 'none'"))
        XCTAssertTrue(secured.contains("<title>Report</title>"))
        XCTAssertLessThan(
            try! XCTUnwrap(secured.range(of: "Content-Security-Policy")?.lowerBound),
            try! XCTUnwrap(secured.range(of: "<title>")?.lowerBound)
        )
    }

    @MainActor
    func testPreviewKnowledgeAndArtifactExportData() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let knowledge = KnowledgeGraphViewModel()
        await knowledge.load(apiClient: client, preview: true)
        XCTAssertFalse(knowledge.graph.nodes.isEmpty)
        XCTAssertEqual(knowledge.stats?.documentCount, 36)

        knowledge.watchlistedOnly = true
        await knowledge.load(apiClient: client, preview: true)
        XCTAssertTrue(knowledge.graph.nodes.allSatisfy(\.watchlisted))

        knowledge.watchlistedOnly = false
        knowledge.entityType = "hk"
        await knowledge.load(apiClient: client, preview: true)
        XCTAssertTrue(knowledge.graph.nodes.allSatisfy { $0.entityType == "hk" })
        let node = try XCTUnwrap(knowledge.graph.nodes.first)
        await knowledge.loadDetail(node, apiClient: client, preview: true)
        XCTAssertEqual(knowledge.selectedDetail?.id, node.id)
        XCTAssertFalse(knowledge.selectedDetail?.documents.isEmpty ?? true)
        await knowledge.reindex(apiClient: client, preview: true)
        XCTAssertEqual(knowledge.statusMessage, "知识图谱重建任务已启动")

        let artifacts = ArtifactsViewModel()
        await artifacts.load(apiClient: client, preview: true, selecting: "analysis/preview.md")
        XCTAssertEqual(artifacts.selection?.path, "analysis/preview.md")
        XCTAssertEqual(artifacts.document?.name, "专属投资分析报告.md")
        XCTAssertEqual(artifacts.filteredFiles(kind: "analysis").count, 1)
        XCTAssertEqual(artifacts.filteredFiles(kind: "automation").count, 4)
        let data = await artifacts.exportData(apiClient: client, preview: true)
        let text = try XCTUnwrap(String(data: try XCTUnwrap(data), encoding: .utf8))
        XCTAssertTrue(text.contains("伦敦金监控命中报告"))
    }

    @MainActor
    func testPreviewInlineChatArtifactLoadsAndExports() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = ChatArtifactPreviewViewModel()

        await model.load(path: "analysis/preview.md", apiClient: client, preview: true)
        let document = try XCTUnwrap(model.document)
        XCTAssertEqual(document.ext, "md")
        XCTAssertTrue(document.content?.contains("专属投资分析报告") == true)

        let exported = await model.export(path: "analysis/preview.md", apiClient: client, preview: true)
        let data = try XCTUnwrap(exported)
        XCTAssertFalse(data.isEmpty)
    }

    func testChatSubmitRequestUsesPublishedContract() throws {
        let attachment = ChatAttachment(
            id: "1234567890abcdef1234567890abcdef",
            kind: "image",
            name: "chart.png"
        )
        let request = ChatSubmitRequest(
            message: "分析 600519",
            model: "auto",
            sessionID: "f9d54c2a-7745-4fe1-9ed9-3d97ed71e672",
            symbols: ["sh600519"],
            attachments: [attachment]
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )

        XCTAssertEqual(object["message"] as? String, "分析 600519")
        XCTAssertEqual(object["model"] as? String, "auto")
        XCTAssertEqual(object["session_id"] as? String, "f9d54c2a-7745-4fe1-9ed9-3d97ed71e672")
        XCTAssertEqual(object["symbols"] as? [String], ["sh600519"])
        let encodedAttachments = try XCTUnwrap(object["attachments"] as? [[String: Any]])
        XCTAssertEqual(encodedAttachments.first?["id"] as? String, attachment.id)
        XCTAssertEqual(encodedAttachments.first?["kind"] as? String, "image")
        XCTAssertEqual(APIEndpoint.chatUpload, "chat/upload")

        let uploadData = Data(#"{"ok":true,"id":"1234567890abcdef1234567890abcdef","filename":"chart.png","ext":"png","size":2048,"path":"15/file.png","kind":"image"}"#.utf8)
        let upload = try JSONDecoder().decode(ChatUploadResponse.self, from: uploadData)
        XCTAssertEqual(upload.filename, "chart.png")
        XCTAssertEqual(upload.kind, "image")
    }

    func testChatClarificationReplyUsesHarnessContract() throws {
        let request = ChatSubmitRequest(
            message: "下一次财报",
            sessionID: "session-ask-1",
            askUserAnswer: "下一次财报"
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )

        XCTAssertEqual(object["session_id"] as? String, "session-ask-1")
        XCTAssertEqual(object["ask_user_answer"] as? String, "下一次财报")
    }

    func testChatSubmitRequestEncodesConfirmedAutoMetadata() throws {
        let request = ChatSubmitRequest(
            message: "@auto 盯住 600519",
            autoMeta: [
                "task_type": .string("W3_CONDITION"),
                "schedule_type": .string("interval"),
                "schedule_value": .string("30m"),
                "timezone": .string("Asia/Shanghai"),
                "params": .object(["标的": .string("600519")]),
            ]
        )
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )
        let meta = try XCTUnwrap(object["auto_meta"] as? [String: Any])

        XCTAssertEqual(meta["task_type"] as? String, "W3_CONDITION")
        XCTAssertEqual(meta["schedule_type"] as? String, "interval")
        XCTAssertEqual(meta["schedule_value"] as? String, "30m")
        XCTAssertEqual((meta["params"] as? [String: String])?["标的"], "600519")
    }

    func testComposerCatalogContractsDecodePublishedPayloads() throws {
        let modelData = Data(#"{"items":[{"id":1,"key":"flash","name":"myfund flash","enabled":true,"sort_order":10,"is_default":false},{"id":2,"key":"auto","name":"智能选择","enabled":true,"sort_order":20,"is_default":true}]}"#.utf8)
        let templateData = Data(#"{"items":[{"id":7,"key":"TECH_TREND","task_type":"TECH","category":"tech","title":"趋势扫描","desc":"识别趋势和关键位置","prompt":"分析我的自选股趋势","enabled":true,"sort_order":30,"schedule":{"planType":"repeat","freq":"weekly","time":"10:30","weekday":"3"},"var_defaults":{"标的":"600519"},"card_config":{"plugin":"market"}}]}"#.utf8)

        let models = try JSONDecoder().decode(ChatModelCatalogResponse.self, from: modelData)
        let templates = try JSONDecoder().decode(ChatTemplateCatalogResponse.self, from: templateData)

        XCTAssertEqual(APIEndpoint.models, "models")
        XCTAssertEqual(APIEndpoint.templates, "templates")
        XCTAssertEqual(models.items.map(\.key), ["flash", "auto"])
        XCTAssertEqual(models.items.last?.displayName, "自动")
        XCTAssertTrue(models.items.last?.isDefault == true)
        XCTAssertEqual(templates.items.first?.taskType, "TECH")
        XCTAssertEqual(templates.items.first?.description, "识别趋势和关键位置")
        XCTAssertEqual(templates.items.first?.sortOrder, 30)
        XCTAssertEqual(templates.items.first?.schedule["freq"]?.stringValue, "weekly")
        XCTAssertEqual(templates.items.first?.variableDefaults["标的"]?.stringValue, "600519")
        XCTAssertEqual(templates.items.first?.cardConfig["plugin"]?.stringValue, "market")
    }

    func testAutoScheduleDraftBuildsWebCompatibleMetadata() throws {
        let template = ChatTemplateItem(
            id: 7,
            key: "TECH_TREND",
            taskType: "TECH",
            category: "tech",
            title: "趋势扫描",
            description: "识别趋势",
            prompt: "扫描趋势",
            variableDefaults: ["标的": .string("600519")],
            schedule: [
                "planType": .string("repeat"),
                "freq": .string("weekly"),
                "time": .string("10:30"),
                "weekday": .string("3"),
            ],
            cardConfig: [
                "plugin": .string("market"),
                "required_dimensions": .array([.string("price")]),
            ],
            enabled: true,
            sortOrder: 1
        )
        let draft = try XCTUnwrap(ChatAutoScheduleDraft(template: template))
        let meta = draft.autoMeta(for: template)

        XCTAssertEqual(draft.frequency, "weekly")
        XCTAssertEqual(draft.summary, "每周三 10:30")
        XCTAssertEqual(meta["schedule_type"]?.stringValue, "cron")
        XCTAssertEqual(meta["schedule_value"]?.stringValue, "30 10 * * 3")
        XCTAssertEqual(meta["template_id"]?.stringValue, "TECH_TREND")
        XCTAssertEqual(meta["plugin"]?.stringValue, "market")
        XCTAssertEqual(meta["params"]?.objectValue?["标的"]?.stringValue, "600519")
        XCTAssertTrue(draft.isValid)
        XCTAssertTrue(ChatAutoScheduleDraft.isAutoCommand("  @auto 扫描趋势"))
    }

    func testManualTemplateDoesNotCreateAutoScheduleDraft() {
        let template = ChatTemplateItem(
            id: 8,
            key: "ONCE",
            taskType: "REPORT",
            category: "overview",
            title: "单次报告",
            description: "",
            prompt: "生成报告",
            schedule: ["planType": .string("manual"), "freq": .string("manual")],
            enabled: true,
            sortOrder: 1
        )
        XCTAssertNil(ChatAutoScheduleDraft(template: template))
    }

    func testComposerMentionAndFactorCatalogContracts() throws {
        let subagentData = Data(#"{"items":[{"name":"data_fetcher","display_name":"数据检索","description":"获取行情与财务数据"}]}"#.utf8)
        let factorData = Data(#"{"count":1,"items":[{"factor_key":"earnings_to_price","display_name":"EP因子","display_name_en":"Earnings Yield","description":"盈利收益率","description_en":"Earnings yield","aliases":["EP"],"aliases_en":["E/P"],"enabled":true}],"fingerprints":{}}"#.utf8)

        let subagents = try JSONDecoder().decode(ChatSubagentCatalogResponse.self, from: subagentData)
        let factors = try JSONDecoder().decode(ChatFactorCatalogResponse.self, from: factorData)

        XCTAssertEqual(APIEndpoint.chatSubagents, "chat/subagents")
        XCTAssertEqual(APIEndpoint.factorCatalog, "admin/factors")
        XCTAssertEqual(subagents.items.first?.displayName, "数据检索")
        XCTAssertEqual(factors.items.first?.resolvedDisplayName, "#EP因子")
        XCTAssertEqual(factors.items.first?.aliasesEnglish, ["E/P"])
    }

    func testComposerSuggestionEngineFindsAndReplacesTrailingTriggers() throws {
        let mention = try XCTUnwrap(ComposerSuggestionEngine.trigger(in: "分析一下 @da"))
        XCTAssertEqual(mention.kind, .subagent)
        XCTAssertEqual(mention.fragment, "da")
        XCTAssertEqual(
            ComposerSuggestionEngine.replacingTrigger(in: "分析一下 @da", with: "@data_fetcher"),
            "分析一下 @data_fetcher "
        )

        let factor = try XCTUnwrap(ComposerSuggestionEngine.trigger(in: "比较 #波动"))
        XCTAssertEqual(factor.kind, .factor)
        XCTAssertEqual(factor.fragment, "波动")
        XCTAssertEqual(
            ComposerSuggestionEngine.replacingTrigger(in: "比较 #波动", with: "#波动率"),
            "比较 #波动率 "
        )
        XCTAssertNil(ComposerSuggestionEngine.trigger(in: "email@test"))
        XCTAssertNil(ComposerSuggestionEngine.trigger(in: "#RSI 后续文字"))
    }

    @MainActor
    func testPreviewComposerCatalogCoversEveryHomeCategory() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        await model.loadComposerCatalog(apiClient: client, preview: true)

        XCTAssertTrue(model.modelOptions.contains(where: \.isDefault))
        XCTAssertTrue(model.modelOptions.allSatisfy(\.enabled))
        XCTAssertFalse(model.subagents.isEmpty)
        XCTAssertGreaterThanOrEqual(model.factors.count, 10)
        XCTAssertEqual(
            Set(model.templates.map(\.category)),
            Set(["watch", "overview", "fundamental", "tech", "discover", "market"])
        )
        XCTAssertTrue(model.templates.allSatisfy { !$0.prompt.isEmpty })
    }

    func testChatJobStatusDecodesLivePlanAndAnswer() throws {
        let data = Data(#"{"job_id":"chat-12345678","session_id":"session-1234","status":"running","answer":null,"answer_so_far":"正在汇总","events":[{"seq":1,"kind":"todo","items":["获取数据","生成报告"]},{"seq":2,"kind":"todo_step","index":1,"status":"done","text":"获取数据完成"}],"artifact":{"title":"分析报告","md_rel":"analysis/report.md","html_rel":"analysis/report.html"}}"#.utf8)
        let status = try JSONDecoder().decode(ChatJobStatus.self, from: data)

        XCTAssertEqual(status.jobID, "chat-12345678")
        XCTAssertEqual(status.answerSoFar, "正在汇总")
        XCTAssertEqual(status.events.first?.items, ["获取数据", "生成报告"])
        XCTAssertEqual(status.events.last?.index, 1)
        XCTAssertEqual(status.artifact?.markdownPath, "analysis/report.md")
    }

    func testChatJobStatusAcceptsAskUserAliasAndEventFallbackFields() throws {
        let data = Data(#"{"job_id":"chat-ask","session_id":"session-ask","status":"done","events":[{"seq":7,"kind":"ask_user","question":"目标事件是什么？","choices":["下一次财报"],"allow_custom":false,"answered":false},{"seq":8,"kind":"artifact","title":"研究报告","md_rel":"analysis/live.md","html_rel":"analysis/live.html"}],"ask_user":{"question":"目标事件是什么？","choices":["下一次财报"],"allow_custom":false,"answered":false}}"#.utf8)
        let status = try JSONDecoder().decode(ChatJobStatus.self, from: data)

        XCTAssertEqual(status.clarification?.question, "目标事件是什么？")
        XCTAssertEqual(status.clarification?.choices, ["下一次财报"])
        XCTAssertFalse(status.clarification?.allowsCustomAnswer ?? true)
        XCTAssertEqual(ChatEventStream.latestArtifact(in: status.events)?.markdownPath, "analysis/live.md")
    }

    func testChatJobStatusDecodesHarnessRunMetadata() throws {
        let data = Data(#"{"job_id":"chat-meta","session_id":"session-meta","status":"done","events":[],"partial":true,"finish_reason":"timeout","model":"pro","tool_calls":[{"name":"quote"},{"name":"kline"}],"usage":{"input_tokens":1200,"output_tokens":340,"total_tokens":1540},"agent_run":{"trace_id":"trace-live-123","run_id":"run-1","research_depth":"focused"},"orchestration":{"effective_mode":"orchestrated"},"research_shadow":{"effective_mode":"orchestrated","depth":"focused","score":7},"research_decision":{"effective_mode":"orchestrated","depth":"focused"},"specialist_dispatch":{"requested":2,"completed":2}}"#.utf8)
        let status = try JSONDecoder().decode(ChatJobStatus.self, from: data)

        XCTAssertTrue(status.partial)
        XCTAssertEqual(status.finishReason, "timeout")
        XCTAssertEqual(status.model, "pro")
        XCTAssertEqual(status.toolCalls.count, 2)
        XCTAssertEqual(status.usage?["total_tokens"]?.numberValue, 1_540)
        XCTAssertEqual(status.runTraceID, "trace-live-123")
        XCTAssertEqual(status.researchShadow?["score"]?.numberValue, 7)
        XCTAssertEqual(status.researchDecision?["depth"]?.stringValue, "focused")
        XCTAssertEqual(status.specialistDispatch?["completed"]?.numberValue, 2)
    }

    func testChatPollRetryPolicyOnlyRetriesTransientFailures() {
        XCTAssertNotNil(ChatPollRetryPolicy.delayNanoseconds(after: 1, error: APIError.timedOut))
        XCTAssertNotNil(ChatPollRetryPolicy.delayNanoseconds(after: 2, error: APIError.server(status: 503, message: "busy")))
        XCTAssertNil(ChatPollRetryPolicy.delayNanoseconds(after: 1, error: APIError.server(status: 422, message: "invalid")))
        XCTAssertNotNil(ChatPollRetryPolicy.delayNanoseconds(after: 20, error: APIError.transport("offline")))
        XCTAssertNil(ChatPollRetryPolicy.delayNanoseconds(after: 5, error: APIError.server(status: 503, message: "busy")))
    }

    @MainActor
    func testChatViewModelRunsRealSubmitAndStatusContractEndToEnd() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let session = URLSession(configuration: configuration)
        let client = APIClient(baseURL: URL(string: "https://mock.myfund.test/api/")!, session: session)
        var submittedBody: [String: Any] = [:]

        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            if path == "/api/chat", request.httpMethod == "POST" {
                submittedBody = try XCTUnwrap(
                    JSONSerialization.jsonObject(with: try capturedRequestBody(request)) as? [String: Any]
                )
                return (202, Data(#"{"job_id":"chat-live-12345678","session_id":"session-live-1","model":"pro","trace_id":"trace-live-1"}"#.utf8))
            }
            if path == "/api/chat/jobs/chat-live-12345678" {
                return (200, Data(##"{"job_id":"chat-live-12345678","session_id":"session-live-1","status":"done","answer":"# 真实结论\n\nHarness 已完成。","model":"pro","tool_calls":[{"name":"quote"}],"usage":{"input_tokens":800,"output_tokens":220},"agent_run":{"trace_id":"trace-live-1"},"orchestration":{"effective_mode":"orchestrated"},"events":[{"seq":1,"kind":"todo","items":["读取行情","形成结论"]},{"seq":2,"kind":"todo_step","index":1,"status":"done"},{"seq":3,"kind":"subagent_terminal","dispatch_id":"specialist-1","display_name":"数据研究","status":"success","summary":"行情已核验","durationMs":840,"tool_calls":["quote"]},{"seq":4,"kind":"artifact","title":"真实报告","md_rel":"analysis/live.md"}],"artifact":{"title":"真实报告","md_rel":"analysis/live.md","html_rel":null}}"##.utf8))
            }
            XCTFail("Unexpected request: \(request.httpMethod ?? "") \(path)")
            return (404, Data(#"{"detail":"not found"}"#.utf8))
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.send("分析 600519", model: "pro", apiClient: client, preview: false)

        XCTAssertEqual(submittedBody["message"] as? String, "分析 600519")
        XCTAssertEqual(submittedBody["model"] as? String, "pro")
        XCTAssertEqual(model.sessionID, "session-live-1")
        XCTAssertEqual(model.traceID, "trace-live-1")
        XCTAssertEqual(model.activeModel, "pro")
        XCTAssertEqual(model.executionMode, "orchestrated")
        XCTAssertEqual(model.messages.last?.content, "# 真实结论\n\nHarness 已完成。")
        XCTAssertEqual(model.messages.last?.execution?.planItems, ["读取行情", "形成结论"])
        XCTAssertEqual(model.messages.last?.execution?.planStates, ["done", "done"])
        XCTAssertGreaterThanOrEqual(model.messages.last?.execution?.snapshot.toolInvocationCount ?? 0, 1)
        XCTAssertEqual(model.planStates, ["done", "done"])
        XCTAssertEqual(model.artifact?.markdownPath, "analysis/live.md")
        XCTAssertEqual(model.researchProgress.first?.summary, "行情已核验")
        XCTAssertEqual(model.researchProgress.first?.durationMilliseconds, 840)
        XCTAssertGreaterThanOrEqual(model.harnessSnapshot.toolInvocationCount, 1)
        XCTAssertEqual(model.harnessSnapshot.tokenCount, 1_020)
        XCTAssertFalse(model.isRunning)
        XCTAssertNil(model.errorMessage)
    }

    @MainActor
    func testGreetingIsSubmittedToLiveHarnessInsteadOfAnsweredLocally() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )
        var submittedMessages: [String] = []
        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            switch (request.httpMethod, path) {
            case ("POST", "/api/chat"):
                let body = try XCTUnwrap(
                    JSONSerialization.jsonObject(with: try capturedRequestBody(request)) as? [String: Any]
                )
                submittedMessages.append(try XCTUnwrap(body["message"] as? String))
                return (202, Data(#"{"job_id":"chat-greeting-12345678","session_id":"session-greeting-1","model":"auto","trace_id":"trace-greeting-1"}"#.utf8))
            case ("GET", "/api/chat/jobs/chat-greeting-12345678"):
                return (200, Data(#"{"job_id":"chat-greeting-12345678","session_id":"session-greeting-1","status":"done","answer":"你好，我是线上 Harness 返回的助手回复。","model":"auto","events":[]}"#.utf8))
            default:
                XCTFail("Unexpected request: \(request.httpMethod ?? "") \(path)")
                return (404, Data(#"{"detail":"not found"}"#.utf8))
            }
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.send("你好", model: "auto", apiClient: client, preview: false)

        XCTAssertEqual(submittedMessages, ["你好"])
        XCTAssertEqual(model.jobID, "chat-greeting-12345678")
        XCTAssertEqual(model.traceID, "trace-greeting-1")
        XCTAssertEqual(model.harnessSnapshot.stage, "已完成")
        XCTAssertEqual(model.harnessSnapshot.model, "auto")
        XCTAssertEqual(model.messages.map(\.content), ["你好", "你好，我是线上 Harness 返回的助手回复。"])
        XCTAssertNil(model.errorMessage)
    }

    @MainActor
    func testChatViewModelForwardsConfirmedAutoMetadataEndToEnd() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )
        var submittedBody: [String: Any] = [:]
        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            if path == "/api/chat" {
                submittedBody = try XCTUnwrap(
                    JSONSerialization.jsonObject(with: try capturedRequestBody(request)) as? [String: Any]
                )
                return (202, Data(#"{"job_id":"chat-auto-12345678","session_id":"session-auto-1","model":"auto","trace_id":"trace-auto-1"}"#.utf8))
            }
            if path == "/api/chat/jobs/chat-auto-12345678" {
                return (200, Data(#"{"job_id":"chat-auto-12345678","session_id":"session-auto-1","status":"done","answer":"自动化提案已生成","events":[]}"#.utf8))
            }
            return (404, Data(#"{"detail":"not found"}"#.utf8))
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.send(
            "@auto 盯住 600519",
            autoMeta: [
                "task_type": .string("W3_CONDITION"),
                "schedule_type": .string("interval"),
                "schedule_value": .string("30m"),
                "timezone": .string("Asia/Shanghai"),
            ],
            model: "auto",
            apiClient: client,
            preview: false
        )

        let autoMeta = try XCTUnwrap(submittedBody["auto_meta"] as? [String: Any])
        XCTAssertEqual(submittedBody["message"] as? String, "@auto 盯住 600519")
        XCTAssertEqual(autoMeta["task_type"] as? String, "W3_CONDITION")
        XCTAssertEqual(autoMeta["schedule_value"] as? String, "30m")
        XCTAssertEqual(model.messages.last?.content, "自动化提案已生成")
        XCTAssertNil(model.errorMessage)
    }

    func testChatEventStreamReconstructsAnswerAndHonorsReset() throws {
        let data = Data(#"[{"seq":1,"kind":"answer_delta","stream_id":"main","generation":1,"text":"旧回答"},{"seq":2,"kind":"answer_reset","stream_id":"main","generation":2},{"seq":3,"kind":"answer_delta","stream_id":"main","generation":2,"text":"新"},{"seq":4,"kind":"answer_delta","stream_id":"main","generation":2,"text":"回答"}]"#.utf8)
        let events = try JSONDecoder().decode([ChatEvent].self, from: data)

        XCTAssertEqual(ChatEventStream.answer(from: events, fallback: "快照"), "新回答")
        XCTAssertEqual(ChatHarnessSnapshot.build(events: events, isRunning: true, hasAnswer: true).answerGeneration, 2)
    }

    func testChatEventStreamClearsPlanAndCompactsLifecycleSlots() throws {
        let first = try JSONDecoder().decode([ChatEvent].self, from: Data(#"[{"seq":1,"kind":"todo","items":["取数","成稿"]},{"seq":2,"kind":"todo_step","index":1,"status":"done"},{"seq":3,"kind":"subagent_started","dispatch_id":"specialist-1","display_name":"技术分析","description":"检查趋势与量价"}]"#.utf8))
        let second = try JSONDecoder().decode([ChatEvent].self, from: Data(#"[{"seq":4,"kind":"todo_clear"},{"seq":5,"kind":"subagent_terminal","dispatch_id":"specialist-1","status":"success","summary":"趋势已核验","tool_calls":["quote","kline"]}]"#.utf8))
        let merged = ChatEventStream.merge(previous: first, incoming: second)

        XCTAssertNil(merged.first(where: { $0.kind == "todo" }))
        XCTAssertNil(merged.first(where: { $0.kind == "todo_step" }))
        XCTAssertEqual(merged.filter { ($0.kind ?? "").hasPrefix("subagent_") }.count, 1)
        XCTAssertEqual(merged.first(where: { $0.kind == "subagent_terminal" })?.toolCalls, ["quote", "kline"])
        XCTAssertEqual(merged.first(where: { $0.kind == "subagent_terminal" })?.displayName, "技术分析")
        XCTAssertEqual(merged.first(where: { $0.kind == "subagent_terminal" })?.description, "检查趋势与量价")
        let rows = ChatHarnessEventRow.rows(from: merged)
        XCTAssertTrue(rows.contains(where: { $0.title.contains("技术分析") && $0.status == "success" }))
        XCTAssertFalse(rows.contains(where: { $0.title == "执行计划已建立" }))
    }

    func testChatResearchEventsDecodePublishedMetadata() throws {
        let data = Data(#"{"seq":4,"kind":"subagent_terminal","dispatch_id":"dispatch-1","trace_id":"trace-1","run_id":"run-1","subagent":"technical","display_name":"技术分析","description":"检查趋势与量价","summary":"趋势保持中性偏强","status":"success","duration_ms":2450,"tool_calls":["quote","kline"],"token_usage":{"input_tokens":120,"output_tokens":30,"cached_input_tokens":10},"data_status":{"state":"available","message":"已取得可核验数据"},"evidence_note":"行情与财报双源"}"#.utf8)
        let event = try JSONDecoder().decode(ChatEvent.self, from: data)

        XCTAssertEqual(event.dispatchID, "dispatch-1")
        XCTAssertEqual(event.displayName, "技术分析")
        XCTAssertEqual(event.durationMilliseconds, 2450)
        XCTAssertEqual(event.toolCalls, ["quote", "kline"])
        XCTAssertEqual(event.tokenUsage?["input_tokens"]?.numberValue, 120)
        XCTAssertEqual(event.dataStatus?["state"]?.stringValue, "available")
        XCTAssertEqual(event.evidenceNote, "行情与财报双源")
    }

    func testChatEventDecodingFlattensMetadataAndEmbeddedJSON() throws {
        let metadataData = Data(#"{"kind":"subagent_terminal","text":"完成","metadata":{"dispatch_id":42,"trace_id":"trace-meta","display_name":"数据研究","durationMs":"1250","tool_calls":["quote"]},"status":"success"}"#.utf8)
        let metadataEvent = try JSONDecoder().decode(ChatEvent.self, from: metadataData)

        XCTAssertEqual(metadataEvent.dispatchID, "42")
        XCTAssertEqual(metadataEvent.traceID, "trace-meta")
        XCTAssertEqual(metadataEvent.displayName, "数据研究")
        XCTAssertEqual(metadataEvent.durationMilliseconds, 1_250)
        XCTAssertEqual(metadataEvent.toolCalls, ["quote"])

        let embeddedData = Data(#"{"seq":8,"text":"{\"kind\":\"child_complete\",\"card_key\":\"child-live\",\"child_label\":\"估值复核\",\"status\":\"success\"}"}"#.utf8)
        let embeddedEvent = try JSONDecoder().decode(ChatEvent.self, from: embeddedData)
        XCTAssertEqual(embeddedEvent.sequence, 8)
        XCTAssertEqual(embeddedEvent.kind, "child_complete")
        XCTAssertEqual(embeddedEvent.cardKey, "child-live")
        XCTAssertEqual(embeddedEvent.childLabel, "估值复核")
    }

    func testChatJobStatusToleratesLegacyStringEventsAndLogTail() throws {
        let data = Data(#"{"job_id":"legacy-job","session_id":"legacy-session","status":"running","answer_generation":"3","answer_streaming":true,"events":["{\"seq\":1,\"kind\":\"todo\",\"items\":[\"取数\"]}","旧版纯文本进度"]}"#.utf8)
        let status = try JSONDecoder().decode(ChatJobStatus.self, from: data)

        XCTAssertEqual(status.answerGeneration, 3)
        XCTAssertTrue(status.answerStreaming)
        XCTAssertEqual(status.events.count, 2)
        XCTAssertEqual(status.events.first?.kind, "todo")
        XCTAssertEqual(status.events.last?.text, "旧版纯文本进度")

        let logTail = """
        [agim_ask] event {"seq":7,"kind":"todo_step","index":1,"status":"done","text":"取数完成"}
        [event] {"seq":8,"kind":"status","text":"正在生成报告"}
        {"ok":true,"answer":"旧版最终回答"}
        """
        XCTAssertEqual(ChatEventStream.legacyEvents(from: logTail).first?.sequence, 7)
        XCTAssertEqual(ChatEventStream.legacyEvents(from: logTail).last?.sequence, 8)
        XCTAssertEqual(ChatEventStream.legacyAnswer(from: logTail), "旧版最终回答")
    }

    func testChatLifecycleMergeDoesNotRegressTerminalChildToRunning() throws {
        let completed = try JSONDecoder().decode(ChatEvent.self, from: Data(#"{"seq":8,"kind":"child_complete","card_type":"research_child_result","card_key":"research-child-1234567890abcdef","child_label":"估值研究","status":"success","key_findings":["已核验"]}"#.utf8))
        let staleRunning = try JSONDecoder().decode(ChatEvent.self, from: Data(#"{"seq":4,"kind":"child_started","card_type":"research_child_result","card_key":"research-child-1234567890abcdef","child_label":"估值研究","objective_summary":"检查估值","status":"running"}"#.utf8))

        let merged = ChatEventStream.merge(previous: [completed], incoming: [staleRunning])

        XCTAssertEqual(merged.count, 1)
        XCTAssertEqual(merged.first?.kind, "child_complete")
        XCTAssertEqual(merged.first?.status, "success")
        XCTAssertEqual(merged.first?.objectiveSummary, "检查估值")
    }

    func testChatTracePresentationHidesPlaceholdersAndInternalPaths() throws {
        let events = try JSONDecoder().decode([ChatEvent].self, from: Data(#"[{"seq":1,"kind":"reason","text":"思考"},{"seq":2,"kind":"child_complete","card_type":"research_child_result","card_key":"research-child-1234567890abcdef","child_label":"child_01","objective_summary":"核验 workspace/evidence/raw.json 中的数据","status":"success","key_findings":["证据已核验"]}]"#.utf8))

        let rows = ChatHarnessEventRow.rows(from: events)
        let cards = ChatResearchProgress.merged(from: events)

        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows.first?.title, "分项研究完成")
        XCTAssertFalse(rows.first?.detail.contains("workspace") ?? true)
        XCTAssertEqual(cards.first?.title, "分项研究")
        XCTAssertFalse(cards.first?.objective.contains("workspace") ?? true)
        XCTAssertEqual(ChatTracePresentation.sanitize("查看 /tmp/workspace/evidence/raw.json 的结果"), "查看 的结果")
    }

    func testChatPublicProgressHidesRawPayloadsAndImplementationNames() throws {
        let events = try JSONDecoder().decode([ChatEvent].self, from: Data(#"""
        [
          {"seq":1,"kind":"tool","label":"corporate_events","detail":"{\"source\":\"/api/v1/findata/fina/share-float\",\"event\":\"share-float\",\"count\":8}"},
          {"seq":2,"kind":"tool","label":"kline_a_daily","detail":"{\"source\":\"local\",\"items_compact\":[\"600570.SH\"]}"},
          {"seq":3,"kind":"tool","label":"data_index_search","detail":"{\"ok\":true,\"query\":\"EPS forecast\",\"matched\":1}"},
          {"seq":4,"kind":"status","text":"{\"ok\":true,\"path\":\"/api/v1/aspd/eps-forecast\"}"},
          {"seq":5,"kind":"event","text":"## 结论\n这是一段不应重复出现在进度里的最终回答"},
          {"seq":6,"kind":"tool","label":"kline_a_daily","status":"success"},
          {"seq":7,"kind":"todo_step","text":"4/5"},
          {"seq":8,"kind":"status","text":"5/5 已完成"}
        ]
        """#.utf8))

        let rows = ChatHarnessEventRow.rows(from: events)
        let currentDetail = ChatHarnessEventRow.currentProgressDetail(from: events, status: "running")

        XCTAssertEqual(rows.map(\.title), ["核验公司动态", "读取市场行情", "检索可用数据"])
        XCTAssertTrue(rows.allSatisfy { $0.detail.isEmpty })
        XCTAssertEqual(currentDetail, "读取市场行情")
        XCTAssertFalse(currentDetail.contains("_"))
        XCTAssertFalse(currentDetail.contains("/api/"))
        XCTAssertNotEqual(currentDetail, "4/5")
        XCTAssertNotEqual(currentDetail, "5/5 已完成")
        XCTAssertEqual(ChatTracePresentation.sanitize(#"{"source":"local","event":"repurchase"}"#), "")
        XCTAssertEqual(ChatTracePresentation.publicLabel("corporate_events", fallback: "分析进度更新"), "分析进度更新")

        let repeatedLatest = events + [try JSONDecoder().decode(
            ChatEvent.self,
            from: Data(#"{"seq":9,"kind":"tool","label":"kline_a_daily","status":"running"}"#.utf8)
        )]
        XCTAssertEqual(
            ChatHarnessEventRow.currentProgressDetail(from: repeatedLatest, status: "running"),
            "读取市场行情"
        )

        let streamingAnswer = repeatedLatest + [try JSONDecoder().decode(
            ChatEvent.self,
            from: Data(#"{"seq":10,"kind":"answer_delta","text":"正在生成"}"#.utf8)
        )]
        XCTAssertEqual(
            ChatHarnessEventRow.currentProgressDetail(from: streamingAnswer, status: "running"),
            "正在生成分析结论…"
        )
    }

    func testChatPlanCountersUpdatePlanInsteadOfActivityText() throws {
        let items = ["确认标的", "获取行情", "分析基本面", "核对技术指标", "形成结论"]
        let partialEvents = try JSONDecoder().decode([ChatEvent].self, from: Data(#"""
        [
          {"seq":1,"kind":"todo","items":["确认标的","获取行情","分析基本面","核对技术指标","形成结论"]},
          {"seq":2,"kind":"status","text":"4/5"},
          {"seq":3,"kind":"tool","label":"kline_a_daily"}
        ]
        """#.utf8))

        XCTAssertEqual(
            ChatPlanProgress.states(for: items, events: partialEvents, terminalStatus: "running"),
            ["done", "done", "done", "done", "running"]
        )
        XCTAssertEqual(
            ChatHarnessEventRow.currentProgressDetail(from: partialEvents, status: "running"),
            "读取市场行情"
        )

        let completedCounter = try JSONDecoder().decode(
            ChatEvent.self,
            from: Data(#"{"seq":4,"kind":"status","text":"5/5 已完成"}"#.utf8)
        )
        let completedEvents = partialEvents + [completedCounter]
        XCTAssertEqual(
            ChatPlanProgress.states(for: items, events: completedEvents, terminalStatus: "running"),
            Array(repeating: "done", count: 5)
        )
        XCTAssertNotEqual(
            ChatHarnessEventRow.currentProgressDetail(from: completedEvents, status: "running"),
            "5/5 已完成"
        )
    }

    func testChatResearchProgressMergesLifecycleAndChildResults() throws {
        let data = Data(#"""
        [
          {"seq":1,"kind":"subagent_queued","dispatch_id":"dispatch-1","subagent":"data_fetcher","display_name":"数据检索","description":"获取双源行情"},
          {"seq":2,"kind":"subagent_started","dispatch_id":"dispatch-1","subagent":"data_fetcher","display_name":"数据检索"},
          {"seq":3,"kind":"subagent_terminal","dispatch_id":"dispatch-1","subagent":"data_fetcher","display_name":"数据检索","status":"success","summary":"双源数据已核验","duration_ms":1600,"tool_calls":["quote"]},
          {"seq":4,"kind":"child_started","card_key":"research-child-1234567890abcdef","child_label":"估值研究","objective_summary":"检查历史估值分位","status":"running"},
          {"seq":5,"kind":"child_complete","card_key":"research-child-1234567890abcdef","child_label":"估值研究","objective_summary":"检查历史估值分位","status":"partial","confidence":"medium","duration_ms":3200,"key_findings":["PE 位于 72% 分位","PB 位于 64% 分位"],"tool_calls":["valuation"],"token_usage":{"input_tokens":100,"output_tokens":25},"data_status":{"state":"partial","message":"历史估值样本不足"},"evidence_note":"近五年可用样本"}
        ]
        """#.utf8)
        let events = try JSONDecoder().decode([ChatEvent].self, from: data)
        let cards = ChatResearchProgress.merged(from: events)

        XCTAssertEqual(cards.count, 2)
        XCTAssertEqual(cards[0].state, .completed)
        XCTAssertEqual(cards[0].summary, "双源数据已核验")
        XCTAssertEqual(cards[1].state, .partial)
        XCTAssertTrue(cards[1].summary.contains("PE 位于 72% 分位"))
        XCTAssertEqual(cards[1].confidence, "medium")
        XCTAssertEqual(cards[1].tokenCount, 125)
        XCTAssertEqual(cards[1].dataStatus, "历史估值样本不足")
        XCTAssertEqual(cards[1].evidenceNote, "近五年可用样本")
    }

    func testChatEndpointPathsRemainRelativeAndEncoded() {
        XCTAssertEqual(APIEndpoint.chatStop("session one"), "chat/sessions/session%20one/stop")
        XCTAssertEqual(APIEndpoint.chatJob("job one"), "chat/jobs/job%20one")
        XCTAssertFalse(APIEndpoint.chatStop("session one").hasPrefix("/"))
    }

    func testChatSessionListAndHistoryDecode() throws {
        let listData = Data(#"[{"id":"session-1","name":null,"title":"黄金分析","updated_at":"2026-10-01 16:00:00","is_pinned":false,"is_archived":false,"last_message_preview":"结论摘要","is_automation":false,"status":"done"}]"#.utf8)
        let historyData = Data(##"{"session_id":"session-1","status":"done","job_id":"chat-12345678","messages":[{"id":1,"role":"user","content":"分析黄金","events":[],"artifact":null,"created_at":"2026-10-01 15:59:00"},{"id":"message-2","role":"assistant","content":"# 结论","events":[],"artifact":{"title":"报告","md_rel":"analysis/gold.md","html_rel":null},"created_at":"2026-10-01 16:00:00"}]}"##.utf8)
        let sessions = try JSONDecoder().decode([ChatSessionSummary].self, from: listData)
        let history = try JSONDecoder().decode(ChatSessionHistory.self, from: historyData)

        XCTAssertEqual(sessions.first?.title, "黄金分析")
        XCTAssertEqual(sessions.first?.status, "done")
        XCTAssertEqual(history.messages.count, 2)
        XCTAssertEqual(history.messages.map(\.messageID), ["1", "message-2"])
        XCTAssertEqual(history.messages.last?.artifact?.markdownPath, "analysis/gold.md")
    }

    @MainActor
    func testChatHistoryFailureCanRetryInPlace() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )
        var attempts = 0
        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            XCTAssertEqual(path, "/api/chat/sessions/session-retry")
            attempts += 1
            if attempts == 1 {
                return (503, Data(#"{"detail":"暂时不可用"}"#.utf8))
            }
            return (200, Data(#"{"session_id":"session-retry","status":"done","job_id":"job-retry","messages":[{"id":1,"role":"user","content":"分析黄金","events":[]},{"id":2,"role":"assistant","content":"恢复成功","events":[]}] }"#.utf8))
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.loadSession("session-retry", apiClient: client, preview: false)
        XCTAssertTrue(model.canRetryCurrentOperation)
        XCTAssertNotNil(model.errorMessage)

        await model.retryCurrentOperation(apiClient: client, preview: false)
        XCTAssertEqual(attempts, 2)
        XCTAssertEqual(model.messages.last?.content, "恢复成功")
        XCTAssertNil(model.errorMessage)
        XCTAssertFalse(model.canRetryCurrentOperation)
    }

    func testChatHistoryToleratesLegacyStringEvents() throws {
        let data = Data(#"{"session_id":"legacy-history","status":"done","job_id":"legacy-job","messages":[{"id":1,"role":"assistant","content":"结论","events":["{\"seq\":3,\"kind\":\"artifact\",\"title\":\"旧版报告\",\"md_rel\":\"analysis/legacy.md\"}"],"artifact":null}]}"#.utf8)
        let history = try JSONDecoder().decode(ChatSessionHistory.self, from: data)

        XCTAssertEqual(history.messages.first?.events.first?.sequence, 3)
        XCTAssertEqual(ChatEventStream.latestArtifact(in: history.messages.first?.events ?? [])?.markdownPath, "analysis/legacy.md")
    }

    @MainActor
    func testChatHistoryRetainsExecutionDetailsForEveryTurn() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )

        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            XCTAssertEqual(path, "/api/chat/sessions/history-turn-details")
            return (200, Data(#"{"session_id":"history-turn-details","status":"done","job_id":"history-turn-job","messages":[{"id":1,"role":"user","content":"第一轮问题","events":[]},{"id":2,"role":"assistant","content":"第一轮回答","events":[{"seq":1,"kind":"todo","items":["读取第一轮行情","形成第一轮结论"]},{"seq":2,"kind":"todo_step","index":1,"status":"done"},{"seq":3,"kind":"tool","label":"quote"}]},{"id":3,"role":"user","content":"第二轮问题","events":[{"seq":10,"kind":"todo","items":["核对第二轮风险"]}]},{"id":4,"role":"assistant","content":"第二轮回答","events":[{"seq":11,"kind":"todo_step","index":1,"status":"done"},{"seq":12,"kind":"tool","label":"news_search"}]}]}"#.utf8))
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.loadSession("history-turn-details", apiClient: client, preview: false)

        let assistantMessages = model.messages.filter { $0.role == .assistant }
        XCTAssertEqual(assistantMessages.count, 2)
        XCTAssertEqual(assistantMessages[0].execution?.planItems, ["读取第一轮行情", "形成第一轮结论"])
        XCTAssertEqual(assistantMessages[0].execution?.planStates, ["done", "done"])
        XCTAssertEqual(assistantMessages[0].execution?.snapshot.toolInvocationCount, 1)
        XCTAssertEqual(assistantMessages[1].execution?.planItems, ["核对第二轮风险"])
        XCTAssertEqual(assistantMessages[1].execution?.planStates, ["done"])
        XCTAssertEqual(assistantMessages[1].execution?.snapshot.toolInvocationCount, 1)
        XCTAssertTrue(assistantMessages.allSatisfy { $0.execution?.hasVisibleDetails == true })
    }

    @MainActor
    func testChatHistoryRecoversTerminalJobBeforeAssistantMessagePersists() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )

        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            switch path {
            case "/api/chat/sessions/recover-1":
                return (200, Data(#"{"session_id":"recover-1","status":"done","job_id":"recover-job","messages":[{"id":1,"role":"user","content":"恢复这次分析","events":[],"artifact":null}]}"#.utf8))
            case "/api/chat/jobs/recover-job":
                return (200, Data(#"{"job_id":"recover-job","session_id":"recover-1","status":"done","answer":"已从 Harness 恢复最终回答","events":[{"seq":1,"kind":"todo","items":["恢复上下文"]},{"seq":2,"kind":"todo_step","index":1,"status":"done"}]}"#.utf8))
            default:
                XCTFail("Unexpected request: \(path)")
                return (404, Data(#"{"detail":"not found"}"#.utf8))
            }
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.loadSession("recover-1", apiClient: client, preview: false)

        XCTAssertEqual(model.messages.count, 2)
        XCTAssertEqual(model.messages.last?.content, "已从 Harness 恢复最终回答")
        XCTAssertEqual(model.planStates, ["done"])
        XCTAssertFalse(model.harnessEvents.isEmpty)
        XCTAssertFalse(model.isRunning)
        XCTAssertNil(model.errorMessage)
    }

    @MainActor
    func testChatHistoryResumesLatestTurnEvenWhenOlderAssistantExists() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatMockURLProtocol.self]
        let client = APIClient(
            baseURL: URL(string: "https://mock.myfund.test/api/")!,
            session: URLSession(configuration: configuration)
        )

        ChatMockURLProtocol.handler = { request in
            let path = try XCTUnwrap(request.url?.path)
            switch path {
            case "/api/chat/sessions/recover-multi":
                return (200, Data(#"{"session_id":"recover-multi","status":"running","job_id":"recover-multi-job","messages":[{"id":1,"role":"user","content":"第一轮","events":[]},{"id":2,"role":"assistant","content":"第一轮回答","events":[]},{"id":3,"role":"user","content":"继续分析","events":[]}]}"#.utf8))
            case "/api/chat/jobs/recover-multi-job":
                return (200, Data(#"{"job_id":"recover-multi-job","session_id":"recover-multi","status":"done","answer":"第二轮 Harness 回答","events":[]}"#.utf8))
            default:
                XCTFail("Unexpected request: \(path)")
                return (404, Data(#"{"detail":"not found"}"#.utf8))
            }
        }
        defer { ChatMockURLProtocol.handler = nil }

        let model = ChatViewModel()
        await model.loadSession("recover-multi", apiClient: client, preview: false)

        XCTAssertEqual(model.messages.map(\.content), ["第一轮", "第一轮回答", "继续分析", "第二轮 Harness 回答"])
        XCTAssertFalse(model.isRunning)
        XCTAssertNil(model.errorMessage)
    }

    func testShareCreateContractAndTurnGrouping() throws {
        let request = ShareCreateRequest(sessionID: "session-1", messageIDs: ["1", "message-2"])
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )
        XCTAssertEqual(object["session_id"] as? String, "session-1")
        XCTAssertEqual(object["message_ids"] as? [String], ["1", "message-2"])

        let messages = [
            ChatDisplayMessage(serverID: "1", role: .user, content: "第一轮问题"),
            ChatDisplayMessage(serverID: "2", role: .assistant, content: "第一轮回答"),
            ChatDisplayMessage(serverID: "3", role: .user, content: "第二轮问题"),
            ChatDisplayMessage(serverID: "4", role: .assistant, content: "第二轮回答"),
        ]
        let turns = ChatShareLogic.turns(from: messages)
        XCTAssertEqual(turns.count, 2)
        XCTAssertEqual(turns.first?.summary, "第一轮问题")
        XCTAssertEqual(turns.last?.messages.map(\.serverID), ["3", "4"])
    }

    @MainActor
    func testPreviewChatShareCreatesPublicURL() async throws {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        await model.loadSession("preview-gold", apiClient: client, preview: true)

        let url = await model.createShare(turnIndexes: [1], apiClient: client, preview: true)

        XCTAssertEqual(url, "https://myfund.work/share/preview-preview-gold")
        XCTAssertNil(model.shareError)
    }

    func testChatSessionPatchContractUsesBackendFields() throws {
        let request = ChatSessionPatchRequest(name: "黄金复盘", isPinned: true, isArchived: nil)
        let object = try XCTUnwrap(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any]
        )
        XCTAssertEqual(object["name"] as? String, "黄金复盘")
        XCTAssertEqual(object["is_pinned"] as? Bool, true)
        XCTAssertNil(object["is_archived"])
    }

    @MainActor
    func testPreviewSidebarSessionLifecycle() async throws {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SidebarViewModel()
        await model.load(apiClient: client, preview: true)
        let initialCount = model.sessions.count
        let session = try XCTUnwrap(model.sessions.first)

        let renamedSuccessfully = await model.rename(session, name: "节日市场复盘", apiClient: client, preview: true)
        XCTAssertTrue(renamedSuccessfully)
        let renamed = try XCTUnwrap(model.sessions.first(where: { $0.id == session.id }))
        XCTAssertEqual(renamed.name, "节日市场复盘")

        await model.togglePin(renamed, apiClient: client, preview: true)
        let pinned = try XCTUnwrap(model.sessions.first(where: { $0.id == session.id }))
        XCTAssertTrue(pinned.isPinned)

        await model.archive(pinned, apiClient: client, preview: true)
        XCTAssertEqual(model.sessions.count, initialCount - 1)

        let another = try XCTUnwrap(model.sessions.first)
        let deletedSuccessfully = await model.delete(another, apiClient: client, preview: true)
        XCTAssertTrue(deletedSuccessfully)
        XCTAssertEqual(model.sessions.count, initialCount - 2)
    }

    @MainActor
    func testGlobalSearchMatchesSessionTitleNameAndPreview() async {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let model = SidebarViewModel()
        await model.load(apiClient: client, preview: true)

        XCTAssertEqual(model.matchingSessions(query: "黄金").map(\.id), ["preview-gold"])
        XCTAssertEqual(model.matchingSessions(query: "综合分析").map(\.id), ["preview-watchlist"])
        XCTAssertEqual(model.matchingSessions(query: "  ").count, model.sessions.count)
        XCTAssertTrue(model.matchingSessions(query: "不存在的关键词").isEmpty)
    }

    @MainActor
    func testPreviewChatRefusesToForgeHarnessAnswer() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        await model.send("分析样例标的", model: "auto", apiClient: client, preview: true)

        XCTAssertFalse(model.isRunning)
        XCTAssertTrue(model.messages.isEmpty)
        XCTAssertTrue(model.planItems.isEmpty)
        XCTAssertNil(model.artifact)
        XCTAssertNil(model.traceID)
        XCTAssertTrue(model.harnessEvents.isEmpty)
        XCTAssertTrue(model.errorMessage?.contains("拒绝生成本地假回复") == true)
        XCTAssertFalse(model.canRetryCurrentOperation)
    }

    @MainActor
    func testRepeatedPreviewSubmissionsCannotCreateMessagesOrHarnessEvents() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        await model.send("第一项分析", model: "auto", apiClient: client, preview: true)
        await model.send("第二项分析", model: "auto", apiClient: client, preview: true)

        XCTAssertFalse(model.isRunning)
        XCTAssertTrue(model.messages.isEmpty)
        XCTAssertTrue(model.harnessEvents.isEmpty)
        XCTAssertTrue(model.researchProgress.isEmpty)
        XCTAssertTrue(model.errorMessage?.contains("未连接在线分析服务") == true)
    }

    @MainActor
    func testPreviewChatWithAttachmentStillCannotForgeAnswer() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
        let attachment = ChatAttachment(
            id: "abcdefabcdefabcdefabcdefabcdefab",
            kind: "file",
            name: "report.pdf"
        )

        await model.send("", attachments: [attachment], model: "auto", apiClient: client, preview: true)

        XCTAssertFalse(model.isRunning)
        XCTAssertTrue(model.messages.isEmpty)
        XCTAssertNil(model.artifact)
        XCTAssertTrue(model.errorMessage?.contains("本地假回复") == true)
    }

    @MainActor
    func testPreviewSessionLoadsHistory() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        await model.loadSession("preview-gold", apiClient: client, preview: true)

        XCTAssertEqual(model.sessionID, "preview-gold")
        XCTAssertEqual(model.messages.count, 2)
        XCTAssertTrue(model.planStates.allSatisfy { $0 == "done" })
        XCTAssertNotNil(model.artifact)
        XCTAssertFalse(model.harnessEvents.isEmpty)
        XCTAssertEqual(model.harnessSnapshot.executionMode, "orchestrated")
    }

    @MainActor
    func testChatNavigationTitleTracksConversationState() async {
        let model = ChatViewModel()
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)

        XCTAssertEqual(model.conversationTitle, "新任务")
        await model.loadSession("preview-session", apiClient: client, preview: true)
        XCTAssertEqual(model.conversationTitle, "分析这项任务，并给出可核验的投资结论。")

        model.reset()
        XCTAssertEqual(model.conversationTitle, "新任务")
    }

    func testMarkdownChartSpecMatchesWebProtocol() throws {
        let line = try XCTUnwrap(MarkdownChartSpec.parse("""
        {
          "type": "line",
          "title": "收盘价",
          "unit": "元",
          "categories": ["2026-08-20", "2026-08-21", "2026-08-22"],
          "series": [{"name": "收盘价", "data": [1275.16, "1,285.13", "￥1290.02"]}],
          "source": "材料出处",
          "note": "仅供参考"
        }
        """))
        XCTAssertEqual(line.type, .line)
        XCTAssertEqual(line.series.first?.values, [1275.16, 1285.13, 1290.02])
        XCTAssertEqual(line.source, "材料出处")

        let candle = try XCTUnwrap(MarkdownChartSpec.parse("""
        {"type":"candlestick","categories":["A","B"],"series":[{"name":"K","data":[[10,12,9,13],[12,11,10,13]]}]}
        """))
        XCTAssertEqual(candle.series.first?.candles.first, [10, 12, 9, 13])

        XCTAssertNil(MarkdownChartSpec.parse("{not json"))
        XCTAssertNil(MarkdownChartSpec.parse("""
        {"type":"bar","categories":["A","B"],"series":[{"name":"值","data":[1]}]}
        """))
    }

    func testMarkdownTableChartInferenceMatchesWebHeuristics() throws {
        let trend = try XCTUnwrap(MarkdownChartSpec.infer(from: [
            ["日期", "收盘价", "成交额"],
            ["2026-08-20", "1275.16", "1.2"],
            ["2026-08-21", "1285.13", "1.4"],
            ["2026-08-22", "1290.02", "1.1"],
        ]))
        XCTAssertEqual(trend.type, .line)
        XCTAssertEqual(trend.series.count, 2)

        let candle = try XCTUnwrap(MarkdownChartSpec.infer(from: [
            ["日期", "开", "高", "低", "收"],
            ["2026-08-20", "10", "13", "9", "12"],
            ["2026-08-21", "12", "13", "10", "11"],
            ["2026-08-22", "11", "14", "10.5", "13"],
        ]))
        XCTAssertEqual(candle.type, .candlestick)
        XCTAssertEqual(candle.series.first?.candles.first, [10, 12, 9, 13])

        XCTAssertNil(MarkdownChartSpec.infer(from: [
            ["品种", "说明"],
            ["黄金", "避险"], ["白银", "工业"], ["原油", "能源"],
        ]))
    }

    func testMarkdownTableDropsEntirelyBlankBodyRows() {
        XCTAssertEqual(MarkdownTableRows.normalized([
            ["项目", "数值", "同比"],
            ["营业收入", "79.88 亿元", "+2.5%"],
            ["", "  ", "\n"],
            ["归母净利润", "9.72 亿元", "+46.5%"],
        ]), [
            ["项目", "数值", "同比"],
            ["营业收入", "79.88 亿元", "+2.5%"],
            ["归母净利润", "9.72 亿元", "+46.5%"],
        ])
    }

    func testMarkdownBareURLsBecomeCompactLinksWithoutChangingNamedLinks() throws {
        let transformed = MarkdownInlineRenderer.compactingBareURLs(
            in: "公告：https://example.com/report?id=8。另见[研报](https://research.example.com/a)。"
        )
        XCTAssertEqual(
            transformed,
            "公告：[↗︎](<https://example.com/report?id=8>)。另见[研报](https://research.example.com/a)。"
        )

        let attributed = MarkdownInlineRenderer.attributedString(from: "来源：https://example.com/report")
        XCTAssertEqual(String(attributed.characters), "来源：↗︎")
        XCTAssertEqual(attributed.runs.compactMap(\.link).first, URL(string: "https://example.com/report"))

        XCTAssertEqual(
            MarkdownInlineRenderer.compactingBareURLs(in: "来源：<https://example.com/a>"),
            "来源：[↗︎](<https://example.com/a>)"
        )
        XCTAssertEqual(
            MarkdownInlineRenderer.compactingBareURLs(in: "[公告](<https://example.com/a>)"),
            "[公告](<https://example.com/a>)"
        )
    }
}
