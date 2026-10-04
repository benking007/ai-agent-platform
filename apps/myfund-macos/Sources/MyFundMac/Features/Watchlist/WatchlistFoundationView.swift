import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct WatchlistFoundationView: View {
    enum Tab: String, Hashable { case stocks, funds, holdings }
    enum GroupEditorMode: String, Identifiable { case create, rename; var id: String { rawValue } }

    @EnvironmentObject private var environment: AppEnvironment
    @StateObject private var model = WatchlistViewModel()
    @State private var tab: Tab = .stocks
    @State private var showingAddSheet = false
    @State private var showingHoldingSheet = false
    @State private var showingOCRSheet = false
    @State private var selectedQuote: WatchlistQuote?
    @State private var selectedFund: FundWatchlistItem?
    @State private var selectedHolding: HoldingItem?
    @State private var showingCacheNotice = false
    @State private var pendingRemoval: WatchlistQuote?
    @State private var pendingFundRemoval: FundWatchlistItem?
    @State private var editingHolding: HoldingItem?
    @State private var pendingHoldingRemoval: HoldingItem?
    @State private var groupEditorMode: GroupEditorMode?
    @State private var pendingGroupDeletion = false
    @State private var isRefreshing = false

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            PageHeader(title: "我的自选", subtitle: "保存希望长期关注的股票与场外基金。") {
                HStack(spacing: 10) {
                    if tab == .holdings {
                        Button {
                            pickHoldingsScreenshot()
                        } label: {
                            Label(model.isRecognizingOCR ? "正在识别…" : "截图导入", systemImage: "viewfinder")
                        }
                        .buttonStyle(SecondaryActionButtonStyle())
                        .disabled(model.isRecognizingOCR || model.isSavingOCR)
                    }
                    Button {
                        if tab == .holdings {
                            editingHolding = nil
                            showingHoldingSheet = true
                        } else {
                            showingAddSheet = true
                        }
                    } label: {
                        Label(
                            tab == .holdings ? "添加持仓" : (tab == .funds ? "添加基金" : "添加股票"),
                            systemImage: "plus"
                        )
                    }
                    .buttonStyle(PrimaryActionButtonStyle())
                }
            }

            PillSegment(
                options: [(.stocks, "自选股"), (.funds, "自选基金"), (.holdings, "我的持仓")],
                selection: $tab
            )

            HStack(spacing: 12) {
                if tab != .holdings {
                    Menu {
                        ForEach(model.groups) { group in
                            Button {
                                Task {
                                    await model.switchGroup(
                                        group.id,
                                        apiClient: environment.apiClient,
                                        preview: environment.isPreview
                                    )
                                }
                            } label: {
                                if model.selectedGroupID == group.id {
                                    Label(group.name, systemImage: "checkmark")
                                } else {
                                    Text(group.name)
                                }
                            }
                        }
                    } label: {
                        HStack(spacing: 7) {
                            Text(selectedGroupName).font(.system(size: 13, weight: .semibold))
                            Image(systemName: "chevron.down").font(.caption2)
                        }
                        .padding(.horizontal, 14)
                        .frame(height: 36)
                        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 9))
                        .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                    }
                    .menuStyle(.borderlessButton)

                    if let group = model.groups.first(where: { $0.id == model.selectedGroupID }) {
                        StatusPill(title: group.isDefault ? "默认" : "列表", color: MyFundPalette.secondaryText)
                    }
                }
                Text(countLabel)
                    .font(.system(size: 12))
                    .foregroundStyle(MyFundPalette.secondaryText)
                if tab != .holdings {
                    Menu {
                        Button("新建分组", systemImage: "folder.badge.plus") { groupEditorMode = .create }
                        Button("重命名", systemImage: "pencil") { groupEditorMode = .rename }
                            .disabled(model.selectedGroupID == nil)
                        Button("设为默认", systemImage: "checkmark.circle") {
                            Task { await model.setSelectedGroupAsDefault(apiClient: environment.apiClient, preview: environment.isPreview) }
                        }
                        .disabled(selectedGroup?.isDefault != false)
                        Divider()
                        Button("删除分组", systemImage: "trash", role: .destructive) { pendingGroupDeletion = true }
                            .disabled(selectedGroup?.isDefault != false)
                    } label: {
                        Image(systemName: "ellipsis").frame(width: 28, height: 28)
                    }
                    .menuStyle(.borderlessButton)
                    .help("管理自选分组")
                }
                if showingCacheNotice && tab != .holdings {
                    Text("已显示缓存行情")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                        .help("部分行情尚未更新，价格可能有延迟；可手动刷新。")
                }
                Spacer()
                if tab != .holdings, let updatedAt = (tab == .funds ? model.fundUpdatedAt : model.updatedAt) {
                    Text("更新于 \(updatedAt)")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
                Button {
                    Task { await refreshCurrentTab() }
                } label: {
                    if isRefreshing {
                        ProgressView().controlSize(.small).frame(width: 16, height: 16)
                    } else {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                    .buttonStyle(.borderless)
                    .disabled(isRefreshing)
                    .help("刷新行情")
            }

            if let error = model.errorMessage { ErrorBanner(message: error) }
            if let message = model.statusMessage {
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
            contentTable
        }
        .frame(maxWidth: MyFundLayout.pageContentWidth, maxHeight: .infinity, alignment: .topLeading)
        .padding(.horizontal, MyFundLayout.pageHorizontalGutter)
        .padding(.top, 30)
        .padding(.bottom, 26)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .allowsHitTesting(!isShowingDetail)
        .overlay { detailOverlay }
        .onExitCommand { dismissDetail() }
        .navigationTitle("我的持仓")
        .task(id: cacheNoticeID) {
            showingCacheNotice = currentTabIsStale
            guard showingCacheNotice else { return }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            showingCacheNotice = false
        }
        .task(id: model.statusMessage) {
            guard let message = model.statusMessage else { return }
            do { try await Task.sleep(for: .seconds(3)) } catch { return }
            if model.statusMessage == message { model.statusMessage = nil }
        }
        .task { await model.load(apiClient: environment.apiClient, preview: environment.isPreview) }
        .task(id: tab) {
            guard !environment.isPreview else { return }
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
                guard !Task.isCancelled else { return }
                await refreshCurrentTab()
            }
        }
        .sheet(isPresented: $showingAddSheet) {
            AddWatchlistAssetSheet(
                model: model,
                assetType: tab == .funds ? "fund" : "stock",
                isPresented: $showingAddSheet
            )
                .environmentObject(environment)
        }
        .sheet(isPresented: $showingHoldingSheet) {
            HoldingEditorSheet(
                model: model,
                holding: editingHolding,
                isPresented: $showingHoldingSheet
            )
            .environmentObject(environment)
        }
        .sheet(isPresented: $showingOCRSheet, onDismiss: { model.clearOCRDrafts() }) {
            HoldingsOCRReviewSheet(
                model: model,
                isPresented: $showingOCRSheet
            )
            .environmentObject(environment)
        }
        .sheet(item: $groupEditorMode) { mode in
            GroupEditorSheet(
                mode: mode,
                initialName: mode == .rename ? selectedGroupName : "",
                isMutating: model.isMutating,
                onSubmit: { name in
                    if mode == .create {
                        return await model.createGroup(name: name, apiClient: environment.apiClient, preview: environment.isPreview)
                    }
                    return await model.renameSelectedGroup(name: name, apiClient: environment.apiClient, preview: environment.isPreview)
                }
            )
        }
        .alert("移出自选？", isPresented: removalConfirmationBinding, presenting: pendingRemoval) { quote in
            Button("取消", role: .cancel) { pendingRemoval = nil }
            Button("移出", role: .destructive) {
                pendingRemoval = nil
                Task {
                    await model.remove(
                        quote,
                        apiClient: environment.apiClient,
                        preview: environment.isPreview
                    )
                }
            }
        } message: { quote in
            Text("将从“\(selectedGroupName)”中移除 \(quote.symbol) \(quote.name)。此操作不会影响你的持仓。")
        }
        .alert("移出自选基金？", isPresented: fundRemovalConfirmationBinding, presenting: pendingFundRemoval) { fund in
            Button("取消", role: .cancel) { pendingFundRemoval = nil }
            Button("移出", role: .destructive) {
                pendingFundRemoval = nil
                Task {
                    await model.removeFund(fund, apiClient: environment.apiClient, preview: environment.isPreview)
                }
            }
        } message: { fund in
            Text("将从“\(selectedGroupName)”中移除 \(fund.code) \(fund.name)。")
        }
        .alert("删除这笔持仓？", isPresented: holdingRemovalConfirmationBinding, presenting: pendingHoldingRemoval) { holding in
            Button("取消", role: .cancel) { pendingHoldingRemoval = nil }
            Button("删除", role: .destructive) {
                pendingHoldingRemoval = nil
                Task { await model.removeHolding(holding, apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: { holding in
            Text("将删除 \(holding.symbol) \(holding.name) 的持仓记录，自选列表不受影响。")
        }
        .alert("删除分组“\(selectedGroupName)”？", isPresented: $pendingGroupDeletion) {
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) {
                Task { await model.deleteSelectedGroup(apiClient: environment.apiClient, preview: environment.isPreview) }
            }
        } message: {
            Text("分组内的自选股和自选基金会一并删除，但不会影响持仓数据。")
        }
    }

    private var removalConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingRemoval != nil },
            set: { if !$0 { pendingRemoval = nil } }
        )
    }

    private var selectedGroupName: String {
        model.groups.first(where: { $0.id == model.selectedGroupID })?.name ?? "默认"
    }

    private func pickHoldingsScreenshot() {
        let panel = NSOpenPanel()
        panel.title = "选择持仓截图"
        panel.prompt = "识别"
        panel.message = "图片仅用于识别持仓，服务端完成识别后会立即清理临时文件。"
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowedContentTypes = ["png", "jpg", "jpeg", "webp", "gif", "heic"].compactMap { UTType(filenameExtension: $0) }
        panel.begin { response in
            guard response == .OK, let url = panel.url else { return }
            Task {
                let scoped = url.startAccessingSecurityScopedResource()
                defer { if scoped { url.stopAccessingSecurityScopedResource() } }
                let recognized = await model.recognizeHoldingsImage(
                    fileURL: url,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
                if recognized { showingOCRSheet = true }
            }
        }
    }

    private var selectedGroup: WatchlistGroup? {
        model.groups.first(where: { $0.id == model.selectedGroupID })
    }

    private var fundRemovalConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingFundRemoval != nil },
            set: { if !$0 { pendingFundRemoval = nil } }
        )
    }

    private var holdingRemovalConfirmationBinding: Binding<Bool> {
        Binding(
            get: { pendingHoldingRemoval != nil },
            set: { if !$0 { pendingHoldingRemoval = nil } }
        )
    }

    private var countLabel: String {
        switch tab {
        case .stocks: "\(model.quotes.count) 支股票"
        case .funds: "\(model.funds.count) 只基金"
        case .holdings: "\(model.holdings.count) 笔持仓"
        }
    }

    private var currentTabIsStale: Bool {
        tab == .stocks ? model.isStale : (tab == .funds && model.fundsAreStale)
    }

    private var cacheNoticeID: String {
        "\(tab.rawValue)-\(model.selectedGroupID ?? -1)-\(currentTabIsStale)"
    }

    private var isShowingDetail: Bool {
        selectedQuote != nil || selectedFund != nil || selectedHolding != nil
    }

    private func dismissDetail() {
        selectedQuote = nil
        selectedFund = nil
        selectedHolding = nil
    }

    @ViewBuilder
    private var detailOverlay: some View {
        if isShowingDetail {
            ZStack {
                Color.black.opacity(0.14)
                    .contentShape(Rectangle())
                    .onTapGesture { dismissDetail() }
                    .accessibilityLabel("关闭详情")
                Group {
                    if let quote = selectedQuote {
                        WatchlistQuoteDetailSheet(quote: quote, onClose: dismissDetail)
                    } else if let fund = selectedFund {
                        FundDetailSheet(fund: fund, onClose: dismissDetail)
                    } else if let holding = selectedHolding {
                        HoldingDetailCard(holding: holding, quote: model.holdingQuotes[holding.symbol], onClose: dismissDetail)
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 18))
                .overlay { RoundedRectangle(cornerRadius: 18).stroke(MyFundPalette.separator) }
                .shadow(color: .black.opacity(0.14), radius: 24, y: 8)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @MainActor
    private func refreshCurrentTab() async {
        guard !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        switch tab {
        case .stocks:
            await model.load(apiClient: environment.apiClient, preview: environment.isPreview, force: true)
        case .funds:
            await model.loadFunds(apiClient: environment.apiClient, preview: environment.isPreview)
        case .holdings:
            await model.loadHoldings(apiClient: environment.apiClient, preview: environment.isPreview)
        }
    }

    @ViewBuilder
    private var contentTable: some View {
        switch tab {
        case .stocks:
            quoteTable
        case .funds:
            FundWatchlistTable(
                funds: model.funds,
                isLoading: model.isLoading,
                onOpen: { selectedFund = $0 },
                onRemove: { pendingFundRemoval = $0 }
            )
        case .holdings:
            HoldingsTable(
                holdings: model.holdings,
                quotes: model.holdingQuotes,
                fx: model.holdingFX,
                onOpen: { selectedHolding = $0 },
                onEdit: {
                    editingHolding = $0
                    showingHoldingSheet = true
                },
                onRemove: { pendingHoldingRemoval = $0 }
            )
        }
    }

    private var quoteTable: some View {
        VStack(spacing: 0) {
            WatchlistHeaderRow()
            Divider()

            if model.isLoading && model.quotes.isEmpty {
                LoadingOverlay(title: "正在读取自选行情…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if model.quotes.isEmpty {
                ContentUnavailableView {
                    Label("暂无自选股票", systemImage: "chart.line.uptrend.xyaxis")
                } description: {
                    Text("添加股票后，价格、涨跌和区间位置会显示在这里。")
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(model.quotes) { quote in
                            WatchlistQuoteRow(
                                quote: quote,
                                onOpen: { selectedQuote = quote },
                                onRemove: { pendingRemoval = quote }
                            )
                            if quote.id != model.quotes.last?.id { Divider() }
                        }
                    }
                }
            }
        }
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipped()
    }
}

private struct WatchlistHeaderRow: View {
    var body: some View {
        HStack(spacing: StockTableColumns.spacing) {
            Text("股票代码").frame(width: StockTableColumns.symbol, alignment: .leading)
            Text("价格").frame(width: StockTableColumns.price, alignment: .leading)
            Text("涨跌").frame(width: StockTableColumns.change, alignment: .leading)
            Text("市值").frame(width: StockTableColumns.marketCap, alignment: .leading)
            Text("日内区间").frame(minWidth: StockTableColumns.range, maxWidth: .infinity, alignment: .leading)
            Text("52 周区间").frame(minWidth: StockTableColumns.range, maxWidth: .infinity, alignment: .leading)
            Text("操作").frame(width: StockTableColumns.action, alignment: .trailing)
        }
        .font(.system(size: 11.5, weight: .medium))
        .foregroundStyle(MyFundPalette.tertiaryText)
        .padding(.horizontal, StockTableColumns.horizontalPadding)
        .frame(height: 46)
        .background(MyFundPalette.secondarySurface.opacity(0.42))
    }
}

private struct WatchlistQuoteRow: View {
    let quote: WatchlistQuote
    let onOpen: () -> Void
    let onRemove: () -> Void
    @State private var hovering = false

    var body: some View {
        HStack(spacing: StockTableColumns.spacing) {
            VStack(alignment: .leading, spacing: 4) {
                Text(quote.symbol).font(.system(size: 14, weight: .bold))
                Text(quote.name.isEmpty ? "—" : quote.name)
                    .font(.system(size: 11.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(1)
            }
            .frame(width: StockTableColumns.symbol, alignment: .leading)

            Text(formattedPrice)
                .font(.system(size: 14, weight: .semibold))
                .lineLimit(1)
                .minimumScaleFactor(0.84)
                .frame(width: StockTableColumns.price, alignment: .leading)
            Text(formattedChange)
                .font(.system(size: 13.5, weight: .semibold))
                .foregroundStyle(changeColor)
                .lineLimit(1)
                .minimumScaleFactor(0.82)
                .frame(width: StockTableColumns.change, alignment: .leading)
            Text(formatMarketCap(quote.marketCap))
                .font(.system(size: 13))
                .lineLimit(1)
                .minimumScaleFactor(0.84)
                .frame(width: StockTableColumns.marketCap, alignment: .leading)
            RangeCell(low: quote.dayLow, high: quote.dayHigh, value: quote.price, color: changeColor)
                .frame(minWidth: StockTableColumns.range, maxWidth: .infinity)
            RangeCell(low: quote.low52Week, high: quote.high52Week, value: quote.price, color: changeColor)
                .frame(minWidth: StockTableColumns.range, maxWidth: .infinity)

            Menu {
                Button("查看行情详情", systemImage: "chart.xyaxis.line", action: onOpen)
                Button("移出自选", systemImage: "trash", role: .destructive, action: onRemove)
            } label: { Image(systemName: "ellipsis").frame(width: 28, height: 28) }
                .menuStyle(.borderlessButton)
                .frame(width: StockTableColumns.action, alignment: .trailing)
                .opacity(hovering ? 1 : 0.36)
        }
        .padding(.horizontal, StockTableColumns.horizontalPadding)
        .frame(height: 76)
        .contentShape(Rectangle())
        .background(hovering ? MyFundPalette.secondarySurface.opacity(0.58) : Color.clear)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
        .onTapGesture(perform: onOpen)
    }

    private var currencyPrefix: String {
        if quote.symbol.range(of: #"^[A-Za-z]"#, options: .regularExpression) != nil { return "$" }
        if quote.symbol.count == 5 { return "HK$" }
        return "¥"
    }

    private var formattedPrice: String {
        guard let price = quote.price else { return "—" }
        return "\(currencyPrefix)\(price.formatted(.number.precision(.fractionLength(0 ... 2))))"
    }

    private var formattedChange: String {
        guard let change = quote.change, let percent = quote.changePercent else { return "—" }
        let arrow = change >= 0 ? "↑" : "↓"
        let sign = change >= 0 ? "+" : ""
        return "\(arrow) \(sign)\(currencyPrefix)\(change.formatted(.number.precision(.fractionLength(0 ... 2)))) (\(sign)\(percent.formatted(.number.precision(.fractionLength(2))))%)"
    }

    private var changeColor: Color { (quote.change ?? 0) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown }

    private func formatMarketCap(_ value: Double?) -> String {
        guard let value else { return "—" }
        if value >= 1_000_000_000_000 {
            return "¥\((value / 1_000_000_000_000).formatted(.number.precision(.fractionLength(2))))万亿"
        }
        if value >= 100_000_000 {
            return "¥\((value / 100_000_000).formatted(.number.precision(.fractionLength(2))))亿"
        }
        return value.formatted(.number.notation(.compactName))
    }
}

/// The expanded split-view can leave the page with about 820 points after its
/// outer padding. Keep the table's intrinsic minimum below that boundary so it
/// cannot widen the whole detail column and push the trailing header action
/// outside the window.
private enum StockTableColumns {
    static let spacing: CGFloat = 12
    static let horizontalPadding: CGFloat = 16
    static let symbol: CGFloat = 128
    static let price: CGFloat = 88
    static let change: CGFloat = 140
    static let marketCap: CGFloat = 96
    static let range: CGFloat = 96
    static let action: CGFloat = 30
}

private struct RangeCell: View {
    let low: Double?
    let high: Double?
    let value: Double?
    let color: Color

    private var position: Double {
        guard let low, let high, let value, high > low else { return 0.5 }
        return min(max((value - low) / (high - low), 0), 1)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(rangeText).font(.system(size: 12.5)).lineLimit(1)
            GeometryReader { proxy in
                ZStack(alignment: .leading) {
                    Capsule().fill(MyFundPalette.separator).frame(height: 3)
                    Capsule().fill(color).frame(width: 2, height: 10)
                        .offset(x: max(0, proxy.size.width * position - 1), y: -3.5)
                }
            }
            .frame(height: 4)
        }
    }

    private var rangeText: String {
        guard let low, let high else { return "—" }
        return "\(low.formatted(.number.precision(.fractionLength(0 ... 2)))) – \(high.formatted(.number.precision(.fractionLength(0 ... 2))))"
    }
}

private struct FundWatchlistTable: View {
    let funds: [FundWatchlistItem]
    let isLoading: Bool
    let onOpen: (FundWatchlistItem) -> Void
    let onRemove: (FundWatchlistItem) -> Void

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: FundTableColumns.spacing) {
                Text("基金代码").frame(width: FundTableColumns.code, alignment: .leading)
                Text("最新净值").frame(width: FundTableColumns.nav, alignment: .leading)
                Text("单日涨跌").frame(width: FundTableColumns.change, alignment: .leading)
                Text("盘中估值").frame(width: FundTableColumns.estimate, alignment: .leading)
                Text("近 3 月").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)
                Text("近 6 月").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)
                Text("近 1 年").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)
                Text("操作").frame(width: FundTableColumns.action, alignment: .trailing)
            }
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(MyFundPalette.tertiaryText)
            .padding(.horizontal, FundTableColumns.horizontalPadding)
            .frame(height: 46)
            .background(MyFundPalette.secondarySurface.opacity(0.42))
            Divider()

            if isLoading && funds.isEmpty {
                LoadingOverlay(title: "正在读取基金净值…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if funds.isEmpty {
                ContentUnavailableView {
                    Label("暂无自选基金", systemImage: "chart.pie")
                } description: {
                    Text("添加场外基金后，可同时查看净值、盘中估值和区间收益。")
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(funds) { fund in
                            FundWatchlistRow(fund: fund, onOpen: { onOpen(fund) }, onRemove: { onRemove(fund) })
                            if fund.id != funds.last?.id { Divider() }
                        }
                    }
                }
            }
        }
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipped()
    }
}

