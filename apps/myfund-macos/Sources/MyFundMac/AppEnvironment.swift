import Foundation

@MainActor
final class AppEnvironment: ObservableObject {
    let apiClient: APIClient
    let authSession: AuthSession
    @Published private(set) var isPreview: Bool

    init(apiClient: APIClient, tokenStore: any TokenStore) {
        self.apiClient = apiClient
        self.authSession = AuthSession(apiClient: apiClient, tokenStore: tokenStore)
        self.isPreview = false
    }

    static func production() -> AppEnvironment {
        let client = APIClient(baseURL: URL(string: "https://myfund.work/api/")!)
#if DEBUG
        if ProcessInfo.processInfo.arguments.contains("--preview-authenticated") {
            return AppEnvironment(
                apiClient: client,
                tokenStore: PreviewTokenStore(),
                previewUser: .preview
            )
        }
#endif
        return AppEnvironment(
            apiClient: client,
            tokenStore: KeychainTokenStore(service: "work.myfund.mac", account: "session-token")
        )
    }

    private init(apiClient: APIClient, tokenStore: any TokenStore, previewUser: UserProfile) {
        self.apiClient = apiClient
        self.authSession = AuthSession(
            apiClient: apiClient,
            tokenStore: tokenStore,
            previewUser: previewUser
        )
        self.isPreview = true
    }

#if DEBUG
    func enterPreviewMode() {
        isPreview = true
        authSession.enterPreviewMode(user: .preview)
    }
#endif
}
