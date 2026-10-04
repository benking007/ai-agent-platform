import Foundation

@MainActor
final class SkillHubsViewModel: ObservableObject {
    enum EmptyState: Equatable {
        case none
        case firstUse
        case unclaimed
        case noTask
    }

    @Published private(set) var tasks: [SkillHubTask] = []
    @Published private(set) var meta = SkillHubTasksMeta()
    @Published private(set) var isLoading = false
    @Published private(set) var loadingDetailID: String?
    @Published var selectedTask: SkillHubTask?
    @Published var errorMessage: String?

    var installs: [SkillHubInstall] {
        var seen = Set<String>()
        return tasks.compactMap { task in
            seen.insert(task.channel.install.installMasked).inserted ? task.channel.install : nil
        }
    }

    var emptyState: EmptyState {
        guard tasks.isEmpty else { return .none }
        if meta.unclaimedInstalls > 0 { return .unclaimed }
        if meta.claimedInstalls > 0 { return .noTask }
        return .firstUse
    }

    func tasks(for installID: String?) -> [SkillHubTask] {
        guard let installID, !installID.isEmpty else { return tasks }
        return tasks.filter { $0.channel.install.installMasked == installID }
    }

    func load(apiClient: APIClient, preview: Bool) async {
        guard !isLoading else { return }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            let response: SkillHubTasksResponse
            if preview {
                response = Self.previewResponse
            } else {
                response = try await apiClient.request(APIEndpoint.channelAutomations)
            }
            tasks = response.items.sorted {
                ($0.channel.createdAt ?? "") > ($1.channel.createdAt ?? "")
            }
            meta = response.meta
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func openDetail(_ task: SkillHubTask, apiClient: APIClient, preview: Bool) async {
        guard loadingDetailID == nil else { return }
        loadingDetailID = task.channel.watchID
        errorMessage = nil
        defer { loadingDetailID = nil }
        do {
            if preview {
                selectedTask = task
            } else {
                let detail: SkillHubTask = try await apiClient.request(
                    APIEndpoint.channelAutomation(task.channel.watchID)
                )
                guard detail.channel.watchID == task.channel.watchID else {
                    throw APIError.decoding("渠道任务详情与请求不匹配")
                }
                selectedTask = detail
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    static let previewResponse = SkillHubTasksResponse(
        items: [
            SkillHubTask(
                id: "ext:watch-gold",
                source: "channel",
                readonly: true,
                name: "监控灵宝黄金",
                description: "价格触及布林带下轨时，通过钉钉通知。",
                symbols: ["03330"],
                enabled: true,
                status: "active",
                notifyChannel: "dingtalk",
                channel: SkillHubChannelTask(
                    watchID: "watch-gold",
                    market: "HK",
                    conditionKind: "boll_lower",
                    conditionText: "布林位置触及或超出下轨",
                    intervalSeconds: 60,
                    notifyType: "dingtalk",
                    lastCheckedAt: "2026-10-01 19:42:12",
                    lastHitAt: "2026-10-01 18:06:20",
                    hitCount: 3,
                    notifyCountToday: 2,
                    install: SkillHubInstall(installMasked: "ins#8f32a1…", displayName: "Codex · Mac", status: "active"),
                    quota: SkillHubQuota(used: 2, limit: 10),
                    createdAt: "2026-09-28 10:30:00"
                )
            ),
            SkillHubTask(
                id: "ext:watch-tencent",
                source: "channel",
                readonly: true,
                name: "腾讯控股回撤提醒",
                description: "股价跌至 410 港元附近时提醒我复盘。",
                symbols: ["00700"],
                enabled: false,
                status: "paused",
                notifyChannel: "feishu",
                channel: SkillHubChannelTask(
                    watchID: "watch-tencent",
                    market: "HK",
                    conditionKind: "price_lte",
                    conditionText: "价格低于或等于 HK$410",
                    intervalSeconds: 300,
                    notifyType: "feishu",
                    lastCheckedAt: "2026-09-30 16:08:00",
                    lastHitAt: nil,
                    hitCount: 0,
                    notifyCountToday: 0,
                    install: SkillHubInstall(installMasked: "ins#54b9d0…", displayName: "WorkBuddy", status: "active"),
                    quota: SkillHubQuota(used: 1, limit: 10),
                    createdAt: "2026-09-27 09:00:00"
                )
            ),
        ],
        meta: SkillHubTasksMeta(unclaimedInstalls: 0, claimedInstalls: 2)
    )
}