private struct FundWatchlistRow: View {
    let fund: FundWatchlistItem
    let onOpen: () -> Void
    let onRemove: () -> Void
    @State private var hovering = false

    var body: some View {
        HStack(spacing: FundTableColumns.spacing) {
            VStack(alignment: .leading, spacing: 4) {
                Text(fund.code).font(.system(size: 14, weight: .bold))
                Text(fund.name.isEmpty ? "—" : fund.name)
                    .font(.system(size: 11.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .lineLimit(1)
            }
            .frame(width: FundTableColumns.code, alignment: .leading)

            VStack(alignment: .leading, spacing: 4) {
                Text(number(fund.nav, digits: 4)).font(.system(size: 14, weight: .semibold))
                Text(fund.navDate ?? "—").font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
            }
            .frame(width: FundTableColumns.nav, alignment: .leading)
            valueText(fund.changePercent, prefix: fund.changePercent.map { $0 >= 0 ? "↑ " : "↓ " } ?? "")
                .lineLimit(1)
                .minimumScaleFactor(0.84)
                .frame(width: FundTableColumns.change, alignment: .leading)
            valueText(fund.estimate?.estimatedChangePercent, prefix: "")
                .lineLimit(1)
                .minimumScaleFactor(0.84)
                .frame(width: FundTableColumns.estimate, alignment: .leading)
            valueText(fund.return3M, prefix: "").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)
            valueText(fund.return6M, prefix: "").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)
            valueText(fund.return12M, prefix: "").frame(minWidth: FundTableColumns.returnPeriod, maxWidth: .infinity, alignment: .leading)

            Menu {
                Button("查看净值详情", systemImage: "chart.line.uptrend.xyaxis", action: onOpen)
                Button("移出自选基金", systemImage: "trash", role: .destructive, action: onRemove)
            } label: { Image(systemName: "ellipsis").frame(width: 28, height: 28) }
                .menuStyle(.borderlessButton)
                .frame(width: FundTableColumns.action, alignment: .trailing)
                .opacity(hovering ? 1 : 0.36)
        }
        .padding(.horizontal, FundTableColumns.horizontalPadding)
        .frame(height: 76)
        .contentShape(Rectangle())
        .background(hovering ? MyFundPalette.secondarySurface.opacity(0.58) : Color.clear)
        .animation(.easeOut(duration: 0.12), value: hovering)
        .onHover { hovering = $0 }
        .onTapGesture(perform: onOpen)
    }

