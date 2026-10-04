import SwiftUI

struct AppRootView: View {
    @EnvironmentObject private var environment: AppEnvironment
    @EnvironmentObject private var authSession: AuthSession
    @AppStorage(AppAppearance.storageKey) private var appearanceRawValue = AppAppearance.system.rawValue

    private var appearance: AppAppearance {
        AppAppearance(rawValue: appearanceRawValue) ?? .system
    }

    var body: some View {
        Group {
            switch authSession.phase {
            case .restoring:
                VStack(spacing: 14) {
                    MyFundLogo(size: 34)
                    ProgressView("正在恢复登录状态…")
                        .controlSize(.small)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(MyFundPalette.appBackground)

            case .signedOut:
                LoginView()

            case .authenticated:
                AppShellView()
            }
        }
        .font(MyFundTypography.body)
        .preferredColorScheme(appearance.colorScheme)
        .task {
            await authSession.restoreIfNeeded()
        }
        .onChange(of: authSession.user?.preferences?.theme, initial: true) { _, theme in
            // A user-selected `system` value is local-only because the account
            // API stores only `light` or `dark`. Do not let a profile refresh
            // replace that explicit native preference with the concrete value
            // preserved on the server.
            if AppAppearance.hasStoredLocalPreference, appearance == .system {
                return
            }
            guard let theme, let appearance = AppAppearance(rawValue: theme) else { return }
            appearanceRawValue = appearance.rawValue
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundSessionExpired)) { notification in
            let reason = notification.object as? String
            let generation = notification.userInfo?["bearerGeneration"] as? Int
            Task { await authSession.expireSession(reason: reason, bearerGeneration: generation) }
        }
        .onReceive(NotificationCenter.default.publisher(for: .myFundEnterPreview)) { _ in
#if DEBUG
            environment.enterPreviewMode()
#endif
        }
    }
}
