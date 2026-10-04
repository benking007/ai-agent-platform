import AppKit
import SwiftUI

enum AppAppearance: String, CaseIterable, Identifiable {
    case system
    case light
    case dark

    static let storageKey = "work.myfund.mac.appearance"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .system: "跟随系统"
        case .light: "浅色"
        case .dark: "深色"
        }
    }

    var subtitle: String {
        switch self {
        case .system: "自动适配 macOS 外观"
        case .light: "始终使用明亮界面"
        case .dark: "始终使用深色界面"
        }
    }

    var systemImage: String {
        switch self {
        case .system: "circle.lefthalf.filled"
        case .light: "sun.max.fill"
        case .dark: "moon.stars.fill"
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }

    /// The account API currently accepts only concrete themes. `system` is a
    /// native macOS preference, so preserve the last valid account value while
    /// the app continues following the OS locally.
    func accountTheme(preserving currentValue: String?) -> String {
        switch self {
        case .light: "light"
        case .dark: "dark"
        case .system:
            if let currentValue, ["light", "dark"].contains(currentValue) {
                currentValue
            } else {
                "light"
            }
        }
    }

    static var hasStoredLocalPreference: Bool {
        UserDefaults.standard.object(forKey: storageKey) != nil
    }
}

enum MyFundPalette {
    static let appBackground = adaptive(light: 0xFAFAFA, dark: 0x1D1E21)
    static let sidebarBackground = adaptive(light: 0xF6F6F7, dark: 0x25262A)
    static let surface = adaptive(light: 0xFFFFFF, dark: 0x292A2E)
    static let secondarySurface = adaptive(light: 0xF2F2F3, dark: 0x333439)
    static let selectedSurface = adaptive(light: 0xE7E7E9, dark: 0x3A3B40)
    static let separator = adaptive(light: 0xE5E5E7, dark: 0x404147)
    // Keep the text contrast in lockstep with myfund-web instead of relying on
    // AppKit's lighter semantic label colors. Typography otherwise appears
    // thinner than the web UI even at the same nominal weight.
    static let secondaryText = adaptive(light: 0x707070, dark: 0xB4B4B8)
    static let tertiaryText = adaptive(light: 0x9C9C9C, dark: 0x85858C)
    static let action = adaptive(light: 0x111113, dark: 0xF4F4F5)
    static let actionForeground = adaptive(light: 0xFFFFFF, dark: 0x151518)
    static let brandText = adaptive(light: 0x0A0A0A, dark: 0xFFFFFF)
    static let marketUp = Color(red: 0.92, green: 0.22, blue: 0.19)
    static let marketDown = Color(red: 0.06, green: 0.56, blue: 0.31)
    static let success = Color(red: 0.07, green: 0.60, blue: 0.37)
    static let warning = Color(red: 0.93, green: 0.58, blue: 0.10)
    static let systemBlue = Color(red: 0.08, green: 0.45, blue: 0.96)

    private static func adaptive(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let value = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
            return NSColor(
                red: CGFloat((value >> 16) & 0xFF) / 255,
                green: CGFloat((value >> 8) & 0xFF) / 255,
                blue: CGFloat(value & 0xFF) / 255,
                alpha: 1
            )
        })
    }
}

/// The semantic type scale mirrors `apps/myfund-web/src/styles/tokens.css`,
/// `components.css`, and `prose.css` from the production web implementation.
/// Web declares Inter first but does not ship a font file, so on macOS it
/// resolves to the same native system stack used by `Font.system`: SF Pro for
/// Latin text and PingFang SC for Chinese glyphs.
enum MyFundTypography {
    // Web: hero 31/400; page-title 28/700.
    static let hero = Font.system(size: 31, weight: .regular, design: .default)
    static let pageTitle = Font.system(size: 28, weight: .bold, design: .default)
    static let sheetTitle = Font.system(size: 20, weight: .semibold, design: .default)
    static let sectionTitle = Font.system(size: 18, weight: .semibold, design: .default)
    static let cardTitle = Font.system(size: 15, weight: .semibold, design: .default)
    // Medium keeps Chinese template headings crisp without the heavy stroke
    // density of a semibold heading inside a compact discovery card.
    static let templateTitle = Font.system(size: 16, weight: .medium, design: .default)
    static let templateBody = Font.system(size: 14, weight: .regular, design: .default)