    private func valueText(_ value: Double?, prefix: String) -> some View {
        let tone = (value ?? 0) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown
        let sign = (value ?? 0) > 0 ? "+" : ""
        return Text(value.map { "\(prefix)\(sign)\($0.formatted(.number.precision(.fractionLength(2))))%" } ?? "—")
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(value == nil ? MyFundPalette.tertiaryText : tone)
    }

    private func number(_ value: Double?, digits: Int) -> String {
        value?.formatted(.number.precision(.fractionLength(0 ... digits))) ?? "—"
    }
}

private enum FundTableColumns {
    static let spacing: CGFloat = 10
    static let horizontalPadding: CGFloat = 16
    static let code: CGFloat = 132
    static let nav: CGFloat = 88
    static let change: CGFloat = 120
    static let estimate: CGFloat = 100
    static let returnPeriod: CGFloat = 72
    static let action: CGFloat = 30
}

private enum HoldingTableColumns {
    static let spacing: CGFloat = 8
    static let horizontalPadding: CGFloat = 12
    static let asset: CGFloat = 110
    static let type: CGFloat = 56
    static let price: CGFloat = 92
    static let quantity: CGFloat = 82
    static let value: CGFloat = 90
    static let pnl: CGFloat = 90
    static let cost: CGFloat = 78
    static let account: CGFloat = 64
    static let action: CGFloat = 28
}

private struct HoldingsTable: View {
    let holdings: [HoldingItem]
    let quotes: [String: HoldingQuote]
    let fx: HoldingFXResponse
    let onOpen: (HoldingItem) -> Void
    let onEdit: (HoldingItem) -> Void
    let onRemove: (HoldingItem) -> Void
    @State private var hoveredHoldingID: Int?

    private var totalCost: Double {
        holdings.compactMap { holding in holding.costAmount.map { $0 * fxRate(for: holding.currency) } }.reduce(0, +)
    }
    private var totalValue: Double {
        holdings.compactMap { holding in
            guard let quantity = holding.quantity, let price = effectivePrice(for: holding) else { return nil }
            return quantity * price * fxRate(for: holding.currency)
        }.reduce(0, +)
    }

