import Foundation

@MainActor
final class AutomationsViewModel: ObservableObject {
    @Published private(set) var tasks: [AutomationTask] = []
    @Published private(set) var runs: [AutomationRun] = []
    @Published private(set) var totalRuns = 0
    @Published private(set) var stats: AutomationStatsResponse?
    @Published private(set) var isLoading = false
    @Published private(set) var isLoadingMore = false
    @Published private(set) var mutatingTaskIDs: Set<Int> = []
    @Published private(set) var mutatingRunIDs: Set<Int> = []
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    var building: [AutomationTask] { tasks.filter(\.isBuilding) }
    var active: [AutomationTask] { tasks.filter { !$0.isBuilding && !$0.isPaused } }
    var paused: [AutomationTask] { tasks.filter { !$0.isBuilding && $0.isPaused } }
    var canLoadMoreRuns: Bool { runs.count < totalRuns }

    private static let runPageSize = 20

    func load(apiClient: APIClient, preview: Bool) async {
        if preview {
            tasks = Self.previewTasks
            runs = Self.previewRuns
            totalRuns = runs.count
            stats = AutomationStatsResponse(
                date: "2026-10-01",
                type: nil,
                taskTotal: tasks.count,
                todaySuccess: runs.filter { $0.status == "success" }.count,
                todayPartial: runs.filter { $0.status == "partial" }.count,
                todayFailed: runs.filter { ["failed", "error"].contains($0.status) }.count,
                todayRunning: runs.filter { ["running", "executing"].contains($0.status) }.count,
                byType: []
            )
            return
        }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            async let tasksRequest: [AutomationTask] = apiClient.request(APIEndpoint.automations)
            async let runsRequest: AutomationRunsResponse = apiClient.request(
                APIEndpoint.automationRuns(limit: Self.runPageSize)
            )
            async let statsRequest: AutomationStatsResponse? = try? await apiClient.request(APIEndpoint.automationStats)
            let (taskResponse, runResponse) = try await (tasksRequest, runsRequest)
            tasks = taskResponse
            runs = runResponse.runs
            totalRuns = runResponse.total
            stats = await statsRequest
        } catch {
            tasks = []
            runs = []
            totalRuns = 0
            stats = nil
            errorMessage = error.localizedDescription
        }
    }

    func loadMoreRuns(apiClient: APIClient, preview: Bool) async {
        guard !preview, canLoadMoreRuns, !isLoadingMore else { return }
        isLoadingMore = true
        errorMessage = nil
        defer { isLoadingMore = false }
        do {
            let response: AutomationRunsResponse = try await apiClient.request(
                APIEndpoint.automationRuns(limit: Self.runPageSize, offset: runs.count)
            )
            let existingIDs = Set(runs.map(\.id))
            runs.append(contentsOf: response.runs.filter { !existingIDs.contains($0.id) })
            totalRuns = response.total
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func run(_ task: AutomationTask, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !task.isBuilding, !task.isExecuting else {
            errorMessage = task.isBuilding ? "任务仍在构建中" : "任务正在执行，请稍候"
            return false
        }
        errorMessage = nil
        statusMessage = nil
        if preview {
            let runID = (runs.map(\.id).max() ?? 1042) + 1
            runs.insert(
                AutomationRun(
                    id: runID,
                    taskID: task.id,
                    taskName: task.name,
                    taskType: task.taskType,
                    status: "running",
                    trigger: "manual",
                    startedAt: "2026-10-01 18:48:00",
                    finishedAt: nil,
                    outputPath: nil,
                    outputName: nil,
                    error: nil,
                    warning: nil,
                    outcomeStatus: nil,
                    publishable: false,
                    reportQualityScore: nil,
                    reportQualityBand: nil,
                    createdAt: "2026-10-01 18:48:00",
                    pending: nil
                ),
                at: 0
            )
            totalRuns = runs.count
            if let current = stats {
                stats = AutomationStatsResponse(
                    date: current.date,
                    type: current.type,
                    taskTotal: current.taskTotal,
                    todaySuccess: current.todaySuccess,
                    todayPartial: current.todayPartial,
                    todayFailed: current.todayFailed,
                    todayRunning: current.todayRunning + 1,
                    byType: current.byType
                )
            }
            replaceTask(task, executing: true)
            statusMessage = "“\(task.name)”已开始执行"
            return true
        }
        do {
            let response: AutomationRunStartResponse = try await apiClient.request(
                APIEndpoint.automationRun(task.id),
                method: .post
            )
            statusMessage = response.message
            await load(apiClient: apiClient, preview: false)
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func cancel(_ task: AutomationTask, apiClient: APIClient, preview: Bool) async -> Bool {
        guard task.isExecuting else {
            errorMessage = "任务当前未在执行"
            return false
        }
        guard !mutatingTaskIDs.contains(task.id) else { return false }
        mutatingTaskIDs.insert(task.id)
        errorMessage = nil
        statusMessage = nil
        defer { mutatingTaskIDs.remove(task.id) }

        if preview {
            replaceTask(task, executing: false)
            statusMessage = "已请求停止“\(task.name)”"
            return true
        }

        do {
            let response: AutomationRunStartResponse = try await apiClient.request(
                APIEndpoint.automationCancel(task.id),
                method: .post
            )
            statusMessage = response.message
            await load(apiClient: apiClient, preview: false)
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func toggleEnabled(_ task: AutomationTask, apiClient: APIClient, preview: Bool) async {
        guard !task.isBuilding, !task.isExecuting, !mutatingTaskIDs.contains(task.id) else {
            errorMessage = task.isBuilding ? "任务仍在构建中" : "任务正在执行，暂时无法切换状态"
            return
        }
        mutatingTaskIDs.insert(task.id)
        errorMessage = nil
        statusMessage = nil
        defer { mutatingTaskIDs.remove(task.id) }
        let nextEnabled = task.isPaused

        if preview {
            replaceTask(task, enabled: nextEnabled)
            statusMessage = nextEnabled ? "已启用“\(task.name)”" : "已暂停“\(task.name)”"
            return
        }

        do {
            let updated: AutomationTask = try await apiClient.request(
                APIEndpoint.automation(task.id),
                method: .patch,
                body: AutomationEnabledPatchRequest(enabled: nextEnabled)
            )
            if let index = tasks.firstIndex(where: { $0.id == updated.id }) { tasks[index] = updated }
            statusMessage = nextEnabled ? "已启用“\(task.name)”" : "已暂停“\(task.name)”"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func delete(_ task: AutomationTask, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !task.isBuilding, !task.isExecuting, !mutatingTaskIDs.contains(task.id) else {
            errorMessage = task.isBuilding ? "构建中的任务不能删除" : "任务正在执行，暂时不能删除"
            return false
        }
        mutatingTaskIDs.insert(task.id)
        errorMessage = nil
        statusMessage = nil
        defer { mutatingTaskIDs.remove(task.id) }
        do {
            if !preview {
                try await apiClient.requestNoContent(APIEndpoint.automation(task.id), method: .delete)
            }
            tasks.removeAll { $0.id == task.id }
            statusMessage = "已删除自动化“\(task.name)”"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func deleteRun(_ run: AutomationRun, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !mutatingRunIDs.contains(run.id) else { return false }
        mutatingRunIDs.insert(run.id)
        errorMessage = nil
        statusMessage = nil
        defer { mutatingRunIDs.remove(run.id) }
        do {
            if !preview {
                try await apiClient.requestNoContent(APIEndpoint.automationRunRecord(run.id), method: .delete)
            }
            runs.removeAll { $0.id == run.id }
            totalRuns = max(0, totalRuns - 1)
            stats = stats?.removing(run: run)
            statusMessage = "已删除执行记录 #\(run.id)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    private func replaceTask(
        _ task: AutomationTask,
        enabled: Bool? = nil,
        executing: Bool? = nil
    ) {
        let resolvedEnabled = enabled ?? task.enabled
        let updated = AutomationTask(
            id: task.id,
            name: task.name,
            description: task.description,
            taskType: task.taskType,
            scheduleType: task.scheduleType,
            scheduleValue: task.scheduleValue,
            planType: task.planType,
            enabled: resolvedEnabled,
            status: enabled == nil ? task.status : (resolvedEnabled ? "active" : "paused"),
            timezone: task.timezone,
            executing: executing ?? task.executing,
            notifyChannel: task.notifyChannel,
            createdAt: task.createdAt,
            symbols: task.symbols,
            prompt: task.prompt,
            definitionVersion: task.definitionVersion,
            approvedAt: task.approvedAt,
            params: task.params
        )
        if let index = tasks.firstIndex(where: { $0.id == task.id }) { tasks[index] = updated }
    }

    private static let previewTasks = [
        AutomationTask(id: 1, name: "监控灵宝黄金", description: "到布林下轨时通知我", taskType: "workflow", scheduleType: "none", scheduleValue: "", enabled: true, status: "active", timezone: "Asia/Shanghai", executing: false, notifyChannel: "dingtalk", createdAt: nil),
        AutomationTask(id: 2, name: "趋势跟踪选品", description: "扫描自选池，寻找趋势延续与成交量健康的候选标的", taskType: "workflow", scheduleType: "daily", scheduleValue: "18:00", enabled: true, status: "active", timezone: "Asia/Shanghai", executing: true, notifyChannel: nil, createdAt: nil),
        AutomationTask(id: 3, name: "红K短波·周三选股扫描", description: "按红K短波规则过滤，输出前 8 只建议清单并推送", taskType: "screen", scheduleType: "cron", scheduleValue: "30 10 * * 3", enabled: true, status: "active", timezone: "Asia/Shanghai", executing: false, notifyChannel: "dingtalk", createdAt: nil),
        AutomationTask(id: 4, name: "监控 MINIMAX 股价", description: "价格回调到 250 港元时通知我", taskType: "workflow", scheduleType: "interval", scheduleValue: "5m", enabled: true, status: "active", timezone: "Asia/Shanghai", executing: false, notifyChannel: "wechat", createdAt: nil),
        AutomationTask(id: 5, name: "监控伦敦金现价价格", description: "伦敦金持续下行监控", taskType: "workflow", scheduleType: "none", scheduleValue: "", enabled: false, status: "paused", timezone: "Asia/Shanghai", executing: false, notifyChannel: nil, createdAt: nil),
        AutomationTask(id: 6, name: "双出边验证-通知", description: "验证连线规则与通知摘要", taskType: "workflow", scheduleType: "daily", scheduleValue: "07:40", enabled: false, status: "paused", timezone: "Asia/Shanghai", executing: false, notifyChannel: "feishu", createdAt: nil),
    ]

    private static let previewRuns = [
        AutomationRun(id: 1042, taskID: 1, taskName: "监控灵宝黄金", taskType: "workflow", status: "success", trigger: "scheduler", startedAt: "2026-10-01 15:42:10", finishedAt: "2026-10-01 15:42:28", outputPath: "automation/监控灵宝黄金_20261001_1542.md", outputName: "监控灵宝黄金_20261001_1542.md", error: nil, warning: nil, outcomeStatus: "success", publishable: true, reportQualityScore: 0.94, reportQualityBand: "A", createdAt: "2026-10-01 15:42:10", pending: nil),
        AutomationRun(id: 1041, taskID: 3, taskName: "红K短波·周三选股扫描", taskType: "screen", status: "success", trigger: "cron", startedAt: "2026-10-01 10:30:00", finishedAt: "2026-10-01 10:31:06", outputPath: "automation/红K短波_20261001.md", outputName: "红K短波_20261001.md", error: nil, warning: "本轮仅 6 只标的满足条件", outcomeStatus: "partial", publishable: true, reportQualityScore: 0.87, reportQualityBand: "B", createdAt: "2026-10-01 10:30:00", pending: nil),
        AutomationRun(id: 1040, taskID: 4, taskName: "监控 MINIMAX 股价", taskType: "workflow", status: "waiting_user", trigger: "poll", startedAt: "2026-10-01 09:05:00", finishedAt: nil, outputPath: "automation/minimax_20261001.md", outputName: "minimax_20261001.md", error: nil, warning: nil, outcomeStatus: nil, publishable: false, reportQualityScore: nil, reportQualityBand: nil, createdAt: "2026-10-01 09:05:00", pending: AutomationRunPending(question: "是否将阈值调整为 248 港元？", choices: ["调整", "保持"], allowsCustomAnswer: true)),
        AutomationRun(id: 1039, taskID: 6, taskName: "双出边验证-通知", taskType: "workflow", status: "failed", trigger: "scheduler", startedAt: "2026-10-01 07:40:00", finishedAt: "2026-10-01 07:40:18", outputPath: nil, outputName: nil, error: "通知渠道暂不可用", warning: nil, outcomeStatus: "failed", publishable: false, reportQualityScore: nil, reportQualityBand: nil, createdAt: "2026-10-01 07:40:00", pending: nil),
    ]
}

@MainActor
final class AutomationDetailViewModel: ObservableObject {
    @Published private(set) var task: AutomationTask?
    @Published private(set) var versions: [AutomationVersion] = []
    @Published private(set) var currentVersion = 0
    @Published private(set) var packageExists = true
    @Published private(set) var packageFiles: [AutomationPackageEntry] = []
    @Published private(set) var selectedPackagePath: String?
    @Published private(set) var packageFile: AutomationPackageFileResponse?
    @Published private(set) var signals: [AutomationSignal] = []
    @Published private(set) var signalTotal = 0
    @Published private(set) var watchTest: AutomationWatchTestResponse?
    @Published private(set) var isLoading = false
    @Published private(set) var isLoadingPackageFile = false
    @Published private(set) var isTestingWatch = false
    @Published private(set) var signalsUnavailable = false
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    func load(summary: AutomationTask, apiClient: APIClient, preview: Bool) async {
        task = summary
        if preview {
            currentVersion = 3
            versions = [
                AutomationVersion(id: 3, version: 3, createdBy: "user:15", changeNote: "优化指标条件与通知摘要", createdAt: "2026-09-30 18:20:00", isCurrent: true),
                AutomationVersion(id: 2, version: 2, createdBy: "user:15", changeNote: "增加交易时段限制", createdAt: "2026-09-25 11:10:00", isCurrent: false),
                AutomationVersion(id: 1, version: 1, createdBy: "system", changeNote: "初始版本", createdAt: "2026-09-21 11:58:23", isCurrent: false),
            ]
            packageExists = true
            packageFiles = Self.previewPackageFiles
            signals = Self.previewSignals
            signalTotal = signals.count
            signalsUnavailable = false
            return
        }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            async let taskRequest: AutomationTask = apiClient.request(APIEndpoint.automation(summary.id))
            async let versionRequest: AutomationVersionsResponse = apiClient.request(APIEndpoint.automationVersions(summary.id))
            async let packageRequest: AutomationPackageTreeResponse? = try? await apiClient.request(
                APIEndpoint.automationPackageTree(summary.id)
            )
            async let signalsRequest: AutomationSignalsResponse? = try? await apiClient.request(
                APIEndpoint.automationSignals(summary.id)
            )
            let (taskResponse, versionResponse) = try await (taskRequest, versionRequest)
            task = taskResponse
            versions = versionResponse.versions
            currentVersion = versionResponse.currentVersion
            if let packageResponse = await packageRequest {
                packageExists = packageResponse.exists
                packageFiles = packageResponse.files
            } else {
                packageExists = false
                packageFiles = []
            }
            if let signalResponse = await signalsRequest {
                signals = signalResponse.signals
                signalTotal = signalResponse.total
                signalsUnavailable = false
            } else {
                signals = []
                signalTotal = 0
                signalsUnavailable = true
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func openPackageFile(_ entry: AutomationPackageEntry, apiClient: APIClient, preview: Bool) async {
        guard selectedPackagePath != entry.path || packageFile == nil else { return }
        selectedPackagePath = entry.path
        packageFile = nil
        isLoadingPackageFile = true
        errorMessage = nil
        defer { isLoadingPackageFile = false }

        if preview {
            packageFile = AutomationPackageFileResponse(
                content: Self.previewPackageContent[entry.path] ?? "# \(entry.name)\n\n此文件用于自动化任务的只读预览。\n",
                size: entry.size,
                binary: false
            )
            return
        }

        do {
            packageFile = try await apiClient.request(
                APIEndpoint.automationPackageFile(task?.id ?? 0, path: entry.path)
            )
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func testWatch(apiClient: APIClient, preview: Bool) async {
        guard !isTestingWatch, let task else { return }
        isTestingWatch = true
        errorMessage = nil
        statusMessage = nil
        watchTest = nil
        defer { isTestingWatch = false }

        if preview {
            try? await Task.sleep(for: .milliseconds(350))
            watchTest = Self.previewWatchTest
            statusMessage = "试跑完成：当前条件已命中"
            return
        }

        do {
            let response: AutomationWatchTestResponse = try await apiClient.request(
                APIEndpoint.automationWatchTest(task.id),
                method: .post
            )
            watchTest = response
            statusMessage = response.hit ? "试跑完成：当前条件已命中" : "试跑完成：当前条件未命中"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    private static let previewPackageFiles = [
        AutomationPackageEntry(path: "README.md", size: 1_284, type: "file"),
        AutomationPackageEntry(path: "config/task.json", size: 892, type: "file"),
        AutomationPackageEntry(path: "scripts/fetch_market.py", size: 4_718, type: "file"),
        AutomationPackageEntry(path: "scripts/evaluate_signal.py", size: 6_204, type: "file"),
        AutomationPackageEntry(path: "templates/notification.md", size: 756, type: "file"),
    ]

    private static let previewPackageContent = [
        "README.md": "# 监控灵宝黄金\n\n读取港股行情与布林带指标，在价格触及下轨时生成可核验的监控摘要。\n\n## 执行约束\n\n- 仅在交易时段检查\n- 每 60 秒轮询一次\n- 每日最多通知 3 次\n",
        "config/task.json": "{\n  \"symbol\": \"03330.HK\",\n  \"indicator\": \"boll_pos\",\n  \"operator\": \"lte\",\n  \"threshold\": \"lower\",\n  \"interval_sec\": 60\n}\n",
        "scripts/fetch_market.py": "from myfund.market import quote, indicators\n\n\ndef collect(symbol: str) -> dict:\n    current = quote(symbol)\n    boll = indicators(symbol, names=[\"boll\"])\n    return {\n        \"price\": current.price,\n        \"boll_pos\": boll.position,\n        \"quote_time\": current.time,\n    }\n",
        "scripts/evaluate_signal.py": "def evaluate(material: dict) -> dict:\n    position = material.get(\"boll_pos\")\n    hit = position in {\"lower\", \"below_lower\"}\n    return {\n        \"hit\": hit,\n        \"reason\": \"触及或超出布林下轨\" if hit else \"仍在布林带内\",\n    }\n",
        "templates/notification.md": "# {{ task_name }}\n\n- 监控对象：{{ symbol }}\n- 当前价格：{{ price }}\n- 指标状态：{{ boll_pos }}\n- 结论：{{ reason }}\n",
    ]

    private static let previewSignals = [
        AutomationSignal(id: 31, taskID: 1, nodeID: "watch-boll", firedAt: 1_791_198_720, reason: "布林位置触及下轨（lower）", action: "notify", result: #"{"status":"sent","channel":"dingtalk"}"#),
        AutomationSignal(id: 30, taskID: 1, nodeID: "watch-boll", firedAt: 1_791_112_180, reason: "布林位置低于下轨（below_lower）", action: "notify", result: #"{"status":"sent","channel":"dingtalk"}"#),
    ]

    private static let previewWatchTest = AutomationWatchTestResponse(
        hit: true,
        results: [
            AutomationWatchNodeResult(nodeID: "market-data", ok: true, hit: nil, skipped: nil, reason: "材料已取得", durationMs: 182.4, detail: nil, data: nil),
            AutomationWatchNodeResult(nodeID: "watch-boll", ok: true, hit: true, skipped: nil, reason: "布林位置 boll_pos = lower，满足触及下轨", durationMs: 8.7, detail: .object(["current": .string("lower"), "label": .string("布林位置")]), data: nil),
        ],
        materials: "market-data：{\"price\": 12.46, \"boll_pos\": \"lower\", \"quote_time\": \"15:42:08\"}",
        scriptFields: [
            "market-data": [
                AutomationScriptField(path: "price", type: "number", example: "12.46"),
                AutomationScriptField(path: "boll_pos", type: "string", example: "lower"),
                AutomationScriptField(path: "quote_time", type: "string", example: "15:42:08"),
            ],
        ]
    )
}