    static let body = Font.system(size: 14, weight: .regular, design: .default)
    static let bodyMedium = Font.system(size: 14, weight: .medium, design: .default)
    static let bodyLarge = Font.system(size: 16, weight: .regular, design: .default)
    static let bodyEmphasis = Font.system(size: 14, weight: .semibold, design: .default)
    static let secondary = Font.system(size: 13, weight: .regular, design: .default)
    static let label = Font.system(size: 13, weight: .medium, design: .default)
    static let metadata = Font.system(size: 12, weight: .regular, design: .default)
    static let metadataEmphasis = Font.system(size: 12, weight: .semibold, design: .default)
    static let code = Font.system(size: 13, weight: .regular, design: .monospaced)
}

/// Shared sizing for the primary content track. Feature pages use the same
/// centered width as the discovery area on the new-task screen while remaining
/// fluid when the detail column is narrower.
enum MyFundLayout {
    static let pageContentWidth: CGFloat = 980
    static let pageHorizontalGutter: CGFloat = 36
}

struct MyFundLogo: View {
    var size: CGFloat = 28

    var body: some View {
        let scale = size / 22
        // Match web LogoMark + components.css: 3px bars, 2px gaps,
        // heights 8/13/18/11, and a superscript domain badge.
        HStack(spacing: 8 * scale) {
            HStack(alignment: .bottom, spacing: 2 * scale) {
                ForEach(Array([8.0, 13, 18, 11].enumerated()), id: \.offset) { _, height in
                    RoundedRectangle(cornerRadius: scale)
                        .frame(width: 3 * scale, height: height * scale)
                }
            }
            .frame(width: 18 * scale, height: 18 * scale)

            HStack(alignment: .firstTextBaseline, spacing: 3 * scale) {
                Text("myfund")
                    .font(.system(size: size, weight: .bold, design: .default))
                    .tracking(-0.3 * scale)

                Text(".work")
                    .font(.system(size: size * 0.55, weight: .semibold, design: .default))
                    .tracking(0.2 * scale)
                    .foregroundStyle(MyFundPalette.actionForeground)
                    .padding(.horizontal, 5 * scale)
                    .padding(.vertical, scale)
                    .background(MyFundPalette.action, in: RoundedRectangle(cornerRadius: 4 * scale))
                    .alignmentGuide(.firstTextBaseline) { $0[.firstTextBaseline] + 6 * scale }
            }
        }
        .foregroundStyle(MyFundPalette.brandText)
        .lineLimit(1)
        .fixedSize(horizontal: true, vertical: true)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("myfund")
    }
}

/// The search control keeps its hit area; the entire brand changes scale as
/// one unit when needed, never compressing individual letters or the badge.
struct MyFundSidebarBrandHeader: View {
    var onSearch: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            ViewThatFits(in: .horizontal) {
                MyFundLogo(size: 22)
                MyFundLogo(size: 20)
                MyFundLogo(size: 18)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Button(action: onSearch) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 15, weight: .medium))
                    .frame(width: 28, height: 28)
            }
            .buttonStyle(.plain)
            .fixedSize()
            .accessibilityLabel("搜索")
            .help("全局搜索（⌘K）")
        }
        .padding(.horizontal, 16)
        .padding(.top, 18)
        .padding(.bottom, 16)
    }
}

enum UserAvatarResource {
    static func url(for profile: UserProfile?, baseURL: URL = URL(string: "https://myfund.work/api/")!) -> URL? {
        guard profile?.avatarType == "image" else { return nil }
        if let raw = profile?.avatarURL,
           let absolute = URL(string: raw),
           absolute.scheme == "https",
           absolute.query?.isEmpty == false {
            return absolute
        }
        guard let query = profile?.avatarFileQS?.trimmingCharacters(in: .whitespacesAndNewlines),
              !query.isEmpty else { return nil }
        return URL(string: "user/avatar?\(query)", relativeTo: baseURL)?.absoluteURL
    }
}

struct UserAvatarView: View {
    let profile: UserProfile?
    var size: CGFloat = 34