    var body: some View {
        VStack(spacing: 14) {
            HStack(spacing: 12) {
                holdingMetric("估算总市值（CNY）", value: money(totalValue), icon: "chart.pie.fill", tone: .primary)
                holdingMetric("总成本（CNY）", value: money(totalCost), icon: "tray.full", tone: .primary)
                holdingMetric("持仓盈亏（CNY）", value: signedMoney(totalValue - totalCost), icon: "arrow.up.arrow.down", tone: (totalValue - totalCost) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown)
            }

            VStack(spacing: 0) {
                HStack(spacing: HoldingTableColumns.spacing) {
                    Text("标的").frame(width: HoldingTableColumns.asset, alignment: .leading)
                    Text("类型").frame(width: HoldingTableColumns.type, alignment: .leading)
                    Text("现价 / 估值").frame(width: HoldingTableColumns.price, alignment: .leading)
                    Text("数量 / 份额").frame(width: HoldingTableColumns.quantity, alignment: .leading)
                    Text("估算市值").frame(minWidth: HoldingTableColumns.value, maxWidth: .infinity, alignment: .leading)
                    Text("持仓盈亏").frame(minWidth: HoldingTableColumns.pnl, maxWidth: .infinity, alignment: .leading)
                    Text("成本价").frame(width: HoldingTableColumns.cost, alignment: .leading)
                    Text("账户").frame(width: HoldingTableColumns.account, alignment: .leading)
                    Text("操作").frame(width: HoldingTableColumns.action, alignment: .trailing)
                }
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(MyFundPalette.tertiaryText)
                .padding(.horizontal, HoldingTableColumns.horizontalPadding)
                .frame(height: 46)
                .background(MyFundPalette.secondarySurface.opacity(0.42))
                Divider()

                if holdings.isEmpty {
                    ContentUnavailableView {
                        Label("暂无持仓", systemImage: "briefcase")
                    } description: {
                        Text("你在 Web 端维护的持仓会同步显示在这里。")
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    ScrollView {
                        LazyVStack(spacing: 0) {
                            ForEach(holdings) { holding in
                                holdingRow(holding)
                                if holding.id != holdings.last?.id { Divider() }
                            }
                        }
                    }
                }
            }
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
            .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func holdingRow(_ holding: HoldingItem) -> some View {
        let price = effectivePrice(for: holding)
        let value = (holding.quantity != nil && price != nil) ? holding.quantity! * price! : nil
        let pnl = (value != nil && holding.costAmount != nil) ? value! - holding.costAmount! : nil
        let change = quotes[holding.symbol]?.estimateChangePercent ?? quotes[holding.symbol]?.changePercent
        return HStack(spacing: HoldingTableColumns.spacing) {
            VStack(alignment: .leading, spacing: 4) {
                Text(holding.symbol).font(.system(size: 14, weight: .bold))
                Text(holding.name.isEmpty ? "—" : holding.name).font(.system(size: 11.5)).foregroundStyle(MyFundPalette.secondaryText).lineLimit(1)
            }.frame(width: HoldingTableColumns.asset, alignment: .leading)
            StatusPill(title: assetTitle(holding.assetType), color: MyFundPalette.secondaryText)
                .frame(width: HoldingTableColumns.type, alignment: .leading)
            VStack(alignment: .leading, spacing: 4) {
                Text(price.map { currency(holding.currency) + formatted($0, digits: holding.assetType == "fund" ? 4 : 2) } ?? "—")
                    .font(.system(size: 13.5, weight: .semibold))
                    .lineLimit(1)
                    .minimumScaleFactor(0.82)
                Text(change.map { ($0 >= 0 ? "+" : "") + formatted($0, digits: 2) + "%" } ?? "行情暂缺")
                    .font(.caption2)
                    .foregroundStyle(change == nil ? MyFundPalette.tertiaryText : ((change ?? 0) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown))
            }.frame(width: HoldingTableColumns.price, alignment: .leading)
            Text(holding.quantity.map { formatted($0, digits: 3) } ?? "—")
                .font(.system(size: 13)).lineLimit(1).minimumScaleFactor(0.82)
                .frame(width: HoldingTableColumns.quantity, alignment: .leading)
            Text(value.map { currency(holding.currency) + formatted($0, digits: 2) } ?? "—")
                .font(.system(size: 13, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.82)
                .frame(minWidth: HoldingTableColumns.value, maxWidth: .infinity, alignment: .leading)
            Text(pnl.map { (($0 >= 0) ? "+" : "") + currency(holding.currency) + formatted($0, digits: 2) } ?? "—")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(pnl == nil ? MyFundPalette.tertiaryText : ((pnl ?? 0) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown))
                .lineLimit(1)
                .minimumScaleFactor(0.82)
                .frame(minWidth: HoldingTableColumns.pnl, maxWidth: .infinity, alignment: .leading)
            Text(holding.costPrice.map { currency(holding.currency) + formatted($0, digits: 4) } ?? "—")
                .font(.system(size: 13)).lineLimit(1).minimumScaleFactor(0.82)
                .frame(width: HoldingTableColumns.cost, alignment: .leading)
            Text(holding.account ?? "—").font(.system(size: 12)).foregroundStyle(MyFundPalette.secondaryText).lineLimit(1)
                .frame(width: HoldingTableColumns.account, alignment: .leading)
            Menu {
                Button("编辑持仓", systemImage: "pencil") { onEdit(holding) }
                Button("删除持仓", systemImage: "trash", role: .destructive) { onRemove(holding) }
            } label: { Image(systemName: "ellipsis").frame(width: 28, height: 28) }
                .menuStyle(.borderlessButton)
                .frame(width: HoldingTableColumns.action, alignment: .trailing)
                .opacity(hoveredHoldingID == holding.id ? 1 : 0.36)
        }
        .padding(.horizontal, HoldingTableColumns.horizontalPadding)
        .frame(height: 76)
        .contentShape(Rectangle())
        .background(hoveredHoldingID == holding.id ? MyFundPalette.secondarySurface.opacity(0.58) : Color.clear)
        .onTapGesture { onOpen(holding) }
        .accessibilityAction(named: "查看持仓详情") { onOpen(holding) }
        .animation(.easeOut(duration: 0.12), value: hoveredHoldingID == holding.id)
        .onHover { hovering in
            hoveredHoldingID = hovering ? holding.id : (hoveredHoldingID == holding.id ? nil : hoveredHoldingID)
        }
    }

    private func holdingMetric(_ title: String, value: String, icon: String, tone: Color) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon).font(.system(size: 16, weight: .semibold)).foregroundStyle(tone)
                .frame(width: 34, height: 34).background(tone.opacity(0.08), in: Circle())
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                Text(value).font(.system(size: 17, weight: .bold)).foregroundStyle(tone)
            }
            Spacer()
        }
        .padding(.horizontal, 16)
        .frame(maxWidth: .infinity, minHeight: 68)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func effectivePrice(for holding: HoldingItem) -> Double? {
        let quote = quotes[holding.symbol]
        if holding.assetType == "fund" { return quote?.estimateNAV ?? quote?.price }
        return quote?.price
    }

    private func fxRate(for currency: String) -> Double {
        if currency == "USD" { return fx.usdCNY ?? 1 }
        if currency == "HKD" { return fx.hkdCNY ?? 1 }
        return 1
    }

    private func assetTitle(_ type: String) -> String {
        switch type { case "fund": "基金"; case "hk": "港股"; case "us": "美股"; case "gold": "黄金"; default: "A 股" }
    }
    private func currency(_ value: String) -> String { value == "USD" ? "$" : (value == "HKD" ? "HK$" : "¥") }
    private func formatted(_ value: Double, digits: Int) -> String { value.formatted(.number.precision(.fractionLength(0 ... digits))) }
    private func money(_ value: Double) -> String { "¥" + formatted(value, digits: 2) }
    private func signedMoney(_ value: Double) -> String { (value >= 0 ? "+" : "") + money(value) }
}

private struct GroupEditorSheet: View {
    @Environment(\.dismiss) private var dismiss
    let mode: WatchlistFoundationView.GroupEditorMode
    let isMutating: Bool
    let onSubmit: (String) async -> Bool
    @State private var name: String
    @State private var isSubmitting = false
    @State private var validationMessage: String?

    init(
        mode: WatchlistFoundationView.GroupEditorMode,
        initialName: String,
        isMutating: Bool,
        onSubmit: @escaping (String) async -> Bool
    ) {
        self.mode = mode
        self.isMutating = isMutating
        self.onSubmit = onSubmit
        _name = State(initialValue: initialName)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(mode == .create ? "新建自选分组" : "重命名自选分组")
                        .font(MyFundTypography.sheetTitle)
                    Text(mode == .create ? "为不同策略或市场建立独立列表。" : "分组内标的和自动化引用不受影响。")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { dismiss() } label: { Image(systemName: "xmark").frame(width: 28, height: 28) }
                    .buttonStyle(.plain)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("分组名称").font(.system(size: 12.5, weight: .semibold))
                TextField("例如：长期持有、港股观察", text: $name)
                    .textFieldStyle(.plain)
                    .padding(.horizontal, 12)
                    .frame(height: 42)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                    .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                    .onSubmit(submit)
                Text("\(name.count) / 64")
                    .font(.caption2)
                    .foregroundStyle(name.count > 64 ? MyFundPalette.marketUp : MyFundPalette.tertiaryText)
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }

