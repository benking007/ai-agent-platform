import AppKit
import SwiftUI

enum AuthInputValidator {
    static func isValidEmail(_ value: String) -> Bool {
        let value = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let at = value.firstIndex(of: "@"), at != value.startIndex else { return false }
        let domain = value[value.index(after: at)...]
        return domain.contains(".") && !value.contains(where: \.isWhitespace)
    }

    static func isValidPassword(_ value: String) -> Bool {
        value.count >= 8 && value.contains(where: \.isLetter) && value.contains(where: \.isNumber)
    }

    static func normalizedCode(_ value: String) -> String {
        String(value.filter(\.isNumber).prefix(8))
    }
}

struct RegistrationView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var authSession: AuthSession
    @State private var step = 1
    @State private var email = ""
    @State private var password = ""
    @State private var passwordConfirm = ""
    @State private var captchaID = ""
    @State private var captchaText = ""
    @State private var captchaRevision = 0
    @State private var emailCode = ""
    @State private var registerToken = ""
    @State private var isSubmitting = false
    @State private var localError: String?

    var body: some View {
        AuthFlowContainer(
            title: step == 1 ? "创建 myfund 账户" : "验证邮箱",
            subtitle: step == 1 ? "注册后即可在 Web 与 Mac 之间同步数据。" : "8 位验证码已发送至 \(email)",
            dismiss: { dismiss() }
        ) {
            if step == 1 { registrationForm } else { verificationForm }
        }
        .onDisappear { authSession.errorMessage = nil }
    }

    private var registrationForm: some View {
        VStack(alignment: .leading, spacing: 14) {
            AuthFieldLabel("邮箱")
            TextField("name@example.com", text: $email)
                .textContentType(.emailAddress)
                .authTextField()

            AuthFieldLabel("密码")
            SecureField("至少 8 位，包含字母和数字", text: $password)
                .textContentType(.newPassword)
                .authTextField()

            AuthFieldLabel("确认密码")
            SecureField("再输入一次", text: $passwordConfirm)
                .textContentType(.newPassword)
                .authTextField()

            CaptchaInputView(captchaID: $captchaID, captchaText: $captchaText)
                .environmentObject(authSession)
                .id(captchaRevision)

            errorView

            Button(isSubmitting ? "正在发送验证码…" : "下一步") { beginRegistration() }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(isSubmitting)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .keyboardShortcut(.defaultAction)
        }
    }

    private var verificationForm: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("验证码 5 分钟内有效", systemImage: "envelope.badge")
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
            AuthFieldLabel("邮箱验证码")
            TextField("8 位数字", text: $emailCode)
                .textContentType(.oneTimeCode)
                .authTextField()
                .onChange(of: emailCode) { _, value in emailCode = AuthInputValidator.normalizedCode(value) }

            errorView

            HStack {
                Button("返回修改") {
                    step = 1
                    emailCode = ""
                    localError = nil
                    authSession.errorMessage = nil
                    captchaRevision += 1
                }
                .buttonStyle(SecondaryActionButtonStyle())
                Spacer()
                Button(isSubmitting ? "正在验证…" : "验证并注册") { verifyRegistration() }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSubmitting || emailCode.count != 8)
                    .keyboardShortcut(.defaultAction)
            }
        }
    }

    @ViewBuilder private var errorView: some View {
        if let message = localError ?? authSession.errorMessage, !message.isEmpty {
            Label(message, systemImage: "exclamationmark.triangle.fill")
                .font(.caption)
                .foregroundStyle(MyFundPalette.marketUp)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func beginRegistration() {
        localError = nil
        authSession.errorMessage = nil
        guard AuthInputValidator.isValidEmail(email) else { localError = "请输入有效的邮箱地址"; return }
        guard AuthInputValidator.isValidPassword(password) else { localError = "密码至少 8 位，且需包含字母和数字"; return }
        guard password == passwordConfirm else { localError = "两次输入的密码不一致"; return }
        guard !captchaID.isEmpty, !captchaText.isEmpty else { localError = "请输入图形验证码"; return }
        isSubmitting = true
        Task {
            let response = await authSession.beginRegistration(
                email: email,
                password: password,
                passwordConfirm: passwordConfirm,
                captchaID: captchaID,
                captchaText: captchaText,
                timezone: TimeZone.current.identifier
            )
            isSubmitting = false
            if let response {
                email = response.email
                registerToken = response.registerToken
                step = 2
            } else {
                captchaRevision += 1
            }
        }
    }

    private func verifyRegistration() {
        guard emailCode.count == 8 else { localError = "请输入 8 位邮箱验证码"; return }
        isSubmitting = true
        Task {
            _ = await authSession.completeRegistration(email: email, code: emailCode, registerToken: registerToken)
            isSubmitting = false
        }
    }
}

struct PasswordRecoveryView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var authSession: AuthSession
    let onCompleted: () -> Void
    @State private var step = 1
    @State private var email = ""
    @State private var captchaID = ""
    @State private var captchaText = ""
    @State private var captchaRevision = 0
    @State private var code = ""
    @State private var password = ""
    @State private var passwordConfirm = ""
    @State private var isSubmitting = false
    @State private var localError: String?

    var body: some View {
        AuthFlowContainer(
            title: "重置密码",
            subtitle: step == 1 ? "验证你的注册邮箱。" : "验证码已发送至 \(email)",
            dismiss: { dismiss() }
        ) {
            VStack(alignment: .leading, spacing: 14) {
                if step == 1 { requestForm } else { resetForm }
                errorView
            }
        }
        .onDisappear { authSession.errorMessage = nil }
    }

    private var requestForm: some View {
        VStack(alignment: .leading, spacing: 14) {
            AuthFieldLabel("邮箱")
            TextField("name@example.com", text: $email).textContentType(.emailAddress).authTextField()
            CaptchaInputView(captchaID: $captchaID, captchaText: $captchaText)
                .environmentObject(authSession)
                .id(captchaRevision)
            Button(isSubmitting ? "正在发送…" : "发送验证码") { requestCode() }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(isSubmitting)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .keyboardShortcut(.defaultAction)
        }
    }

    private var resetForm: some View {
        VStack(alignment: .leading, spacing: 14) {
            AuthFieldLabel("邮箱验证码")
            TextField("8 位数字", text: $code)
                .textContentType(.oneTimeCode)
                .authTextField()
                .onChange(of: code) { _, value in code = AuthInputValidator.normalizedCode(value) }
            AuthFieldLabel("新密码")
            SecureField("至少 8 位，包含字母和数字", text: $password).authTextField()
            AuthFieldLabel("确认新密码")
            SecureField("再输入一次", text: $passwordConfirm).authTextField()
            HStack {
                Button("重新发送") {
                    step = 1
                    code = ""
                    localError = nil
                    authSession.errorMessage = nil
                    captchaRevision += 1
                }
                .buttonStyle(SecondaryActionButtonStyle())
                Spacer()
                Button(isSubmitting ? "正在重置…" : "重置密码") { resetPassword() }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSubmitting)
                    .keyboardShortcut(.defaultAction)
            }
        }
    }

    @ViewBuilder private var errorView: some View {
        if let message = localError ?? authSession.errorMessage, !message.isEmpty {
            Label(message, systemImage: "exclamationmark.triangle.fill")
                .font(.caption)
                .foregroundStyle(MyFundPalette.marketUp)
        }
    }

    private func requestCode() {
        localError = nil
        authSession.errorMessage = nil
        guard AuthInputValidator.isValidEmail(email) else { localError = "请输入有效的邮箱地址"; return }
        guard !captchaID.isEmpty, !captchaText.isEmpty else { localError = "请输入图形验证码"; return }
        isSubmitting = true
        Task {
            let sent = await authSession.requestPasswordReset(email: email, captchaID: captchaID, captchaText: captchaText)
            isSubmitting = false
            if sent { step = 2 } else { captchaRevision += 1 }
        }
    }

    private func resetPassword() {
        localError = nil
        guard code.count == 8 else { localError = "请输入 8 位邮箱验证码"; return }
        guard AuthInputValidator.isValidPassword(password) else { localError = "密码至少 8 位，且需包含字母和数字"; return }
        guard password == passwordConfirm else { localError = "两次输入的密码不一致"; return }
        isSubmitting = true
        Task {
            let succeeded = await authSession.resetPassword(email: email, code: code, newPassword: password)
            isSubmitting = false
            if succeeded {
                dismiss()
                onCompleted()
            }
        }
    }
}

