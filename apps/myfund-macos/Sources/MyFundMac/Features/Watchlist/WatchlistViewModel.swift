import Foundation

@MainActor
final class WatchlistViewModel: ObservableObject {
    @Published private(set) var groups: [WatchlistGroup] = []
    @Published private(set) var quotes: [WatchlistQuote] = []
    @Published private(set) var funds: [FundWatchlistItem] = []
    @Published private(set) var holdings: [HoldingItem] = []
    @Published private(set) var holdingQuotes: [String: HoldingQuote] = [:]
    @Published private(set) var holdingFX = HoldingFXResponse(usdCNY: nil, hkdCNY: nil, timestamp: nil, source: nil)
    @Published private(set) var goldBanks: [GoldBank] = []
    @Published private(set) var goldPrice: GoldPriceResponse?
    @Published private(set) var isLoadingGoldOptions = false
    @Published private(set) var ocrDrafts: [HoldingOCRDraft] = []
    @Published private(set) var isRecognizingOCR = false
    @Published private(set) var isSavingOCR = false
    @Published private(set) var isLoading = false
    @Published private(set) var isStale = false
    @Published private(set) var fundsAreStale = false
    private var quoteGeneration = 0
    private var fundGeneration = 0
    @Published private(set) var updatedAt: String?
    @Published private(set) var fundUpdatedAt: String?
    @Published private(set) var searchResults: [SecuritySearchResult] = []
    @Published private(set) var isSearching = false
    @Published private(set) var isMutating = false
    @Published var selectedGroupID: Int?
    @Published var errorMessage: String?
    @Published var statusMessage: String?

    func load(apiClient: APIClient, preview: Bool, force: Bool = false) async {
        if isLoading && !force { return }
        if preview {
            applyPreview()
            return
        }

        quoteGeneration += 1
        let generation = quoteGeneration
        isLoading = true
        errorMessage = nil
        defer { if generation == quoteGeneration { isLoading = false } }
        do {
            let groupResponse: WatchlistGroupsResponse = try await apiClient.request(APIEndpoint.watchlistGroups)
            guard generation == quoteGeneration else { return }
            groups = groupResponse.groups
            let groupID = selectedGroupID ?? groups.first(where: \.isDefault)?.id ?? groups.first?.id
            selectedGroupID = groupID
            let quoteResponse: WatchlistQuotesResponse = try await apiClient.request(
                APIEndpoint.watchlistQuotes(groupID: groupID)
            )
            guard generation == quoteGeneration, selectedGroupID == groupID else { return }
            quotes = quoteResponse.items
            isStale = quoteResponse.stale
            updatedAt = quoteResponse.updatedAt
            await loadFunds(apiClient: apiClient, preview: false)
            guard generation == quoteGeneration else { return }
            await loadHoldings(apiClient: apiClient, preview: false)
        } catch {
            guard generation == quoteGeneration else { return }
            errorMessage = error.localizedDescription
        }
    }

    func switchGroup(_ groupID: Int, apiClient: APIClient, preview: Bool) async {
        selectedGroupID = groupID
        if preview { return }
        quoteGeneration += 1
        let generation = quoteGeneration
        isLoading = true
        errorMessage = nil
        defer { if generation == quoteGeneration { isLoading = false } }
        do {
            let response: WatchlistQuotesResponse = try await apiClient.request(
                APIEndpoint.watchlistQuotes(groupID: groupID)
            )
            guard generation == quoteGeneration, selectedGroupID == groupID else { return }
            quotes = response.items
            isStale = response.stale
            updatedAt = response.updatedAt
            await loadFunds(apiClient: apiClient, preview: false)
        } catch {
            guard generation == quoteGeneration else { return }
            errorMessage = error.localizedDescription
        }
    }

    func search(_ query: String, type: String? = nil, apiClient: APIClient, preview: Bool) async {
        let keyword = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !keyword.isEmpty else {
            searchResults = []
            isSearching = false
            return
        }
        isSearching = true
        defer { isSearching = false }
        if preview {
            let catalog = type == "fund" ? Self.previewFunds : Self.previewSecurities
            searchResults = catalog.filter {
                $0.code.localizedCaseInsensitiveContains(keyword)
                    || $0.name.localizedCaseInsensitiveContains(keyword)
            }
            return
        }
        do {
            let response: SecuritySearchResponse = try await apiClient.request(
                APIEndpoint.localSearch(keyword, type: type)
            )
            searchResults = type == "fund"
                ? response.items.filter { $0.type == "fund" }
                : response.items.filter { $0.type != "fund" }
        } catch is CancellationError {
            return
        } catch {
            searchResults = []
            errorMessage = error.localizedDescription
        }
    }