            if let validationMessage { ErrorBanner(message: validationMessage) }

            HStack {
                Spacer()
                Button("取消") { dismiss() }.buttonStyle(SecondaryActionButtonStyle())
                Button(isSubmitting || isMutating ? "正在保存…" : (mode == .create ? "创建分组" : "保存")) { submit() }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(isSubmitting || isMutating)
            }
        }
        .padding(24)
        .frame(width: 470)
        .background(MyFundPalette.appBackground)
    }

    private func submit() {
        let normalized = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else {
            validationMessage = "请输入分组名称"
            return
        }
        guard normalized.count <= 64 else {
            validationMessage = "分组名称最多 64 个字符"
            return
        }
        validationMessage = nil
        isSubmitting = true
        Task {
            let succeeded = await onSubmit(normalized)
            isSubmitting = false
            if succeeded { dismiss() }
        }
    }
}

private struct HoldingsOCRReviewSheet: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: WatchlistViewModel
    @Binding var isPresented: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                Image(systemName: "viewfinder.circle.fill")
                    .font(.system(size: 28))
                    .foregroundStyle(MyFundPalette.systemBlue)
                VStack(alignment: .leading, spacing: 5) {
                    Text("确认识别结果")
                        .font(MyFundTypography.sheetTitle)
                    Text("识别结果尚未写入账户。请检查代码、数量和成本，确认后再批量导入。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                StatusPill(title: "\(model.ocrDrafts.count) 条", color: MyFundPalette.systemBlue)
                Button { isPresented = false } label: { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            .padding(24)
            .background(MyFundPalette.surface)
            Divider()

            ScrollView {
                LazyVStack(spacing: 12) {
                    ForEach(Array(model.ocrDrafts.indices), id: \.self) { index in
                        ocrRow(index)
                    }
                    if model.ocrDrafts.isEmpty {
                        ContentUnavailableView("没有待导入持仓", systemImage: "doc.text.magnifyingglass")
                            .frame(maxWidth: .infinity, minHeight: 280)
                    }
                    if let error = model.errorMessage { ErrorBanner(message: error) }
                }
                .padding(20)
            }

            Divider()
            HStack(spacing: 12) {
                Image(systemName: "lock.shield")
                Text("截图只用于本次识别，后端完成 OCR 后立即清理临时图片。")
                    .font(.caption)
                Spacer()
                Button("取消") { isPresented = false }
                    .buttonStyle(SecondaryActionButtonStyle())
                Button(model.isSavingOCR ? "正在导入…" : "导入全部") {
                    Task {
                        let completed = await model.saveOCRDrafts(
                            apiClient: environment.apiClient,
                            preview: environment.isPreview
                        )
                        if completed { isPresented = false }
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(model.ocrDrafts.isEmpty || model.isSavingOCR)
            }
            .foregroundStyle(MyFundPalette.tertiaryText)
            .padding(.horizontal, 24)
            .frame(height: 70)
            .background(MyFundPalette.surface)
        }
        .frame(width: 980, height: 700)
        .background(MyFundPalette.appBackground)
    }

    private func ocrRow(_ index: Int) -> some View {
        let draft = model.ocrDrafts[index]
        return VStack(alignment: .leading, spacing: 13) {
            HStack(spacing: 10) {
                Text("#\(index + 1)")
                    .font(.system(size: 12, weight: .bold))
                    .foregroundStyle(MyFundPalette.tertiaryText)
                    .frame(width: 28, height: 28)
                    .background(MyFundPalette.secondarySurface, in: Circle())
                Picker("类型", selection: Binding(
                    get: { model.ocrDrafts[index].assetType },
                    set: { model.setOCRAssetType($0, at: index) }
                )) {
                    Text("A 股").tag("stock")
                    Text("港股").tag("hk")
                    Text("美股").tag("us")
                    Text("基金").tag("fund")
                    Text("黄金").tag("gold")
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(width: 110)
                Text(draft.name.isEmpty ? "待补充名称" : draft.name)
                    .font(.system(size: 14, weight: .bold))
                    .lineLimit(1)
                Spacer()
                if draft.derivedCostPrice == nil {
                    StatusPill(title: "需补成本", color: MyFundPalette.warning)
                } else {
                    StatusPill(title: "可导入", color: MyFundPalette.success)
                }
                Button(role: .destructive) { model.removeOCRDraft(at: index) } label: {
                    Image(systemName: "trash").frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .help("移除这条识别结果")
            }

            if draft.assetType == "gold" {
                HStack(alignment: .top, spacing: 12) {
                    compactPicker("黄金类型", selection: Binding(
                        get: { model.ocrDrafts[index].goldSubType },
                        set: {
                            model.updateOCRDraft(index, keyPath: \.goldSubType, value: $0)
                            if $0 == "physical" {
                                model.updateOCRDraft(index, keyPath: \.symbol, value: "AU9999")
                            }
                        }
                    ), options: [("accumulated", "积存金"), ("physical", "实物金")])
                    if draft.goldSubType == "accumulated" {
                        compactBankPicker(index)
                    } else {
                        ocrField("产品名称", index: index, keyPath: \.name, prompt: "实物黄金")
                    }
                    ocrField("克数", index: index, keyPath: \.quantity, prompt: "0")
                    ocrField("成本 / 克", index: index, keyPath: \.costPrice, prompt: "可由市值推算")
                }
            } else {
                HStack(alignment: .top, spacing: 12) {
                    ocrField("代码", index: index, keyPath: \.symbol, prompt: "必填")
                    ocrField("名称", index: index, keyPath: \.name, prompt: "持仓名称")
                    ocrField(draft.assetType == "fund" ? "份额" : "数量", index: index, keyPath: \.quantity, prompt: "0")
                    ocrField("成本价", index: index, keyPath: \.costPrice, prompt: "可由市值推算")
                }
            }

            HStack(alignment: .top, spacing: 12) {
                ocrField("识别市值", index: index, keyPath: \.marketValue, prompt: "可选")
                ocrField("识别盈亏", index: index, keyPath: \.profit, prompt: "可选")
                ocrField("账户", index: index, keyPath: \.account, prompt: "可选")
                ocrField("备注", index: index, keyPath: \.note, prompt: "可选")
            }
        }
        .padding(16)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(MyFundPalette.separator) }
    }

    private func ocrField(
        _ title: String,
        index: Int,
        keyPath: WritableKeyPath<HoldingOCRDraft, String>,
        prompt: String
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.system(size: 10.5, weight: .semibold)).foregroundStyle(MyFundPalette.tertiaryText)
            TextField(prompt, text: Binding(
                get: { model.ocrDrafts.indices.contains(index) ? model.ocrDrafts[index][keyPath: keyPath] : "" },
                set: { model.updateOCRDraft(index, keyPath: keyPath, value: $0) }
            ))
            .textFieldStyle(.plain)
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
            .overlay { RoundedRectangle(cornerRadius: 7).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity)
    }

    private func compactPicker(
        _ title: String,
        selection: Binding<String>,
        options: [(String, String)]
    ) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.system(size: 10.5, weight: .semibold)).foregroundStyle(MyFundPalette.tertiaryText)
            Picker(title, selection: selection) {
                ForEach(options, id: \.0) { Text($0.1).tag($0.0) }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .frame(maxWidth: .infinity, minHeight: 36, alignment: .leading)
            .padding(.horizontal, 6)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 7))
            .overlay { RoundedRectangle(cornerRadius: 7).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity)
    }

    private func compactBankPicker(_ index: Int) -> some View {
        compactPicker("开户银行", selection: Binding(
            get: { model.ocrDrafts.indices.contains(index) ? model.ocrDrafts[index].bankCode : "" },
            set: { model.setOCRBank($0, at: index) }
        ), options: [("", "请选择")] + model.goldBanks.map { ($0.code, $0.name) })
    }
}