struct EmailCodeLoginView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var authSession: AuthSession
    @State private var step = 1
    @State private var email = ""
    @State private var captchaID = ""
    @State private var captchaText = ""
    @State private var captchaRevision = 0
    @State private var code = ""
    @State private var isSubmitting = false
    @State private var localError: String?

    var body: some View {
        AuthFlowContainer(
            title: "邮箱验证码登录",
            subtitle: step == 1 ? "无需输入密码。" : "验证码已发送至 \(email)",
            dismiss: { dismiss() }
        ) {
            VStack(alignment: .leading, spacing: 14) {
                if step == 1 {
                    AuthFieldLabel("邮箱")
                    TextField("name@example.com", text: $email).textContentType(.emailAddress).authTextField()
                    CaptchaInputView(captchaID: $captchaID, captchaText: $captchaText)
                        .environmentObject(authSession)
                        .id(captchaRevision)
                    Button(isSubmitting ? "正在发送…" : "发送验证码") { requestCode() }
                        .buttonStyle(PrimaryActionButtonStyle())
                        .disabled(isSubmitting)
                        .frame(maxWidth: .infinity, alignment: .trailing)
                        .keyboardShortcut(.defaultAction)
                } else {
                    Label("验证码 5 分钟内有效", systemImage: "envelope.badge")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                    AuthFieldLabel("邮箱验证码")
                    TextField("8 位数字", text: $code)
                        .textContentType(.oneTimeCode)
                        .authTextField()
                        .onChange(of: code) { _, value in code = AuthInputValidator.normalizedCode(value) }
                    HStack {
                        Button("重新发送") {
                            step = 1
                            code = ""
                            localError = nil
                            authSession.errorMessage = nil
                            captchaRevision += 1
                        }
                        .buttonStyle(SecondaryActionButtonStyle())
                        Spacer()
                        Button(isSubmitting ? "正在登录…" : "登录") { verifyCode() }
                            .buttonStyle(PrimaryActionButtonStyle())
                            .disabled(isSubmitting || code.count != 8)
                            .keyboardShortcut(.defaultAction)
                    }
                }

                if let message = localError ?? authSession.errorMessage, !message.isEmpty {
                    Label(message, systemImage: "exclamationmark.triangle.fill")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.marketUp)
                }
            }
        }
        .onDisappear { authSession.errorMessage = nil }
    }

    private func requestCode() {
        localError = nil
        authSession.errorMessage = nil
        guard AuthInputValidator.isValidEmail(email) else { localError = "请输入有效的邮箱地址"; return }
        guard !captchaID.isEmpty, !captchaText.isEmpty else { localError = "请输入图形验证码"; return }
        isSubmitting = true
        Task {
            let sent = await authSession.requestLoginCode(email: email, captchaID: captchaID, captchaText: captchaText)
            isSubmitting = false
            if sent { step = 2 } else { captchaRevision += 1 }
        }
    }

    private func verifyCode() {
        guard code.count == 8 else { localError = "请输入 8 位邮箱验证码"; return }
        isSubmitting = true
        Task {
            _ = await authSession.signInWithCode(email: email, code: code)
            isSubmitting = false
        }
    }
}