    func clearSearch() {
        searchResults = []
    }

    func refreshGroups(apiClient: APIClient, preview: Bool) async {
        if preview { return }
        do {
            let response: WatchlistGroupsResponse = try await apiClient.request(APIEndpoint.watchlistGroups)
            groups = response.groups
            if !groups.contains(where: { $0.id == selectedGroupID }) {
                selectedGroupID = groups.first(where: \.isDefault)?.id ?? groups.first?.id
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func createGroup(name: String, apiClient: APIClient, preview: Bool) async -> Bool {
        let normalized = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else {
            errorMessage = "分组名称不能为空"
            return false
        }
        guard !groups.contains(where: { $0.name.caseInsensitiveCompare(normalized) == .orderedSame }) else {
            errorMessage = "分组名称已存在"
            return false
        }
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            let group = WatchlistGroup(id: (groups.map(\.id).max() ?? 0) + 1, name: normalized, isDefault: false, itemCount: 0)
            groups.append(group)
            selectedGroupID = group.id
            quotes = []
            funds = []
            statusMessage = "已新建分组“\(normalized)”"
            return true
        }

        do {
            let group: WatchlistGroup = try await apiClient.request(
                APIEndpoint.watchlistGroups,
                method: .post,
                body: WatchlistGroupCreateRequest(name: normalized)
            )
            await refreshGroups(apiClient: apiClient, preview: false)
            await switchGroup(group.id, apiClient: apiClient, preview: false)
            statusMessage = "已新建分组“\(normalized)”"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func renameSelectedGroup(name: String, apiClient: APIClient, preview: Bool) async -> Bool {
        guard let groupID = selectedGroupID else { return false }
        let normalized = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else {
            errorMessage = "分组名称不能为空"
            return false
        }
        guard !groups.contains(where: { $0.id != groupID && $0.name.caseInsensitiveCompare(normalized) == .orderedSame }) else {
            errorMessage = "分组名称已存在"
            return false
        }
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            if let index = groups.firstIndex(where: { $0.id == groupID }) {
                let current = groups[index]
                groups[index] = WatchlistGroup(id: current.id, name: normalized, isDefault: current.isDefault, itemCount: current.itemCount)
            }
            statusMessage = "分组已重命名"
            return true
        }
        do {
            let _: WatchlistGroup = try await apiClient.request(
                APIEndpoint.watchlistGroup(groupID),
                method: .patch,
                body: WatchlistGroupPatchRequest(name: normalized, isDefault: nil)
            )
            await refreshGroups(apiClient: apiClient, preview: false)
            statusMessage = "分组已重命名"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func setSelectedGroupAsDefault(apiClient: APIClient, preview: Bool) async {
        guard let groupID = selectedGroupID,
              groups.first(where: { $0.id == groupID })?.isDefault != true,
              !isMutating else { return }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            groups = groups.map { WatchlistGroup(id: $0.id, name: $0.name, isDefault: $0.id == groupID, itemCount: $0.itemCount) }
            statusMessage = "已设为默认分组"
            return
        }
        do {
            let _: WatchlistGroup = try await apiClient.request(
                APIEndpoint.watchlistGroup(groupID),
                method: .patch,
                body: WatchlistGroupPatchRequest(name: nil, isDefault: true)
            )
            await refreshGroups(apiClient: apiClient, preview: false)
            statusMessage = "已设为默认分组"
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func deleteSelectedGroup(apiClient: APIClient, preview: Bool) async -> Bool {
        guard let groupID = selectedGroupID,
              let group = groups.first(where: { $0.id == groupID }),
              !group.isDefault,
              !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        do {
            if preview {
                groups.removeAll { $0.id == groupID }
            } else {
                try await apiClient.requestNoContent(APIEndpoint.watchlistGroup(groupID), method: .delete)
                let response: WatchlistGroupsResponse = try await apiClient.request(APIEndpoint.watchlistGroups)
                groups = response.groups
            }
            let fallback = groups.first(where: \.isDefault) ?? groups.first
            selectedGroupID = fallback?.id
            if let fallback {
                await switchGroup(fallback.id, apiClient: apiClient, preview: preview)
            } else {
                quotes = []
                funds = []
            }
            statusMessage = "分组“\(group.name)”已删除"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    func loadFunds(apiClient: APIClient, preview: Bool) async {
        if preview {
            if funds.isEmpty { funds = Self.previewFundItems }
            return
        }
        fundGeneration += 1
        let generation = fundGeneration
        let groupID = selectedGroupID
        do {
            let response: FundWatchlistResponse = try await apiClient.request(
                APIEndpoint.watchlistFunds(groupID: groupID)
            )
            guard generation == fundGeneration, selectedGroupID == groupID else { return }
            funds = response.items
            fundsAreStale = response.stale
            fundUpdatedAt = response.updatedAt
        } catch {
            guard generation == fundGeneration, selectedGroupID == groupID else { return }
            errorMessage = error.localizedDescription
        }
    }

    func loadHoldings(apiClient: APIClient, preview: Bool) async {
        if preview {
            if holdings.isEmpty {
                holdings = Self.previewHoldings
                holdingQuotes = Self.previewHoldingQuotes
                holdingFX = HoldingFXResponse(usdCNY: 7.12, hkdCNY: 0.915, timestamp: "2026-10-01 15:45", source: "preview")
            }
            return
        }
        do {
            async let holdingsRequest: HoldingsResponse = apiClient.request(APIEndpoint.holdings)
            async let quotesRequest: HoldingQuotesResponse = apiClient.request(APIEndpoint.holdingQuotes)
            async let fxRequest: HoldingFXResponse = apiClient.request(APIEndpoint.holdingFX)
            let (holdingResponse, quoteResponse, fxResponse) = try await (holdingsRequest, quotesRequest, fxRequest)
            holdings = holdingResponse.items.filter { $0.status == "active" }
            holdingQuotes = quoteResponse.items
            holdingFX = fxResponse
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func loadGoldOptions(subType: String, apiClient: APIClient, preview: Bool) async {
        let normalized = subType == "physical" ? "physical" : "accumulated"
        isLoadingGoldOptions = true
        errorMessage = nil
        defer { isLoadingGoldOptions = false }
        if preview {
            goldBanks = Self.previewGoldBanks
            goldPrice = GoldPriceResponse(
                price: normalized == "physical" ? 894.72 : 889.36,
                timestamp: "2026-10-01 15:45",
                source: normalized == "physical" ? "SGE AU9999" : "SGE AU(T+D)"
            )
            return
        }
        do {
            async let banksRequest: GoldBanksResponse = apiClient.request(APIEndpoint.holdingGoldBanks)
            async let priceRequest: GoldPriceResponse = apiClient.request(APIEndpoint.holdingGoldPrice(subType: normalized))
            let (banksResponse, priceResponse) = try await (banksRequest, priceRequest)
            goldBanks = banksResponse.banks
            goldPrice = priceResponse
        } catch {
            goldPrice = nil
            errorMessage = error.localizedDescription
        }
    }

    @discardableResult
    func recognizeHoldingsImage(fileURL: URL, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isRecognizingOCR else { return false }
        isRecognizingOCR = true
        errorMessage = nil
        statusMessage = nil
        defer { isRecognizingOCR = false }
        do {
            let items: [HoldingOCRItem]
            if preview {
                items = Self.previewOCRItems
            } else {
                let response = try await apiClient.recognizeHoldingsImage(fileURL: fileURL)
                items = response.items
            }
            guard !items.isEmpty else {
                errorMessage = "未识别到持仓，请换一张更清晰的截图或手工录入"
                ocrDrafts = []
                return false
            }
            ocrDrafts = items.map(HoldingOCRDraft.init)
            if items.contains(where: { $0.assetType == "gold" }) {
                await loadGoldOptions(subType: "accumulated", apiClient: apiClient, preview: preview)
            }
            statusMessage = "已识别 \(items.count) 条持仓，请确认后导入"
            return true
        } catch {
            ocrDrafts = []
            errorMessage = error.localizedDescription
            return false
        }
    }

    func updateOCRDraft<Value>(_ index: Int, keyPath: WritableKeyPath<HoldingOCRDraft, Value>, value: Value) {
        guard ocrDrafts.indices.contains(index) else { return }
        ocrDrafts[index][keyPath: keyPath] = value
    }

    func setOCRAssetType(_ type: String, at index: Int) {
        guard ocrDrafts.indices.contains(index) else { return }
        ocrDrafts[index].assetType = type
        switch type {
        case "us": ocrDrafts[index].currency = "USD"
        case "hk": ocrDrafts[index].currency = "HKD"
        default: ocrDrafts[index].currency = "CNY"
        }
        if type == "gold", ocrDrafts[index].goldSubType.isEmpty {
            ocrDrafts[index].goldSubType = "accumulated"
        }
    }

    func setOCRBank(_ code: String, at index: Int) {
        guard ocrDrafts.indices.contains(index) else { return }
        ocrDrafts[index].bankCode = code
        ocrDrafts[index].symbol = code
        if let bank = goldBanks.first(where: { $0.code == code }) {
            ocrDrafts[index].name = bank.name + "积存金"
        }
    }

    func removeOCRDraft(at index: Int) {
        guard ocrDrafts.indices.contains(index) else { return }
        ocrDrafts.remove(at: index)
    }

    func clearOCRDrafts() {
        ocrDrafts = []
    }

    @discardableResult
    func saveOCRDrafts(apiClient: APIClient, preview: Bool) async -> Bool {
        guard !ocrDrafts.isEmpty, !isSavingOCR else { return false }
        isSavingOCR = true
        errorMessage = nil
        statusMessage = nil
        defer { isSavingOCR = false }

        var remaining: [HoldingOCRDraft] = []
        var failures: [String] = []
        let drafts = ocrDrafts
        for draft in drafts {
            let label = draft.symbol.isEmpty ? (draft.name.isEmpty ? "未命名持仓" : draft.name) : draft.symbol
            guard let quantity = Double(draft.quantity), quantity > 0 else {
                remaining.append(draft)
                failures.append("\(label)：数量无效")
                continue
            }
            guard let costPrice = draft.derivedCostPrice else {
                remaining.append(draft)
                failures.append("\(label)：缺少成本价")
                continue
            }

            let succeeded: Bool
            if draft.assetType == "gold" {
                succeeded = await addGoldHolding(
                    subType: draft.goldSubType,
                    bankCode: draft.goldSubType == "accumulated" ? draft.bankCode : nil,
                    name: draft.name,
                    quantity: quantity,
                    costPrice: costPrice,
                    account: draft.account,
                    note: draft.note,
                    apiClient: apiClient,
                    preview: preview
                )
            } else {
                guard !draft.symbol.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                    remaining.append(draft)
                    failures.append("\(label)：缺少代码")
                    continue
                }
                let security = SecuritySearchResult(
                    code: draft.symbol,
                    name: draft.name,
                    type: draft.assetType,
                    market: draft.assetType == "us" ? "US" : (draft.assetType == "hk" ? "HK" : "CN"),
                    exchange: nil
                )
                succeeded = await addHolding(
                    security,
                    quantity: quantity,
                    costPrice: costPrice,
                    account: draft.account,
                    note: draft.note,
                    apiClient: apiClient,
                    preview: preview
                )
            }
            if !succeeded {
                remaining.append(draft)
                failures.append("\(label)：\(errorMessage ?? "保存失败")")
            }
        }
        ocrDrafts = remaining
        if remaining.isEmpty {
            errorMessage = nil
            statusMessage = "已导入 \(drafts.count) 条持仓"
            return true
        }
        errorMessage = "部分持仓未导入：" + failures.joined(separator: "；")
        statusMessage = drafts.count > remaining.count ? "已导入 \(drafts.count - remaining.count) 条，剩余 \(remaining.count) 条待修正" : nil
        return false
    }

    @discardableResult
    func add(_ security: SecuritySearchResult, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            if !quotes.contains(where: { $0.symbol == security.code }) {
                quotes.insert(
                    WatchlistQuote(
                        id: (quotes.map(\.id).max() ?? 0) + 1,
                        symbol: security.code,
                        name: security.name,
                        price: nil,
                        change: nil,
                        changePercent: nil,
                        marketCap: nil,
                        dayHigh: nil,
                        dayLow: nil,
                        high52Week: nil,
                        low52Week: nil,
                        updatedAt: nil
                    ),
                    at: 0
                )
            }
            statusMessage = "已添加 \(security.code) \(security.name)"
            return true
        }

        do {
            let request = WatchlistCreateRequest(
                symbol: security.code,
                name: security.name,
                type: security.type,
                market: security.market,
                exchange: security.exchange,
                groupID: selectedGroupID
            )
            let _: WatchlistItem = try await apiClient.request(
                APIEndpoint.watchlist,
                method: .post,
                body: request
            )
            await refreshGroups(apiClient: apiClient, preview: false)
            if let selectedGroupID {
                await switchGroup(selectedGroupID, apiClient: apiClient, preview: false)
            } else {
                await load(apiClient: apiClient, preview: false, force: true)
            }
            statusMessage = "已添加 \(security.code) \(security.name)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func remove(_ quote: WatchlistQuote, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        do {
            if preview {
                quotes.removeAll { $0.id == quote.id }
            } else {
                try await apiClient.requestNoContent(
                    APIEndpoint.watchlistItem(quote.id),
                    method: .delete
                )
                await refreshGroups(apiClient: apiClient, preview: false)
                if let selectedGroupID {
                    await switchGroup(selectedGroupID, apiClient: apiClient, preview: false)
                }
            }
            statusMessage = "已将 \(quote.symbol) 移出自选"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func addFund(_ security: SecuritySearchResult, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            if !funds.contains(where: { $0.code == security.code }) {
                funds.insert(
                    FundWatchlistItem(
                        id: (funds.map(\.id).max() ?? 0) + 1,
                        symbol: security.code,
                        code: security.code,
                        name: security.name,
                        groupID: selectedGroupID,
                        nav: nil,
                        navDate: nil,
                        change: nil,
                        changePercent: nil,
                        return3M: nil,
                        return6M: nil,
                        return12M: nil,
                        estimate: nil,
                        updatedAt: nil
                    ),
                    at: 0
                )
            }
            statusMessage = "已添加基金 \(security.code) \(security.name)"
            return true
        }

        do {
            let request = WatchlistCreateRequest(
                symbol: security.code,
                name: security.name,
                type: "fund",
                market: security.market ?? "CN",
                exchange: security.exchange ?? "OF",
                groupID: selectedGroupID
            )
            let _: WatchlistItem = try await apiClient.request(
                APIEndpoint.watchlist,
                method: .post,
                body: request
            )
            await refreshGroups(apiClient: apiClient, preview: false)
            await loadFunds(apiClient: apiClient, preview: false)
            statusMessage = "已添加基金 \(security.code) \(security.name)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func removeFund(_ fund: FundWatchlistItem, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }
        do {
            if preview {
                funds.removeAll { $0.id == fund.id }
            } else {
                try await apiClient.requestNoContent(APIEndpoint.watchlistItem(fund.id), method: .delete)
                await refreshGroups(apiClient: apiClient, preview: false)
                await loadFunds(apiClient: apiClient, preview: false)
            }
            statusMessage = "已将 \(fund.code) 移出自选基金"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func addHolding(
        _ security: SecuritySearchResult,
        quantity: Double,
        costPrice: Double,
        account: String,
        note: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard !isMutating else { return false }
        guard quantity > 0, costPrice >= 0 else {
            errorMessage = "数量必须大于 0，成本价不能为负数"
            return false
        }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        let assetType = security.type == "fund" ? "fund" : security.type
        let market = security.market ?? (assetType == "us" ? "US" : (assetType == "hk" ? "HK" : "CN"))
        let currency = assetType == "us" ? "USD" : (assetType == "hk" ? "HKD" : "CNY")
        if preview {
            let item = HoldingItem(
                id: (holdings.map(\.id).max() ?? 0) + 1,
                assetType: assetType,
                symbol: security.code,
                name: security.name,
                market: market,
                currency: currency,
                quantity: quantity,
                costPrice: costPrice,
                costAmount: quantity * costPrice,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note
            )
            holdings.insert(item, at: 0)
            statusMessage = "已添加持仓 \(security.code) \(security.name)"
            return true
        }

        do {
            let request = HoldingCreateRequest(
                assetType: assetType,
                symbol: security.code,
                name: security.name,
                market: market,
                currency: currency,
                quantity: quantity,
                costPrice: costPrice,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note
            )
            let _: HoldingItem = try await apiClient.request(APIEndpoint.holdings, method: .post, body: request)
            await loadHoldings(apiClient: apiClient, preview: false)
            statusMessage = "已添加持仓 \(security.code) \(security.name)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func addGoldHolding(
        subType: String,
        bankCode: String?,
        name: String,
        quantity: Double,
        costPrice: Double,
        account: String,
        note: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard !isMutating else { return false }
        let normalizedSubType = subType == "physical" ? "physical" : "accumulated"
        let normalizedBank = bankCode?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard normalizedSubType == "physical" || !(normalizedBank ?? "").isEmpty else {
            errorMessage = "请选择积存金开户银行"
            return false
        }
        guard quantity > 0, costPrice >= 0 else {
            errorMessage = "克数必须大于 0，成本价不能为负数"
            return false
        }
        let symbol = normalizedSubType == "physical" ? "AU9999" : (normalizedBank ?? "")
        let displayName: String = {
            let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
            if normalizedSubType == "physical" { return "实物黄金" }
            return goldBanks.first(where: { $0.code == normalizedBank })?.name.appending("积存金") ?? "积存金"
        }()
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            let item = HoldingItem(
                id: (holdings.map(\.id).max() ?? 0) + 1,
                assetType: "gold",
                goldSubType: normalizedSubType,
                symbol: symbol,
                name: displayName,
                market: "CN",
                currency: "CNY",
                quantity: quantity,
                costPrice: costPrice,
                costAmount: quantity * costPrice,
                bankCode: normalizedSubType == "accumulated" ? normalizedBank : nil,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note
            )
            holdings.insert(item, at: 0)
            if let goldPrice {
                holdingQuotes[symbol] = HoldingQuote(
                    price: goldPrice.price,
                    previousClose: nil,
                    changePercent: nil,
                    quoteTime: goldPrice.timestamp,
                    source: goldPrice.source
                )
            }
            statusMessage = "已添加黄金持仓 \(displayName)"
            return true
        }

        do {
            let request = HoldingCreateRequest(
                assetType: "gold",
                goldSubType: normalizedSubType,
                symbol: symbol,
                name: displayName,
                market: "CN",
                currency: "CNY",
                quantity: quantity,
                costPrice: costPrice,
                bankCode: normalizedSubType == "accumulated" ? normalizedBank : nil,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note
            )
            let _: HoldingItem = try await apiClient.request(APIEndpoint.holdings, method: .post, body: request)
            await loadHoldings(apiClient: apiClient, preview: false)
            statusMessage = "已添加黄金持仓 \(displayName)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func updateHolding(
        _ holding: HoldingItem,
        quantity: Double,
        costPrice: Double,
        account: String,
        note: String,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard !isMutating else { return false }
        guard quantity > 0, costPrice >= 0 else {
            errorMessage = "数量必须大于 0，成本价不能为负数"
            return false
        }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }

        if preview {
            let updated = HoldingItem(
                id: holding.id,
                assetType: holding.assetType,
                goldSubType: holding.goldSubType,
                symbol: holding.symbol,
                name: holding.name,
                market: holding.market,
                currency: holding.currency,
                quantity: quantity,
                costPrice: costPrice,
                costAmount: quantity * costPrice,
                bankCode: holding.bankCode,
                buyDate: holding.buyDate,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note,
                status: holding.status
            )
            if let index = holdings.firstIndex(where: { $0.id == holding.id }) { holdings[index] = updated }
            statusMessage = "已更新持仓 \(holding.symbol)"
            return true
        }

        do {
            let request = HoldingUpdateRequest(
                quantity: quantity,
                costPrice: costPrice,
                account: account.isEmpty ? nil : account,
                note: note.isEmpty ? nil : note
            )
            let _: HoldingItem = try await apiClient.request(
                APIEndpoint.holding(holding.id),
                method: .put,
                body: request
            )
            await loadHoldings(apiClient: apiClient, preview: false)
            statusMessage = "已更新持仓 \(holding.symbol)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func removeHolding(_ holding: HoldingItem, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !isMutating else { return false }
        isMutating = true
        errorMessage = nil
        statusMessage = nil
        defer { isMutating = false }
        do {
            if preview {
                holdings.removeAll { $0.id == holding.id }
                holdingQuotes[holding.symbol] = nil
            } else {
                try await apiClient.requestNoContent(APIEndpoint.holding(holding.id), method: .delete)
                await loadHoldings(apiClient: apiClient, preview: false)
            }
            statusMessage = "已删除持仓 \(holding.symbol)"
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    private func applyPreview() {
        groups = [WatchlistGroup(id: 1, name: "默认", isDefault: true, itemCount: 8)]
        selectedGroupID = 1
        updatedAt = "2026-10-01 15:45"
        fundUpdatedAt = updatedAt
        quotes = [
            WatchlistQuote(id: 1, symbol: "000426", name: "兴业银锡", price: 31.50, change: -0.07, changePercent: -0.22, marketCap: 55_933_000_000, dayHigh: 31.82, dayLow: 31.30, high52Week: 74.80, low52Week: 23.70, updatedAt: updatedAt),
            WatchlistQuote(id: 2, symbol: "00100", name: "MINIMAX-W", price: 250.20, change: 8.80, changePercent: 3.65, marketCap: 96_111_000_000, dayHigh: 256.20, dayLow: 242.20, high52Week: 1_330, low52Week: 186.20, updatedAt: updatedAt),
            WatchlistQuote(id: 3, symbol: "AAPL", name: "苹果", price: 333.02, change: 3.62, changePercent: 1.10, marketCap: 4_730_000_000_000, dayHigh: 339.50, dayLow: 330.14, high52Week: 341.07, low52Week: 191.98, updatedAt: updatedAt),
            WatchlistQuote(id: 4, symbol: "588000", name: "科创50ETF华夏", price: 1.62, change: -0.04, changePercent: -2.47, marketCap: 93_747_000_000, dayHigh: 1.67, dayLow: 1.61, high52Week: 2.39, low52Week: 1.32, updatedAt: updatedAt),
            WatchlistQuote(id: 5, symbol: "03330", name: "灵宝黄金", price: 19.85, change: 0.17, changePercent: 0.86, marketCap: 29_206_000_000, dayHigh: 20.10, dayLow: 19.46, high52Week: 31.20, low52Week: 11.70, updatedAt: updatedAt),
            WatchlistQuote(id: 6, symbol: "002155", name: "湖南黄金", price: 23.20, change: 0.12, changePercent: 0.52, marketCap: 36_254_000_000, dayHigh: 23.32, dayLow: 22.95, high52Week: 43.67, low52Week: 19.71, updatedAt: updatedAt),
            WatchlistQuote(id: 7, symbol: "600570", name: "恒生电子", price: 19.40, change: 0.08, changePercent: 0.41, marketCap: 36_737_000_000, dayHigh: 19.44, dayLow: 19.24, high52Week: 36.18, low52Week: 19.24, updatedAt: updatedAt),
            WatchlistQuote(id: 8, symbol: "00700", name: "腾讯控股", price: 431, change: -1, changePercent: -0.23, marketCap: 3_930_000_000_000, dayHigh: 432.20, dayLow: 424.40, high52Week: 683, low52Week: 411, updatedAt: updatedAt),
        ]
        funds = Self.previewFundItems
        holdings = Self.previewHoldings
        holdingQuotes = Self.previewHoldingQuotes
        holdingFX = HoldingFXResponse(usdCNY: 7.12, hkdCNY: 0.915, timestamp: "2026-10-01 15:45", source: "preview")
    }

    private static let previewSecurities = [
        SecuritySearchResult(code: "600519", name: "贵州茅台", type: "stock", market: "CN", exchange: "SH"),
        SecuritySearchResult(code: "00700", name: "腾讯控股", type: "hk", market: "HK", exchange: "HKEX"),
        SecuritySearchResult(code: "AAPL", name: "苹果", type: "us", market: "US", exchange: "NASDAQ"),
        SecuritySearchResult(code: "03330", name: "灵宝黄金", type: "hk", market: "HK", exchange: "HKEX"),
        SecuritySearchResult(code: "000426", name: "兴业银锡", type: "stock", market: "CN", exchange: "SZ"),
    ]

    private static let previewFunds = [
        SecuritySearchResult(code: "000001", name: "华夏成长", type: "fund", market: "CN", exchange: "OF"),
        SecuritySearchResult(code: "110022", name: "易方达消费行业", type: "fund", market: "CN", exchange: "OF"),
        SecuritySearchResult(code: "000216", name: "华安黄金易ETF联接A", type: "fund", market: "CN", exchange: "OF"),
    ]

    private static let previewFundItems = [
        FundWatchlistItem(id: 101, symbol: "000001", code: "000001", name: "华夏成长", groupID: 1, nav: 1.4236, navDate: "2026-09-30", change: 0.0136, changePercent: 0.96, return3M: 5.48, return6M: 9.12, return12M: 18.35, estimate: FundEstimate(estimatedChangePercent: 0.42, estimatedTime: "14:52", confidence: 0.76, disclaimer: "净值估算仅供参考"), updatedAt: "2026-10-01 15:45"),
        FundWatchlistItem(id: 102, symbol: "110022", code: "110022", name: "易方达消费行业", groupID: 1, nav: 3.8912, navDate: "2026-09-30", change: -0.0241, changePercent: -0.62, return3M: -2.18, return6M: 6.44, return12M: 21.07, estimate: FundEstimate(estimatedChangePercent: -0.18, estimatedTime: "14:52", confidence: 0.72, disclaimer: "净值估算仅供参考"), updatedAt: "2026-10-01 15:45"),
        FundWatchlistItem(id: 103, symbol: "000216", code: "000216", name: "华安黄金易ETF联接A", groupID: 1, nav: 2.1560, navDate: "2026-09-30", change: 0.018, changePercent: 0.84, return3M: 7.21, return6M: 18.55, return12M: 32.40, estimate: FundEstimate(estimatedChangePercent: 0.41, estimatedTime: "15:00", confidence: 0.81, disclaimer: "净值估算仅供参考"), updatedAt: "2026-10-01 15:45"),
    ]

    private static let previewHoldings = [
        HoldingItem(id: 201, assetType: "stock", symbol: "600519", name: "贵州茅台", market: "CN", currency: "CNY", quantity: 100, costPrice: 1_420, costAmount: 142_000, account: "主账户", note: "核心持仓"),
        HoldingItem(id: 202, assetType: "hk", symbol: "00700", name: "腾讯控股", market: "HK", currency: "HKD", quantity: 500, costPrice: 382.4, costAmount: 191_200, account: "港股账户"),
        HoldingItem(id: 203, assetType: "fund", symbol: "110022", name: "易方达消费行业", market: "CN", currency: "CNY", quantity: 45_000, costPrice: 3.42, costAmount: 153_900, account: "基金账户"),
        HoldingItem(id: 204, assetType: "us", symbol: "AAPL", name: "苹果", market: "US", currency: "USD", quantity: 80, costPrice: 241.2, costAmount: 19_296, account: "美股账户"),
        HoldingItem(id: 205, assetType: "gold", goldSubType: "accumulated", symbol: "ICBC", name: "工商银行积存金", market: "CN", currency: "CNY", quantity: 120.8, costPrice: 735.6, costAmount: 88_860.48, bankCode: "ICBC", account: "黄金账户"),
    ]

    private static let previewHoldingQuotes: [String: HoldingQuote] = [
        "600519": HoldingQuote(price: 1_548.30, previousClose: 1_532.10, changePercent: 1.06, quoteTime: "15:00:00", source: "preview"),
        "00700": HoldingQuote(price: 431, previousClose: 432, changePercent: -0.23, quoteTime: "16:08:00", source: "preview"),
        "110022": HoldingQuote(price: 3.8912, previousClose: 3.9153, changePercent: -0.62, quoteTime: "2026-09-30", source: "preview", estimateNAV: 3.8842, estimateChangePercent: -0.18, estimateTime: "14:52"),
        "AAPL": HoldingQuote(price: 333.02, previousClose: 329.40, changePercent: 1.10, quoteTime: "15:58:00", source: "preview"),
        "ICBC": HoldingQuote(price: 889.36, previousClose: 884.20, changePercent: 0.58, quoteTime: "15:45:00", source: "preview"),
    ]

    private static let previewGoldBanks = [
        GoldBank(code: "ICBC", name: "工商银行"),
        GoldBank(code: "CCB", name: "建设银行"),
        GoldBank(code: "ABC", name: "农业银行"),
        GoldBank(code: "BOC", name: "中国银行"),
        GoldBank(code: "CMB", name: "招商银行"),
        GoldBank(code: "BOCOM", name: "交通银行"),
    ]

    private static let previewOCRItems = [
        HoldingOCRItem(assetType: "stock", symbol: "600519", name: "贵州茅台", quantity: 100, costPrice: 1_420, marketValue: 154_830, profit: 12_830),
        HoldingOCRItem(assetType: "hk", symbol: "00700", name: "腾讯控股", quantity: 500, costPrice: 382.4, marketValue: 215_500, profit: 24_300, currency: "HKD"),
        HoldingOCRItem(assetType: "gold", goldSubType: "accumulated", symbol: "ICBC", name: "工商银行积存金", quantity: 120.8, costPrice: 735.6, marketValue: 107_437.69, profit: 18_577.21, bankCode: "ICBC"),
    ]
}