private struct HoldingEditorSheet: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: WatchlistViewModel
    let holding: HoldingItem?
    @Binding var isPresented: Bool

    @State private var assetKind: String
    @State private var query = ""
    @State private var selected: SecuritySearchResult?
    @State private var goldSubType: String
    @State private var selectedBankCode: String
    @State private var goldName: String
    @State private var quantity: String
    @State private var costPrice: String
    @State private var account: String
    @State private var note: String
    @State private var validationMessage: String?

    init(model: WatchlistViewModel, holding: HoldingItem?, isPresented: Binding<Bool>) {
        self.model = model
        self.holding = holding
        _isPresented = isPresented
        _assetKind = State(initialValue: holding?.assetType == "gold" ? "gold" : (holding?.assetType == "fund" ? "fund" : "stock"))
        _goldSubType = State(initialValue: holding?.goldSubType == "physical" ? "physical" : "accumulated")
        _selectedBankCode = State(initialValue: holding?.bankCode ?? (holding?.goldSubType == "accumulated" ? holding?.symbol ?? "" : ""))
        _goldName = State(initialValue: holding?.name ?? "")
        _quantity = State(initialValue: holding?.quantity.map { String($0) } ?? "")
        _costPrice = State(initialValue: holding?.costPrice.map { String($0) } ?? "")
        _account = State(initialValue: holding?.account ?? "")
        _note = State(initialValue: holding?.note ?? "")
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(holding == nil ? "添加持仓" : "编辑持仓")
                        .font(MyFundTypography.sheetTitle)
                    Text(holding == nil ? "记录数量与成本，行情和盈亏由服务端实时合并。" : "调整数量、成本和备注，标的身份保持不变。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { isPresented = false } label: { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain)
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            .padding(24)
            .background(MyFundPalette.surface)
            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    if let holding {
                        HStack(spacing: 13) {
                            Image(systemName: holding.assetType == "gold" ? "seal.fill" : (holding.assetType == "fund" ? "chart.pie" : "chart.line.uptrend.xyaxis"))
                                .font(.system(size: 18, weight: .semibold))
                                .frame(width: 42, height: 42)
                                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                            VStack(alignment: .leading, spacing: 3) {
                                Text("\(holding.symbol)  \(holding.name)").font(.system(size: 14, weight: .bold))
                                Text(holding.assetType == "gold" ? (holding.goldSubType == "physical" ? "实物黄金" : "银行积存金") : (holding.assetType == "fund" ? "场外基金" : "股票持仓"))
                                    .font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                            }
                            Spacer()
                        }
                        .padding(14)
                        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 10))
                        .overlay { RoundedRectangle(cornerRadius: 10).stroke(MyFundPalette.separator) }
                    } else {
                        PillSegment(options: [("stock", "股票"), ("fund", "基金"), ("gold", "黄金")], selection: $assetKind)

                        if assetKind == "gold" {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("黄金类型").font(.system(size: 12.5, weight: .semibold))
                                PillSegment(options: [("accumulated", "积存金"), ("physical", "实物金")], selection: $goldSubType)
                            }

                            if goldSubType == "accumulated" {
                                VStack(alignment: .leading, spacing: 7) {
                                    Text("开户银行").font(.system(size: 11.5, weight: .semibold)).foregroundStyle(MyFundPalette.secondaryText)
                                    Picker("开户银行", selection: $selectedBankCode) {
                                        Text("请选择银行").tag("")
                                        ForEach(model.goldBanks) { bank in
                                            Text("\(bank.name) · \(bank.code)").tag(bank.code)
                                        }
                                    }
                                    .labelsHidden()
                                    .pickerStyle(.menu)
                                    .frame(maxWidth: .infinity, minHeight: 40, alignment: .leading)
                                    .padding(.horizontal, 8)
                                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                                    .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
                                }
                            } else {
                                editorField("产品名称", text: $goldName, prompt: "例如：投资金条")
                            }

                            HStack(spacing: 12) {
                                Image(systemName: "waveform.path.ecg")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(MyFundPalette.warning)
                                    .frame(width: 34, height: 34)
                                    .background(MyFundPalette.warning.opacity(0.09), in: Circle())
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(goldSubType == "physical" ? "AU9999 参考金价" : "AU(T+D) 参考金价")
                                        .font(.system(size: 11.5)).foregroundStyle(MyFundPalette.secondaryText)
                                    Text(model.goldPrice?.price.map { "¥" + $0.formatted(.number.precision(.fractionLength(2))) + " / 克" } ?? "行情暂不可用")
                                        .font(.system(size: 17, weight: .bold))
                                }
                                Spacer()
                                if model.isLoadingGoldOptions {
                                    ProgressView().controlSize(.small)
                                } else if let source = model.goldPrice?.source {
                                    Text(source).font(.caption2).foregroundStyle(MyFundPalette.tertiaryText)
                                }
                            }
                            .padding(.horizontal, 14)
                            .frame(minHeight: 62)
                            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 10))
                            .overlay { RoundedRectangle(cornerRadius: 10).stroke(MyFundPalette.separator) }
                        } else {
                            VStack(alignment: .leading, spacing: 8) {
                                Text("搜索标的").font(.system(size: 12.5, weight: .semibold))
                                HStack(spacing: 9) {
                                    Image(systemName: "magnifyingglass").foregroundStyle(MyFundPalette.tertiaryText)
                                    TextField(assetKind == "fund" ? "基金代码或名称" : "股票代码或名称", text: $query)
                                        .textFieldStyle(.plain)
                                    if model.isSearching { ProgressView().controlSize(.small) }
                                }
                                .padding(.horizontal, 12)
                                .frame(height: 42)
                                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                                .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                            }

                            if !query.isEmpty {
                                ScrollView {
                                    LazyVStack(spacing: 6) {
                                        ForEach(model.searchResults.prefix(6)) { security in
                                            Button {
                                                selected = security
                                                query = security.code
                                            } label: {
                                                HStack {
                                                    VStack(alignment: .leading, spacing: 3) {
                                                        Text(security.code).font(.system(size: 13.5, weight: .bold))
                                                        Text(security.name).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                                                    }
                                                    Spacer()
                                                    StatusPill(title: security.marketTitle, color: MyFundPalette.secondaryText)
                                                    Image(systemName: selected?.id == security.id ? "checkmark.circle.fill" : "circle")
                                                        .foregroundStyle(selected?.id == security.id ? MyFundPalette.success : MyFundPalette.tertiaryText)
                                                }
                                                .padding(.horizontal, 12)
                                                .frame(height: 54)
                                                .background(selected?.id == security.id ? MyFundPalette.selectedSurface : MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 9))
                                                .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                                .frame(maxHeight: 182)
                            }
                        }
                    }

                    HStack(alignment: .top, spacing: 14) {
                        editorField(assetKind == "gold" || holding?.assetType == "gold" ? "克数" : (assetKind == "fund" || holding?.assetType == "fund" ? "份额" : "数量"), text: $quantity, prompt: "大于 0")
                        editorField(assetKind == "gold" || holding?.assetType == "gold" ? "成本价 / 克" : "成本价", text: $costPrice, prompt: assetKind == "gold" || holding?.assetType == "gold" ? "元 / 克" : "每股 / 每份")
                    }
                    HStack(alignment: .top, spacing: 14) {
                        editorField("账户（可选）", text: $account, prompt: "例如：主账户")
                        editorField("备注（可选）", text: $note, prompt: "持仓策略或用途")
                    }

                    if let validationMessage {
                        ErrorBanner(message: validationMessage)
                    }
                }
                .padding(24)
            }

            Divider()
            HStack {
                Text("市值与盈亏根据最新行情自动计算")
                    .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                Spacer()
                Button("取消") { isPresented = false }.buttonStyle(SecondaryActionButtonStyle())
                Button(model.isMutating ? "正在保存…" : "保存持仓") { save() }
                    .buttonStyle(PrimaryActionButtonStyle())
                    .disabled(model.isMutating || !canSave)
            }
            .padding(.horizontal, 24)
            .frame(height: 70)
            .background(MyFundPalette.surface)
        }
        .frame(width: 620, height: 690)
        .background(MyFundPalette.appBackground)
        .task(id: query) {
            guard holding == nil, assetKind != "gold" else { return }
            do { try await Task.sleep(for: .milliseconds(280)) } catch { return }
            await model.search(
                query,
                type: assetKind == "fund" ? "fund" : nil,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
        }
        .task(id: "\(assetKind)-\(goldSubType)") {
            guard assetKind == "gold" else { return }
            await model.loadGoldOptions(
                subType: goldSubType,
                apiClient: environment.apiClient,
                preview: environment.isPreview
            )
            if goldSubType == "accumulated", selectedBankCode.isEmpty {
                selectedBankCode = model.goldBanks.first?.code ?? ""
            }
        }
        .onChange(of: query) { _, value in
            if selected?.code != value { selected = nil }
        }
        .onChange(of: assetKind) { _, _ in
            query = ""
            selected = nil
            model.clearSearch()
        }
        .onChange(of: goldSubType) { _, value in
            if value == "physical", goldName.isEmpty { goldName = "实物黄金" }
        }
        .onDisappear { model.clearSearch() }
    }

    private func editorField(_ title: String, text: Binding<String>, prompt: String) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.system(size: 11.5, weight: .semibold)).foregroundStyle(MyFundPalette.secondaryText)
            TextField(prompt, text: text)
                .textFieldStyle(.plain)
                .padding(.horizontal, 12)
                .frame(minHeight: 40)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 8))
                .overlay { RoundedRectangle(cornerRadius: 8).stroke(MyFundPalette.separator) }
        }
        .frame(maxWidth: .infinity)
    }

    private var canSave: Bool {
        guard holding == nil else { return true }
        if assetKind == "gold" {
            return goldSubType == "physical" || !selectedBankCode.isEmpty
        }
        return selected != nil
    }

    private func save() {
        guard let quantityValue = Double(quantity), quantityValue > 0 else {
            validationMessage = "请输入大于 0 的数量或份额"
            return
        }
        guard let costValue = Double(costPrice), costValue >= 0 else {
            validationMessage = "请输入有效的成本价"
            return
        }
        validationMessage = nil
        Task {
            let succeeded: Bool
            if let holding {
                succeeded = await model.updateHolding(
                    holding,
                    quantity: quantityValue,
                    costPrice: costValue,
                    account: account,
                    note: note,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
            } else if assetKind == "gold" {
                succeeded = await model.addGoldHolding(
                    subType: goldSubType,
                    bankCode: goldSubType == "accumulated" ? selectedBankCode : nil,
                    name: goldSubType == "physical" ? goldName : "",
                    quantity: quantityValue,
                    costPrice: costValue,
                    account: account,
                    note: note,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
            } else if let selected {
                succeeded = await model.addHolding(
                    selected,
                    quantity: quantityValue,
                    costPrice: costValue,
                    account: account,
                    note: note,
                    apiClient: environment.apiClient,
                    preview: environment.isPreview
                )
            } else {
                succeeded = false
            }
            if succeeded { isPresented = false }
        }
    }
}

private struct AddWatchlistAssetSheet: View {
    @EnvironmentObject private var environment: AppEnvironment
    @ObservedObject var model: WatchlistViewModel
    let assetType: String
    @Binding var isPresented: Bool
    @State private var query = ""
    @State private var selected: SecuritySearchResult?

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    Text(assetType == "fund" ? "添加场外基金" : "添加股票")
                        .font(MyFundTypography.sheetTitle)
                    Text(assetType == "fund" ? "搜索场外基金代码或名称，加入当前分组。" : "搜索 A 股、港股或美股代码与名称，选择准确标的后加入当前分组。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { isPresented = false } label: {
                    Image(systemName: "xmark").frame(width: 30, height: 30)
                }
                .buttonStyle(.plain)
                .foregroundStyle(MyFundPalette.secondaryText)
                .accessibilityLabel("关闭")
            }
            .padding(24)
            .background(MyFundPalette.surface)

            Divider()

            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("证券代码或名称")
                        .font(.system(size: 12.5, weight: .semibold))
                    HStack(spacing: 9) {
                        Image(systemName: "magnifyingglass")
                            .foregroundStyle(MyFundPalette.tertiaryText)
                        TextField(assetType == "fund" ? "例如 110022、易方达消费行业" : "例如 600519、腾讯控股、AAPL", text: $query)
                            .textFieldStyle(.plain)
                        if model.isSearching {
                            ProgressView().controlSize(.small)
                        } else if !query.isEmpty {
                            Button {
                                query = ""
                                selected = nil
                                model.clearSearch()
                            } label: { Image(systemName: "xmark.circle.fill") }
                                .buttonStyle(.plain)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                    }
                    .padding(.horizontal, 12)
                    .frame(height: 42)
                    .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
                    .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                }

                Group {
                    if query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        VStack(spacing: 10) {
                            Image(systemName: assetType == "fund" ? "chart.pie" : "chart.line.uptrend.xyaxis")
                                .font(.system(size: 27, weight: .light))
                            Text("输入代码或名称开始搜索")
                                .font(.system(size: 13, weight: .medium))
                            Text(assetType == "fund" ? "仅显示可由服务端校验的场外基金。" : "支持 A 股、港股和美股；标的身份由服务端统一校验。")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else if !model.isSearching && model.searchResults.isEmpty {
                        ContentUnavailableView {
                            Label("没有匹配标的", systemImage: "magnifyingglass")
                        } description: {
                            Text(assetType == "fund" ? "请尝试 6 位基金代码或完整名称。" : "请尝试完整代码、股票简称或英文代码。")
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        ScrollView {
                            LazyVStack(spacing: 7) {
                                ForEach(model.searchResults) { security in
                                    Button {
                                        selected = security
                                        query = security.code
                                    } label: {
                                        HStack(spacing: 12) {
                                            VStack(alignment: .leading, spacing: 4) {
                                                HStack(spacing: 8) {
                                                    Text(security.code)
                                                        .font(.system(size: 14, weight: .bold))
                                                    StatusPill(title: security.marketTitle, color: MyFundPalette.secondaryText)
                                                }
                                                Text(security.name.isEmpty ? "—" : security.name)
                                                    .font(.system(size: 12.5))
                                                    .foregroundStyle(MyFundPalette.secondaryText)
                                            }
                                            Spacer()
                                            Text(security.exchange ?? security.market ?? "")
                                                .font(.caption)
                                                .foregroundStyle(MyFundPalette.tertiaryText)
                                            Image(systemName: selected?.id == security.id ? "checkmark.circle.fill" : "circle")
                                                .foregroundStyle(selected?.id == security.id ? MyFundPalette.success : MyFundPalette.tertiaryText)
                                        }
                                        .padding(.horizontal, 13)
                                        .frame(height: 62)
                                        .background(
                                            selected?.id == security.id ? MyFundPalette.selectedSurface : MyFundPalette.surface,
                                            in: RoundedRectangle(cornerRadius: 9)
                                        )
                                        .overlay { RoundedRectangle(cornerRadius: 9).stroke(MyFundPalette.separator) }
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                    }
                }
                .frame(maxHeight: .infinity)
            }
            .padding(24)

            Divider()
            HStack {
                if let selected {
                    Label("将添加 \(selected.code) \(selected.name)", systemImage: "checkmark.circle")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.secondaryText)
                        .lineLimit(1)
                }
                Spacer()
                Button("取消") { isPresented = false }
                    .buttonStyle(SecondaryActionButtonStyle())
                Button(model.isMutating ? "正在添加…" : (assetType == "fund" ? "添加到自选基金" : "添加到自选")) {
                    guard let selected else { return }
                    Task {
                        let succeeded = if assetType == "fund" {
                            await model.addFund(selected, apiClient: environment.apiClient, preview: environment.isPreview)
                        } else {
                            await model.add(selected, apiClient: environment.apiClient, preview: environment.isPreview)
                        }
                        if succeeded {
                            isPresented = false
                        }
                    }
                }
                .buttonStyle(PrimaryActionButtonStyle())
                .disabled(selected == nil || model.isMutating)
            }
            .padding(.horizontal, 24)
            .frame(height: 70)
            .background(MyFundPalette.surface)
        }
        .frame(width: 570, height: 560)
        .background(MyFundPalette.appBackground)
        .task(id: query) {
            do { try await Task.sleep(for: .milliseconds(280)) } catch { return }
            await model.search(query, type: assetType == "fund" ? "fund" : nil, apiClient: environment.apiClient, preview: environment.isPreview)
        }
        .onChange(of: query) { _, value in
            if selected?.code != value { selected = nil }
        }
        .onDisappear { model.clearSearch() }
    }
}

private extension SecuritySearchResult {
    var marketTitle: String {
        switch type.lowercased() {
        case "hk": "港股"
        case "us": "美股"
        case "fund": "基金"
        case "metal": "贵金属"
        default: "A 股"
        }
    }
}

private struct HoldingDetailCard: View {
    let holding: HoldingItem
    let quote: HoldingQuote?
    let onClose: () -> Void

    private var price: Double? {
        holding.assetType == "fund" ? (quote?.estimateNAV ?? quote?.price) : quote?.price
    }
    private var value: Double? {
        guard let price, let quantity = holding.quantity else { return nil }
        return price * quantity
    }
    private var profit: Double? {
        guard let value, let cost = holding.costAmount else { return nil }
        return value - cost
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 6) {
                    Text(holding.name.isEmpty ? holding.symbol : holding.name).font(MyFundTypography.sheetTitle)
                    Text("\(holding.symbol) · \(holding.currency)").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button(action: onClose) { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain).keyboardShortcut(.cancelAction).accessibilityLabel("关闭持仓详情")
            }
            .padding(26)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 22) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(number(price)).font(.system(size: 34, weight: .medium))
                        Text("最新价格 · \(holding.currency)").font(.caption).foregroundStyle(MyFundPalette.secondaryText)
                    }
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 14) {
                        metric("持有数量", holding.quantity)
                        metric("成本单价", holding.costPrice)
                        metric("持仓市值", value)
                        metric("持仓盈亏", profit)
                    }
                    if let account = holding.account, !account.isEmpty { Text("账户：\(account)") }
                    if let note = holding.note, !note.isEmpty { Text("备注：\(note)").textSelection(.enabled) }
                    Text("行情可能有延迟；市值与盈亏按当前可用报价估算。")
                        .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                }.padding(26)
            }
        }
        .frame(width: 720, height: 500)
        .background(MyFundPalette.appBackground)
    }

    private func metric(_ title: String, _ value: Double?) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            Text(number(value)).font(.system(size: 17, weight: .medium)).monospacedDigit()
        }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
            .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
    }

    private func number(_ value: Double?) -> String {
        value?.formatted(.number.precision(.fractionLength(0 ... 4))) ?? "—"
    }
}

