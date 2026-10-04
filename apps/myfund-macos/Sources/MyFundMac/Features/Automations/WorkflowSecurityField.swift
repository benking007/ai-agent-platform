import SwiftUI
import AppKit

/// The automation picker uses the same /search contract as the Web designer.
/// Keep ts_code (including its exchange suffix), rather than guessing from a numeric code.
struct WorkflowSecurity: Decodable, Sendable, Equatable, Identifiable {
    let symbol: String
    let name: String
    let market: String
    var id: String { symbol }
    var marketTitle: String {
        ["A": "A 股", "SH": "沪市", "SZ": "深市", "HK": "港股", "US": "美股", "GLOBAL": "全球市场"][market.uppercased()] ?? market
    }

    init(symbol: String, name: String, market: String) {
        self.symbol = symbol
        self.name = name
        self.market = market
    }

    private enum CodingKeys: String, CodingKey { case tsCode = "ts_code", symbol, name, market }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let tsCode = try values.decodeIfPresent(String.self, forKey: .tsCode)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallback = try values.decodeIfPresent(String.self, forKey: .symbol)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        symbol = tsCode.flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        name = try values.decodeIfPresent(String.self, forKey: .name) ?? ""
        market = try values.decodeIfPresent(String.self, forKey: .market) ?? ""
    }
}

struct WorkflowSecurityResponse: Decodable, Sendable { let items: [WorkflowSecurity] }

@MainActor
final class WorkflowSecuritySearchModel: ObservableObject {
    typealias Fetch = @Sendable (String) async throws -> [WorkflowSecurity]
    @Published private(set) var results: [WorkflowSecurity] = []
    @Published private(set) var isSearching = false
    @Published private(set) var didSearch = false
    @Published private(set) var errorMessage: String?
    @Published var activeIndex = 0
    private var generation = 0
    private(set) var pendingSearch: Task<Void, Never>?

    func update(_ rawQuery: String, fetch: @escaping Fetch, debounce: UInt64 = 300_000_000) {
        dismiss()
        let query = rawQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return }
        let requestGeneration = generation
        isSearching = true
        pendingSearch = Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: debounce)
                guard !Task.isCancelled else { return }
                let items = try await fetch(query)
                guard let self, !Task.isCancelled, generation == requestGeneration else { return }
                var seen = Set<String>()
                results = items.filter { !$0.symbol.isEmpty && seen.insert($0.symbol).inserted }.prefix(10).map { $0 }
                isSearching = false
                didSearch = true
            } catch {
                guard let self, !Task.isCancelled, generation == requestGeneration else { return }
                isSearching = false
                if error is CancellationError || (error as? APIError) == .cancelled { return }
                errorMessage = "搜索暂不可用，请重试；也可直接输入完整代码"
            }
        }
    }

    func dismiss() {
        generation += 1
        pendingSearch?.cancel()
        pendingSearch = nil
        results = []
        activeIndex = 0
        isSearching = false
        didSearch = false
        errorMessage = nil
    }

    func moveSelection(_ offset: Int) {
        guard !results.isEmpty else { return }
        activeIndex = (activeIndex + offset + results.count) % results.count
    }

    nonisolated static func query(in text: String, multiple: Bool) -> String {
        let fragment = multiple ? text.components(separatedBy: CharacterSet(charactersIn: ",，\n")).last ?? "" : text
        return fragment.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    nonisolated static func selecting(_ security: WorkflowSecurity, in text: String, multiple: Bool) -> String {
        guard multiple else { return security.symbol }
        var codes = text.components(separatedBy: CharacterSet(charactersIn: ",，\n"))
        // Replace the current search fragment; keep previously committed symbols.
        codes.removeLast()
        codes = codes.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        if !codes.contains(where: { $0.caseInsensitiveCompare(security.symbol) == .orderedSame }) { codes.append(security.symbol) }
        return codes.joined(separator: ", ") + ", "
    }

    nonisolated static let previewSecurities: [WorkflowSecurity] = [
        .init(symbol: "600519.SH", name: "贵州茅台", market: "A"),
        .init(symbol: "00700.HK", name: "腾讯控股", market: "HK"),
        .init(symbol: "AAPL", name: "苹果 Apple", market: "US"),
        .init(symbol: "03330.HK", name: "灵宝黄金", market: "HK"),
        .init(symbol: "000426.SZ", name: "兴业银锡", market: "A"),
        .init(symbol: "600570.SH", name: "恒生电子", market: "A"),
        .init(symbol: "XAUUSD", name: "伦敦金 现货黄金", market: "GLOBAL"),
        .init(symbol: "XAGUSD", name: "伦敦银 现货白银", market: "GLOBAL"),
    ]
}

