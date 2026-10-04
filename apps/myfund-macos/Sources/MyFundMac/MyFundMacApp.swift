import SwiftUI

@main
struct MyFundMacApp: App {
    @StateObject private var environment = AppEnvironment.production()
    @AppStorage(AppAppearance.storageKey) private var appearanceRawValue = AppAppearance.system.rawValue

    var body: some Scene {
        WindowGroup {
            AppRootView()
                .environmentObject(environment)
                .environmentObject(environment.authSession)
                .frame(minWidth: 1_180, minHeight: 760)
        }
        .defaultSize(width: 1_360, height: 860)
        .windowResizability(.contentMinSize)
        .windowToolbarStyle(.unifiedCompact)
        .commands {
            CommandGroup(after: .newItem) {
                Button("新任务") {
                    NotificationCenter.default.post(name: .myFundNewTask, object: nil)
                }
                .keyboardShortcut("n", modifiers: [.command, .shift])
            }
            CommandMenu("导航") {
                Button("全局搜索") {
                    NotificationCenter.default.post(name: .myFundSearch, object: nil)
                }
                .keyboardShortcut("k", modifiers: .command)

                Button("显示/隐藏侧栏") {
                    NotificationCenter.default.post(name: .myFundToggleSidebar, object: nil)
                }
                .keyboardShortcut("s", modifiers: [.command, .control])

                Divider()

                ForEach(Array(AppSection.allCases.enumerated()), id: \.element.id) { index, section in
                    Button {
                        NotificationCenter.default.post(name: .myFundNavigate, object: section.rawValue)
                    } label: {
                        Label(section.title, systemImage: section.systemImage)
                    }
                    .keyboardShortcut(KeyEquivalent(Character(String(index + 1))), modifiers: .command)
                }
            }
            CommandMenu("显示") {
                Picker("外观", selection: $appearanceRawValue) {
                    ForEach(AppAppearance.allCases) { appearance in
                        Label(appearance.title, systemImage: appearance.systemImage)
                            .tag(appearance.rawValue)
                    }
                }
            }
#if DEBUG
            CommandMenu("开发") {
                Button("进入样例数据预览（不连接线上）") {
                    NotificationCenter.default.post(name: .myFundEnterPreview, object: nil)
                }
                .keyboardShortcut("p", modifiers: [.command, .option])
            }
#endif
        }
    }
}

extension Notification.Name {
    static let myFundNewTask = Notification.Name("work.myfund.mac.new-task")
    static let myFundSearch = Notification.Name("work.myfund.mac.search")
    static let myFundToggleSidebar = Notification.Name("work.myfund.mac.toggle-sidebar")
    static let myFundNavigate = Notification.Name("work.myfund.mac.navigate")
    static let myFundSessionExpired = Notification.Name("work.myfund.mac.session-expired")
    static let myFundEnterPreview = Notification.Name("work.myfund.mac.enter-preview")
}