private struct FundDetailSheet: View {
    @Environment(\.dismiss) private var dismiss
    let fund: FundWatchlistItem
    var onClose: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 9) {
                        Text(fund.name.isEmpty ? fund.code : fund.name)
                            .font(MyFundTypography.sheetTitle)
                        StatusPill(title: "场外基金", color: MyFundPalette.secondaryText)
                    }
                    Text(fund.code).font(.system(size: 12.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { if let onClose { onClose() } else { dismiss() } } label: { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.cancelAction)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .accessibilityLabel("关闭")
            }
            .padding(.horizontal, 26)
            .frame(height: 82)
            .background(MyFundPalette.surface)
            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    HStack(alignment: .firstTextBaseline, spacing: 16) {
                        Text(fund.nav.map { $0.formatted(.number.precision(.fractionLength(4))) } ?? "—")
                            .font(.system(size: 38, weight: .bold))
                        Text(percent(fund.changePercent))
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(tone(fund.changePercent))
                        Spacer()
                        VStack(alignment: .trailing, spacing: 4) {
                            Text("净值日期 \(fund.navDate ?? "—")")
                            Text("更新于 \(fund.updatedAt ?? "—")")
                        }
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                    }

                    HStack(spacing: 12) {
                        detailMetric("盘中估值", value: percent(fund.estimate?.estimatedChangePercent), color: tone(fund.estimate?.estimatedChangePercent))
                        detailMetric("近 3 月", value: percent(fund.return3M), color: tone(fund.return3M))
                        detailMetric("近 6 月", value: percent(fund.return6M), color: tone(fund.return6M))
                        detailMetric("近 1 年", value: percent(fund.return12M), color: tone(fund.return12M))
                    }

                    VStack(alignment: .leading, spacing: 12) {
                        Label("估值说明", systemImage: "waveform.path.ecg")
                            .font(MyFundTypography.cardTitle)
                        Text(fund.estimate?.disclaimer ?? "净值估算仅供参考，实际涨跌幅以基金公司公布为准。")
                            .font(.system(size: 13))
                            .foregroundStyle(MyFundPalette.secondaryText)
                            .fixedSize(horizontal: false, vertical: true)
                        if let time = fund.estimate?.estimatedTime {
                            Label("估值时点 \(time)", systemImage: "clock")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                    }
                    .padding(18)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
                    .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }
                }
                .padding(26)
            }
        }
        .frame(width: 720, height: 500)
        .background(MyFundPalette.appBackground)
    }

    private func detailMetric(_ title: String, value: String, color: Color) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title).font(.caption).foregroundStyle(MyFundPalette.secondaryText)
            Text(value).font(.system(size: 17, weight: .bold)).foregroundStyle(color)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func percent(_ value: Double?) -> String {
        guard let value else { return "—" }
        return (value > 0 ? "+" : "") + value.formatted(.number.precision(.fractionLength(2))) + "%"
    }

    private func tone(_ value: Double?) -> Color {
        guard let value else { return MyFundPalette.tertiaryText }
        return value >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown
    }
}

