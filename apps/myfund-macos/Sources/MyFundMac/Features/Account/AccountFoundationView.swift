import AppKit
import SwiftUI
import UniformTypeIdentifiers

enum AccountSection: String, Identifiable {
    case profile
    case points

    var id: String { rawValue }
}

struct AccountFoundationView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var environment: AppEnvironment
    @EnvironmentObject private var authSession: AuthSession
    @StateObject private var model = AccountViewModel()
    @State private var section: AccountSection
    @State private var showingRecharge = false
    @State private var showingEmailChange = false

    init(initialSection: AccountSection = .profile) {
        _section = State(initialValue: initialSection)
    }

    var body: some View {
        HStack(spacing: 0) {
            accountSidebar
            Divider()
            Group {
                if model.isLoading && model.summary == nil {
                    LoadingOverlay(title: "正在读取个人中心…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if section == .profile {
                    profileContent
                } else {
                    pointsContent
                }
            }
            .background(MyFundPalette.appBackground)
        }
        .frame(width: 1060, height: 740)
        .task {
            await model.load(
                currentProfile: authSession.user,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
        }
        .alert("密码已更新", isPresented: reauthenticationBinding) {
            Button("重新登录") {
                model.requiresReauthentication = false
                dismiss()
                authSession.signOut()
            }
        } message: {
            Text("为保护账户安全，修改密码后当前登录已失效。")
        }
        .sheet(isPresented: $showingRecharge, onDismiss: {
            Task {
                await model.load(
                    currentProfile: authSession.user,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
            }
        }) {
            RechargeCheckoutSheet(username: authSession.user?.username ?? authSession.user?.email ?? "")
        }
        .sheet(isPresented: $showingEmailChange) {
            EmailChangeSheet(model: model)
        }
    }

    private var accountSidebar: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { dismiss() } label: {
                Label("返回 App", systemImage: "chevron.left")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            .buttonStyle(.plain)
            .padding(.bottom, 30)

            Text("个人中心")
                .font(MyFundTypography.sheetTitle)
                .padding(.horizontal, 10)
                .padding(.bottom, 20)

            accountNavigationButton(.profile, title: "账户", icon: "person.crop.circle")
            accountNavigationButton(.points, title: "点数", icon: "sparkles")

            Spacer()

            HStack(spacing: 10) {
                Text("语言")
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)
                Spacer()
                Picker("语言", selection: languageBinding) {
                    Text("中文").tag("zh")
                    Text("English").tag("en")
                }
                .labelsHidden()
                .frame(width: 92)
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 14)

            Divider().padding(.bottom, 16)
            HStack(spacing: 10) {
                UserAvatarView(profile: authSession.user, size: 38)
                VStack(alignment: .leading, spacing: 2) {
                    Text(authSession.user?.resolvedDisplayName ?? "myfund")
                        .font(.system(size: 12.5, weight: .semibold))
                    Text(authSession.user?.email ?? authSession.user?.username ?? "")
                        .font(.caption2)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .lineLimit(1)
                }
            }
        }
        .padding(22)
        .frame(width: 210)
        .background(MyFundPalette.sidebarBackground)
    }

    private func accountNavigationButton(_ value: AccountSection, title: String, icon: String) -> some View {
        Button { section = value } label: {
            HStack(spacing: 12) {
                Image(systemName: icon).frame(width: 18)
                Text(title).font(.system(size: 13.5, weight: .semibold))
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.caption2)
                    .foregroundStyle(MyFundPalette.tertiaryText)
            }
            .padding(.horizontal, 13)
            .frame(height: 44)
            .background(section == value ? MyFundPalette.selectedSurface : .clear, in: RoundedRectangle(cornerRadius: 9))
        }
        .buttonStyle(.plain)
    }

    private var languageBinding: Binding<String> {
        Binding(
            get: { model.language },
            set: { value in
                guard value != model.language else { return }
                model.language = value
                Task {
                    if let profile = await model.saveLanguage(
                        apiClient: environment.apiClient,
                        preview: environment.isPreview
                    ) {
                        authSession.applyProfile(profile)
                    }
                }
            }
        )
    }

    private var profileContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                accountHeader(title: "账户", subtitle: "管理个人资料、头像和显示时区。")
                feedback

                SurfaceCard {
                    VStack(alignment: .leading, spacing: 20) {
                        Text("头像")
                            .font(MyFundTypography.cardTitle)

                        HStack(alignment: .top, spacing: 22) {
                            avatarPreview

                            VStack(alignment: .leading, spacing: 14) {
                                Picker("头像类型", selection: $model.avatarType) {
                                    Text("文字头像").tag("text")
                                    Text("图片头像").tag("image")
                                }
                                .pickerStyle(.segmented)
                                .frame(width: 205)

                                if model.avatarType == "text" {
                                    labeledField("文字头像", text: $model.avatarText, prompt: "最多 2 个字符")
                                        .frame(maxWidth: 300)
                                    VStack(alignment: .leading, spacing: 8) {
                                        Text("背景色")
                                            .font(.system(size: 11.5, weight: .semibold))
                                            .foregroundStyle(MyFundPalette.secondaryText)
                                        HStack(spacing: 9) {
                                            ForEach(Self.avatarColors, id: \.self) { color in
                                                Button { model.avatarColor = color } label: {
                                                    Circle()
                                                        .fill(Color(hexString: color))
                                                        .frame(width: 24, height: 24)
                                                        .overlay {
                                                            Circle().stroke(.primary.opacity(model.avatarColor == color ? 0.72 : 0.12), lineWidth: model.avatarColor == color ? 3 : 1)
                                                        }
                                                    }
                                                .buttonStyle(.plain)
                                                .accessibilityLabel("头像颜色 \(color)")
                                            }
                                        }
                                    }
                                } else {
                                    Button(model.isAvatarUploading ? "正在上传…" : (model.avatarImageData == nil ? "上传图片" : "更换图片")) {
                                        pickAvatarImage()
                                    }
                                    .buttonStyle(SecondaryActionButtonStyle())
                                    .disabled(model.isAvatarUploading)
                                    Text("支持 PNG、JPEG、WebP，文件不超过 5MB。")
                                        .font(.caption)
                                        .foregroundStyle(MyFundPalette.tertiaryText)
                                }
                            }
                            Spacer()
                        }

                        Divider()

                        HStack(spacing: 18) {
                            labeledField("称呼", text: $model.displayName, prompt: "你的称呼")
                            VStack(alignment: .leading, spacing: 7) {
                                HStack {
                                    Text("电子邮件")
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(MyFundPalette.secondaryText)
                                    Spacer()
                                    Button("更改") {
                                        model.beginEmailChange()
                                        showingEmailChange = true
                                    }
                                    .buttonStyle(.plain)
                                    .font(.system(size: 11.5, weight: .semibold))
                                }
                                Text(authSession.user?.email ?? "—")
                                    .font(.system(size: 13))
                                    .foregroundStyle(MyFundPalette.secondaryText)
                                    .padding(.horizontal, 12)
                                    .frame(maxWidth: .infinity, minHeight: 40, alignment: .leading)
                                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                                    .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
                            }
                        }

                        HStack {
                            Spacer()
                            Button(model.isSaving ? "正在保存…" : "保存个人资料") {
                                Task {
                                    if let profile = await model.save(
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    ) {
                                        authSession.applyProfile(profile)
                                    }
                                }
                            }
                            .buttonStyle(PrimaryActionButtonStyle())
                            .disabled(model.isSaving)
                        }
                    }
                }

                SurfaceCard {
                    VStack(alignment: .leading, spacing: 15) {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 5) {
                                Text("时区")
                                    .font(MyFundTypography.cardTitle)
                                Text("用于自动化调度、运行记录与报告时间展示。")
                                    .font(.caption)
                                    .foregroundStyle(MyFundPalette.secondaryText)
                            }
                            Spacer()
                            Button(model.isSaving ? "正在保存…" : "保存") {
                                Task {
                                    if let profile = await model.saveTimezone(
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    ) {
                                        authSession.applyProfile(profile)
                                    }
                                }
                            }
                            .buttonStyle(PrimaryActionButtonStyle())
                            .disabled(model.isSaving)
                        }
                        Picker("时区", selection: $model.timezone) {
                            ForEach(Self.timezones, id: \.self) { Text($0).tag($0) }
                        }
                        .labelsHidden()
                        .frame(maxWidth: .infinity)
                    }
                }

                SurfaceCard {
                    VStack(alignment: .leading, spacing: 16) {
                        VStack(alignment: .leading, spacing: 5) {
                            Text(model.hasPassword ? "更改密码" : "设置密码")
                                .font(MyFundTypography.cardTitle)
                            Text(model.hasPassword ? "更新后其他登录会话将失效，你需要重新登录。" : "设置后即可使用邮箱与密码登录。")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.secondaryText)
                        }

                        HStack(alignment: .top, spacing: 14) {
                            if model.hasPassword {
                                secureField("当前密码", text: $model.oldPassword, prompt: "输入当前密码")
                            }
                            secureField("新密码", text: $model.newPassword, prompt: "至少 8 位")
                            secureField("确认新密码", text: $model.confirmedPassword, prompt: "再次输入")
                        }

                        HStack {
                            Label("至少 8 位，同时包含字母与数字", systemImage: "lock.shield")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                            Spacer()
                            Button(model.isPasswordSaving ? "正在更新…" : (model.hasPassword ? "更新密码" : "设置密码")) {
                                Task {
                                    await model.updatePassword(
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    )
                                }
                            }
                            .buttonStyle(SecondaryActionButtonStyle())
                            .disabled(model.isPasswordSaving)
                        }
                    }
                }

                SurfaceCard {
                    VStack(alignment: .leading, spacing: 14) {
                        Text("关联账户")
                            .font(MyFundTypography.cardTitle)
                        HStack(spacing: 13) {
                            Text("G")
                                .font(.system(size: 15, weight: .bold))
                                .frame(width: 36, height: 36)
                                .background(MyFundPalette.secondarySurface, in: Circle())
                                .overlay { Circle().stroke(MyFundPalette.separator) }
                            VStack(alignment: .leading, spacing: 3) {
                                Text("Google")
                                    .font(.system(size: 13.5, weight: .semibold))
                                Text(authSession.user?.googleSub == nil ? "尚未绑定" : "已关联到当前 myfund 账户")
                                    .font(.caption)
                                    .foregroundStyle(MyFundPalette.secondaryText)
                            }
                            Spacer()
                            StatusPill(
                                title: authSession.user?.googleSub == nil ? "未绑定" : "已绑定",
                                color: authSession.user?.googleSub == nil ? MyFundPalette.secondaryText : MyFundPalette.success
                            )
                        }
                        Divider()
                        Text("Google 登录绑定由 Web 授权流程管理；Mac 端会同步显示最新关联状态。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                    }
                }
            }
            .padding(30)
        }
    }

    @ViewBuilder
    private var avatarPreview: some View {
        if model.avatarType == "image",
           let data = model.avatarImageData,
           let image = NSImage(data: data) {
            Image(nsImage: image)
                .resizable()
                .scaledToFill()
                .frame(width: 82, height: 82)
                .clipShape(Circle())
                .overlay { Circle().stroke(MyFundPalette.separator) }
        } else {
            Text(String(model.avatarText.prefix(2)).uppercased())
                .font(.system(size: 22, weight: .bold))
                .foregroundStyle(.white)
                .frame(width: 82, height: 82)
                .background(Color(hexString: model.avatarColor), in: Circle())
        }
    }

    private func pickAvatarImage() {
        let panel = NSOpenPanel()
        panel.title = "选择头像图片"
        panel.prompt = "上传"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowedContentTypes = ["png", "jpg", "jpeg", "webp"].compactMap { UTType(filenameExtension: $0) }
        panel.begin { response in
            guard response == .OK, let url = panel.url else { return }
            Task {
                let scoped = url.startAccessingSecurityScopedResource()
                defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                if let profile = await model.uploadAvatar(
                    fileURL: url,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                ) {
                    authSession.applyProfile(profile)
                }
            }
        }
    }

    private var pointsContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                HStack(alignment: .top) {
                    accountHeader(title: "点数", subtitle: "查看点数余额、入账和消耗明细。")
                    Spacer()
                    Button("充值") { showingRecharge = true }
                        .buttonStyle(PrimaryActionButtonStyle())
                }
                feedback

                if let summary = model.summary {
                    VStack(alignment: .leading, spacing: 20) {
                        Text("剩余点数")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(.white.opacity(0.66))
                        Text(summary.balance.formatted())
                            .font(.system(size: 42, weight: .bold))
                            .foregroundStyle(.white)
                            .tracking(-1)
                        HStack(spacing: 12) {
                            pointsMetric("累计赠送", summary.totalGranted)
                            pointsMetric("充值入账", summary.rechargeTotal)
                            pointsMetric("累计消耗", summary.totalConsumed)
                        }
                    }
                    .padding(24)
                    .background(
                        LinearGradient(colors: [Color.black.opacity(0.94), Color.black.opacity(0.76)], startPoint: .topLeading, endPoint: .bottomTrailing),
                        in: RoundedRectangle(cornerRadius: 13)
                    )
                }

                transactionSection(title: "账单", subtitle: "充值和管理员调整产生的入账记录。", items: model.billingTransactions, billing: true)
                transactionFilters
                transactionSection(
                    title: "消耗明细",
                    subtitle: "第 \(model.transactionPage) 页 · 共 \(model.totalTransactions) 条点数变化。",
                    items: model.consumptionTransactions,
                    billing: false
                )
                HStack(spacing: 12) {
                    Spacer()
                    Button("上一页") {
                        Task {
                            await model.queryTransactions(
                                page: model.transactionPage - 1,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    }
                    .disabled(model.transactionPage <= 1 || model.isTransactionLoading)
                    Text("第 \(model.transactionPage) / \(model.transactionPageCount) 页")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(MyFundPalette.secondaryText)
                    Button("下一页") {
                        Task {
                            await model.queryTransactions(
                                page: model.transactionPage + 1,
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    }
                    .disabled(model.transactionPage >= model.transactionPageCount || model.isTransactionLoading)
                }
                .buttonStyle(SecondaryActionButtonStyle())
            }
            .padding(30)
        }
    }

    private var transactionFilters: some View {
        SurfaceCard {
            VStack(alignment: .leading, spacing: 13) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("筛选点数流水")
                            .font(.system(size: 14, weight: .bold))
                        Text("按类型、日期和点数范围查找记录。")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }
                    Spacer()
                    if model.isTransactionLoading { ProgressView().controlSize(.small) }
                }

                HStack(alignment: .bottom, spacing: 10) {
                    compactFilterLabel("类型") {
                        Picker("类型", selection: $model.transactionType) {
                            Text("全部类型").tag("")
                            Text("消耗").tag("consume")
                            Text("赠送").tag("grant")
                            Text("管理员调整").tag("admin_adjust")
                        }
                        .labelsHidden()
                        .frame(width: 122)
                    }
                    compactFilterField("日期起", text: $model.transactionDateFrom, prompt: "YYYY-MM-DD", width: 116)
                    compactFilterField("日期止", text: $model.transactionDateTo, prompt: "YYYY-MM-DD", width: 116)
                    compactFilterField("最小点数", text: $model.transactionMinPoints, prompt: "0", width: 88)
                    compactFilterField("最大点数", text: $model.transactionMaxPoints, prompt: "不限", width: 88)
                    Button("查询") {
                        Task {
                            await model.queryTransactions(
                                apiClient: environment.apiClient,
                                preview: environment.isPreview
                            )
                        }
                    }
                    .buttonStyle(SecondaryActionButtonStyle())
                    .disabled(model.isTransactionLoading)
                }
            }
        }
    }

    private func compactFilterLabel<Content: View>(
        _ title: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            content()
        }
    }

    private func compactFilterField(
        _ title: String,
        text: Binding<String>,
        prompt: String,
        width: CGFloat
    ) -> some View {
        compactFilterLabel(title) {
            TextField(prompt, text: text)
                .textFieldStyle(.plain)
                .padding(.horizontal, 9)
                .frame(width: width, height: 34)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
                .overlay { RoundedRectangle(cornerRadius: 7).stroke(MyFundPalette.separator) }
        }
    }

    private func accountHeader(title: String, subtitle: String) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .font(MyFundTypography.pageTitle)
                .tracking(-0.45)
            Text(subtitle)
                .font(.system(size: 13.5))
                .foregroundStyle(MyFundPalette.secondaryText)
        }
    }

    @ViewBuilder
    private var feedback: some View {
        if let error = model.errorMessage {
            ErrorBanner(message: error)
        } else if let message = model.statusMessage {
            HStack(spacing: 9) {
                Image(systemName: "checkmark.circle.fill")
                Text(message)
                Spacer()
            }
            .font(.system(size: 12.5, weight: .medium))
            .foregroundStyle(MyFundPalette.success)
            .padding(.horizontal, 14)
            .frame(minHeight: 40)
            .background(MyFundPalette.success.opacity(0.07), in: RoundedRectangle(cornerRadius: 9))
        }
    }

    private func labeledField(_ label: String, text: Binding<String>, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(label)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: text)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .frame(minHeight: 40)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity)
    }

    private func secureField(_ label: String, text: Binding<String>, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(label)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(MyFundPalette.secondaryText)
            SecureField(prompt, text: text)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .frame(minHeight: 40)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity)
    }

    private var reauthenticationBinding: Binding<Bool> {
        Binding(
            get: { model.requiresReauthentication },
            set: { model.requiresReauthentication = $0 }
        )
    }

    private func pointsMetric(_ title: String, _ value: Int) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.caption).foregroundStyle(.white.opacity(0.58))
            Text(value.formatted()).font(.system(size: 17, weight: .bold)).foregroundStyle(.white)
        }
        .padding(15)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 9))
        .overlay { RoundedRectangle(cornerRadius: 9).stroke(.white.opacity(0.16)) }
    }

    private func transactionSection(
        title: String,
        subtitle: String,
        items: [PointsTransaction],
        billing: Bool
    ) -> some View {
        VStack(alignment: .leading, spacing: 15) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(MyFundTypography.cardTitle)
                Text(subtitle).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            }

            if items.isEmpty {
                Text(billing ? "暂无充值入账记录" : "暂无点数消耗记录")
                    .font(.system(size: 13))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .frame(maxWidth: .infinity, minHeight: 92)
            } else {
                VStack(spacing: 0) {
                    transactionHeader(billing: billing)
                    Divider()
                    ForEach(items) { item in
                        transactionRow(item, billing: billing)
                        if item.id != items.last?.id { Divider() }
                    }
                }
            }
        }
        .padding(18)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
    }

    private func transactionHeader(billing: Bool) -> some View {
        HStack(spacing: 12) {
            Text("时间").frame(width: 145, alignment: .leading)
            Text("类型").frame(width: 90, alignment: .leading)
            if !billing {
                Text("模型").frame(width: 95, alignment: .leading)
                Text("输入 / 输出 token").frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text("备注").frame(maxWidth: .infinity, alignment: .leading)
            }
            Text("点数").frame(width: 70, alignment: .trailing)
        }
        .font(.caption.weight(.medium))
        .foregroundStyle(MyFundPalette.tertiaryText)
        .frame(height: 34)
    }

    private func transactionRow(_ item: PointsTransaction, billing: Bool) -> some View {
        HStack(spacing: 12) {
            Text(item.createdAt).frame(width: 145, alignment: .leading)
            Text(transactionType(item.type)).frame(width: 90, alignment: .leading)
            if !billing {
                Text(item.modelKey ?? "—").frame(width: 95, alignment: .leading)
                Text("\((item.tokensInput ?? 0).formatted()) / \((item.tokensOutput ?? 0).formatted())")
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text(item.note ?? "—").frame(maxWidth: .infinity, alignment: .leading)
            }
            Text("\(item.delta > 0 ? "+" : "")\(item.delta.formatted())")
                .fontWeight(.semibold)
                .foregroundStyle(item.delta >= 0 ? MyFundPalette.success : MyFundPalette.marketUp)
                .frame(width: 70, alignment: .trailing)
        }
        .font(.system(size: 12.5))
        .frame(height: 44)
    }

    private func transactionType(_ type: String) -> String {
        switch type {
        case "grant": "赠送"
        case "consume": "消耗"
        case "admin_adjust": "管理员调整"
        default: type
        }
    }

    private static let avatarColors = ["#111111", "#5B5BD6", "#0C7C86", "#B45309", "#B42318", "#8B5CF6", "#047857", "#DB2777"]
    private static let timezones = ["Asia/Shanghai", "Asia/Hong_Kong", "Asia/Tokyo", "Europe/London", "America/New_York", "America/Los_Angeles"]
}

