import Foundation

/// Keychain calls may block or display an OS prompt. Never run them on the UI actor.
private actor TokenStoreWorker {
    let store: any TokenStore
    private var latestGeneration = 0
    init(_ store: any TokenStore) { self.store = store }
    func read() throws -> String? { try store.readToken() }
    func write(_ token: String?, generation: Int) throws {
        guard generation >= latestGeneration else { return }
        latestGeneration = generation
        if let token { try store.writeToken(token) } else { try store.deleteToken() }
    }
}

@MainActor
final class AuthSession: ObservableObject {
    enum Phase: Equatable {
        case restoring
        case signedOut
        case authenticated
    }

    @Published private(set) var phase: Phase = .restoring
    @Published private(set) var user: UserProfile?
    @Published var errorMessage: String?

    private let apiClient: APIClient
    private let tokenStore: TokenStoreWorker
    private var didAttemptRestore = false
    private var operationGeneration = 0

    init(apiClient: APIClient, tokenStore: any TokenStore, previewUser: UserProfile? = nil) {
        self.apiClient = apiClient
        self.tokenStore = TokenStoreWorker(tokenStore)
        if let previewUser {
            self.user = previewUser
            self.phase = .authenticated
            self.didAttemptRestore = true
        }
    }

    func restoreIfNeeded() async {
        guard !didAttemptRestore else { return }
        didAttemptRestore = true
        operationGeneration += 1
        let generation = operationGeneration
        phase = .restoring

        do {
            let storedToken = try await tokenStore.read()
            guard generation == operationGeneration else { return }
            guard let token = storedToken, !token.isEmpty else {
                phase = .signedOut
                return
            }
            await apiClient.setBearerToken(token)
            guard generation == operationGeneration else { return }
            let profile: UserProfile = try await apiClient.request(APIEndpoint.currentUser)
            guard generation == operationGeneration else { return }
            user = profile
            phase = .authenticated
        } catch let error as APIError {
            guard generation == operationGeneration else { return }
            if case .unauthorized = error {
                try? await tokenStore.write(nil, generation: generation)
                guard generation == operationGeneration else { return }
                await apiClient.setBearerToken(nil)
            }
            guard generation == operationGeneration else { return }
            errorMessage = error.localizedDescription
            phase = .signedOut
        } catch {
            guard generation == operationGeneration else { return }
            errorMessage = error.localizedDescription
            phase = .signedOut
        }
    }

    func loadCaptcha() async throws -> CaptchaResponse {
        try await apiClient.request(APIEndpoint.captcha, authenticated: false)
    }

