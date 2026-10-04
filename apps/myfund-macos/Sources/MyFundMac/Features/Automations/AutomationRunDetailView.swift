import SwiftUI

struct AutomationRunDetailSheet: View {
    enum Tab: Hashable { case overview, trace }

    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = AutomationRunDetailViewModel()
    @State private var tab: Tab = .overview
    @State private var confirmationAnswer = ""
    @State private var rerunAfterConfirmation = true
    @State private var supplementText = ""
    @State private var isShowingSupplement = false
    @State private var isConfirmingScriptFix = false
    @State private var feedbackHelpful: Bool?
    @State private var feedbackComment = ""
    let run: AutomationRun
    let onOpenArtifact: (String) -> Void
    let onDelete: (AutomationRun) -> Void

    init(
        run: AutomationRun,
        onOpenArtifact: @escaping (String) -> Void = { _ in },
        onDelete: @escaping (AutomationRun) -> Void = { _ in }
    ) {
        self.run = run
        self.onOpenArtifact = onOpenArtifact
        self.onDelete = onDelete
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()

            if model.isLoading {
                LoadingOverlay(title: "正在读取运行详情…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let error = model.errorMessage {
                VStack(spacing: 14) {
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 28, weight: .light))
                    Text(error)
                        .font(.system(size: 13))
                        .multilineTextAlignment(.center)
                    Button("关闭") { dismiss() }
                        .buttonStyle(SecondaryActionButtonStyle())
                }
                .foregroundStyle(MyFundPalette.secondaryText)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let detail = model.detail {
                VStack(spacing: 0) {
                    HStack {
                        PillSegment(options: [(.overview, "概览"), (.trace, "执行数据")], selection: $tab)
                        Spacer()
                        if detail.workspace.exists {
                            Label("运行工作区已保留", systemImage: "checkmark.seal")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.success)
                        }
                    }
                    .padding(.horizontal, 26)
                    .frame(height: 58)

                    Divider()

                    if tab == .overview {
                        overview(detail)
                    } else {
                        trace(detail)
                    }
                }
            }
        }
        .frame(width: 840, height: 720)
        .background(MyFundPalette.appBackground)
        .task { await model.load(run: run, apiClient: environment.apiClient, preview: environment.isPreview) }
        .alert("按本次预警修复脚本配置？", isPresented: $isConfirmingScriptFix) {
            Button("取消", role: .cancel) {}
            Button("开始修复") {
                Task {
                    await model.fixScript(run: run, apiClient: environment.apiClient, preview: environment.isPreview)
                }
            }
        } message: {
            Text("服务将基于本次运行预警调整 task.json 的参数或管线引用，并自动保留修改前备份。")
        }
    }

    private var header: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 9) {
                    Text(model.detail?.run.taskName ?? run.taskName ?? "运行详情")
                        .font(MyFundTypography.sheetTitle)
                        .lineLimit(1)
                    StatusPill(title: status.title, color: status.color)
                }
                Text("运行 #\(run.id) · \(triggerTitle) · \(model.detail?.run.type ?? run.taskType ?? "automation")")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            Spacer()
            if let path = preferredArtifactPath, !path.isEmpty {
                Button("在产物中打开", systemImage: "arrow.up.right.square") {
                    openArtifact(path)
                }
                .buttonStyle(SecondaryActionButtonStyle())
            }
            Menu {
                Button("删除执行记录", systemImage: "trash", role: .destructive) { onDelete(run) }
            } label: {
                Image(systemName: "ellipsis")
                    .frame(width: 30, height: 30)
            }
            .menuStyle(.borderlessButton)
            .help("更多操作")
            Button { dismiss() } label: {
                Image(systemName: "xmark")
                    .frame(width: 30, height: 30)
            }
            .buttonStyle(.plain)
            .foregroundStyle(MyFundPalette.secondaryText)
            .accessibilityLabel("关闭")
        }
        .padding(.horizontal, 26)
        .frame(height: 76)
        .background(MyFundPalette.surface)
    }

    private func overview(_ detail: AutomationRunDetailResponse) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(spacing: 12) {
                    RunMetricCard(
                        icon: "clock",
                        title: "开始时间",
                        value: formatDate(detail.run.startedAt ?? detail.run.createdAt),
                        tint: MyFundPalette.systemBlue
                    )
                    RunMetricCard(
                        icon: "flag.checkered",
                        title: "结束时间",
                        value: formatDate(detail.run.finishedAt),
                        tint: MyFundPalette.success
                    )
                    RunMetricCard(
                        icon: "checkmark.seal",
                        title: "报告质量",
                        value: qualityText(detail.run),
                        tint: qualityColor(detail.run.reportQualityBand)
                    )
                }

                if let pending = run.pending, !model.confirmationResolved {
                    runConfirmationCard(pending)
                } else if let message = model.confirmationMessage {
                    noticeCard(
                        icon: "checkmark.circle.fill",
                        title: "已确认",
                        message: message,
                        color: MyFundPalette.success
                    )
                }
                if let proposal = run.proposal, run.status == "waiting_proposal", !model.proposalResolved {
                    runProposalCard(proposal)
                } else if let message = model.proposalMessage {
                    noticeCard(
                        icon: "checkmark.circle.fill",
                        title: "提案已处理",
                        message: message,
                        color: MyFundPalette.success
                    )
                }
                if run.status == "waiting_user", run.taskID != nil {
                    runSupplementCard
                }
                if !detail.run.error.isEmpty {
                    noticeCard(icon: "xmark.octagon.fill", title: "执行失败", message: detail.run.error, color: MyFundPalette.marketUp)
                }
                if !detail.run.warning.isEmpty {
                    noticeCard(icon: "exclamationmark.triangle.fill", title: "运行提示", message: detail.run.warning, color: MyFundPalette.warning)
                    if run.taskID != nil {
                        scriptFixCard(warning: detail.run.warning)
                    }
                }

                runSection("报告预览", subtitle: detail.report.path) {
                    if detail.report.exists, !detail.report.excerpt.isEmpty {
                        MarkdownContentView(content: detail.report.excerpt)
                        if !detail.report.path.isEmpty {
                            HStack {
                                Spacer()
                                Button("完整预览", systemImage: "eye") {
                                    Task {
                                        await model.preview(
                                            path: detail.report.path,
                                            run: run,
                                            apiClient: environment.apiClient,
                                            preview: environment.isPreview
                                        )
                                    }
                                }
                                .buttonStyle(SecondaryActionButtonStyle())
                            }
                        }
                    } else if status.title == "执行中" {
                        HStack(spacing: 9) {
                            ProgressView().controlSize(.small)
                            Text("任务正在执行，完成后将在这里生成报告。")
                        }
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    } else {
                        Text("本次运行没有可预览的报告。")
                            .font(.system(size: 12.5))
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                }

                if run.taskID != nil {
                    automationFeedbackCard
                }

                runSection("运行产物", subtitle: "\(detail.artifacts.count) 个文件") {
                    if detail.artifacts.isEmpty {
                        Text("暂无产物")
                            .font(.system(size: 12.5))
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    } else {
                        VStack(spacing: 0) {
                            ForEach(Array(detail.artifacts.enumerated()), id: \.element.id) { index, artifact in
                                HStack(spacing: 11) {
                                    Image(systemName: artifact.path.lowercased().hasSuffix(".md") ? "doc.text" : "doc")
                                        .foregroundStyle(MyFundPalette.secondaryText)
                                        .frame(width: 22)
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text((artifact.path as NSString).lastPathComponent)
                                            .font(.system(size: 12.5, weight: .medium))
                                        Text([artifact.source, artifact.size.map(byteCount)].compactMap { $0 }.joined(separator: " · "))
                                            .font(.caption)
                                            .foregroundStyle(MyFundPalette.tertiaryText)
                                    }
                                    Spacer()
                                    Text(artifact.path)
                                        .font(.caption.monospaced())
                                        .foregroundStyle(MyFundPalette.tertiaryText)
                                        .lineLimit(1)
                                        .frame(maxWidth: 180, alignment: .trailing)
                                    Button("预览") {
                                        Task {
                                            await model.preview(
                                                path: artifact.path,
                                                run: run,
                                                apiClient: environment.apiClient,
                                                preview: environment.isPreview
                                            )
                                        }
                                    }
                                    .buttonStyle(.plain)
                                    .foregroundStyle(MyFundPalette.systemBlue)
                                    Button {
                                        openArtifact(artifact.path)
                                    } label: {
                                        Image(systemName: "arrow.up.right.square")
                                    }
                                    .buttonStyle(.plain)
                                    .help("在产物中打开")
                                }
                                .padding(.vertical, 9)
                                if index < detail.artifacts.count - 1 { Divider() }
                            }
                        }
                    }
                }

                if model.isLoadingPreview {
                    runSection("文件预览", subtitle: nil) {
                        HStack(spacing: 9) {
                            ProgressView().controlSize(.small)
                            Text("正在读取运行文件…")
                        }
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                    }
                } else if let error = model.previewError {
                    runSection("文件预览", subtitle: nil) {
                        ErrorBanner(message: error)
                    }
                } else if let file = model.previewFile {
                    runSection("文件预览", subtitle: file.path) {
                        preview(file)
                    }
                }
            }
            .padding(26)
        }
    }

    private func runConfirmationCard(_ pending: AutomationRunPending) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "questionmark.bubble.fill")
                    .font(.system(size: 18))
                    .foregroundStyle(MyFundPalette.warning)
                VStack(alignment: .leading, spacing: 3) {
                    Text("等待用户确认").font(.system(size: 14, weight: .bold))
                    Text(pending.question)
                        .font(.system(size: 13))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
            }

            if !pending.choices.isEmpty {
                HStack(spacing: 8) {
                    ForEach(pending.choices, id: \.self) { choice in
                        if confirmationAnswer == choice {
                            Button(choice) { confirmationAnswer = choice }
                                .buttonStyle(.borderedProminent)
                                .tint(MyFundPalette.action)
                        } else {
                            Button(choice) { confirmationAnswer = choice }
                                .buttonStyle(.bordered)
                        }
                    }
                }
            }

            if pending.allowsCustomAnswer {
                TextField("也可以输入自定义答案", text: $confirmationAnswer)
                    .textFieldStyle(.roundedBorder)
            }

            if let error = model.errorMessage {
                ErrorBanner(message: error)
            }

            HStack {
                Toggle("提交后重新执行", isOn: $rerunAfterConfirmation)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                Spacer()
                Button(model.isConfirming ? "提交中…" : "提交确认") {
                    Task {
                        await model.confirm(
                            run: run,
                            answer: confirmationAnswer,
                            rerun: rerunAfterConfirmation,
                            apiClient: environment.apiClient,
                            preview: environment.isPreview
                        )
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(model.isConfirming || confirmationAnswer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(16)
        .background(MyFundPalette.warning.opacity(0.07), in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.warning.opacity(0.24)) }
    }

    private func runProposalCard(_ proposal: AutomationRunProposal) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                Image(systemName: "wand.and.stars")
                    .font(.system(size: 18))
                    .foregroundStyle(MyFundPalette.systemBlue)
                VStack(alignment: .leading, spacing: 3) {
                    Text("任务优化提案").font(.system(size: 14, weight: .bold))
                    Text("本次运行建议调整自动化配置，确认后会更新现有任务。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
            }

            VStack(spacing: 0) {
                proposalRow("名称", proposal.name)
                Divider()
                proposalRow("类型", proposal.taskType)
                Divider()
                proposalRow("频率", proposalSchedule(proposal))
                if !proposal.symbols.isEmpty {
                    Divider()
                    proposalRow("标的", proposal.symbols.joined(separator: "、"))
                }
                if !proposal.description.isEmpty {
                    Divider()
                    proposalRow("说明", proposal.description)
                }
            }
            .background(MyFundPalette.surface.opacity(0.72), in: RoundedRectangle(cornerRadius: 10))
            .overlay { RoundedRectangle(cornerRadius: 10).stroke(MyFundPalette.separator) }

            if let error = model.errorMessage { ErrorBanner(message: error) }

            HStack {
                Spacer()
                Button("忽略") {
                    Task {
                        await model.resolveProposal(
                            run: run,
                            action: "ignore",
                            apiClient: environment.apiClient,
                            preview: environment.isPreview
                        )
                    }
                }
                .buttonStyle(SecondaryActionButtonStyle())
                .disabled(model.isResolvingProposal)
                Button(model.isResolvingProposal ? "处理中…" : "采纳提案") {
                    Task {
                        await model.resolveProposal(
                            run: run,
                            action: "apply",
                            apiClient: environment.apiClient,
                            preview: environment.isPreview
                        )
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(model.isResolvingProposal)
            }
        }
        .padding(16)
        .background(MyFundPalette.systemBlue.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.systemBlue.opacity(0.20)) }
    }

    private var runSupplementCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                Image(systemName: "text.badge.plus")
                    .font(.system(size: 17))
                    .foregroundStyle(MyFundPalette.systemBlue)
                VStack(alignment: .leading, spacing: 2) {
                    Text("给任务补充长期上下文").font(.system(size: 13.5, weight: .bold))
                    Text("补充内容会写入任务，后续调度与手动执行都会携带。")
                        .font(.system(size: 12))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                if !isShowingSupplement {
                    Button("补充说明") { isShowingSupplement = true }
                        .buttonStyle(SecondaryActionButtonStyle())
                }
            }

            if isShowingSupplement {
                TextEditor(text: $supplementText)
                    .font(.system(size: 12.5))
                    .scrollContentBackground(.hidden)
                    .padding(8)
                    .frame(minHeight: 82)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 9))
                    .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                    .onChange(of: supplementText) { _, value in
                        if value.count > 1_000 { supplementText = String(value.prefix(1_000)) }
                    }
                HStack {
                    Text("\(supplementText.count)/1000")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    Spacer()
                    Button("仅补充") { submitSupplement(rerun: false) }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(!canSubmitSupplement)
                    Button(model.isSupplementing ? "提交中…" : "补充并重新运行") { submitSupplement(rerun: true) }
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(!canSubmitSupplement)
                }
            }

            if let message = model.recoveryMessage {
                Label(message, systemImage: "checkmark.circle.fill")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(MyFundPalette.success)
            }
        }
        .padding(16)
        .background(MyFundPalette.secondarySurface.opacity(0.55), in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func scriptFixCard(warning: String) -> some View {
        HStack(spacing: 12) {
            Image(systemName: "wrench.and.screwdriver")
                .font(.system(size: 17))
                .foregroundStyle(MyFundPalette.warning)
            VStack(alignment: .leading, spacing: 3) {
                Text("按预警修复任务脚本").font(.system(size: 13, weight: .semibold))
                Text("仅调整脚本参数或管线引用，修复前会创建备份。")
                    .font(.system(size: 11.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            Spacer()
            if let message = model.recoveryMessage {
                Label(message, systemImage: "checkmark.circle.fill")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.success)
                    .lineLimit(2)
            }
            Button(model.isFixingScript ? "修复中…" : "修复脚本") { isConfirmingScriptFix = true }
                .buttonStyle(SecondaryActionButtonStyle())
                .disabled(model.isFixingScript || warning.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(14)
        .background(MyFundPalette.warning.opacity(0.05), in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.warning.opacity(0.18)) }
    }

    private var automationFeedbackCard: some View {
        VStack(alignment: .leading, spacing: 13) {
            if model.isLoadingFeedback {
                HStack(spacing: 9) {
                    ProgressView().controlSize(.small)
                    Text("正在读取你的报告反馈…")
                }
                .font(.system(size: 12.5))
                .foregroundStyle(MyFundPalette.secondaryText)
            } else if let feedback = model.feedback {
                HStack(alignment: .top, spacing: 11) {
                    Image(systemName: "checkmark.seal.fill")
                        .font(.system(size: 18))
                        .foregroundStyle(MyFundPalette.success)
                    VStack(alignment: .leading, spacing: 5) {
                        Text("反馈已保存").font(.system(size: 13.5, weight: .bold))
                        Text(feedbackSummary(feedback))
                            .font(.system(size: 12.5))
                            .foregroundStyle(MyFundPalette.secondaryText)
                        if !feedback.preferences.isEmpty {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(feedback.preferences, id: \.self) { preference in
                                        Text(preference)
                                            .font(.caption)
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 4)
                                            .background(MyFundPalette.success.opacity(0.09), in: Capsule())
                                    }
                                }
                            }
                        }
                    }
                    Spacer()
                }
            } else {
                HStack(alignment: .top) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("这份报告对你有帮助吗？").font(.system(size: 13.5, weight: .bold))
                        Text("评价和建议会用于改进这项自动化之后的报告。")
                            .font(.system(size: 12))
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    HStack(spacing: 7) {
                        feedbackRatingButton(title: "有用", image: "hand.thumbsup", value: true)
                        feedbackRatingButton(title: "无用", image: "hand.thumbsdown", value: false)
                    }
                }

                HStack(spacing: 10) {
                    TextField("补充一句建议，例如：以后重点展示现金流变化", text: $feedbackComment)
                        .textFieldStyle(.roundedBorder)
                        .onChange(of: feedbackComment) { _, value in
                            if value.count > 500 { feedbackComment = String(value.prefix(500)) }
                        }
                    Text("\(feedbackComment.count)/500")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    Button(model.isSubmittingFeedback ? "提交中…" : "提交") {
                        Task {
                            await model.submitFeedback(
                                run: run,
                                helpful: feedbackHelpful,
                                comment: feedbackComment,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(model.isSubmittingFeedback || (feedbackHelpful == nil && feedbackComment.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty))
                }
                if let error = model.feedbackError { ErrorBanner(message: error) }
            }
        }
        .padding(16)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func feedbackRatingButton(title: String, image: String, value: Bool) -> some View {
        let selected = feedbackHelpful == value
        return Button {
            feedbackHelpful = feedbackHelpful == value ? nil : value
        } label: {
            Label(title, systemImage: image)
                .font(.system(size: 12, weight: .semibold))
                .padding(.horizontal, 10)
                .frame(height: 30)
                .background(selected ? Color.primary : MyFundPalette.secondarySurface, in: Capsule())
                .foregroundStyle(selected ? Color.white : MyFundPalette.secondaryText)
        }
        .buttonStyle(.plain)
        .disabled(model.isSubmittingFeedback)
    }

    private func feedbackSummary(_ feedback: AutomationFeedbackItem) -> String {
        let rating = feedback.helpful.map { $0 ? "评价：有用" : "评价：无用" } ?? "未评分"
        return feedback.comment.isEmpty ? rating : "\(rating) · \(feedback.comment)"
    }

    private var canSubmitSupplement: Bool {
        let value = supplementText.trimmingCharacters(in: .whitespacesAndNewlines)
        return !value.isEmpty && value.count <= 1_000 && !model.isSupplementing
    }

    private func submitSupplement(rerun: Bool) {
        Task {
            if await model.supplement(
                run: run,
                content: supplementText,
                rerun: rerun,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            ) {
                supplementText = ""
                isShowingSupplement = false
            }
        }
    }

    private func proposalRow(_ title: String, _ value: String) -> some View {
        HStack(alignment: .top, spacing: 14) {
            Text(title)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(MyFundPalette.tertiaryText)
                .frame(width: 54, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(Color.primary)
                .textSelection(.enabled)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 13)
        .padding(.vertical, 10)
    }

    private func proposalSchedule(_ proposal: AutomationRunProposal) -> String {
        let schedule: String
        switch proposal.scheduleType {
        case "daily": schedule = "每天 \(proposal.scheduleValue)"
        case "weekly": schedule = "每周 \(proposal.scheduleValue)"
        case "interval": schedule = "每 \(proposal.scheduleValue)"
        case "cron": schedule = "cron \(proposal.scheduleValue)"
        case "none": schedule = "不自动执行"
        default: schedule = proposal.scheduleValue.isEmpty ? proposal.scheduleType : proposal.scheduleValue
        }
        return proposal.timezone.isEmpty ? schedule : "\(schedule) · \(proposal.timezone)"
    }

    private func trace(_ detail: AutomationRunDetailResponse) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                runSection("任务提示词", subtitle: nil) {
                    Text(detail.orchestrator.input.taskPrompt.isEmpty ? "未记录提示词" : detail.orchestrator.input.taskPrompt)
                        .font(.system(size: 12.5))
                        .lineSpacing(4)
                        .textSelection(.enabled)
                }

                jsonSection("执行计划", value: detail.orchestrator.input.plan)
                jsonSection("编排结论", value: detail.orchestrator.output.verdict)
                jsonSection("收尾结果", value: detail.orchestrator.output.finalization)

                HStack(spacing: 12) {
                    RunMetricCard(icon: "person.2", title: "子任务", value: "\(detail.children.count)", tint: MyFundPalette.systemBlue)
                    RunMetricCard(icon: "switch.2", title: "质量闸门", value: "\(detail.gates.count)", tint: MyFundPalette.warning)
                    RunMetricCard(icon: "doc.on.doc", title: "产物", value: "\(detail.artifacts.count)", tint: MyFundPalette.success)
                }

                if !detail.children.isEmpty { jsonSection("子任务记录", value: .array(detail.children)) }
                if !detail.gates.isEmpty { jsonSection("闸门记录", value: .array(detail.gates)) }
            }
            .padding(26)
        }
    }

    private func jsonSection(_ title: String, value: JSONValue) -> some View {
        runSection(title, subtitle: nil) {
            if value.isEmptyContainer {
                Text("暂无数据")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MyFundPalette.tertiaryText)
            } else {
                ScrollView(.horizontal) {
                    Text(value.prettyPrinted)
                        .font(.system(size: 11.5, design: .monospaced))
                        .textSelection(.enabled)
                }
            }
        }
    }

    private func noticeCard(icon: String, title: String, message: String, color: Color) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 16))
                .foregroundStyle(color)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.system(size: 13, weight: .semibold))
                Text(message)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
        }
        .padding(15)
        .background(color.opacity(0.07), in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(color.opacity(0.16)) }
    }

    private func runSection<Content: View>(_ title: String, subtitle: String?, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text(title).font(.system(size: 14, weight: .bold))
                Spacer()
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .lineLimit(1)
                }
            }
            content()
        }
        .padding(17)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private var status: (title: String, color: Color) {
        let value = model.detail?.run.status ?? run.status
        switch value {
        case "success", "completed", "done": return ("已完成", MyFundPalette.success)
        case "running", "executing": return ("执行中", MyFundPalette.systemBlue)
        case "waiting_user", "pending": return ("待确认", MyFundPalette.warning)
        case "waiting_proposal": return ("待批准", MyFundPalette.warning)
        case "failed", "error": return ("失败", MyFundPalette.marketUp)
        default: return (value, MyFundPalette.secondaryText)
        }
    }

    private var triggerTitle: String {
        switch run.trigger {
        case "manual": "手动执行"
        case "scheduler", "cron": "计划调度"
        case "poll": "持续监听"
        default: run.trigger ?? "自动执行"
        }
    }

    private func formatDate(_ value: String?) -> String {
        guard let value, !value.isEmpty else { return "—" }
        return value.replacingOccurrences(of: "T", with: " ").split(separator: "+").first.map(String.init) ?? value
    }

    private func qualityText(_ run: AutomationRunDetailSummary) -> String {
        guard let band = run.reportQualityBand else { return "—" }
        guard let score = run.reportQualityScore else { return band }
        return "\(band) · \(Int((score * 100).rounded()))"
    }

    private func qualityColor(_ band: String?) -> Color {
        switch band?.uppercased() {
        case "A": MyFundPalette.success
        case "B": MyFundPalette.systemBlue
        case "C": MyFundPalette.warning
        default: MyFundPalette.secondaryText
        }
    }

    private func byteCount(_ value: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(value), countStyle: .file)
    }

    @ViewBuilder
    private func preview(_ file: AutomationRunFile) -> some View {
        let ext = (file.path as NSString).pathExtension.lowercased()
        if ["html", "htm"].contains(ext) {
            SecureHTMLArtifactView(html: file.content)
                .frame(minHeight: 360)
                .clipShape(RoundedRectangle(cornerRadius: 9))
                .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
        } else if ["md", "markdown"].contains(ext) {
            MarkdownContentView(content: file.content)
        } else {
            ScrollView([.horizontal, .vertical]) {
                Text(file.content)
                    .font(.system(size: 11.5, design: .monospaced))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(13)
            }
            .frame(minHeight: 180, maxHeight: 360)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
        }
    }

    private var preferredArtifactPath: String? {
        let value = model.detail?.run.outputPath ?? run.outputPath
        return value?.isEmpty == false ? value : model.detail?.artifacts.first?.path
    }

    private func openArtifact(_ path: String) {
        dismiss()
        DispatchQueue.main.async { onOpenArtifact(path) }
    }
}

private struct RunMetricCard: View {
    let icon: String
    let title: String
    let value: String
    let tint: Color

    var body: some View {
        HStack(spacing: 11) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(tint)
                .frame(width: 32, height: 32)
                .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.tertiaryText)
                Text(value)
                    .font(.system(size: 12.5, weight: .semibold))
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .frame(maxWidth: .infinity, minHeight: 62)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 11))
        .overlay { RoundedRectangle(cornerRadius: 11).stroke(MyFundPalette.separator) }
    }
}
