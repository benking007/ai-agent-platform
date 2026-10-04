import Foundation

@MainActor
final class AutomationRunDetailViewModel: ObservableObject {
    @Published private(set) var detail: AutomationRunDetailResponse?
    @Published private(set) var previewFile: AutomationRunFile?
    @Published private(set) var isLoading = false
    @Published private(set) var isLoadingPreview = false
    @Published private(set) var isConfirming = false
    @Published private(set) var confirmationResolved = false
    @Published private(set) var isResolvingProposal = false
    @Published private(set) var proposalResolved = false
    @Published private(set) var isSupplementing = false
    @Published private(set) var isFixingScript = false
    @Published private(set) var isLoadingFeedback = false
    @Published private(set) var isSubmittingFeedback = false
    @Published private(set) var feedback: AutomationFeedbackItem?
    @Published var errorMessage: String?
    @Published var previewError: String?
    @Published var confirmationMessage: String?
    @Published var proposalMessage: String?
    @Published var recoveryMessage: String?
    @Published var feedbackError: String?

    func load(run: AutomationRun, apiClient: APIClient, preview: Bool) async {
        if preview {
            detail = Self.previewDetail(for: run)
            return
        }
        isLoading = true
        errorMessage = nil
        defer { isLoading = false }
        do {
            detail = try await apiClient.request(APIEndpoint.automationRunDetail(run.id))
            await loadFeedback(run: run, apiClient: apiClient)
        } catch {
            detail = nil
            errorMessage = error.localizedDescription
        }
    }

    func loadFeedback(run: AutomationRun, apiClient: APIClient) async {
        guard let taskID = run.taskID else { return }
        isLoadingFeedback = true
        feedbackError = nil
        defer { isLoadingFeedback = false }
        do {
            let envelope: AutomationFeedbackEnvelope = try await apiClient.request(APIEndpoint.automationFeedback(taskID))
            feedback = envelope.recent.first(where: { $0.runID == run.id })
        } catch {
            // Prior feedback is advisory. Keep the form usable when this read fails.
            feedback = nil
        }
    }

    func preview(path: String, run: AutomationRun, apiClient: APIClient, preview: Bool) async {
        guard !path.isEmpty, !isLoadingPreview else { return }
        isLoadingPreview = true
        previewError = nil
        defer { isLoadingPreview = false }
        if preview {
            let content = detail?.report.excerpt ?? ""
            previewFile = AutomationRunFile(path: path, content: content, size: content.utf8.count, binary: false)
            return
        }
        do {
            previewFile = try await apiClient.request(APIEndpoint.automationRunFile(run.id, path: path))
        } catch {
            previewFile = nil
            previewError = error.localizedDescription
        }
    }

    func clearPreview() {
        previewFile = nil
        previewError = nil
    }