    @discardableResult
    func signIn(email: String, password: String, captchaID: String, captchaText: String) async -> Bool {
        operationGeneration += 1
        let generation = operationGeneration
        errorMessage = nil
        do {
            let request = LoginRequest(
                email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                password: password,
                captchaID: captchaID,
                captchaText: captchaText.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            let response: AuthResponse = try await apiClient.request(
                APIEndpoint.login,
                method: .post,
                body: request,
                authenticated: false
            )
            return try await establishSession(response, generation: generation)
        } catch {
            guard generation == operationGeneration else { return false }
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func requestLoginCode(email: String, captchaID: String, captchaText: String) async -> Bool {
        errorMessage = nil
        do {
            let response: EmailCodeResponse = try await apiClient.request(
                APIEndpoint.loginCode,
                method: .post,
                body: EmailCaptchaRequest(
                    email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                    captchaID: captchaID,
                    captchaText: captchaText.trimmingCharacters(in: .whitespacesAndNewlines)
                ),
                authenticated: false
            )
            return response.sent
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func signInWithCode(email: String, code: String) async -> Bool {
        operationGeneration += 1
        let generation = operationGeneration
        errorMessage = nil
        do {
            let response: AuthResponse = try await apiClient.request(
                APIEndpoint.loginCodeVerify,
                method: .post,
                body: EmailCodeVerifyRequest(
                    email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                    code: code.trimmingCharacters(in: .whitespacesAndNewlines)
                ),
                authenticated: false
            )
            return try await establishSession(response, generation: generation)
        } catch {
            guard generation == operationGeneration else { return false }
            errorMessage = error.localizedDescription
            return false
        }
    }

    func beginRegistration(
        email: String,
        password: String,
        passwordConfirm: String,
        captchaID: String,
        captchaText: String,
        timezone: String?
    ) async -> RegistrationPendingResponse? {
        errorMessage = nil
        do {
            let request = RegistrationRequest(
                email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                password: password,
                passwordConfirm: passwordConfirm,
                captchaID: captchaID,
                captchaText: captchaText.trimmingCharacters(in: .whitespacesAndNewlines),
                timezone: timezone
            )
            return try await apiClient.request(
                APIEndpoint.register,
                method: .post,
                body: request,
                authenticated: false
            )
        } catch {
            errorMessage = error.localizedDescription
            return nil
        }
    }

    @discardableResult
    func completeRegistration(email: String, code: String, registerToken: String) async -> Bool {
        operationGeneration += 1
        let generation = operationGeneration
        errorMessage = nil
        do {
            let response: AuthResponse = try await apiClient.request(
                APIEndpoint.registerVerify,
                method: .post,
                body: RegistrationVerifyRequest(
                    email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                    code: code.trimmingCharacters(in: .whitespacesAndNewlines),
                    registerToken: registerToken
                ),
                authenticated: false
            )
            return try await establishSession(response, generation: generation)
        } catch {
            guard generation == operationGeneration else { return false }
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func requestPasswordReset(email: String, captchaID: String, captchaText: String) async -> Bool {
        errorMessage = nil
        do {
            let response: EmailCodeResponse = try await apiClient.request(
                APIEndpoint.forgotPassword,
                method: .post,
                body: EmailCaptchaRequest(
                    email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                    captchaID: captchaID,
                    captchaText: captchaText.trimmingCharacters(in: .whitespacesAndNewlines)
                ),
                authenticated: false
            )
            return response.sent
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func resetPassword(email: String, code: String, newPassword: String) async -> Bool {
        errorMessage = nil
        do {
            let response: OperationOKResponse = try await apiClient.request(
                APIEndpoint.resetPassword,
                method: .post,
                body: PasswordResetRequest(
                    email: email.trimmingCharacters(in: .whitespacesAndNewlines),
                    code: code.trimmingCharacters(in: .whitespacesAndNewlines),
                    newPassword: newPassword
                ),
                authenticated: false
            )
            return response.ok
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func signOut() {
        operationGeneration += 1
        let generation = operationGeneration
        Task {
            guard generation == operationGeneration else { return }
            await apiClient.setBearerToken(nil)
            try? await tokenStore.write(nil, generation: generation)
        }
        user = nil
        errorMessage = nil
        phase = .signedOut
    }

    func expireSession(reason: String?, bearerGeneration: Int? = nil) async {
        let previousGeneration = operationGeneration
        if let bearerGeneration {
            guard await apiClient.isCurrentBearerGeneration(bearerGeneration), previousGeneration == operationGeneration else { return }
        }
        guard phase == .authenticated else { return }
        operationGeneration += 1
        let generation = operationGeneration
        user = nil
        phase = .signedOut
        await apiClient.setBearerToken(nil)
        try? await tokenStore.write(nil, generation: generation)
        guard generation == operationGeneration else { return }
        let normalized = reason?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        errorMessage = normalized.isEmpty ? "登录状态已失效，请重新登录" : "登录状态已失效：\(normalized)"
    }

    func applyProfile(_ profile: UserProfile) {
        user = profile
    }

#if DEBUG
    func enterPreviewMode(user: UserProfile) {
        operationGeneration += 1
        self.user = user
        phase = .authenticated
        errorMessage = nil
        didAttemptRestore = true
    }
#endif

    private func establishSession(_ response: AuthResponse, generation: Int) async throws -> Bool {
        guard generation == operationGeneration else { return false }
        try await tokenStore.write(response.token, generation: generation)
        guard generation == operationGeneration else { return false }
        await apiClient.setBearerToken(response.token)
        guard generation == operationGeneration else { return false }
        let profile: UserProfile = try await apiClient.request(APIEndpoint.currentUser)
        guard generation == operationGeneration else { return false }
        user = profile
        phase = .authenticated
        return true
    }
}