struct WorkflowSecurityField: View {
    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var search = WorkflowSecuritySearchModel()
    @State private var focused = false
    @State private var focusRequest = 0
    @State private var open = false
    @State private var selectedValue: String?
    let title: String
    @Binding var value: String
    var multiple = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.secondaryText)
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass").foregroundStyle(MyFundPalette.tertiaryText)
                WorkflowSecurityTextInput(value: $value, focused: $focused, focusRequest: focusRequest, title: title) { command in
                    switch command {
                    case .submit: return chooseActive()
                    case .next: guard open, !search.results.isEmpty else { return false }; search.moveSelection(1); return true
                    case .previous: guard open, !search.results.isEmpty else { return false }; search.moveSelection(-1); return true
                    case .dismiss: guard open else { return false }; dismissResults(); return true
                    }
                }
                if search.isSearching { ProgressView().controlSize(.mini) }
                if !value.isEmpty {
                    Button {
                        selectedValue = nil
                        value = ""
                        dismissResults()
                        focusRequest += 1
                    } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.plain).foregroundStyle(MyFundPalette.tertiaryText)
                    .help("清除\(title)").accessibilityLabel("清除\(title)")
                }
            }
            .font(.system(size: 12)).padding(.horizontal, 9).frame(height: 34)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
            .overlay { RoundedRectangle(cornerRadius: 8).stroke(focused ? MyFundPalette.action.opacity(0.4) : .clear) }

            if open, !search.results.isEmpty {
                ScrollViewReader { proxy in
                    ScrollView {
                        VStack(spacing: 2) {
                            ForEach(Array(search.results.enumerated()), id: \.element.id) { index, security in
                                Button { choose(security) } label: {
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text(security.name.isEmpty ? security.symbol : security.name)
                                            .font(.system(size: 12, weight: .medium)).lineLimit(1)
                                        Text([security.symbol, security.marketTitle].filter { !$0.isEmpty }.joined(separator: " · "))
                                            .font(.system(size: 11)).foregroundStyle(MyFundPalette.secondaryText).lineLimit(1)
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading).padding(9)
                                    .background(search.activeIndex == index ? MyFundPalette.action.opacity(0.08) : Color.clear, in: RoundedRectangle(cornerRadius: 6))
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain).id(security.id)
                                .onHover { hovering in if hovering { search.activeIndex = index } }
                                .accessibilityLabel("\(security.name)，\(security.symbol)，\(security.marketTitle)")
                            }
                        }.padding(4)
                    }
                    .frame(height: CGFloat(min(search.results.count, 4)) * 54 + 8)
                    .onChange(of: search.activeIndex) { _, index in
                        if search.results.indices.contains(index) { proxy.scrollTo(search.results[index].id, anchor: .center) }
                    }
                }
                .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.secondaryText.opacity(0.15)) }
            }
            if open, let error = search.errorMessage {
                HStack(alignment: .top) {
                    Text(error).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                    Button("重试") { refresh() }.buttonStyle(.plain).font(.caption).foregroundStyle(MyFundPalette.systemBlue)
                }
            } else if open, search.didSearch, search.results.isEmpty {
                Text("未找到匹配项，可换用名称或完整代码")
                    .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
            }
            if multiple {
                Text("支持多个标的，用逗号分隔；输入名称后选择搜索结果")
                    .font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            }
        }
        .onChange(of: value) { _, next in
            guard focused, next != selectedValue else { return }
            selectedValue = nil
            open = true
            refresh()
        }
        .onChange(of: focused) { _, next in
            if next { open = true; refresh() }
            else {
                // Give a result button's mouse click time to complete before closing the list.
                Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 150_000_000)
                    if !focused { dismissResults() }
                }
            }
        }
        .onDisappear { search.dismiss() }
    }

    private func refresh() {
        let api = environment.apiClient
        let preview = environment.isPreview
        search.update(WorkflowSecuritySearchModel.query(in: value, multiple: multiple)) { query in
            if preview {
                return WorkflowSecuritySearchModel.previewSecurities.filter {
                    $0.symbol.localizedCaseInsensitiveContains(query) || $0.name.localizedCaseInsensitiveContains(query)
                }
            }
            let response: WorkflowSecurityResponse = try await api.request(APIEndpoint.securitySearch(query))
            return response.items
        }
    }

    private func chooseActive() -> Bool {
        guard open, search.results.indices.contains(search.activeIndex) else { return false }
        choose(search.results[search.activeIndex])
        return true
    }

    private func choose(_ security: WorkflowSecurity) {
        dismissResults()
        let next = WorkflowSecuritySearchModel.selecting(security, in: value, multiple: multiple)
        selectedValue = next
        value = next
        focusRequest += 1
    }

    private func dismissResults() { open = false; search.dismiss() }
}

