import AppKit
import SwiftUI

struct LoginView: View {
    @EnvironmentObject private var authSession: AuthSession

    @State private var email = ""
    @State private var password = ""
    @State private var captchaText = ""
    @State private var captchaID = ""
    @State private var captchaImage: NSImage?
    @State private var isLoadingCaptcha = false
    @State private var isSubmitting = false
    @State private var showingRegistration = false
    @State private var showingPasswordReset = false
    @State private var noticeMessage: String?
    @State private var showingCodeLogin = false

    private var canSubmit: Bool {
        email.contains("@") && !password.isEmpty && !captchaID.isEmpty && !captchaText.isEmpty && !isSubmitting
    }

    var body: some View {
        ZStack {
            MyFundPalette.appBackground.ignoresSafeArea()

            HStack(spacing: 0) {
                VStack(alignment: .leading, spacing: 28) {
                    MyFundLogo(size: 38)
                    Spacer()
                    Text("把市场研究，\n放进你的 Mac。")
                        .font(.system(size: 42, weight: .medium, design: .default))
                        .tracking(-0.8)
                    Text("原生访问 myfund 的分析、持仓、自动化与产物。")
                        .font(MyFundTypography.bodyLarge)
                        .foregroundStyle(MyFundPalette.secondaryText)
                    Spacer()
                    Label("连接至 myfund.work", systemImage: "lock.shield")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                .padding(48)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(MyFundPalette.sidebarBackground)

                VStack(spacing: 22) {
                    VStack(spacing: 7) {
                        Text("登录")
                            .font(.system(size: 28, weight: .semibold))
                        Text("使用现有 myfund 账号继续")
                            .font(MyFundTypography.secondary)
                            .foregroundStyle(MyFundPalette.secondaryText)
                    }

                    VStack(alignment: .leading, spacing: 15) {
                        TextField("邮箱", text: $email)
                            .textFieldStyle(.roundedBorder)
                            .textContentType(.username)

                        SecureField("密码", text: $password)
                            .textFieldStyle(.roundedBorder)
                            .textContentType(.password)

                        HStack(spacing: 10) {
                            Button {
                                Task { await refreshCaptcha() }
                            } label: {
                                Group {
                                    if let captchaImage {
                                        Image(nsImage: captchaImage)
                                            .resizable()
                                            .scaledToFit()
                                    } else if isLoadingCaptcha {
                                        ProgressView()
                                            .controlSize(.small)
                                    } else {
                                        Label("刷新验证码", systemImage: "arrow.clockwise")
                                            .font(.caption)
                                    }
                                }
                                .frame(width: 126, height: 38)
                            }
                            .buttonStyle(.bordered)
                            .disabled(isLoadingCaptcha)
                            .accessibilityLabel("刷新图形验证码")
                            .help("刷新图形验证码")

                            TextField("图形验证码", text: $captchaText)
                                .textFieldStyle(.roundedBorder)
                                .onSubmit(submit)
                        }

                        if let errorMessage = authSession.errorMessage, !errorMessage.isEmpty {
                            Label(errorMessage, systemImage: "exclamationmark.triangle.fill")
                                .font(.caption)
                                .foregroundStyle(.red)
                                .fixedSize(horizontal: false, vertical: true)
                        }

                        if let noticeMessage {
                            Label(noticeMessage, systemImage: "checkmark.circle.fill")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.success)
                                .fixedSize(horizontal: false, vertical: true)
                        }

                        Button(action: submit) {
                            HStack {
                                Spacer()
                                if isSubmitting {
                                    ProgressView().controlSize(.small)
                                } else {
                                    Text("登录")
                                }
                                Spacer()
                            }
                            .frame(height: 28)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.primary)
                        .disabled(!canSubmit)
                        .keyboardShortcut(.defaultAction)

                        HStack {
                            Button("注册账户") {
                                authSession.errorMessage = nil
                                showingRegistration = true
                            }
                            .buttonStyle(.plain)
                            Spacer()
                            Button("忘记密码？") {
                                authSession.errorMessage = nil
                                showingPasswordReset = true
                            }
                            .buttonStyle(.plain)
                        }
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(MyFundPalette.secondaryText)

                        HStack(spacing: 10) {
                            Rectangle()
                                .fill(MyFundPalette.separator)
                                .frame(height: 1)
                            Text("或")
                                .font(.caption2)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                            Rectangle()
                                .fill(MyFundPalette.separator)
                                .frame(height: 1)
                        }
                        .frame(height: 16)

                        Button("使用邮箱验证码登录", systemImage: "envelope") {
                            authSession.errorMessage = nil
                            showingCodeLogin = true
                        }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .frame(maxWidth: .infinity)
                    }
                    .frame(width: 360)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .task { await refreshCaptcha() }
        .sheet(isPresented: $showingRegistration) {
            RegistrationView()
                .environmentObject(authSession)
        }
        .sheet(isPresented: $showingPasswordReset) {
            PasswordRecoveryView {
                noticeMessage = "密码已重置，请使用新密码登录。"
                password = ""
                captchaText = ""
                Task { await refreshCaptcha() }
            }
            .environmentObject(authSession)
        }
        .sheet(isPresented: $showingCodeLogin) {
            EmailCodeLoginView()
                .environmentObject(authSession)
        }
    }

    private func submit() {
        guard canSubmit else { return }
        isSubmitting = true
        Task {
            let success = await authSession.signIn(
                email: email,
                password: password,
                captchaID: captchaID,
                captchaText: captchaText
            )
            isSubmitting = false
            if !success { await refreshCaptcha() }
        }
    }

    private func refreshCaptcha() async {
        guard !isLoadingCaptcha else { return }
        isLoadingCaptcha = true
        defer { isLoadingCaptcha = false }
        do {
            let response = try await authSession.loadCaptcha()
            captchaID = response.captchaID
            captchaText = ""
            captchaImage = Self.decodeCaptchaImage(response.captchaImage)
        } catch {
            captchaID = ""
            captchaImage = nil
            authSession.errorMessage = error.localizedDescription
        }
    }

    private static func decodeCaptchaImage(_ encoded: String) -> NSImage? {
        let payload = encoded.split(separator: ",", maxSplits: 1).last.map(String.init) ?? encoded
        guard let data = Data(base64Encoded: payload) else { return nil }
        return NSImage(data: data)
    }
}