private struct WatchlistQuoteDetailSheet: View {
    @Environment(\.dismiss) private var dismiss
    let quote: WatchlistQuote
    var onClose: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 9) {
                        Text(quote.name.isEmpty ? quote.symbol : quote.name)
                            .font(MyFundTypography.sheetTitle)
                        StatusPill(title: marketTitle, color: MyFundPalette.secondaryText)
                    }
                    Text(quote.symbol)
                        .font(.system(size: 12.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(MyFundPalette.secondaryText)
                }
                Spacer()
                Button { if let onClose { onClose() } else { dismiss() } } label: { Image(systemName: "xmark").frame(width: 30, height: 30) }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.cancelAction)
                    .foregroundStyle(MyFundPalette.secondaryText)
                    .accessibilityLabel("关闭")
            }
            .padding(.horizontal, 26)
            .frame(height: 82)
            .background(MyFundPalette.surface)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    HStack(alignment: .firstTextBaseline, spacing: 16) {
                        Text(priceText)
                            .font(.system(size: 38, weight: .bold))
                            .tracking(-1)
                        Text(changeText)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(changeColor)
                        Spacer()
                        if let updatedAt = quote.updatedAt {
                            Label(updatedAt, systemImage: "clock")
                                .font(.caption)
                                .foregroundStyle(MyFundPalette.tertiaryText)
                        }
                    }

                    HStack(spacing: 12) {
                        quoteMetric("市值", value: marketCapText, icon: "building.columns")
                        quoteMetric("日内低点", value: numberText(quote.dayLow), icon: "arrow.down.right")
                        quoteMetric("日内高点", value: numberText(quote.dayHigh), icon: "arrow.up.right")
                    }

                    VStack(alignment: .leading, spacing: 16) {
                        Text("价格位置")
                            .font(MyFundTypography.cardTitle)
                        detailRange("日内区间", low: quote.dayLow, high: quote.dayHigh)
                        Divider()
                        detailRange("52 周区间", low: quote.low52Week, high: quote.high52Week)
                    }
                    .padding(18)
                    .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 13))
                    .overlay { RoundedRectangle(cornerRadius: 13).stroke(MyFundPalette.separator) }

                    Label("行情数据可能有延迟，仅供分析参考，不构成投资建议。", systemImage: "info.circle")
                        .font(.caption)
                        .foregroundStyle(MyFundPalette.tertiaryText)
                }
                .padding(26)
            }
        }
        .frame(width: 720, height: 520)
        .background(MyFundPalette.appBackground)
    }

    private func quoteMetric(_ title: String, value: String, icon: String) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(MyFundPalette.secondaryText)
                .frame(width: 34, height: 34)
                .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                Text(value).font(.system(size: 14, weight: .semibold))
            }
            Spacer()
        }
        .padding(14)
        .frame(maxWidth: .infinity)
        .background(MyFundPalette.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay { RoundedRectangle(cornerRadius: 12).stroke(MyFundPalette.separator) }
    }

    private func detailRange(_ title: String, low: Double?, high: Double?) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(title).font(.system(size: 12.5, weight: .semibold))
                Spacer()
                Text("\(numberText(low)) — \(numberText(high))")
                    .font(.system(size: 12.5))
                    .foregroundStyle(MyFundPalette.secondaryText)
            }
            RangeCell(low: low, high: high, value: quote.price, color: changeColor)
                .frame(height: 28)
        }
    }

    private var currencyPrefix: String {
        if quote.symbol.range(of: #"^[A-Za-z]"#, options: .regularExpression) != nil { return "$" }
        if quote.symbol.count == 5 { return "HK$" }
        return "¥"
    }

    private var marketTitle: String {
        if currencyPrefix == "HK$" { return "港股" }
        if currencyPrefix == "$" { return "美股" }
        return "A 股"
    }

    private var priceText: String { quote.price.map { "\(currencyPrefix)\(numberText($0))" } ?? "—" }
    private var changeColor: Color { (quote.change ?? 0) >= 0 ? MyFundPalette.marketUp : MyFundPalette.marketDown }
    private var changeText: String {
        guard let change = quote.change, let percent = quote.changePercent else { return "行情暂未更新" }
        let arrow = change >= 0 ? "↑" : "↓"
        let sign = change >= 0 ? "+" : ""
        return "\(arrow) \(sign)\(currencyPrefix)\(numberText(change))  \(sign)\(percent.formatted(.number.precision(.fractionLength(2))))%"
    }

    private var marketCapText: String {
        guard let value = quote.marketCap else { return "—" }
        if value >= 1_000_000_000_000 { return "¥\((value / 1_000_000_000_000).formatted(.number.precision(.fractionLength(2))))万亿" }
        if value >= 100_000_000 { return "¥\((value / 100_000_000).formatted(.number.precision(.fractionLength(2))))亿" }
        return value.formatted(.number.notation(.compactName))
    }

    private func numberText(_ value: Double?) -> String {
        value?.formatted(.number.precision(.fractionLength(0 ... 2))) ?? "—"
    }
}

struct ErrorBanner: View {
    let message: String
    var body: some View {
        Label(message, systemImage: "exclamationmark.triangle.fill")
            .font(.system(size: 12.5))
            .foregroundStyle(.red)
            .padding(.horizontal, 13)
            .frame(maxWidth: .infinity, minHeight: 38, alignment: .leading)
            .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 9))
    }
}