    var body: some View {
        Group {
            if let url = UserAvatarResource.url(for: profile) {
                AsyncImage(url: url, transaction: Transaction(animation: .easeOut(duration: 0.16))) { phase in
                    switch phase {
                    case let .success(image):
                        image.resizable().scaledToFill()
                    default:
                        fallback
                    }
                }
            } else {
                fallback
            }
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .overlay { Circle().stroke(MyFundPalette.separator.opacity(0.72), lineWidth: 1) }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(profile?.resolvedDisplayName ?? "myfund") 的头像")
    }

    private var fallback: some View {
        Text(profile?.resolvedAvatarText ?? "MF")
            .font(.system(size: max(10, size * 0.34), weight: .bold))
            .foregroundStyle(.white)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(avatarColor)
    }

    private var avatarColor: Color {
        let normalized = (profile?.avatarColor ?? "#111111")
            .trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
        let value = UInt64(normalized, radix: 16) ?? 0x111111
        return Color(
            red: Double((value >> 16) & 0xFF) / 255,
            green: Double((value >> 8) & 0xFF) / 255,
            blue: Double(value & 0xFF) / 255
        )
    }
}

struct SurfaceCard<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        content
            .padding(18)
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .stroke(MyFundPalette.separator.opacity(0.75), lineWidth: 1)
            }
            .shadow(color: .black.opacity(0.035), radius: 3, y: 1)
    }
}

struct StatusPill: View {
    let title: String
    var color: Color = .primary

    var body: some View {
        Text(title)
            .font(.caption.weight(.semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 9)
            .padding(.vertical, 5)
            .background(color.opacity(0.10), in: Capsule())
    }
}

struct PageHeader<Trailing: View>: View {
    let title: String
    let subtitle: String
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(alignment: .top, spacing: 20) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title)
                    .font(MyFundTypography.pageTitle)
                    .tracking(-0.45)
                Text(subtitle)
                    .font(MyFundTypography.secondary)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            Spacer(minLength: 18)
            trailing
        }
    }
}

struct PrimaryActionButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        PrimaryActionButtonBody(configuration: configuration, isEnabled: isEnabled)
    }
}

private struct PrimaryActionButtonBody: View {
    let configuration: ButtonStyleConfiguration
    let isEnabled: Bool
    @State private var hovering = false

    var body: some View {
        configuration.label
            .font(MyFundTypography.bodyMedium)
            .foregroundStyle(isEnabled ? MyFundPalette.actionForeground : MyFundPalette.tertiaryText)
            .padding(.horizontal, 17)
            .frame(height: 36)
            .background(
                isEnabled
                    ? MyFundPalette.action.opacity(configuration.isPressed ? 0.76 : hovering ? 0.88 : 1)
                    : MyFundPalette.secondarySurface,
                in: Capsule()
            )
            .shadow(color: .black.opacity(isEnabled && hovering ? 0.13 : 0), radius: 7, y: 3)
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(.easeOut(duration: 0.12), value: hovering)
            .onHover { hovering = $0 }
    }
}

struct SecondaryActionButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        SecondaryActionButtonBody(configuration: configuration)
    }
}

private struct SecondaryActionButtonBody: View {
    let configuration: ButtonStyleConfiguration
    @State private var hovering = false

    var body: some View {
        configuration.label
            .font(MyFundTypography.body)
            .padding(.horizontal, 14)
            .frame(height: 34)
            .background(
                (hovering ? MyFundPalette.selectedSurface : MyFundPalette.secondarySurface)
                    .opacity(configuration.isPressed ? 0.72 : 1),
                in: Capsule()
            )
            .overlay {
                Capsule().stroke(hovering ? MyFundPalette.secondaryText.opacity(0.28) : MyFundPalette.separator, lineWidth: 1)
            }
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(.easeOut(duration: 0.12), value: hovering)
            .onHover { hovering = $0 }
    }
}

struct PillSegment<Value: Hashable>: View {
    let options: [(Value, String)]
    @Binding var selection: Value

    var body: some View {
        HStack(spacing: 8) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                PillSegmentOption(title: option.1, selected: selection == option.0) {
                    withAnimation(.easeOut(duration: 0.16)) {
                        selection = option.0
                    }
                }
            }
        }
    }
}

private struct PillSegmentOption: View {
    let title: String
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(MyFundTypography.label)
                .foregroundStyle(selected ? MyFundPalette.actionForeground : MyFundPalette.secondaryText)
                .padding(.horizontal, 16)
                .frame(height: 34)
                .background(
                    selected ? MyFundPalette.action : hovering ? MyFundPalette.selectedSurface : MyFundPalette.secondarySurface,
                    in: Capsule()
                )
                .overlay {
                    if hovering && !selected {
                        Capsule().stroke(MyFundPalette.separator, lineWidth: 1)
                    }
                }
        }
        .buttonStyle(.plain)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
    }
}

struct LoadingOverlay: View {
    let title: String

    var body: some View {
        VStack(spacing: 10) {
            ProgressView().controlSize(.small)
            Text(title)
                .font(.caption)
                .foregroundStyle(MyFundPalette.secondaryText)
        }
        .padding(20)
    }
}