struct CaptchaInputView: View {
    @EnvironmentObject private var authSession: AuthSession
    @Binding var captchaID: String
    @Binding var captchaText: String
    @State private var image: NSImage?
    @State private var isLoading = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            AuthFieldLabel("图形验证码")
            HStack(spacing: 10) {
                Button { Task { await refresh() } } label: {
                    Group {
                        if let image { Image(nsImage: image).resizable().scaledToFit() }
                        else if isLoading { ProgressView().controlSize(.small) }
                        else { Image(systemName: "arrow.clockwise") }
                    }
                    .frame(width: 120, height: 38)
                }
                .buttonStyle(.bordered)
                .disabled(isLoading)
                .help("点击刷新验证码")
                TextField("输入图中字符", text: $captchaText).authTextField()
            }
        }
        .task { await refresh() }
    }

    private func refresh() async {
        guard !isLoading else { return }
        isLoading = true
        defer { isLoading = false }
        do {
            let response = try await authSession.loadCaptcha()
            captchaID = response.captchaID
            captchaText = ""
            let payload = response.captchaImage.split(separator: ",", maxSplits: 1).last.map(String.init) ?? response.captchaImage
            image = Data(base64Encoded: payload).flatMap(NSImage.init(data:))
        } catch {
            captchaID = ""
            image = nil
            authSession.errorMessage = error.localizedDescription
        }
    }
}

private struct AuthFlowContainer<Content: View>: View {
    let title: String
    let subtitle: String
    let dismiss: () -> Void
    @ViewBuilder let content: Content

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(title).font(MyFundTypography.sheetTitle)
                    Text(subtitle).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button(action: dismiss) { Image(systemName: "xmark").frame(width: 28, height: 28) }
                    .buttonStyle(.plain)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            .padding(24)
            .background(MyFundPalette.surface)
            Divider()
            ScrollView {
                content
                    .padding(24)
            }
        }
        .frame(width: 520, height: 590)
        .background(MyFundPalette.appBackground)
    }
}

private struct AuthFieldLabel: View {
    let title: String
    init(_ title: String) { self.title = title }
    var body: some View { Text(title).font(.system(size: 12.5, weight: .semibold)) }
}

private extension View {
    func authTextField() -> some View {
        textFieldStyle(.plain)
            .padding(.horizontal, 12)
            .frame(height: 42)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
            .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
    }
}