private struct EmailChangeSheet: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var environment: AppEnvironment
    @EnvironmentObject private var authSession: AuthSession
    @ObservedObject var model: AccountViewModel
    @State private var captchaID = ""
    @State private var captchaText = ""
    @State private var captchaRevision = 0

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 5) {
                    Text("更改登录邮箱")
                        .font(MyFundTypography.sheetTitle)
                    Text(model.emailChangeStep == 1 ? "验证新邮箱并发送验证码" : "输入发送到新邮箱的验证码")
                        .font(.system(size: 13))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark").frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭")
            }
            .padding(24)

            Divider()

            VStack(alignment: .leading, spacing: 18) {
                stepIndicator

                if let error = model.errorMessage ?? authSession.errorMessage {
                    ErrorBanner(message: error)
                }

                if model.emailChangeStep == 1 {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("新邮箱地址")
                            .font(.system(size: 12.5, weight: .semibold))
                        TextField("name@example.com", text: $model.pendingEmail)
                            .textContentType(.emailAddress)
                            .textFieldStyle(.plain)
                            .padding(.horizontal, 12)
                            .frame(height: 42)
                            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                            .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                    }

                    CaptchaInputView(captchaID: $captchaID, captchaText: $captchaText)
                        .id(captchaRevision)

                    HStack {
                        Text("当前邮箱：\(model.currentEmail.isEmpty ? "—" : model.currentEmail)")
                            .font(.caption)
                            .foregroundStyle(MyFundPalette.tertiaryText)
                        Spacer()
                        Button(model.isEmailChanging ? "正在发送…" : "发送验证码") {
                            requestCode()
                        }
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(model.isEmailChanging)
                    }
                } else {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("邮箱验证码")
                            .font(.system(size: 12.5, weight: .semibold))
                        TextField("输入 6–8 位数字验证码", text: $model.emailVerificationCode)
                            .textFieldStyle(.plain)
                            .font(.system(size: 15, weight: .medium, design: .monospaced))
                            .padding(.horizontal, 12)
                            .frame(height: 42)
                            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                            .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                            .onChange(of: model.emailVerificationCode) { _, value in
                                model.emailVerificationCode = AuthInputValidator.normalizedCode(value)
                            }
                    }

                    HStack(spacing: 8) {
                        Image(systemName: "envelope.badge")
                        Text("验证码已发送至 \(model.pendingEmail)")
                    }
                    .font(.caption)
                    .foregroundStyle(MyFundPalette.secondaryText)

                    HStack {
                        Button("返回修改邮箱") { model.returnToEmailEntry() }
                            .buttonStyle(SecondaryActionButtonStyle())
                        Spacer()
                        Button(model.isEmailChanging ? "正在验证…" : "确认更改") {
                            verifyCode()
                        }
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(model.isEmailChanging)
                    }
                }
            }
            .padding(24)
        }
        .frame(width: 520)
        .background(MyFundPalette.appBackground)
        .onAppear { authSession.errorMessage = nil }
        .onDisappear { authSession.errorMessage = nil }
    }

    private var stepIndicator: some View {
        HStack(spacing: 10) {
            stepBadge(1, title: "验证新邮箱")
            Rectangle()
                .fill(model.emailChangeStep == 2 ? MyFundPalette.action : MyFundPalette.separator)
                .frame(height: 1)
            stepBadge(2, title: "确认验证码")
        }
    }

    private func stepBadge(_ value: Int, title: String) -> some View {
        HStack(spacing: 7) {
            Text(String(value))
                .font(.caption2.weight(.bold))
                .foregroundStyle(model.emailChangeStep >= value ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .frame(width: 22, height: 22)
                .background(model.emailChangeStep >= value ? MyFundPalette.action : MyFundPalette.secondarySurface, in: Circle())
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(model.emailChangeStep >= value ? Color.primary : MyFundPalette.secondaryText)
        }
    }

    private func requestCode() {
        authSession.errorMessage = nil
        Task {
            let sent = await model.requestEmailChange(
                captchaID: captchaID,
                captchaText: captchaText,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
            if !sent { captchaRevision += 1 }
        }
    }

    private func verifyCode() {
        Task {
            if let profile = await model.verifyEmailChange(
                apiClient: environment.apiClient,
                preview: environment.isPreview
            ) {
                authSession.applyProfile(profile)
                dismiss()
            }
        }
    }
}

private struct RechargeCheckoutSheet: View {
    @Environment(\.dismiss) private var dismiss
    let username: String

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack {
                VStack(alignment: .leading, spacing: 5) {
                    Text("选择充值金额")
                        .font(MyFundTypography.sheetTitle)
                    Text("支付完成后点数自动到账")
                        .font(.system(size: 13))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark").frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("关闭")
            }

            HStack(spacing: 12) {
                ForEach(RechargeCheckout.tiers, id: \.self) { yuan in
                    if let url = RechargeCheckout.url(username: username, yuan: yuan) {
                        Link(destination: url) {
                            VStack(alignment: .leading, spacing: 8) {
                                Text("\(yuan) 元")
                                    .font(.system(size: 18, weight: .bold))
                                Text("\(RechargeCheckout.points(for: yuan).formatted()) 点")
                                    .font(.system(size: 12.5, weight: .medium))
                                    .foregroundStyle(MyFundPalette.secondaryText)
                                Spacer()
                                Label("打开收银台", systemImage: "arrow.up.right.square")
                                    .font(.caption.weight(.semibold))
                            }
                            .foregroundStyle(.primary)
                            .padding(16)
                            .frame(maxWidth: .infinity, minHeight: 126, alignment: .leading)
                            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
                            .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            HStack(spacing: 8) {
                Image(systemName: "lock.shield")
                Text("收银台将在默认浏览器中打开；请在完成支付后返回并重新进入点数页查看余额。")
            }
            .font(.caption)
            .foregroundStyle(MyFundPalette.tertiaryText)
        }
        .padding(26)
        .frame(width: 590)
        .background(MyFundPalette.appBackground)
    }
}

private extension Color {
    init(hexString: String) {
        let normalized = hexString.trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
        let value = UInt64(normalized, radix: 16) ?? 0x111111
        self.init(
            red: Double((value >> 16) & 0xFF) / 255,
            green: Double((value >> 8) & 0xFF) / 255,
            blue: Double(value & 0xFF) / 255
        )
    }
}