    @discardableResult
    func confirm(
        run: AutomationRun,
        answer: String,
        rerun: Bool,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        let normalized = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty, normalized.count <= 500, !isConfirming else {
            if normalized.isEmpty { errorMessage = "请选择或填写确认答案" }
            if normalized.count > 500 { errorMessage = "确认答案不能超过 500 个字符" }
            return false
        }
        isConfirming = true
        errorMessage = nil
        confirmationMessage = nil
        defer { isConfirming = false }

        if preview {
            confirmationResolved = true
            confirmationMessage = rerun ? "确认已提交，任务将按新信息重新执行" : "确认已提交"
            return true
        }

        do {
            let response: AutomationRunConfirmResponse = try await apiClient.request(
                APIEndpoint.automationRunConfirm(run.id),
                method: .post,
                body: AutomationRunConfirmRequest(answer: normalized, rerun: rerun)
            )
            guard response.ok else {
                errorMessage = "确认未被服务接受，请稍后重试"
                return false
            }
            confirmationResolved = true
            if rerun && !response.rerunStarted {
                confirmationMessage = response.skipReason == "busy"
                    ? "确认已提交；任务正在执行，本次未重复启动"
                    : "确认已提交；暂未启动重跑"
            } else {
                confirmationMessage = response.rerunStarted ? "确认已提交，任务已重新执行" : "确认已提交"
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func resolveProposal(
        run: AutomationRun,
        action: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        let normalized = action == "ignore" ? "ignore" : "apply"
        guard run.proposal != nil, !isResolvingProposal else {
            if run.proposal == nil { errorMessage = "该执行记录没有可处理的任务提案" }
            return false
        }
        isResolvingProposal = true
        errorMessage = nil
        proposalMessage = nil
        defer { isResolvingProposal = false }

        if preview {
            proposalResolved = true
            proposalMessage = normalized == "ignore" ? "已忽略任务提案" : "已采纳，任务已按提案更新"
            return true
        }

        do {
            let response: AutomationRunProposalResponse = try await apiClient.request(
                APIEndpoint.automationRunProposal(run.id),
                method: .post,
                body: AutomationRunProposalRequest(action: normalized)
            )
            guard response.ok else {
                errorMessage = "提案处理未被服务接受，请稍后重试"
                return false
            }
            proposalResolved = true
            if normalized == "ignore" {
                proposalMessage = "已忽略任务提案"
            } else if response.applied == "created" {
                proposalMessage = "已采纳，任务已按提案创建"
            } else {
                proposalMessage = "已采纳，任务已按提案更新"
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func supplement(
        run: AutomationRun,
        content: String,
        rerun: Bool,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        let normalized = content.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let taskID = run.taskID, !isSupplementing else {
            if run.taskID == nil { errorMessage = "原任务已删除，无法追加说明" }
            return false
        }
        guard !normalized.isEmpty, normalized.count <= 1_000 else {
            errorMessage = normalized.isEmpty ? "请输入补充说明" : "补充说明不能超过 1000 个字符"
            return false
        }
        isSupplementing = true
        errorMessage = nil
        recoveryMessage = nil
        defer { isSupplementing = false }

        if preview {
            recoveryMessage = rerun ? "已补充，任务重新运行中" : "补充说明已写入任务"
            return true
        }

        do {
            let response: AutomationRunConfirmResponse = try await apiClient.request(
                APIEndpoint.automationTaskSupplement(taskID),
                method: .post,
                body: AutomationSupplementRequest(content: normalized, rerun: rerun)
            )
            guard response.ok else {
                errorMessage = "补充说明未被服务接受，请稍后重试"
                return false
            }
            if rerun && !response.rerunStarted {
                recoveryMessage = response.skipReason == "busy"
                    ? "补充已保存；任务正在运行，本次未重复启动"
                    : "补充已保存；暂未启动重跑"
            } else {
                recoveryMessage = response.rerunStarted ? "已补充，任务重新运行中" : "补充说明已写入任务"
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func fixScript(run: AutomationRun, apiClient: APIClient, preview: Bool) async -> Bool {
        guard let taskID = run.taskID, !isFixingScript else {
            if run.taskID == nil { errorMessage = "原任务已删除，无法修复脚本" }
            return false
        }
        guard let warning = run.warning?.trimmingCharacters(in: .whitespacesAndNewlines), !warning.isEmpty else {
            errorMessage = "该执行记录没有可用于修复的预警"
            return false
        }
        isFixingScript = true
        errorMessage = nil
        recoveryMessage = nil
        defer { isFixingScript = false }

        if preview {
            recoveryMessage = "脚本配置已修复，并保留了修改前备份"
            return true
        }

        do {
            let response: AutomationFixScriptResponse = try await apiClient.request(
                APIEndpoint.automationTaskFixScript(taskID),
                method: .post,
                body: AutomationFixScriptRequest(runID: run.id)
            )
            guard response.fixed else {
                errorMessage = "脚本修复未完成，请稍后重试"
                return false
            }
            if let version = response.definitionVersion {
                recoveryMessage = "脚本配置已修复并生成版本 v\(version)，修改前文件已备份"
            } else {
                recoveryMessage = "脚本配置已修复，并保留了修改前备份"
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func submitFeedback(
        run: AutomationRun,
        helpful: Bool?,
        comment: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        let normalized = comment.trimmingCharacters(in: .whitespacesAndNewlines)
        guard run.taskID != nil else {
            feedbackError = "原任务已删除，无法保存反馈"
            return false
        }
        guard helpful != nil || !normalized.isEmpty else {
            feedbackError = "请选择有用或无用，或填写一句建议"
            return false
        }
        guard normalized.count <= 500, !isSubmittingFeedback else {
            if normalized.count > 500 { feedbackError = "反馈不能超过 500 个字符" }
            return false
        }
        isSubmittingFeedback = true
        feedbackError = nil
        defer { isSubmittingFeedback = false }

        if preview {
            feedback = AutomationFeedbackItem(
                id: 1,
                taskID: run.taskID ?? 0,
                runID: run.id,
                helpful: helpful,
                comment: normalized,
                preferences: normalized.contains("重点") ? [normalized] : [],
                createdAt: "2026-10-01 22:00:00"
            )
            return true
        }

        do {
            let response: AutomationFeedbackSubmitResponse = try await apiClient.request(
                APIEndpoint.automationRunFeedback(run.id),
                method: .post,
                body: AutomationFeedbackRequest(helpful: helpful, comment: normalized)
            )
            feedback = response.feedback
            return true
        } catch {
            feedbackError = error.localizedDescription
            return false
        }
    }

    private static func previewDetail(for run: AutomationRun) -> AutomationRunDetailResponse {
        let succeeded = ["success", "completed", "done"].contains(run.status)
        let failed = ["failed", "error"].contains(run.status)
        let prompt = run.taskType == "screen"
            ? "扫描自选池并筛选趋势延续、成交量健康的候选标的。所有行情注明数据时间，输出候选原因、失效条件与风险。"
            : "核对监控对象与指标条件。条件命中时列出当前读数、阈值、数据时间和结论；无法核实的信息明确标注。"
        let report = succeeded
            ? """
              ## 本轮结论

              自动化已完成数据核对与条件判断。本轮输出已通过基础质量检查，关键读数均附带时间口径。

              - 任务：\(run.taskName ?? "自动化任务")
              - 触发方式：\(run.trigger == "manual" ? "手动执行" : "计划调度")
              - 结果：已生成可发布产物
              """
            : ""
        let artifactPath = run.outputPath ?? ""
        return AutomationRunDetailResponse(
            run: AutomationRunDetailSummary(
                runID: run.id,
                taskID: run.taskID,
                taskName: run.taskName ?? "已删除任务",
                type: run.taskType,
                status: run.status,
                outcomeStatus: run.outcomeStatus,
                reportQualityScore: run.reportQualityScore,
                reportQualityBand: run.reportQualityBand,
                error: run.error ?? (failed ? "执行失败" : ""),
                warning: run.warning ?? "",
                startedAt: run.startedAt,
                finishedAt: run.finishedAt,
                createdAt: run.createdAt,
                outputPath: artifactPath,
                outputName: run.outputName ?? ""
            ),
            workspace: AutomationRunWorkspace(exists: succeeded),
            orchestrator: AutomationRunOrchestrator(
                input: AutomationRunOrchestratorInput(
                    taskPrompt: prompt,
                    plan: .object([
                        "steps": .array([
                            .string("读取任务定义与市场数据"),
                            .string("执行条件判断"),
                            .string("生成报告并完成质量检查"),
                        ]),
                    ])
                ),
                output: AutomationRunOrchestratorOutput(
                    verdict: succeeded ? .object(["status": .string("pass"), "publishable": .bool(true)]) : .object([:]),
                    finalization: succeeded ? .object(["action": .string("publish"), "quality": .string(run.reportQualityBand ?? "A")]) : .object([:])
                )
            ),
            gates: succeeded ? [.object(["pass": .bool(true), "round": .number(1)])] : [],
            children: succeeded ? [.object(["child_id": .string("market-data"), "status": .string("success")])] : [],
            report: AutomationRunReport(path: artifactPath, exists: succeeded && !artifactPath.isEmpty, excerpt: report),
            artifacts: artifactPath.isEmpty ? [] : [AutomationRunArtifact(path: artifactPath, size: 4_912, source: "final_report")]
        )
    }
}