/// Intercept picker commands without the single-line field's default Return/select-all behavior.
/// Let marked text pass through untouched so Chinese IME confirmation never selects a security.
private struct WorkflowSecurityTextInput: NSViewRepresentable {
    enum Command { case submit, next, previous, dismiss }
    @Binding var value: String
    @Binding var focused: Bool
    let focusRequest: Int
    let title: String
    var command: (Command) -> Bool

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSTextField {
        let field = NSTextField()
        field.isBordered = false
        field.drawsBackground = false
        field.focusRingType = .none
        field.font = .systemFont(ofSize: 12)
        field.placeholderString = "输入股票代码或名称"
        field.setAccessibilityLabel(title)
        field.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        field.delegate = context.coordinator
        return field
    }

    func updateNSView(_ field: NSTextField, context: Context) {
        context.coordinator.parent = self
        if field.stringValue != value, (field.currentEditor() as? NSTextView)?.hasMarkedText() != true {
            field.stringValue = value
            if let editor = field.currentEditor() as? NSTextView, !editor.hasMarkedText() {
                editor.string = value
                editor.setSelectedRange(NSRange(location: (value as NSString).length, length: 0))
            }
        }
        if context.coordinator.focusRequest != focusRequest {
            context.coordinator.focusRequest = focusRequest
            field.window?.makeFirstResponder(field)
            field.currentEditor()?.selectedRange = NSRange(location: (value as NSString).length, length: 0)
        }
    }

    final class Coordinator: NSObject, NSTextFieldDelegate {
        var parent: WorkflowSecurityTextInput
        var focusRequest: Int
        init(_ parent: WorkflowSecurityTextInput) { self.parent = parent; focusRequest = parent.focusRequest }
        func controlTextDidBeginEditing(_ notification: Notification) { parent.focused = true }
        func controlTextDidEndEditing(_ notification: Notification) { parent.focused = false }
        func controlTextDidChange(_ notification: Notification) {
            guard let field = notification.object as? NSTextField else { return }
            // Search only confirmed text; never overwrite or consume an active IME composition.
            if let editor = field.currentEditor() as? NSTextView, editor.hasMarkedText() { return }
            parent.value = field.stringValue
        }
        func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
            guard !textView.hasMarkedText() else { return false }
            switch selector {
            case #selector(NSResponder.insertNewline(_:)): return parent.command(.submit)
            case #selector(NSResponder.moveDown(_:)): return parent.command(.next)
            case #selector(NSResponder.moveUp(_:)): return parent.command(.previous)
            case #selector(NSResponder.cancelOperation(_:)): return parent.command(.dismiss)
            default: return false
            }
        }
    }
}
