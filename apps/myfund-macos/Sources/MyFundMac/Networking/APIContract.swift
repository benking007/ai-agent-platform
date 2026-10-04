import Foundation

enum APIEndpoint {
    static let captcha = "auth/captcha"
    static let login = "auth/login"
    static let loginCode = "auth/login/code"
    static let loginCodeVerify = "auth/login/code/verify"
    static let register = "auth/register"
    static let registerVerify = "auth/register/verify"
    static let forgotPassword = "auth/forgot"
    static let resetPassword = "auth/reset"
    static let currentUser = "user/me"
    static let userAvatar = "user/avatar"
    static let userEmailRequest = "user/email/request"
    static let userEmailVerify = "user/email/verify"
    static let userPoints = "user/points"
    static let userPointTransactions = pointTransactions(page: 1, pageSize: 50)
    static let userPassword = "user/password"
    static let watchlist = "watchlist"
    static let watchlistGroups = "watchlist/groups"
    static let watchlistQuotes = "watchlist/quotes"
    static let holdings = "holdings"
    static let holdingQuotes = "holdings/quotes"
    static let holdingFX = "holdings/fx"
    static let holdingGoldBanks = "holdings/gold-banks"
    static let holdingOCR = "holdings/ocr"
    static let automations = "automations"
    static let automationStats = "automations/stats?date=today"
    static let channelAutomations = "automations/channel"
    static let artifactTree = "artifacts/tree"
    static let chat = "chat"
    static let chatUpload = "chat/upload"
    static let chatSessions = "chat/sessions"
    static let chatSubagents = "chat/subagents"
    static let factorCatalog = "admin/factors"
    static let channels = "channels"
    static let models = "models"
    static let templates = "templates"
    static let shares = "shares"
    static let channelClaimCode = "user/channel-claim-code"

    static func pointTransactions(
        type: String? = nil,
        dateFrom: String? = nil,
        dateTo: String? = nil,
        minPoints: Int? = nil,
        maxPoints: Int? = nil,
        page: Int = 1,
        pageSize: Int = 20
    ) -> String {
        var components = URLComponents()
        components.path = "user/points/transactions"
        var items: [URLQueryItem] = []
        if let type, !type.isEmpty { items.append(URLQueryItem(name: "type", value: type)) }
        if let dateFrom, !dateFrom.isEmpty { items.append(URLQueryItem(name: "date_from", value: dateFrom)) }
        if let dateTo, !dateTo.isEmpty { items.append(URLQueryItem(name: "date_to", value: dateTo)) }
        if let minPoints { items.append(URLQueryItem(name: "min_points", value: String(minPoints))) }
        if let maxPoints { items.append(URLQueryItem(name: "max_points", value: String(maxPoints))) }
        items.append(URLQueryItem(name: "page", value: String(page)))
        items.append(URLQueryItem(name: "page_size", value: String(pageSize)))
        components.queryItems = items
        return components.string ?? "user/points/transactions"
    }

    static func chatSession(_ id: String) -> String {
        "chat/sessions/\(id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id)"
    }

    static func chatStop(_ sessionID: String) -> String {
        "\(chatSession(sessionID))/stop"
    }

    static func automation(_ id: Int) -> String { "automations/\(id)" }
    static func automationApprove(_ id: Int) -> String { "automations/\(id)/approve" }
    static func automationReject(_ id: Int) -> String { "automations/\(id)/reject" }

    static func channelAutomation(_ watchID: String) -> String {
        "automations/channel/\(watchID.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? watchID)"
    }

    static func automationVersions(_ id: Int) -> String { "automations/\(id)/versions" }

    static func automationSignals(_ id: Int, limit: Int = 50, offset: Int = 0) -> String {
        "automations/\(id)/signals?limit=\(limit)&offset=\(offset)"
    }

    static func automationWatchTest(_ id: Int) -> String { "automations/\(id)/watch/test" }

    static func automationPackageTree(_ id: Int) -> String { "automations/\(id)/package/tree" }

    static func automationPackageFile(_ id: Int, path: String) -> String {
        var components = URLComponents()
        components.path = "automations/\(id)/package/file"
        components.queryItems = [URLQueryItem(name: "path", value: path)]
        return components.string ?? "automations/\(id)/package/file"
    }

    static let workflowNodeCatalog = "automations/workflow/node-catalog"
    static let workflowScriptLibrary = "automations/script-library"
    static let automationPromptDraft = "automations/prompt-draft"

    static func workflowCapabilityCatalog(kind: String? = nil) -> String {
        var components = URLComponents()
        components.path = "automations/workflow/capability-catalog"
        if let kind, !kind.isEmpty {
            components.queryItems = [URLQueryItem(name: "kind", value: kind)]
        }
        return components.string ?? "automations/workflow/capability-catalog"
    }

    static func automationRun(_ id: Int) -> String { "automations/\(id)/run" }
    static func automationCancel(_ id: Int) -> String { "automations/\(id)/cancel" }

    static func automationRunDetail(_ runID: Int) -> String { "automations/runs/\(runID)/detail" }
    static func automationRunConfirm(_ runID: Int) -> String { "automations/runs/\(runID)/confirm" }
    static func automationRunProposal(_ runID: Int) -> String { "automations/runs/\(runID)/proposal" }
    static func automationRunRecord(_ runID: Int) -> String { "automations/runs/\(runID)" }
    static func automationRunFeedback(_ runID: Int) -> String { "automations/runs/\(runID)/feedback" }

    static func automationFeedback(_ taskID: Int, limit: Int = 20) -> String {
        "automations/\(taskID)/feedback?limit=\(limit)"
    }
    static func automationTaskSupplement(_ taskID: Int) -> String { "automations/tasks/\(taskID)/supplement" }
    static func automationTaskFixScript(_ taskID: Int) -> String { "automations/tasks/\(taskID)/fix-script" }

    static func automationRunFile(_ runID: Int, path: String) -> String {
        var components = URLComponents()
        components.path = "automations/runs/\(runID)/file"
        components.queryItems = [URLQueryItem(name: "path", value: path)]
        return components.string ?? "automations/runs/\(runID)/file"
    }

    static func automationRuns(taskID: Int? = nil, limit: Int = 50, offset: Int = 0) -> String {
        var components = URLComponents()
        components.path = "automations/runs"
        var items = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
        ]
        if let taskID { items.insert(URLQueryItem(name: "task_id", value: String(taskID)), at: 0) }
        components.queryItems = items
        return components.string ?? "automations/runs"
    }

    static func channel(_ id: Int) -> String { "channels/\(id)" }
    static func channelTest(_ id: Int) -> String { "channels/\(id)/test" }
    static func channelBindStart(_ id: Int) -> String { "channels/\(id)/bind-start" }
    static func channelBindStatus(_ id: Int) -> String { "channels/\(id)/bind-status" }
    static func telegramConnectStart(_ id: Int) -> String { "channels/\(id)/telegram-connect/start" }
    static func telegramConnectStatus(_ id: Int) -> String { "channels/\(id)/telegram-connect/status" }
    static func qqConnectStart(_ id: Int) -> String { "channels/\(id)/qq-connect/start" }
    static func qqConnectStatus(_ id: Int) -> String { "channels/\(id)/qq-connect/status" }
    static func closeShare(_ token: String) -> String {
        "shares/\(token.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? token)/close"
    }

    static func watchlistItem(_ id: Int) -> String { "watchlist/\(id)" }
    static func watchlistGroup(_ id: Int) -> String { "watchlist/groups/\(id)" }

    static func watchlistFunds(groupID: Int? = nil) -> String {
        var components = URLComponents()
        components.path = "watchlist/funds"
        if let groupID {
            components.queryItems = [URLQueryItem(name: "group_id", value: String(groupID))]
        }
        return components.string ?? "watchlist/funds"
    }

    static func holding(_ id: Int) -> String { "holdings/\(id)" }

    static func holdingGoldPrice(subType: String) -> String {
        var components = URLComponents()
        components.path = "holdings/gold-price"
        components.queryItems = [URLQueryItem(name: "sub", value: subType)]
        return components.string ?? "holdings/gold-price"
    }

    static func securitySearch(_ query: String, limit: Int = 10) -> String {
        var components = URLComponents()
        components.path = "search"
        components.queryItems = [URLQueryItem(name: "q", value: query), URLQueryItem(name: "limit", value: String(limit))]
        return components.string ?? "search"
    }

    static func localSearch(_ query: String, limit: Int = 10, type: String? = nil) -> String {
        var components = URLComponents()
        components.path = "search/local"
        var items = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        if let type, !type.isEmpty { items.append(URLQueryItem(name: "type", value: type)) }
        components.queryItems = items
        return components.string ?? "search/local"
    }

    static func watchlistQuotes(groupID: Int? = nil, types: [String] = ["stock", "hk", "us"]) -> String {
        var components = URLComponents()
        components.path = watchlistQuotes
        var items = [URLQueryItem(name: "type", value: types.joined(separator: ","))]
        if let groupID { items.append(URLQueryItem(name: "group_id", value: String(groupID))) }
        components.queryItems = items
        return components.string ?? watchlistQuotes
    }

    static func artifactRead(_ path: String) -> String {
        var components = URLComponents()
        components.path = "artifacts/read"
        components.queryItems = [URLQueryItem(name: "path", value: path)]
        return components.string ?? "artifacts/read"
    }

    static func artifactFile(_ path: String) -> String {
        var components = URLComponents()
        components.path = "artifacts/file"
        components.queryItems = [URLQueryItem(name: "path", value: path)]
        return components.string ?? "artifacts/file"
    }

    static func knowledgeGraph(
        limit: Int = 120,
        entityType: String? = nil,
        watchlisted: Bool = false,
        includeDocuments: Bool = false
    ) -> String {
        var components = URLComponents()
        components.path = "knowledge/graph"
        var items = [URLQueryItem(name: "limit", value: String(limit))]
        if let entityType, !entityType.isEmpty { items.append(URLQueryItem(name: "entity_type", value: entityType)) }
        if watchlisted { items.append(URLQueryItem(name: "watchlisted", value: "1")) }
        if includeDocuments { items.append(URLQueryItem(name: "include_docs", value: "1")) }
        components.queryItems = items
        return components.string ?? "knowledge/graph"
    }

    static let knowledgeStats = "knowledge/stats"
    static let knowledgeReindex = "knowledge/reindex"
    static func knowledgeEntity(_ id: Int) -> String { "knowledge/entities/\(id)" }

    static func chatJob(_ id: String) -> String {
        "chat/jobs/\(id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id)"
    }
}

enum JSONValue: Codable, Sendable, Equatable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case object([String: JSONValue])
    case array([JSONValue])
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Double.self) {
            self = .number(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .object(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSON value")
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case let .string(value): try container.encode(value)
        case let .number(value): try container.encode(value)
        case let .bool(value): try container.encode(value)
        case let .object(value): try container.encode(value)
        case let .array(value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    var stringValue: String? {
        switch self {
        case let .string(value): value
        case let .number(value):
            value.isFinite && value >= Double(Int.min) && value < Double(Int.max) && value.rounded() == value
                ? String(Int(value)) : String(value)
        case let .bool(value): value ? "true" : "false"
        default: nil
        }
    }

    var boolValue: Bool? {
        if case let .bool(value) = self { return value }
        return nil
    }

    var numberValue: Double? {
        switch self {
        case let .number(value): value
        case let .string(value): Double(value)
        default: nil
        }
    }

    var objectValue: [String: JSONValue]? {
        if case let .object(value) = self { return value }
        return nil
    }

    var arrayValue: [JSONValue]? {
        if case let .array(value) = self { return value }
        return nil
    }

    var prettyPrinted: String {
        guard let data = try? JSONEncoder.pretty.encode(self) else { return "—" }
        return String(data: data, encoding: .utf8) ?? "—"
    }

    var isEmptyContainer: Bool {
        switch self {
        case let .object(value): value.isEmpty
        case let .array(value): value.isEmpty
        case .null: true
        default: false
        }
    }
}

private extension JSONEncoder {
    static var pretty: JSONEncoder {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return encoder
    }
}

struct WatchlistGroup: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let name: String
    let isDefault: Bool
    let itemCount: Int

    enum CodingKeys: String, CodingKey {
        case id, name
        case isDefault = "is_default"
        case itemCount = "item_count"
    }
}

struct WatchlistGroupsResponse: Decodable, Sendable, Equatable {
    let groups: [WatchlistGroup]
}

struct WatchlistGroupCreateRequest: Encodable, Sendable, Equatable {
    let name: String
}

struct WatchlistGroupPatchRequest: Encodable, Sendable, Equatable {
    let name: String?
    let isDefault: Bool?

    enum CodingKeys: String, CodingKey {
        case name
        case isDefault = "is_default"
    }
}

struct WatchlistQuote: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let symbol: String
    let name: String
    let price: Double?
    let change: Double?
    let changePercent: Double?
    let marketCap: Double?
    let dayHigh: Double?
    let dayLow: Double?
    let high52Week: Double?
    let low52Week: Double?
    let updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, symbol, name, price, change
        case changePercent = "change_pct"
        case marketCap = "market_cap"
        case dayHigh = "day_high"
        case dayLow = "day_low"
        case high52Week = "high_52w"
        case low52Week = "low_52w"
        case updatedAt = "updated_at"
    }
}

struct WatchlistQuotesResponse: Decodable, Sendable, Equatable {
    let updatedAt: String?
    let stale: Bool
    let items: [WatchlistQuote]

    enum CodingKeys: String, CodingKey {
        case stale, items
        case updatedAt = "updated_at"
    }
}

struct WatchlistCreateRequest: Encodable, Sendable, Equatable {
    let symbol: String
    let name: String
    let type: String
    let market: String?
    let exchange: String?
    let groupID: Int?

    enum CodingKeys: String, CodingKey {
        case symbol, name, type, market, exchange
        case groupID = "group_id"
    }
}

struct WatchlistItem: Codable, Sendable, Equatable, Identifiable {
    let id: Int
    let symbol: String
    let name: String
    let type: String
    let market: String?
    let exchange: String?
    let groupID: Int

    enum CodingKeys: String, CodingKey {
        case id, symbol, name, type, market, exchange
        case groupID = "group_id"
    }
}

struct SecuritySearchResult: Decodable, Sendable, Equatable, Identifiable {
    let code: String
    let name: String
    let type: String
    let market: String?
    let exchange: String?

    var id: String { "\(code)-\(exchange ?? market ?? type)" }
}

struct SecuritySearchResponse: Decodable, Sendable, Equatable {
    let items: [SecuritySearchResult]
}

private extension KeyedDecodingContainer {
    func decodeFlexibleDoubleIfPresent(forKey key: Key) throws -> Double? {
        if let value = try? decodeIfPresent(Double.self, forKey: key) { return value }
        if let value = try? decodeIfPresent(Int.self, forKey: key) { return Double(value) }
        if let value = try? decodeIfPresent(String.self, forKey: key) {
            return Double(value.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        return nil
    }

    func decodeFlexibleIntIfPresent(forKey key: Key) throws -> Int? {
        if let value = try? decodeIfPresent(Int.self, forKey: key) { return value }
        if let value = try? decodeIfPresent(Double.self, forKey: key), value.isFinite {
            return Int(value)
        }
        if let value = try? decodeIfPresent(String.self, forKey: key) {
            return Int(value.trimmingCharacters(in: .whitespacesAndNewlines))
        }
        return nil
    }

    func decodeFlexibleStringIfPresent(forKey key: Key) throws -> String? {
        if let value = try? decodeIfPresent(String.self, forKey: key) { return value }
        if let value = try? decodeIfPresent(Int.self, forKey: key) { return String(value) }
        if let value = try? decodeIfPresent(Double.self, forKey: key), value.isFinite {
            return value.rounded() == value ? String(Int(value)) : String(value)
        }
        return nil
    }
}

struct FundEstimate: Decodable, Sendable, Equatable {
    let estimatedChangePercent: Double?
    let estimatedTime: String?
    let confidence: Double?
    let disclaimer: String?

    enum CodingKeys: String, CodingKey {
        case confidence, disclaimer
        case estimatedChangePercent = "est_change_pct"
        case estimatedTime = "est_time"
    }

    init(estimatedChangePercent: Double?, estimatedTime: String?, confidence: Double?, disclaimer: String?) {
        self.estimatedChangePercent = estimatedChangePercent
        self.estimatedTime = estimatedTime
        self.confidence = confidence
        self.disclaimer = disclaimer
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        estimatedChangePercent = try container.decodeFlexibleDoubleIfPresent(forKey: .estimatedChangePercent)
        estimatedTime = try container.decodeIfPresent(String.self, forKey: .estimatedTime)
        confidence = try container.decodeFlexibleDoubleIfPresent(forKey: .confidence)
        disclaimer = try container.decodeIfPresent(String.self, forKey: .disclaimer)
    }
}

struct FundWatchlistItem: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let symbol: String
    let code: String
    let name: String
    let groupID: Int?
    let nav: Double?
    let navDate: String?
    let change: Double?
    let changePercent: Double?
    let return3M: Double?
    let return6M: Double?
    let return12M: Double?
    let estimate: FundEstimate?
    let updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, symbol, code, name, nav, change
        case estimate = "est"
        case groupID = "group_id"
        case navDate = "nav_date"
        case changePercent = "change_pct"
        case return3M = "ret_3m"
        case return6M = "ret_6m"
        case return12M = "ret_12m"
        case updatedAt = "updated_at"
    }

    init(
        id: Int,
        symbol: String,
        code: String,
        name: String,
        groupID: Int?,
        nav: Double?,
        navDate: String?,
        change: Double?,
        changePercent: Double?,
        return3M: Double?,
        return6M: Double?,
        return12M: Double?,
        estimate: FundEstimate?,
        updatedAt: String?
    ) {
        self.id = id
        self.symbol = symbol
        self.code = code
        self.name = name
        self.groupID = groupID
        self.nav = nav
        self.navDate = navDate
        self.change = change
        self.changePercent = changePercent
        self.return3M = return3M
        self.return6M = return6M
        self.return12M = return12M
        self.estimate = estimate
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(Int.self, forKey: .id)
        symbol = try container.decodeIfPresent(String.self, forKey: .symbol) ?? ""
        code = try container.decodeIfPresent(String.self, forKey: .code) ?? symbol
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? ""
        groupID = try container.decodeIfPresent(Int.self, forKey: .groupID)
        nav = try container.decodeFlexibleDoubleIfPresent(forKey: .nav)
        navDate = try container.decodeIfPresent(String.self, forKey: .navDate)
        change = try container.decodeFlexibleDoubleIfPresent(forKey: .change)
        changePercent = try container.decodeFlexibleDoubleIfPresent(forKey: .changePercent)
        return3M = try container.decodeFlexibleDoubleIfPresent(forKey: .return3M)
        return6M = try container.decodeFlexibleDoubleIfPresent(forKey: .return6M)
        return12M = try container.decodeFlexibleDoubleIfPresent(forKey: .return12M)
        estimate = try container.decodeIfPresent(FundEstimate.self, forKey: .estimate)
        updatedAt = try container.decodeIfPresent(String.self, forKey: .updatedAt)
    }
}

struct FundWatchlistResponse: Decodable, Sendable, Equatable {
    let updatedAt: String?
    let stale: Bool
    let items: [FundWatchlistItem]

    enum CodingKeys: String, CodingKey {
        case stale, items
        case updatedAt = "updated_at"
    }
}

struct HoldingItem: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let assetType: String
    let goldSubType: String?
    let symbol: String
    let name: String
    let market: String
    let currency: String
    let quantity: Double?
    let costPrice: Double?
    let costAmount: Double?
    let bankCode: String?
    let buyDate: String?
    let account: String?
    let note: String?
    let status: String

    enum CodingKeys: String, CodingKey {
        case id, symbol, name, market, currency, quantity, account, note, status
        case assetType = "asset_type"
        case goldSubType = "gold_sub_type"
        case costPrice = "cost_price"
        case costAmount = "cost_amount"
        case bankCode = "bank_code"
        case buyDate = "buy_date"
    }

    init(
        id: Int,
        assetType: String,
        goldSubType: String? = nil,
        symbol: String,
        name: String,
        market: String,
        currency: String,
        quantity: Double?,
        costPrice: Double?,
        costAmount: Double?,
        bankCode: String? = nil,
        buyDate: String? = nil,
        account: String? = nil,
        note: String? = nil,
        status: String = "active"
    ) {
        self.id = id
        self.assetType = assetType
        self.goldSubType = goldSubType
        self.symbol = symbol
        self.name = name
        self.market = market
        self.currency = currency
        self.quantity = quantity
        self.costPrice = costPrice
        self.costAmount = costAmount
        self.bankCode = bankCode
        self.buyDate = buyDate
        self.account = account
        self.note = note
        self.status = status
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(Int.self, forKey: .id)
        assetType = try container.decode(String.self, forKey: .assetType)
        goldSubType = try container.decodeIfPresent(String.self, forKey: .goldSubType)
        symbol = try container.decode(String.self, forKey: .symbol)
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? ""
        market = try container.decodeIfPresent(String.self, forKey: .market) ?? "CN"
        currency = try container.decodeIfPresent(String.self, forKey: .currency) ?? "CNY"
        quantity = try container.decodeFlexibleDoubleIfPresent(forKey: .quantity)
        costPrice = try container.decodeFlexibleDoubleIfPresent(forKey: .costPrice)
        costAmount = try container.decodeFlexibleDoubleIfPresent(forKey: .costAmount)
        bankCode = try container.decodeIfPresent(String.self, forKey: .bankCode)
        buyDate = try container.decodeIfPresent(String.self, forKey: .buyDate)
        account = try container.decodeIfPresent(String.self, forKey: .account)
        note = try container.decodeIfPresent(String.self, forKey: .note)
        status = try container.decodeIfPresent(String.self, forKey: .status) ?? "active"
    }
}

struct HoldingsResponse: Decodable, Sendable, Equatable {
    let items: [HoldingItem]
}

struct HoldingCreateRequest: Encodable, Sendable, Equatable {
    let assetType: String
    let goldSubType: String?
    let symbol: String
    let name: String
    let market: String
    let currency: String
    let quantity: Double
    let costPrice: Double
    let costAmount: Double?
    let bankCode: String?
    let buyDate: String?
    let account: String?
    let note: String?

    enum CodingKeys: String, CodingKey {
        case symbol, name, market, currency, quantity, account, note
        case assetType = "asset_type"
        case goldSubType = "gold_sub_type"
        case costPrice = "cost_price"
        case costAmount = "cost_amount"
        case bankCode = "bank_code"
        case buyDate = "buy_date"
    }

    init(
        assetType: String,
        goldSubType: String? = nil,
        symbol: String,
        name: String,
        market: String,
        currency: String,
        quantity: Double,
        costPrice: Double,
        costAmount: Double? = nil,
        bankCode: String? = nil,
        buyDate: String? = nil,
        account: String?,
        note: String?
    ) {
        self.assetType = assetType
        self.goldSubType = goldSubType
        self.symbol = symbol
        self.name = name
        self.market = market
        self.currency = currency
        self.quantity = quantity
        self.costPrice = costPrice
        self.costAmount = costAmount
        self.bankCode = bankCode
        self.buyDate = buyDate
        self.account = account
        self.note = note
    }
}

struct GoldBank: Decodable, Sendable, Equatable, Identifiable {
    let code: String
    let name: String
    var id: String { code }
}

struct GoldBanksResponse: Decodable, Sendable, Equatable {
    let banks: [GoldBank]
}

struct GoldPriceResponse: Decodable, Sendable, Equatable {
    let price: Double?
    let timestamp: String?
    let source: String?

    enum CodingKeys: String, CodingKey {
        case price, source
        case timestamp = "ts"
    }

    init(price: Double?, timestamp: String?, source: String?) {
        self.price = price
        self.timestamp = timestamp
        self.source = source
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        price = try container.decodeFlexibleDoubleIfPresent(forKey: .price)
        timestamp = try container.decodeIfPresent(String.self, forKey: .timestamp)
        source = try container.decodeIfPresent(String.self, forKey: .source)
    }
}

struct HoldingOCRItem: Decodable, Sendable, Equatable {
    let assetType: String
    let goldSubType: String?
    let symbol: String
    let name: String
    let quantity: Double?
    let costPrice: Double?
    let marketValue: Double?
    let profit: Double?
    let currency: String
    let bankCode: String?

    enum CodingKeys: String, CodingKey {
        case symbol, name, quantity, profit, currency
        case assetType = "asset_type"
        case goldSubType = "gold_sub_type"
        case costPrice = "cost_price"
        case marketValue = "market_value"
        case bankCode = "bank_code"
    }

    init(
        assetType: String,
        goldSubType: String? = nil,
        symbol: String,
        name: String,
        quantity: Double?,
        costPrice: Double?,
        marketValue: Double? = nil,
        profit: Double? = nil,
        currency: String = "CNY",
        bankCode: String? = nil
    ) {
        self.assetType = assetType
        self.goldSubType = goldSubType
        self.symbol = symbol
        self.name = name
        self.quantity = quantity
        self.costPrice = costPrice
        self.marketValue = marketValue
        self.profit = profit
        self.currency = currency
        self.bankCode = bankCode
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        assetType = try container.decodeIfPresent(String.self, forKey: .assetType) ?? "stock"
        goldSubType = try container.decodeIfPresent(String.self, forKey: .goldSubType)
        symbol = try container.decodeIfPresent(String.self, forKey: .symbol) ?? ""
        name = try container.decodeIfPresent(String.self, forKey: .name) ?? ""
        quantity = try container.decodeFlexibleDoubleIfPresent(forKey: .quantity)
        costPrice = try container.decodeFlexibleDoubleIfPresent(forKey: .costPrice)
        marketValue = try container.decodeFlexibleDoubleIfPresent(forKey: .marketValue)
        profit = try container.decodeFlexibleDoubleIfPresent(forKey: .profit)
        currency = try container.decodeIfPresent(String.self, forKey: .currency) ?? "CNY"
        bankCode = try container.decodeIfPresent(String.self, forKey: .bankCode)
    }
}

struct HoldingOCRResponse: Decodable, Sendable, Equatable {
    let items: [HoldingOCRItem]
}

struct HoldingOCRDraft: Identifiable, Sendable, Equatable {
    let id: UUID
    var assetType: String
    var goldSubType: String
    var symbol: String
    var name: String
    var quantity: String
    var costPrice: String
    var marketValue: String
    var profit: String
    var currency: String
    var bankCode: String
    var account: String
    var note: String

    init(item: HoldingOCRItem) {
        id = UUID()
        assetType = item.assetType
        goldSubType = item.goldSubType == "physical" ? "physical" : "accumulated"
        symbol = item.symbol
        name = item.name
        quantity = Self.fieldString(item.quantity)
        costPrice = Self.fieldString(item.costPrice)
        marketValue = Self.fieldString(item.marketValue)
        profit = Self.fieldString(item.profit)
        currency = item.currency
        bankCode = item.bankCode ?? (item.assetType == "gold" && item.goldSubType != "physical" ? item.symbol : "")
        account = ""
        note = ""
    }

    var derivedCostPrice: Double? {
        if let explicit = Double(costPrice), explicit >= 0 { return explicit }
        guard let quantity = Double(quantity), quantity > 0,
              let marketValue = Double(marketValue) else { return nil }
        return max(0, (marketValue - (Double(profit) ?? 0)) / quantity)
    }

    private static func fieldString(_ value: Double?) -> String {
        guard let value else { return "" }
        return value.formatted(.number.grouping(.never).precision(.fractionLength(0 ... 4)))
    }
}

struct HoldingUpdateRequest: Encodable, Sendable, Equatable {
    let quantity: Double
    let costPrice: Double
    let account: String?
    let note: String?

    enum CodingKeys: String, CodingKey {
        case quantity, account, note
        case costPrice = "cost_price"
    }
}

struct HoldingQuote: Decodable, Sendable, Equatable {
    let price: Double?
    let previousClose: Double?
    let changePercent: Double?
    let quoteTime: String?
    let source: String?
    let estimateNAV: Double?
    let estimateChangePercent: Double?
    let estimateTime: String?

    enum CodingKeys: String, CodingKey {
        case price, source
        case previousClose = "prev_close"
        case changePercent = "change_pct"
        case quoteTime = "quote_time"
        case estimateNAV = "estimate_nav"
        case estimateChangePercent = "estimate_change_pct"
        case estimateTime = "estimate_time"
    }

    init(
        price: Double?, previousClose: Double?, changePercent: Double?, quoteTime: String?,
        source: String?, estimateNAV: Double? = nil, estimateChangePercent: Double? = nil,
        estimateTime: String? = nil
    ) {
        self.price = price
        self.previousClose = previousClose
        self.changePercent = changePercent
        self.quoteTime = quoteTime
        self.source = source
        self.estimateNAV = estimateNAV
        self.estimateChangePercent = estimateChangePercent
        self.estimateTime = estimateTime
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        price = try container.decodeFlexibleDoubleIfPresent(forKey: .price)
        previousClose = try container.decodeFlexibleDoubleIfPresent(forKey: .previousClose)
        changePercent = try container.decodeFlexibleDoubleIfPresent(forKey: .changePercent)
        quoteTime = try container.decodeIfPresent(String.self, forKey: .quoteTime)
        source = try container.decodeIfPresent(String.self, forKey: .source)
        estimateNAV = try container.decodeFlexibleDoubleIfPresent(forKey: .estimateNAV)
        estimateChangePercent = try container.decodeFlexibleDoubleIfPresent(forKey: .estimateChangePercent)
        estimateTime = try container.decodeIfPresent(String.self, forKey: .estimateTime)
    }
}

struct HoldingQuotesResponse: Decodable, Sendable, Equatable {
    let items: [String: HoldingQuote]
}

struct HoldingFXResponse: Decodable, Sendable, Equatable {
    let usdCNY: Double?
    let hkdCNY: Double?
    let timestamp: String?
    let source: String?

    enum CodingKeys: String, CodingKey {
        case source
        case usdCNY = "USDCNY"
        case hkdCNY = "HKDCNY"
        case timestamp = "ts"
    }

    init(usdCNY: Double?, hkdCNY: Double?, timestamp: String?, source: String?) {
        self.usdCNY = usdCNY
        self.hkdCNY = hkdCNY
        self.timestamp = timestamp
        self.source = source
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        usdCNY = try container.decodeFlexibleDoubleIfPresent(forKey: .usdCNY)
        hkdCNY = try container.decodeFlexibleDoubleIfPresent(forKey: .hkdCNY)
        timestamp = try container.decodeIfPresent(String.self, forKey: .timestamp)
        source = try container.decodeIfPresent(String.self, forKey: .source)
    }
}

struct AutomationTask: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let name: String
    let description: String?
    let taskType: String
    let scheduleType: String
    let scheduleValue: String
    let planType: String?
    let enabled: Bool
    let status: String
    let timezone: String?
    let executing: Bool?
    let notifyChannel: String?
    let createdAt: String?
    let symbols: [String]?
    let prompt: String?
    let definitionVersion: Int?
    let approvedAt: String?
    let params: [String: JSONValue]?

    init(
        id: Int,
        name: String,
        description: String?,
        taskType: String,
        scheduleType: String,
        scheduleValue: String,
        planType: String? = nil,
        enabled: Bool,
        status: String,
        timezone: String?,
        executing: Bool?,
        notifyChannel: String?,
        createdAt: String?,
        symbols: [String]? = nil,
        prompt: String? = nil,
        definitionVersion: Int? = nil,
        approvedAt: String? = nil,
        params: [String: JSONValue]? = nil
    ) {
        self.id = id
        self.name = name
        self.description = description
        self.taskType = taskType
        self.scheduleType = scheduleType
        self.scheduleValue = scheduleValue
        self.planType = planType
        self.enabled = enabled
        self.status = status
        self.timezone = timezone
        self.executing = executing
        self.notifyChannel = notifyChannel
        self.createdAt = createdAt
        self.symbols = symbols
        self.prompt = prompt
        self.definitionVersion = definitionVersion
        self.approvedAt = approvedAt
        self.params = params
    }

    enum CodingKeys: String, CodingKey {
        case id, name, description, enabled, status, timezone, executing, symbols, prompt, params
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
        case planType = "plan_type"
        case notifyChannel = "notify_channel"
        case createdAt = "created_at"
        case definitionVersion = "definition_version"
        case approvedAt = "approved_at"
    }

    var isPaused: Bool { !enabled || status == "paused" }
    var isBuilding: Bool { status == "building" }
    var isExecuting: Bool { executing == true }
}

struct SkillHubTasksResponse: Decodable, Sendable, Equatable {
    let items: [SkillHubTask]
    let meta: SkillHubTasksMeta
}

struct SkillHubTasksMeta: Decodable, Sendable, Equatable {
    let unclaimedInstalls: Int
    let claimedInstalls: Int

    enum CodingKeys: String, CodingKey {
        case unclaimedInstalls = "unclaimed_installs"
        case claimedInstalls = "claimed_installs"
    }

    init(unclaimedInstalls: Int = 0, claimedInstalls: Int = 0) {
        self.unclaimedInstalls = unclaimedInstalls
        self.claimedInstalls = claimedInstalls
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        unclaimedInstalls = try values.decodeIfPresent(Int.self, forKey: .unclaimedInstalls) ?? 0
        claimedInstalls = try values.decodeIfPresent(Int.self, forKey: .claimedInstalls) ?? 0
    }
}

struct SkillHubTask: Decodable, Sendable, Equatable, Identifiable {
    let id: String
    let source: String
    let readonly: Bool
    let name: String
    let description: String?
    let symbols: [String]
    let enabled: Bool
    let status: String
    let notifyChannel: String?
    let channel: SkillHubChannelTask

    enum CodingKeys: String, CodingKey {
        case id, source, readonly, name, description, symbols, enabled, status, channel
        case notifyChannel = "notify_channel"
    }
}

struct SkillHubChannelTask: Decodable, Sendable, Equatable {
    let watchID: String
    let market: String?
    let conditionKind: String?
    let conditionText: String
    let intervalSeconds: Int
    let notifyType: String?
    let lastCheckedAt: String?
    let lastHitAt: String?
    let hitCount: Int
    let notifyCountToday: Int
    let install: SkillHubInstall
    let quota: SkillHubQuota
    let createdAt: String?

    enum CodingKeys: String, CodingKey {
        case market, install, quota
        case watchID = "watch_id"
        case conditionKind = "condition_kind"
        case conditionText = "condition_text"
        case intervalSeconds = "interval_sec"
        case notifyType = "notify_type"
        case lastCheckedAt = "last_checked_at"
        case lastHitAt = "last_hit_at"
        case hitCount = "hit_count"
        case notifyCountToday = "notify_count_today"
        case createdAt = "created_at"
    }
}

struct SkillHubInstall: Decodable, Sendable, Equatable, Identifiable {
    let installMasked: String
    let displayName: String
    let status: String

    var id: String { installMasked }

    enum CodingKeys: String, CodingKey {
        case status
        case installMasked = "install_masked"
        case displayName = "display_name"
    }
}

struct SkillHubQuota: Decodable, Sendable, Equatable {
    let used: Int
    let limit: Int
}

struct WorkflowPoint: Codable, Sendable, Equatable {
    var x: Double
    var y: Double
}

struct WorkflowNode: Codable, Sendable, Equatable, Identifiable {
    let id: String
    let type: String
    var position: WorkflowPoint
    var data: [String: JSONValue]
}

struct WorkflowEdge: Codable, Sendable, Equatable, Identifiable {
    let id: String
    let source: String
    let target: String
    let sourceHandle: String?
    let targetHandle: String?

    enum CodingKeys: String, CodingKey {
        case id, source, target
        case sourceHandle, targetHandle
    }
}

struct WorkflowGraph: Codable, Sendable, Equatable {
    var version: Int
    var mode: String
    var graphSchemaVersion: Int?
    var inputs: [String: JSONValue]?
    var nodes: [WorkflowNode]
    var edges: [WorkflowEdge]

    enum CodingKeys: String, CodingKey {
        case version, mode, inputs, nodes, edges
        case graphSchemaVersion = "graph_schema_version"
    }

    static let empty = WorkflowGraph(version: 1, mode: "workflow", graphSchemaVersion: nil, inputs: nil, nodes: [], edges: [])

    var jsonValue: JSONValue {
        guard
            let data = try? JSONEncoder().encode(self),
            let value = try? JSONDecoder().decode(JSONValue.self, from: data)
        else { return .object([:]) }
        return value
    }

    static func decode(from value: JSONValue?) -> WorkflowGraph? {
        guard let value else { return nil }
        if case let .string(raw) = value {
            return try? JSONDecoder().decode(WorkflowGraph.self, from: Data(raw.utf8))
        }
        guard let data = try? JSONEncoder().encode(value) else { return nil }
        return try? JSONDecoder().decode(WorkflowGraph.self, from: data)
    }
}

struct WorkflowNodePorts: Decodable, Sendable, Equatable {
    let inputs: [String]
    let outputs: [String]
}

struct WorkflowNodeSpec: Decodable, Sendable, Equatable {
    let label: String?
    let labelEn: String?
    let category: String
    let singleton: Bool
    let palette: Bool
    let ports: WorkflowNodePorts
    let acceptsFrom: [String]

    enum CodingKeys: String, CodingKey {
        case label, category, singleton, palette, ports
        case labelEn = "labelEn"
        case acceptsFrom = "accepts_from"
    }
}

struct WorkflowNodeCatalogResponse: Decodable, Sendable, Equatable {
    let schemaVersion: Int
    let graph: [String: JSONValue]
    let nodeTypes: [String: WorkflowNodeSpec]

    enum CodingKeys: String, CodingKey {
        case graph
        case schemaVersion = "schema_version"
        case nodeTypes = "node_types"
    }
}

struct WorkflowScriptLibraryResponse: Decodable, Sendable, Equatable {
    let scripts: [WorkflowScript]
}

struct WorkflowCapabilityCatalogResponse: Decodable, Sendable, Equatable {
    let kind: String
    let items: [WorkflowCapability]
}

struct AutomationPromptDraftRequest: Encodable, Sendable, Equatable {
    let taskID: Int?
    let nodeID: String?
    let context: AutomationPromptDraftContext
    let locale: String

    enum CodingKeys: String, CodingKey {
        case context, locale
        case taskID = "task_id"
        case nodeID = "node_id"
    }
}

struct AutomationPromptDraftContext: Encodable, Sendable, Equatable {
    let upstream: [[String: JSONValue]]
}

struct AutomationPromptDraftResponse: Decodable, Sendable, Equatable {
    let draft: String
}

struct WorkflowCapability: Decodable, Sendable, Equatable, Identifiable {
    let key: String
    let kind: String
    let version: String
    let contentHash: String
    let title: [String: String]
    let inputSchema: JSONValue
    let outputSchema: JSONValue
    let sideEffect: String
    let permission: String
    let freshness: String
    let source: String
    let status: String
    let exposure: [String: Bool]
    let stamp: String
    let path: String?
    let method: String?
    let allowlisted: Bool?
    let tags: [String]
    let factorKey: String?
    let screenable: Bool
    let category: String
    let coverage: String
    let ops: [String]
    let windows: [String]
    let units: [String]
    let valueType: String
    let unitLabel: String

    var id: String { key }
    var displayTitle: String { title["zh"]?.isEmpty == false ? title["zh"]! : (title["en"] ?? key) }
    var isCanvasVisible: Bool { exposure["canvas"] != false && status == "active" }
    var resolvedFactorKey: String { factorKey ?? key.replacingOccurrences(of: "factor:", with: "") }
    var outputFields: [WorkflowScriptOutput] {
        guard let fields = outputSchema.objectValue?["fields"]?.arrayValue else { return [] }
        return fields.compactMap { value in
            guard let row = value.objectValue,
                  let path = row["path"]?.stringValue, !path.isEmpty else { return nil }
            return WorkflowScriptOutput(
                path: path,
                type: row["type"]?.stringValue ?? "unknown",
                label: row["label"]?.stringValue ?? displayTitle,
                labelEn: row["labelEn"]?.stringValue ?? "",
                unit: row["unit"]?.stringValue ?? unitLabel
            )
        }
    }

    enum CodingKeys: String, CodingKey {
        case key, kind, version, title, source, status, exposure, stamp, path, method, allowlisted, tags
        case category, coverage, ops, windows, units, screenable
        case contentHash = "content_hash"
        case inputSchema = "input_schema"
        case outputSchema = "output_schema"
        case sideEffect = "side_effect"
        case permission, freshness
        case factorKey
        case valueType
        case unitLabel = "unit_label"
    }

    init(
        key: String,
        kind: String,
        title: String,
        version: String = "1.0.0",
        path: String? = nil,
        method: String? = nil,
        factorKey: String? = nil,
        screenable: Bool = false,
        category: String = "",
        freshness: String = "T+0",
        source: String = "preview",
        status: String = "active",
        tags: [String] = [],
        ops: [String] = [],
        windows: [String] = [],
        units: [String] = [],
        outputFields: [WorkflowScriptOutput] = []
    ) {
        self.key = key
        self.kind = kind
        self.version = version
        contentHash = "preview"
        self.title = ["zh": title]
        inputSchema = .object(["type": .string("object")])
        outputSchema = .object(["fields": .array(outputFields.map { field in
            .object(["path": .string(field.path), "type": .string(field.type), "label": .string(field.label), "unit": .string(field.unit)])
        })])
        sideEffect = "read"
        permission = "market:read"
        self.freshness = freshness
        self.source = source
        self.status = status
        exposure = ["canvas": true]
        stamp = "\(key)@\(version)#preview"
        self.path = path
        self.method = method
        allowlisted = true
        self.tags = tags
        self.factorKey = factorKey
        self.screenable = screenable
        self.category = category
        coverage = freshness
        self.ops = ops
        self.windows = windows
        self.units = units
        valueType = "number"
        unitLabel = units.first ?? ""
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        key = try values.decode(String.self, forKey: .key)
        kind = try values.decode(String.self, forKey: .kind)
        version = try values.decodeIfPresent(String.self, forKey: .version) ?? "1.0.0"
        contentHash = try values.decodeIfPresent(String.self, forKey: .contentHash) ?? ""
        title = try values.decodeIfPresent([String: String].self, forKey: .title) ?? [:]
        inputSchema = try values.decodeIfPresent(JSONValue.self, forKey: .inputSchema) ?? .object([:])
        outputSchema = try values.decodeIfPresent(JSONValue.self, forKey: .outputSchema) ?? .object([:])
        sideEffect = try values.decodeIfPresent(String.self, forKey: .sideEffect) ?? "read"
        permission = try values.decodeIfPresent(String.self, forKey: .permission) ?? ""
        freshness = try values.decodeIfPresent(String.self, forKey: .freshness) ?? ""
        source = try values.decodeIfPresent(String.self, forKey: .source) ?? ""
        status = try values.decodeIfPresent(String.self, forKey: .status) ?? "active"
        exposure = try values.decodeIfPresent([String: Bool].self, forKey: .exposure) ?? [:]
        stamp = try values.decodeIfPresent(String.self, forKey: .stamp) ?? key
        path = try values.decodeIfPresent(String.self, forKey: .path)
        method = try values.decodeIfPresent(String.self, forKey: .method)
        allowlisted = try values.decodeIfPresent(Bool.self, forKey: .allowlisted)
        tags = try values.decodeIfPresent([String].self, forKey: .tags) ?? []
        factorKey = try values.decodeIfPresent(String.self, forKey: .factorKey)
        screenable = try values.decodeIfPresent(Bool.self, forKey: .screenable) ?? false
        category = try values.decodeIfPresent(String.self, forKey: .category) ?? ""
        coverage = try values.decodeIfPresent(String.self, forKey: .coverage) ?? ""
        ops = try values.decodeIfPresent([String].self, forKey: .ops) ?? []
        windows = try values.decodeIfPresent([String].self, forKey: .windows) ?? []
        units = try values.decodeIfPresent([String].self, forKey: .units) ?? []
        valueType = try values.decodeIfPresent(String.self, forKey: .valueType) ?? "number"
        unitLabel = try values.decodeIfPresent(String.self, forKey: .unitLabel) ?? ""
    }
}

struct WorkflowScript: Decodable, Sendable, Equatable, Identifiable {
    let scriptKey: String
    let title: String
    let titleEn: String
    let description: String
    let descriptionEn: String
    let paramsSchema: JSONValue
    let source: String
    let internalScript: Bool
    let watchVisible: Bool
    let outputs: [WorkflowScriptOutput]
    let metadataMissing: Bool

    var id: String { scriptKey }
    var displayTitle: String { title.isEmpty ? scriptKey : title }

    enum CodingKeys: String, CodingKey {
        case title, titleEn, description, descriptionEn, paramsSchema, source, watchVisible, outputs, metadataMissing
        case scriptKey
        case internalScript = "internal"
    }

    init(
        scriptKey: String,
        title: String,
        titleEn: String = "",
        description: String,
        descriptionEn: String = "",
        paramsSchema: JSONValue = .object(["type": .string("object")]),
        source: String = "template",
        internalScript: Bool = false,
        watchVisible: Bool = true,
        outputs: [WorkflowScriptOutput] = [],
        metadataMissing: Bool = false
    ) {
        self.scriptKey = scriptKey
        self.title = title
        self.titleEn = titleEn
        self.description = description
        self.descriptionEn = descriptionEn
        self.paramsSchema = paramsSchema
        self.source = source
        self.internalScript = internalScript
        self.watchVisible = watchVisible
        self.outputs = outputs
        self.metadataMissing = metadataMissing
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        scriptKey = try values.decode(String.self, forKey: .scriptKey)
        title = try values.decodeIfPresent(String.self, forKey: .title) ?? scriptKey
        titleEn = try values.decodeIfPresent(String.self, forKey: .titleEn) ?? ""
        description = try values.decodeIfPresent(String.self, forKey: .description) ?? ""
        descriptionEn = try values.decodeIfPresent(String.self, forKey: .descriptionEn) ?? ""
        paramsSchema = try values.decodeIfPresent(JSONValue.self, forKey: .paramsSchema) ?? .object([:])
        source = try values.decodeIfPresent(String.self, forKey: .source) ?? "template"
        internalScript = try values.decodeIfPresent(Bool.self, forKey: .internalScript) ?? false
        watchVisible = try values.decodeIfPresent(Bool.self, forKey: .watchVisible) ?? false
        outputs = try values.decodeIfPresent([WorkflowScriptOutput].self, forKey: .outputs) ?? []
        metadataMissing = try values.decodeIfPresent(Bool.self, forKey: .metadataMissing) ?? false
    }

    var parameters: [WorkflowScriptParameter] {
        guard let root = paramsSchema.objectValue,
              let properties = root["properties"]?.objectValue else { return [] }
        let required = Set(root["required"]?.arrayValue?.compactMap(\.stringValue) ?? [])
        return properties.keys.sorted().compactMap { key in
            guard let schema = properties[key]?.objectValue else { return nil }
            let optionValues = schema["enum"]?.arrayValue ?? []
            let optionNames = schema["enumNames"]?.arrayValue?.compactMap(\.stringValue) ?? []
            let options = optionValues.enumerated().map { index, value in
                WorkflowScriptOption(
                    value: value,
                    label: optionNames.indices.contains(index) ? optionNames[index] : (value.stringValue ?? "—")
                )
            }
            return WorkflowScriptParameter(
                key: key,
                title: schema["title"]?.stringValue ?? key,
                titleEn: schema["titleEn"]?.stringValue ?? "",
                type: schema["type"]?.stringValue ?? "string",
                description: schema["description"]?.stringValue ?? "",
                format: schema["format"]?.stringValue,
                required: required.contains(key),
                defaultValue: schema["default"],
                options: options
            )
        }
    }
}

struct WorkflowScriptOutput: Decodable, Sendable, Equatable, Identifiable {
    let path: String
    let type: String
    let label: String
    let labelEn: String
    let unit: String
    let example: JSONValue?
    let role: String

    var id: String { path }

    enum CodingKeys: String, CodingKey {
        case path, type, label, labelEn, unit, example, role
    }

    init(path: String, type: String, label: String, labelEn: String = "", unit: String = "", example: JSONValue? = nil, role: String = "threshold") {
        self.path = path
        self.type = type
        self.label = label
        self.labelEn = labelEn
        self.unit = unit
        self.example = example
        self.role = role
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        path = try values.decode(String.self, forKey: .path)
        type = try values.decodeIfPresent(String.self, forKey: .type) ?? "unknown"
        label = try values.decodeIfPresent(String.self, forKey: .label) ?? path
        labelEn = try values.decodeIfPresent(String.self, forKey: .labelEn) ?? ""
        unit = try values.decodeIfPresent(String.self, forKey: .unit) ?? ""
        example = try values.decodeIfPresent(JSONValue.self, forKey: .example)
        role = try values.decodeIfPresent(String.self, forKey: .role) ?? "threshold"
    }
}

struct WorkflowScriptParameter: Sendable, Equatable, Identifiable {
    let key: String
    let title: String
    let titleEn: String
    let type: String
    let description: String
    let format: String?
    let required: Bool
    let defaultValue: JSONValue?
    let options: [WorkflowScriptOption]

    var id: String { key }
}

struct WorkflowScriptOption: Sendable, Equatable, Identifiable {
    let value: JSONValue
    let label: String

    var id: String { value.stringValue ?? value.prettyPrinted }
}

struct AutomationWorkflowPatchRequest: Encodable, Sendable, Equatable {
    let name: String
    let description: String
    let taskType: String
    let scheduleType: String
    let scheduleValue: String
    let planType: String
    let symbols: [String]
    let enabled: Bool
    let timezone: String
    let prompt: String
    let notifyChannel: String?
    let params: [String: JSONValue]

    enum CodingKeys: String, CodingKey {
        case name, description, symbols, enabled, timezone, prompt, params
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
        case planType = "plan_type"
        case notifyChannel = "notify_channel"
    }
}

struct AutomationWorkflowCreateRequest: Encodable, Sendable, Equatable {
    let name: String
    let description: String
    let taskType: String
    let source: String
    let scheduleType: String
    let scheduleValue: String
    let planType: String
    let symbols: [String]
    let enabled: Bool
    let timezone: String
    let prompt: String
    let notifyChannel: String?
    let params: [String: JSONValue]

    enum CodingKeys: String, CodingKey {
        case name, description, source, symbols, enabled, timezone, prompt, params
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
        case planType = "plan_type"
        case notifyChannel = "notify_channel"
    }
}

/// Prompt-mode mutations intentionally have their own contract. This keeps editing a legacy
/// automation from accidentally adding a workflow graph or changing its task classification.
struct AutomationPromptPatchRequest: Encodable, Sendable, Equatable {
    let name: String
    let description: String
    let taskType: String
    let scheduleType: String
    let scheduleValue: String
    let planType: String
    let symbols: [String]
    let enabled: Bool
    let timezone: String
    let prompt: String
    let notifyChannel: JSONValue
    let params: [String: JSONValue]

    enum CodingKeys: String, CodingKey {
        case name, description, symbols, enabled, timezone, prompt, params
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
        case planType = "plan_type"
        case notifyChannel = "notify_channel"
    }
}

struct AutomationPromptCreateRequest: Encodable, Sendable, Equatable {
    let name: String
    let description: String
    let taskType: String
    let source: String
    let scheduleType: String
    let scheduleValue: String
    let planType: String
    let symbols: [String]
    let enabled: Bool
    let timezone: String
    let prompt: String
    let notifyChannel: JSONValue
    let params: [String: JSONValue]?

    enum CodingKeys: String, CodingKey {
        case name, description, source, symbols, enabled, timezone, prompt, params
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
        case planType = "plan_type"
        case notifyChannel = "notify_channel"
    }
}

struct AutomationRunStartResponse: Decodable, Sendable, Equatable {
    let status: String
    let message: String
}

struct AutomationPackageTreeResponse: Decodable, Sendable, Equatable {
    let exists: Bool
    let files: [AutomationPackageEntry]
}

struct AutomationPackageEntry: Decodable, Sendable, Equatable, Identifiable {
    let path: String
    let size: Int
    let type: String

    var id: String { path }
    var name: String { path.split(separator: "/").last.map(String.init) ?? path }
    var directory: String {
        let components = path.split(separator: "/").dropLast()
        return components.isEmpty ? "任务根目录" : components.joined(separator: "/")
    }
}

struct AutomationPackageFileResponse: Decodable, Sendable, Equatable {
    let content: String
    let size: Int
    let binary: Bool
}

struct AutomationSignalsResponse: Decodable, Sendable, Equatable {
    let signals: [AutomationSignal]
    let total: Int
    let limit: Int
    let offset: Int
    let states: [JSONValue]
}

struct AutomationSignal: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let taskID: Int
    let nodeID: String
    let firedAt: Double
    let reason: String
    let action: String
    let result: String?

    enum CodingKeys: String, CodingKey {
        case id, reason, action, result
        case taskID = "task_id"
        case nodeID = "node_id"
        case firedAt = "fired_at"
    }

    init(id: Int, taskID: Int, nodeID: String, firedAt: Double, reason: String, action: String, result: String?) {
        self.id = id
        self.taskID = taskID
        self.nodeID = nodeID
        self.firedAt = firedAt
        self.reason = reason
        self.action = action
        self.result = result
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(Int.self, forKey: .id)
        taskID = try values.decode(Int.self, forKey: .taskID)
        nodeID = try values.decode(String.self, forKey: .nodeID)
        firedAt = try values.decodeFlexibleDoubleIfPresent(forKey: .firedAt) ?? 0
        reason = try values.decodeIfPresent(String.self, forKey: .reason) ?? ""
        action = try values.decodeIfPresent(String.self, forKey: .action) ?? ""
        result = try values.decodeIfPresent(String.self, forKey: .result)
    }
}

struct AutomationWatchTestResponse: Decodable, Sendable, Equatable {
    let hit: Bool
    let results: [AutomationWatchNodeResult]
    let materials: String?
    let scriptFields: [String: [AutomationScriptField]]

    enum CodingKeys: String, CodingKey {
        case hit, results, materials
        case scriptFields
    }
}

struct AutomationWatchNodeResult: Decodable, Sendable, Equatable, Identifiable {
    let nodeID: String
    let ok: Bool
    let hit: Bool?
    let skipped: Bool?
    let reason: String
    let durationMs: Double
    let detail: JSONValue?
    let data: JSONValue?

    var id: String { nodeID }

    enum CodingKeys: String, CodingKey {
        case ok, hit, skipped, reason, detail, data
        case nodeID = "nodeId"
        case durationMs
    }
}

struct AutomationScriptField: Decodable, Sendable, Equatable, Identifiable {
    let path: String
    let type: String
    let example: String

    var id: String { path }
}

struct AutomationEnabledPatchRequest: Encodable, Sendable, Equatable {
    let enabled: Bool
}

struct AutomationRunDetailResponse: Decodable, Sendable, Equatable {
    let run: AutomationRunDetailSummary
    let workspace: AutomationRunWorkspace
    let orchestrator: AutomationRunOrchestrator
    let gates: [JSONValue]
    let children: [JSONValue]
    let report: AutomationRunReport
    let artifacts: [AutomationRunArtifact]
}

struct AutomationRunDetailSummary: Decodable, Sendable, Equatable {
    let runID: Int
    let taskID: Int?
    let taskName: String
    let type: String?
    let status: String
    let outcomeStatus: String?
    let reportQualityScore: Double?
    let reportQualityBand: String?
    let error: String
    let warning: String
    let startedAt: String?
    let finishedAt: String?
    let createdAt: String?
    let outputPath: String
    let outputName: String

    enum CodingKeys: String, CodingKey {
        case type, status, error, warning
        case runID = "run_id"
        case taskID = "task_id"
        case taskName = "task_name"
        case outcomeStatus = "outcome_status"
        case reportQualityScore = "report_quality_score"
        case reportQualityBand = "report_quality_band"
        case startedAt = "started_at"
        case finishedAt = "finished_at"
        case createdAt = "created_at"
        case outputPath = "output_path"
        case outputName = "output_name"
    }
}

struct AutomationRunWorkspace: Decodable, Sendable, Equatable {
    let exists: Bool
}

struct AutomationRunOrchestrator: Decodable, Sendable, Equatable {
    let input: AutomationRunOrchestratorInput
    let output: AutomationRunOrchestratorOutput
}

struct AutomationRunOrchestratorInput: Decodable, Sendable, Equatable {
    let taskPrompt: String
    let plan: JSONValue

    enum CodingKeys: String, CodingKey {
        case plan
        case taskPrompt = "task_prompt"
    }
}

struct AutomationRunOrchestratorOutput: Decodable, Sendable, Equatable {
    let verdict: JSONValue
    let finalization: JSONValue
}

struct AutomationRunReport: Decodable, Sendable, Equatable {
    let path: String
    let exists: Bool
    let excerpt: String
}

struct AutomationRunArtifact: Decodable, Sendable, Equatable, Identifiable {
    let path: String
    let size: Int?
    let source: String?

    var id: String { path }
}

struct AutomationRunFile: Decodable, Sendable, Equatable {
    let path: String
    let content: String
    let size: Int
    let binary: Bool
}

struct AutomationRun: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let taskID: Int?
    let taskName: String?
    let taskType: String?
    let status: String
    let trigger: String?
    let startedAt: String?
    let finishedAt: String?
    let outputPath: String?
    let outputName: String?
    let error: String?
    let warning: String?
    let outcomeStatus: String?
    let publishable: Bool?
    let reportQualityScore: Double?
    let reportQualityBand: String?
    let createdAt: String?
    let pending: AutomationRunPending?
    var proposal: AutomationRunProposal? = nil
    var proposalStatus: String? = nil

    enum CodingKeys: String, CodingKey {
        case id, status, trigger, error, warning, publishable, pending, proposal
        case taskID = "task_id"
        case taskName = "task_name"
        case taskType = "task_type"
        case startedAt = "started_at"
        case finishedAt = "finished_at"
        case outputPath = "output_path"
        case outputName = "output_name"
        case outcomeStatus = "outcome_status"
        case reportQualityScore = "report_quality_score"
        case reportQualityBand = "report_quality_band"
        case createdAt = "created_at"
        case proposalStatus = "proposal_status"
    }
}

struct AutomationRunProposal: Decodable, Sendable, Equatable {
    let name: String
    let taskType: String
    let scheduleType: String
    let scheduleValue: String
    let description: String
    let symbols: [String]
    let timezone: String

    enum CodingKeys: String, CodingKey {
        case name, description, symbols, timezone
        case taskType = "task_type"
        case scheduleType = "schedule_type"
        case scheduleValue = "schedule_value"
    }
}

struct AutomationRunPending: Decodable, Sendable, Equatable {
    let question: String
    let choices: [String]
    let allowsCustomAnswer: Bool

    enum CodingKeys: String, CodingKey {
        case question, choices
        case allowsCustomAnswer = "allow_custom"
    }
}

struct AutomationRunConfirmRequest: Encodable, Sendable, Equatable {
    let answer: String
    let rerun: Bool
}

struct AutomationRunConfirmResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let rerunStarted: Bool
    let skipReason: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case rerunStarted = "rerun_started"
        case skipReason = "skip_reason"
    }
}

struct AutomationRunProposalRequest: Encodable, Sendable, Equatable {
    let action: String
}

struct AutomationRunProposalResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let applied: String?
    let taskID: Int?

    enum CodingKeys: String, CodingKey {
        case ok, applied
        case taskID = "task_id"
    }
}

struct AutomationSupplementRequest: Encodable, Sendable, Equatable {
    let content: String
    let rerun: Bool
}

struct AutomationFixScriptRequest: Encodable, Sendable, Equatable {
    let runID: Int?

    enum CodingKeys: String, CodingKey {
        case runID = "run_id"
    }
}

struct AutomationFixScriptResponse: Decodable, Sendable, Equatable {
    let fixed: Bool
    let script: String?
    let backup: String?
    let definitionVersion: Int?

    enum CodingKeys: String, CodingKey {
        case fixed, script, backup
        case definitionVersion = "definition_version"
    }
}

struct AutomationFeedbackRequest: Encodable, Sendable, Equatable {
    let helpful: Bool?
    let comment: String
}

struct AutomationFeedbackItem: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let taskID: Int
    let runID: Int
    let helpful: Bool?
    let comment: String
    let preferences: [String]
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id, helpful, comment, preferences
        case taskID = "task_id"
        case runID = "run_id"
        case createdAt = "created_at"
    }
}

struct AutomationFeedbackAggregate: Decodable, Sendable, Equatable {
    let total: Int
    let helpfulCount: Int
    let unhelpfulCount: Int
    let unratedCount: Int
    let helpfulRate: Double?

    enum CodingKeys: String, CodingKey {
        case total
        case helpfulCount = "helpful_count"
        case unhelpfulCount = "unhelpful_count"
        case unratedCount = "unrated_count"
        case helpfulRate = "helpful_rate"
    }
}

struct AutomationFeedbackEnvelope: Decodable, Sendable, Equatable {
    let taskID: Int
    let recent: [AutomationFeedbackItem]
    let aggregate: AutomationFeedbackAggregate
    let feedbackPreferences: [String]

    enum CodingKeys: String, CodingKey {
        case recent, aggregate
        case taskID = "task_id"
        case feedbackPreferences = "feedback_preferences"
    }
}

struct AutomationFeedbackSubmitResponse: Decodable, Sendable, Equatable {
    let feedback: AutomationFeedbackItem
    let created: Bool
    let taskID: Int
    let recent: [AutomationFeedbackItem]
    let aggregate: AutomationFeedbackAggregate
    let feedbackPreferences: [String]

    enum CodingKeys: String, CodingKey {
        case feedback, created, recent, aggregate
        case taskID = "task_id"
        case feedbackPreferences = "feedback_preferences"
    }
}

struct AutomationRunsResponse: Decodable, Sendable, Equatable {
    let runs: [AutomationRun]
    let total: Int
}

struct AutomationStatsResponse: Decodable, Sendable, Equatable {
    let date: String
    let type: String?
    let taskTotal: Int
    let todaySuccess: Int
    let todayPartial: Int
    let todayFailed: Int
    let todayRunning: Int
    let byType: [AutomationStatsType]

    enum CodingKeys: String, CodingKey {
        case date, type
        case taskTotal = "task_total"
        case todaySuccess = "today_success"
        case todayPartial = "today_partial"
        case todayFailed = "today_failed"
        case todayRunning = "today_running"
        case byType = "by_type"
    }

    var completedCount: Int { todaySuccess + todayPartial + todayFailed }
    var successfulCount: Int { todaySuccess + todayPartial }
    var successRate: Double? {
        completedCount > 0 ? Double(successfulCount) / Double(completedCount) : nil
    }

    func removing(run: AutomationRun) -> AutomationStatsResponse {
        var success = todaySuccess
        var partial = todayPartial
        var failed = todayFailed
        var running = todayRunning
        switch run.status {
        case "success": success = max(0, success - 1)
        case "partial": partial = max(0, partial - 1)
        case "failed", "error": failed = max(0, failed - 1)
        case "running", "executing": running = max(0, running - 1)
        default: break
        }
        return AutomationStatsResponse(
            date: date,
            type: type,
            taskTotal: taskTotal,
            todaySuccess: success,
            todayPartial: partial,
            todayFailed: failed,
            todayRunning: running,
            byType: byType
        )
    }
}

struct AutomationStatsType: Decodable, Sendable, Equatable, Identifiable {
    let type: String
    let displayName: String
    let taskTotal: Int
    let todaySuccess: Int
    let todayPartial: Int
    let todayFailed: Int
    let todayRunning: Int

    var id: String { type }

    enum CodingKeys: String, CodingKey {
        case type
        case displayName = "display_name"
        case taskTotal = "task_total"
        case todaySuccess = "today_success"
        case todayPartial = "today_partial"
        case todayFailed = "today_failed"
        case todayRunning = "today_running"
    }
}

struct AutomationVersion: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let version: Int
    let createdBy: String?
    let changeNote: String?
    let createdAt: String?
    let isCurrent: Bool

    enum CodingKeys: String, CodingKey {
        case id, version
        case createdBy = "created_by"
        case changeNote = "change_note"
        case createdAt = "created_at"
        case isCurrent = "is_current"
    }
}

struct AutomationVersionsResponse: Decodable, Sendable, Equatable {
    let taskID: Int
    let currentVersion: Int
    let versions: [AutomationVersion]

    enum CodingKeys: String, CodingKey {
        case versions
        case taskID = "task_id"
        case currentVersion = "current_version"
    }
}

struct NotificationBinding: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let platformUserID: String?
    let displayName: String?

    enum CodingKeys: String, CodingKey {
        case id
        case platformUserID = "platform_user_id"
        case displayName = "display_name"
    }
}

struct NotificationChannel: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let platform: String
    let enabled: Bool
    let isDefault: Bool
    let bindings: [NotificationBinding]
    let configMeta: NotificationChannelConfigMeta

    enum CodingKeys: String, CodingKey {
        case id, platform, enabled, bindings
        case isDefault = "is_default"
        case configMeta = "config_meta"
    }

    init(
        id: Int,
        platform: String,
        enabled: Bool,
        isDefault: Bool,
        bindings: [NotificationBinding],
        configMeta: NotificationChannelConfigMeta = .empty
    ) {
        self.id = id
        self.platform = platform
        self.enabled = enabled
        self.isDefault = isDefault
        self.bindings = bindings
        self.configMeta = configMeta
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(Int.self, forKey: .id)
        platform = try container.decode(String.self, forKey: .platform)
        enabled = try container.decodeIfPresent(Bool.self, forKey: .enabled) ?? false
        isDefault = try container.decodeIfPresent(Bool.self, forKey: .isDefault) ?? false
        bindings = try container.decodeIfPresent([NotificationBinding].self, forKey: .bindings) ?? []
        configMeta = try container.decodeIfPresent(NotificationChannelConfigMeta.self, forKey: .configMeta) ?? .empty
    }
}

struct NotificationChannelConfigMeta: Decodable, Sendable, Equatable {
    let mode: String?
    let recipientCount: Int
    let hasAuthCode: Bool
    let hasWebhook: Bool
    let hasSecret: Bool
    let smtpHost: String?
    let smtpPort: Int?
    let useSSL: Bool?
    let fromAddress: String?
    let appID: String?
    let hasAppID: Bool
    let hasAppSecret: Bool
    let botUsername: String?
    let hasBotToken: Bool
    let chatID: String?
    let hasChatID: Bool
    let supported: Bool?
    let bound: Bool?
    let hasGroupOpenID: Bool
    let hasUserOpenID: Bool

    static let empty = NotificationChannelConfigMeta()

    init(
        mode: String? = nil,
        recipientCount: Int = 0,
        hasAuthCode: Bool = false,
        hasWebhook: Bool = false,
        hasSecret: Bool = false,
        smtpHost: String? = nil,
        smtpPort: Int? = nil,
        useSSL: Bool? = nil,
        fromAddress: String? = nil,
        appID: String? = nil,
        hasAppID: Bool = false,
        hasAppSecret: Bool = false,
        botUsername: String? = nil,
        hasBotToken: Bool = false,
        chatID: String? = nil,
        hasChatID: Bool = false,
        supported: Bool? = nil,
        bound: Bool? = nil,
        hasGroupOpenID: Bool = false,
        hasUserOpenID: Bool = false
    ) {
        self.mode = mode
        self.recipientCount = recipientCount
        self.hasAuthCode = hasAuthCode
        self.hasWebhook = hasWebhook
        self.hasSecret = hasSecret
        self.smtpHost = smtpHost
        self.smtpPort = smtpPort
        self.useSSL = useSSL
        self.fromAddress = fromAddress
        self.appID = appID
        self.hasAppID = hasAppID
        self.hasAppSecret = hasAppSecret
        self.botUsername = botUsername
        self.hasBotToken = hasBotToken
        self.chatID = chatID
        self.hasChatID = hasChatID
        self.supported = supported
        self.bound = bound
        self.hasGroupOpenID = hasGroupOpenID
        self.hasUserOpenID = hasUserOpenID
    }

    enum CodingKeys: String, CodingKey {
        case mode, supported, bound
        case recipientCount = "recipient_count"
        case hasAuthCode = "has_auth_code"
        case hasWebhook = "has_webhook"
        case hasSecret = "has_secret"
        case smtpHost = "smtp_host"
        case smtpPort = "smtp_port"
        case useSSL = "use_ssl"
        case fromAddress = "from_addr"
        case appID = "app_id"
        case hasAppID = "has_app_id"
        case hasAppSecret = "has_app_secret"
        case botUsername = "bot_username"
        case hasBotToken = "has_bot_token"
        case chatID = "chat_id"
        case hasChatID = "has_chat_id"
        case hasGroupOpenID = "has_group_openid"
        case hasUserOpenID = "has_user_openid"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        mode = try container.decodeIfPresent(String.self, forKey: .mode)
        recipientCount = try container.decodeIfPresent(Int.self, forKey: .recipientCount) ?? 0
        hasAuthCode = try container.decodeIfPresent(Bool.self, forKey: .hasAuthCode) ?? false
        hasWebhook = try container.decodeIfPresent(Bool.self, forKey: .hasWebhook) ?? false
        hasSecret = try container.decodeIfPresent(Bool.self, forKey: .hasSecret) ?? false
        smtpHost = try container.decodeIfPresent(String.self, forKey: .smtpHost)
        smtpPort = try container.decodeIfPresent(Int.self, forKey: .smtpPort)
        useSSL = try container.decodeIfPresent(Bool.self, forKey: .useSSL)
        fromAddress = try container.decodeIfPresent(String.self, forKey: .fromAddress)
        appID = try container.decodeIfPresent(String.self, forKey: .appID)
        hasAppID = try container.decodeIfPresent(Bool.self, forKey: .hasAppID) ?? false
        hasAppSecret = try container.decodeIfPresent(Bool.self, forKey: .hasAppSecret) ?? false
        botUsername = try container.decodeIfPresent(String.self, forKey: .botUsername)
        hasBotToken = try container.decodeIfPresent(Bool.self, forKey: .hasBotToken) ?? false
        chatID = try container.decodeIfPresent(String.self, forKey: .chatID)
        hasChatID = try container.decodeIfPresent(Bool.self, forKey: .hasChatID) ?? false
        supported = try container.decodeIfPresent(Bool.self, forKey: .supported)
        bound = try container.decodeIfPresent(Bool.self, forKey: .bound)
        hasGroupOpenID = try container.decodeIfPresent(Bool.self, forKey: .hasGroupOpenID) ?? false
        hasUserOpenID = try container.decodeIfPresent(Bool.self, forKey: .hasUserOpenID) ?? false
    }
}

struct ChannelPatchRequest: Encodable, Sendable, Equatable {
    let enabled: Bool
}

struct ChannelDefaultPatchRequest: Encodable, Sendable, Equatable {
    let isDefault: Bool

    enum CodingKeys: String, CodingKey { case isDefault = "is_default" }
}

struct ChannelCreateRequest: Encodable, Sendable, Equatable {
    let platform: String
    let config: [String: JSONValue]
    let enabled: Bool

    init(platform: String, config: [String: JSONValue], enabled: Bool = true) {
        self.platform = platform
        self.config = config
        self.enabled = enabled
    }
}

struct ChannelConfigurationPatchRequest: Encodable, Sendable, Equatable {
    let config: [String: JSONValue]
}

struct TelegramConnectStartRequest: Encodable, Sendable, Equatable {
    let botToken: String

    enum CodingKeys: String, CodingKey { case botToken = "bot_token" }
}

struct TelegramConnectStartResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let botUsername: String
    let deepLink: String

    enum CodingKeys: String, CodingKey {
        case ok
        case botUsername = "bot_username"
        case deepLink = "deeplink"
    }
}

struct ChannelBindStartResponse: Decodable, Sendable, Equatable {
    let authorizeURL: String?
    let qrDataURL: String?
    let redirectURI: String?

    enum CodingKeys: String, CodingKey {
        case authorizeURL = "authorize_url"
        case qrDataURL = "qr_data_url"
        case redirectURI = "redirect_uri"
    }
}

struct ChannelScanStartResponse: Decodable, Sendable, Equatable {
    let qrURL: String?
    let qrDataURL: String?
    let session: String?
    let taskID: String?

    enum CodingKeys: String, CodingKey {
        case session
        case qrURL = "qr_url"
        case qrDataURL = "qr_data_url"
        case taskID = "task_id"
    }
}

struct ChannelConnectionStatusResponse: Decodable, Sendable, Equatable {
    let status: String
    let message: String?
    let displayName: String?
    let platformUserID: String?
    let chatID: String?

    enum CodingKeys: String, CodingKey {
        case status, message
        case displayName = "display_name"
        case platformUserID = "platform_user_id"
        case chatID = "chat_id"
    }
}

struct ArtifactTreeResponse: Decodable, Sendable, Equatable {
    let root: String
    let children: [ArtifactNode]
}

struct ArtifactNode: Decodable, Sendable, Equatable, Hashable, Identifiable {
    let name: String
    let path: String
    let type: String
    let ext: String?
    let kind: String?
    let size: Int
    let mtime: Double
    let children: [ArtifactNode]?

    var id: String { path }
    var isDirectory: Bool { type == "dir" }
}

struct ArtifactDocument: Decodable, Sendable, Equatable {
    let name: String
    let ext: String
    let size: Int
    let content: String?
    let isBinary: Bool

    init(name: String, ext: String, size: Int, content: String?, isBinary: Bool) {
        self.name = name
        self.ext = ext
        self.size = size
        self.content = content
        self.isBinary = isBinary
    }

    enum CodingKeys: String, CodingKey {
        case name, filename, path, ext, content, document
        case fileExtension = "extension"
        case size
        case isBinary = "is_binary"
        case isBinaryCamel = "isBinary"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        if let wrapped = try? values.decode(ArtifactDocument.self, forKey: .document) {
            self = wrapped
            return
        }

        content = try? values.decodeIfPresent(String.self, forKey: .content)
        let decodedName = (try? values.decodeIfPresent(String.self, forKey: .name))
            ?? (try? values.decodeIfPresent(String.self, forKey: .filename))
            ?? (try? values.decodeIfPresent(String.self, forKey: .path)).map { ($0 as NSString).lastPathComponent }
        name = decodedName ?? "分析产物"
        ext = (try? values.decodeIfPresent(String.self, forKey: .ext))
            ?? (try? values.decodeIfPresent(String.self, forKey: .fileExtension))
            ?? (name as NSString).pathExtension

        if let decodedSize = try? values.decode(Int.self, forKey: .size) {
            size = max(0, decodedSize)
        } else if let stringSize = try? values.decode(String.self, forKey: .size),
                  let decodedSize = Int(stringSize) {
            size = max(0, decodedSize)
        } else {
            size = content?.utf8.count ?? 0
        }

        let decodedBinary = (try? values.decodeIfPresent(Bool.self, forKey: .isBinary))
            ?? (try? values.decodeIfPresent(Bool.self, forKey: .isBinaryCamel))
        if let decodedBinary {
            isBinary = decodedBinary
        } else {
            isBinary = ["png", "jpg", "jpeg", "gif", "webp", "pdf"].contains(ext.lowercased())
        }
    }
}

struct KnowledgeGraphNode: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let entityType: String
    let name: String
    let code: String?
    let watchlisted: Bool
    let documentCount: Int
    let mentionTotal: Int
    let size: Int

    enum CodingKeys: String, CodingKey {
        case id, name, code, watchlisted, size
        case entityType = "entity_type"
        case documentCount = "doc_count"
        case mentionTotal = "mention_total"
    }
}

struct KnowledgeGraphLink: Decodable, Sendable, Equatable {
    let sourceID: Int
    let targetID: Int
    let relationType: String
    let weight: Int

    enum CodingKeys: String, CodingKey {
        case weight
        case sourceID = "source_id"
        case targetID = "target_id"
        case relationType = "rel_type"
    }
}

struct KnowledgeGraphResponse: Decodable, Sendable, Equatable {
    let nodes: [KnowledgeGraphNode]
    let links: [KnowledgeGraphLink]
}

struct KnowledgeStats: Decodable, Sendable, Equatable {
    let documentCount: Int
    let entityCount: Int
    let edgeCount: Int
    let lastExtractedAt: String?
    let documentsByStatus: [String: Int]

    enum CodingKeys: String, CodingKey {
        case documentCount = "doc_count"
        case entityCount = "entity_count"
        case edgeCount = "edge_count"
        case lastExtractedAt = "last_extracted_at"
        case documentsByStatus = "documents_by_status"
    }
}

struct KnowledgeDocument: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let title: String?
    let relativePath: String
    let readPath: String?
    let documentDate: String?
    let status: String?
    let updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, title, status
        case relativePath = "rel_path"
        case readPath = "read_path"
        case documentDate = "doc_date"
        case updatedAt = "updated_at"
    }
}

struct KnowledgeRelatedEntity: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let entityType: String
    let name: String
    let code: String?
    let watchlisted: Bool
    let documentCount: Int
    let mentionTotal: Int
    let weight: Int
    let relationNote: String?
    let relationType: String?

    enum CodingKeys: String, CodingKey {
        case id, name, code, watchlisted, weight
        case entityType = "entity_type"
        case documentCount = "doc_count"
        case mentionTotal = "mention_total"
        case relationNote = "relation_note"
        case relationType = "relation_type"
    }
}

struct KnowledgeEntityDetail: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let entityType: String
    let name: String
    let code: String?
    let watchlisted: Bool
    let documentCount: Int
    let mentionTotal: Int
    let documents: [KnowledgeDocument]
    let relatedEntities: [KnowledgeRelatedEntity]

    enum CodingKeys: String, CodingKey {
        case id, name, code, watchlisted, documents
        case entityType = "entity_type"
        case documentCount = "doc_count"
        case mentionTotal = "mention_total"
        case relatedEntities = "related_entities"
    }
}

struct KnowledgeReindexResponse: Decodable, Sendable, Equatable {
    let started: Bool
    let status: String
    let running: Bool
}

struct ChatSubmitRequest: Encodable, Sendable, Equatable {
    let message: String
    let model: String
    let sessionID: String?
    let symbols: [String]?
    let attachments: [ChatAttachment]?
    let askUserAnswer: String?
    let autoMeta: [String: JSONValue]?

    init(
        message: String,
        model: String = "auto",
        sessionID: String? = nil,
        symbols: [String]? = nil,
        attachments: [ChatAttachment]? = nil,
        askUserAnswer: String? = nil,
        autoMeta: [String: JSONValue]? = nil
    ) {
        self.message = message
        self.model = model
        self.sessionID = sessionID
        self.symbols = symbols
        self.attachments = attachments
        self.askUserAnswer = askUserAnswer
        self.autoMeta = autoMeta
    }

    enum CodingKeys: String, CodingKey {
        case message, model, symbols, attachments
        case sessionID = "session_id"
        case askUserAnswer = "ask_user_answer"
        case autoMeta = "auto_meta"
    }
}

struct ChatAttachment: Codable, Sendable, Equatable, Identifiable {
    let id: String
    let kind: String
    let name: String?
}

struct ChatUploadResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let id: String
    let filename: String
    let ext: String
    let size: Int
    let kind: String
}

struct ChatModelCatalogResponse: Decodable, Sendable, Equatable {
    let items: [ChatModelOption]
}

struct ChatModelOption: Decodable, Sendable, Equatable, Identifiable {
    let key: String
    let name: String
    let enabled: Bool
    let sortOrder: Int
    let isDefault: Bool

    var id: String { key }
    var displayName: String { key.lowercased().contains("auto") ? "自动" : (name.isEmpty ? key : name) }

    enum CodingKeys: String, CodingKey {
        case key, name, enabled
        case sortOrder = "sort_order"
        case isDefault = "is_default"
    }

    init(key: String, name: String, enabled: Bool = true, sortOrder: Int = 0, isDefault: Bool = false) {
        self.key = key
        self.name = name
        self.enabled = enabled
        self.sortOrder = sortOrder
        self.isDefault = isDefault
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        key = try values.decode(String.self, forKey: .key)
        name = try values.decodeIfPresent(String.self, forKey: .name) ?? key
        enabled = try values.decodeIfPresent(Bool.self, forKey: .enabled) ?? true
        sortOrder = try values.decodeIfPresent(Int.self, forKey: .sortOrder) ?? 0
        isDefault = try values.decodeIfPresent(Bool.self, forKey: .isDefault) ?? false
    }
}

struct ChatTemplateCatalogResponse: Decodable, Sendable, Equatable {
    let items: [ChatTemplateItem]
}

struct ChatTemplateItem: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let key: String
    let taskType: String
    let category: String
    let title: String
    let description: String
    let prompt: String
    let variableDefaults: [String: JSONValue]
    let schedule: [String: JSONValue]
    let cardConfig: [String: JSONValue]
    let enabled: Bool
    let sortOrder: Int

    init(
        id: Int,
        key: String,
        taskType: String,
        category: String,
        title: String,
        description: String,
        prompt: String,
        variableDefaults: [String: JSONValue] = [:],
        schedule: [String: JSONValue] = [:],
        cardConfig: [String: JSONValue] = [:],
        enabled: Bool,
        sortOrder: Int
    ) {
        self.id = id
        self.key = key
        self.taskType = taskType
        self.category = category
        self.title = title
        self.description = description
        self.prompt = prompt
        self.variableDefaults = variableDefaults
        self.schedule = schedule
        self.cardConfig = cardConfig
        self.enabled = enabled
        self.sortOrder = sortOrder
    }

    enum CodingKeys: String, CodingKey {
        case id, key, category, title, prompt, enabled
        case taskType = "task_type"
        case description = "desc"
        case variableDefaults = "var_defaults"
        case schedule
        case cardConfig = "card_config"
        case sortOrder = "sort_order"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(Int.self, forKey: .id)
        key = try values.decode(String.self, forKey: .key)
        taskType = try values.decodeIfPresent(String.self, forKey: .taskType) ?? key
        category = try values.decodeIfPresent(String.self, forKey: .category) ?? "watch"
        title = try values.decodeIfPresent(String.self, forKey: .title) ?? key
        description = try values.decodeIfPresent(String.self, forKey: .description) ?? ""
        prompt = try values.decodeIfPresent(String.self, forKey: .prompt) ?? ""
        variableDefaults = try values.decodeIfPresent([String: JSONValue].self, forKey: .variableDefaults) ?? [:]
        schedule = try values.decodeIfPresent([String: JSONValue].self, forKey: .schedule) ?? [:]
        cardConfig = try values.decodeIfPresent([String: JSONValue].self, forKey: .cardConfig) ?? [:]
        enabled = try values.decodeIfPresent(Bool.self, forKey: .enabled) ?? true
        sortOrder = try values.decodeIfPresent(Int.self, forKey: .sortOrder) ?? 0
    }
}

struct ChatSubagentCatalogResponse: Decodable, Sendable, Equatable {
    let items: [ChatSubagentOption]
}

struct ChatSubagentOption: Decodable, Sendable, Equatable, Identifiable {
    let name: String
    let displayName: String
    let description: String

    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, description
        case displayName = "display_name"
    }

    init(name: String, displayName: String, description: String) {
        self.name = name
        self.displayName = displayName
        self.description = description
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        name = try values.decode(String.self, forKey: .name)
        displayName = try values.decodeIfPresent(String.self, forKey: .displayName) ?? name
        description = try values.decodeIfPresent(String.self, forKey: .description) ?? ""
    }
}

struct ChatFactorCatalogResponse: Decodable, Sendable, Equatable {
    let items: [ChatFactorOption]
}

struct ChatFactorOption: Decodable, Sendable, Equatable, Identifiable {
    let factorKey: String
    let displayName: String
    let displayNameEnglish: String
    let description: String
    let descriptionEnglish: String
    let aliases: [String]
    let aliasesEnglish: [String]
    let enabled: Bool

    var id: String { factorKey }
    var resolvedDisplayName: String {
        let value = displayName.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallback = value.isEmpty ? factorKey : value
        return fallback.hasPrefix("#") ? fallback : "#\(fallback)"
    }

    var searchValues: [String] {
        [factorKey, displayName, displayNameEnglish, description, descriptionEnglish] + aliases + aliasesEnglish
    }

    enum CodingKeys: String, CodingKey {
        case description, aliases, enabled
        case factorKey = "factor_key"
        case displayName = "display_name"
        case displayNameEnglish = "display_name_en"
        case descriptionEnglish = "description_en"
        case aliasesEnglish = "aliases_en"
    }

    init(
        factorKey: String,
        displayName: String,
        displayNameEnglish: String = "",
        description: String = "",
        descriptionEnglish: String = "",
        aliases: [String] = [],
        aliasesEnglish: [String] = [],
        enabled: Bool = true
    ) {
        self.factorKey = factorKey
        self.displayName = displayName
        self.displayNameEnglish = displayNameEnglish
        self.description = description
        self.descriptionEnglish = descriptionEnglish
        self.aliases = aliases
        self.aliasesEnglish = aliasesEnglish
        self.enabled = enabled
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        factorKey = try values.decode(String.self, forKey: .factorKey)
        displayName = try values.decodeIfPresent(String.self, forKey: .displayName) ?? factorKey
        displayNameEnglish = try values.decodeIfPresent(String.self, forKey: .displayNameEnglish) ?? ""
        description = try values.decodeIfPresent(String.self, forKey: .description) ?? ""
        descriptionEnglish = try values.decodeIfPresent(String.self, forKey: .descriptionEnglish) ?? ""
        aliases = try values.decodeIfPresent([String].self, forKey: .aliases) ?? []
        aliasesEnglish = try values.decodeIfPresent([String].self, forKey: .aliasesEnglish) ?? []
        enabled = try values.decodeIfPresent(Bool.self, forKey: .enabled) ?? true
    }
}

struct ChatSubmitResponse: Decodable, Sendable, Equatable {
    let jobID: String
    let sessionID: String
    let model: String?
    let traceID: String?

    enum CodingKeys: String, CodingKey {
        case model
        case jobID = "job_id"
        case sessionID = "session_id"
        case traceID = "trace_id"
    }
}

struct ChatEvent: Decodable, Sendable, Equatable {
    var eventID: String?
    var sequence: Int?
    var kind: String?
    var text: String?
    var label: String?
    var detail: String?
    var status: String?
    var items: [String]?
    var index: Int?
    var total: Int?
    var question: String?
    var choices: [String]?
    var allowsCustomAnswer: Bool?
    var answered: Bool?
    var dispatchID: String?
    var traceID: String?
    var spanTraceID: String?
    var parentTraceID: String?
    var runID: String?
    var streamID: String?
    var generation: Int?
    var subagent: String?
    var displayName: String?
    var description: String?
    var summary: String?
    var durationMilliseconds: Int?
    var toolCalls: [String]?
    var tokenUsage: [String: JSONValue]?
    var dataStatus: [String: JSONValue]?
    var cardType: String?
    var source: String?
    var cardKey: String?
    var childLabel: String?
    var objectiveSummary: String?
    var keyFindings: [String]?
    var confidence: String?
    var evidenceNote: String?
    var proposalID: Int?
    var artifactTitle: String?
    var markdownPath: String?
    var htmlPath: String?

    enum CodingKeys: String, CodingKey {
        case id, message, name, type, detail, question, choices, answered, title, metadata
        case sequence = "seq"
        case kind, text, label, status, items, index, total, subagent, description, summary, confidence, source
        case eventID = "event_id"
        case allowsCustomAnswer = "allow_custom"
        case dispatchID = "dispatch_id"
        case traceID = "trace_id"
        case spanTraceID = "span_trace_id"
        case parentTraceID = "parent_trace_id"
        case runID = "run_id"
        case streamID = "stream_id"
        case generation
        case displayName = "display_name"
        case durationMilliseconds = "duration_ms"
        case durationMillisecondsCamel = "durationMs"
        case toolCalls = "tool_calls"
        case tokenUsage = "token_usage"
        case dataStatus = "data_status"
        case cardType = "card_type"
        case cardKey = "card_key"
        case childLabel = "child_label"
        case objectiveSummary = "objective_summary"
        case keyFindings = "key_findings"
        case evidenceNote = "evidence_note"
        case proposalID = "proposal_id"
        case markdownPath = "md_rel"
        case htmlPath = "html_rel"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        let metadata = try values.decodeIfPresent(ChatEvent.self, forKey: .metadata)
        let rawText = (try? values.decode(String.self, forKey: .text))
            ?? (try? values.decode(String.self, forKey: .message))
            ?? (try? values.decode(String.self, forKey: .name))
        let nested = rawText.flatMap(Self.embeddedEvent)

        eventID = nested?.eventID
            ?? (try? values.decodeFlexibleStringIfPresent(forKey: .id))
            ?? (try? values.decodeFlexibleStringIfPresent(forKey: .eventID))
            ?? metadata?.eventID
        sequence = nested?.sequence
            ?? (try? values.decodeFlexibleIntIfPresent(forKey: .sequence))
            ?? metadata?.sequence
        kind = nested?.kind
            ?? (try? values.decode(String.self, forKey: .kind))
            ?? (try? values.decode(String.self, forKey: .type))
            ?? metadata?.kind
        text = nested?.text ?? rawText ?? metadata?.text
        label = nested?.label ?? (try? values.decodeIfPresent(String.self, forKey: .label)) ?? metadata?.label
        detail = nested?.detail ?? (try? values.decodeIfPresent(String.self, forKey: .detail)) ?? metadata?.detail
        status = nested?.status ?? (try? values.decodeIfPresent(String.self, forKey: .status)) ?? metadata?.status
        items = nested?.items ?? (try? values.decodeIfPresent([String].self, forKey: .items)) ?? metadata?.items
        index = nested?.index ?? (try? values.decodeFlexibleIntIfPresent(forKey: .index)) ?? metadata?.index
        total = nested?.total ?? (try? values.decodeFlexibleIntIfPresent(forKey: .total)) ?? metadata?.total
        question = nested?.question ?? (try? values.decodeIfPresent(String.self, forKey: .question)) ?? metadata?.question
        choices = nested?.choices ?? (try? values.decodeIfPresent([String].self, forKey: .choices)) ?? metadata?.choices
        allowsCustomAnswer = nested?.allowsCustomAnswer
            ?? (try? values.decodeIfPresent(Bool.self, forKey: .allowsCustomAnswer))
            ?? metadata?.allowsCustomAnswer
        answered = nested?.answered ?? (try? values.decodeIfPresent(Bool.self, forKey: .answered)) ?? metadata?.answered
        dispatchID = nested?.dispatchID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .dispatchID)) ?? metadata?.dispatchID
        traceID = nested?.traceID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .traceID)) ?? metadata?.traceID
        spanTraceID = nested?.spanTraceID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .spanTraceID)) ?? metadata?.spanTraceID
        parentTraceID = nested?.parentTraceID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .parentTraceID)) ?? metadata?.parentTraceID
        runID = nested?.runID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .runID)) ?? metadata?.runID
        streamID = nested?.streamID ?? (try? values.decodeFlexibleStringIfPresent(forKey: .streamID)) ?? metadata?.streamID
        generation = nested?.generation ?? (try? values.decodeFlexibleIntIfPresent(forKey: .generation)) ?? metadata?.generation
        subagent = nested?.subagent ?? (try? values.decodeIfPresent(String.self, forKey: .subagent)) ?? metadata?.subagent
        displayName = nested?.displayName ?? (try? values.decodeIfPresent(String.self, forKey: .displayName)) ?? metadata?.displayName
        description = nested?.description ?? (try? values.decodeIfPresent(String.self, forKey: .description)) ?? metadata?.description
        summary = nested?.summary ?? (try? values.decodeIfPresent(String.self, forKey: .summary)) ?? metadata?.summary
        durationMilliseconds = nested?.durationMilliseconds
            ?? (try? values.decodeFlexibleIntIfPresent(forKey: .durationMilliseconds))
            ?? (try? values.decodeFlexibleIntIfPresent(forKey: .durationMillisecondsCamel))
            ?? metadata?.durationMilliseconds
        toolCalls = nested?.toolCalls ?? (try? values.decodeIfPresent([String].self, forKey: .toolCalls)) ?? metadata?.toolCalls
        tokenUsage = nested?.tokenUsage
            ?? (try? values.decodeIfPresent([String: JSONValue].self, forKey: .tokenUsage))
            ?? metadata?.tokenUsage
        dataStatus = nested?.dataStatus
            ?? (try? values.decodeIfPresent([String: JSONValue].self, forKey: .dataStatus))
            ?? metadata?.dataStatus
        cardType = nested?.cardType ?? (try? values.decodeIfPresent(String.self, forKey: .cardType)) ?? metadata?.cardType
        source = nested?.source ?? (try? values.decodeIfPresent(String.self, forKey: .source)) ?? metadata?.source
        cardKey = nested?.cardKey ?? (try? values.decodeFlexibleStringIfPresent(forKey: .cardKey)) ?? metadata?.cardKey
        childLabel = nested?.childLabel ?? (try? values.decodeIfPresent(String.self, forKey: .childLabel)) ?? metadata?.childLabel
        objectiveSummary = nested?.objectiveSummary ?? (try? values.decodeIfPresent(String.self, forKey: .objectiveSummary)) ?? metadata?.objectiveSummary
        keyFindings = nested?.keyFindings ?? (try? values.decodeIfPresent([String].self, forKey: .keyFindings)) ?? metadata?.keyFindings
        confidence = nested?.confidence ?? (try? values.decodeIfPresent(String.self, forKey: .confidence)) ?? metadata?.confidence
        evidenceNote = nested?.evidenceNote ?? (try? values.decodeIfPresent(String.self, forKey: .evidenceNote)) ?? metadata?.evidenceNote
        proposalID = nested?.proposalID ?? (try? values.decodeFlexibleIntIfPresent(forKey: .proposalID)) ?? metadata?.proposalID
        artifactTitle = nested?.artifactTitle ?? (try? values.decodeIfPresent(String.self, forKey: .title)) ?? metadata?.artifactTitle
        markdownPath = nested?.markdownPath ?? (try? values.decodeIfPresent(String.self, forKey: .markdownPath)) ?? metadata?.markdownPath
        htmlPath = nested?.htmlPath ?? (try? values.decodeIfPresent(String.self, forKey: .htmlPath)) ?? metadata?.htmlPath
    }

    static func decodeLegacy(_ raw: String) -> ChatEvent? {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return nil }
        if let data = value.data(using: .utf8),
           let decoded = try? JSONDecoder().decode(ChatEvent.self, from: data) {
            return decoded
        }
        guard let data = try? JSONEncoder().encode(["text": value]) else { return nil }
        return try? JSONDecoder().decode(ChatEvent.self, from: data)
    }

    private static func embeddedEvent(_ raw: String) -> ChatEvent? {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.first == "{", let data = value.data(using: .utf8),
              let event = try? JSONDecoder().decode(ChatEvent.self, from: data),
              event.kind != nil else { return nil }
        return event
    }

    func merging(over previous: ChatEvent) -> ChatEvent {
        var value = previous
        if eventID != nil { value.eventID = eventID }
        if sequence != nil { value.sequence = sequence }
        if kind != nil { value.kind = kind }
        if text != nil { value.text = text }
        if label != nil { value.label = label }
        if detail != nil { value.detail = detail }
        if status != nil { value.status = status }
        if items != nil { value.items = items }
        if index != nil { value.index = index }
        if total != nil { value.total = total }
        if question != nil { value.question = question }
        if choices != nil { value.choices = choices }
        if allowsCustomAnswer != nil { value.allowsCustomAnswer = allowsCustomAnswer }
        if answered != nil { value.answered = answered }
        if dispatchID != nil { value.dispatchID = dispatchID }
        if traceID != nil { value.traceID = traceID }
        if spanTraceID != nil { value.spanTraceID = spanTraceID }
        if parentTraceID != nil { value.parentTraceID = parentTraceID }
        if runID != nil { value.runID = runID }
        if streamID != nil { value.streamID = streamID }
        if generation != nil { value.generation = generation }
        if subagent != nil { value.subagent = subagent }
        if displayName != nil { value.displayName = displayName }
        if description != nil { value.description = description }
        if summary != nil { value.summary = summary }
        if durationMilliseconds != nil { value.durationMilliseconds = durationMilliseconds }
        if toolCalls != nil { value.toolCalls = toolCalls }
        if tokenUsage != nil { value.tokenUsage = tokenUsage }
        if dataStatus != nil { value.dataStatus = dataStatus }
        if cardType != nil { value.cardType = cardType }
        if source != nil { value.source = source }
        if cardKey != nil { value.cardKey = cardKey }
        if childLabel != nil { value.childLabel = childLabel }
        if objectiveSummary != nil { value.objectiveSummary = objectiveSummary }
        if keyFindings != nil { value.keyFindings = keyFindings }
        if confidence != nil { value.confidence = confidence }
        if evidenceNote != nil { value.evidenceNote = evidenceNote }
        if proposalID != nil { value.proposalID = proposalID }
        if artifactTitle != nil { value.artifactTitle = artifactTitle }
        if markdownPath != nil { value.markdownPath = markdownPath }
        if htmlPath != nil { value.htmlPath = htmlPath }
        return value
    }

    var displayText: String? {
        let value = (text ?? label ?? detail ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return value.isEmpty ? nil : value
    }

    var clarification: ChatClarification? {
        guard kind == "clarification" || kind == "ask_user" || question != nil else { return nil }
        let value = (question ?? text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return nil }
        return ChatClarification(
            question: value,
            choices: choices ?? [],
            allowsCustomAnswer: allowsCustomAnswer ?? true,
            answered: answered ?? false
        )
    }

    var artifact: ChatArtifact? {
        guard kind == "artifact", markdownPath != nil || htmlPath != nil else { return nil }
        return ChatArtifact(title: artifactTitle, markdownPath: markdownPath, htmlPath: htmlPath)
    }
}

private struct ChatEventEnvelope: Decodable {
    let event: ChatEvent?

    init(from decoder: Decoder) throws {
        if let raw = try? decoder.singleValueContainer().decode(String.self) {
            event = ChatEvent.decodeLegacy(raw)
        } else {
            event = try? ChatEvent(from: decoder)
        }
    }
}

struct ChatArtifact: Decodable, Sendable, Equatable {
    let title: String?
    let markdownPath: String?
    let htmlPath: String?

    enum CodingKeys: String, CodingKey {
        case title
        case markdownPath = "md_rel"
        case htmlPath = "html_rel"
    }
}

struct ChatClarification: Decodable, Sendable, Equatable {
    let question: String
    let choices: [String]
    let allowsCustomAnswer: Bool
    let answered: Bool

    enum CodingKeys: String, CodingKey {
        case question, choices, answered
        case allowsCustomAnswer = "allow_custom"
    }

    init(question: String, choices: [String], allowsCustomAnswer: Bool, answered: Bool = false) {
        self.question = question
        self.choices = choices
        self.allowsCustomAnswer = allowsCustomAnswer
        self.answered = answered
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        question = try values.decode(String.self, forKey: .question)
        choices = try values.decodeIfPresent([String].self, forKey: .choices) ?? []
        allowsCustomAnswer = try values.decodeIfPresent(Bool.self, forKey: .allowsCustomAnswer) ?? true
        answered = try values.decodeIfPresent(Bool.self, forKey: .answered) ?? false
    }
}

struct ChatJobStatus: Decodable, Sendable, Equatable {
    let jobID: String
    let sessionID: String
    let status: String
    let answer: String?
    let answerSoFar: String?
    let logTail: String?
    let answerDeltaSequence: Int?
    let answerGeneration: Int?
    let answerStreaming: Bool
    let events: [ChatEvent]
    let error: String?
    let artifact: ChatArtifact?
    let clarification: ChatClarification?
    let proposalID: Int?
    let proposalStatus: String?
    let partial: Bool
    let finishReason: String?
    let model: String?
    let toolCalls: [JSONValue]
    let usage: [String: JSONValue]?
    let agentRun: [String: JSONValue]?
    let orchestration: [String: JSONValue]?
    let researchShadow: [String: JSONValue]?
    let researchDecision: [String: JSONValue]?
    let specialistDispatch: [String: JSONValue]?

    enum CodingKeys: String, CodingKey {
        case status, answer, events, error, artifact, clarification, partial, model, usage
        case askUser = "ask_user"
        case jobID = "job_id"
        case sessionID = "session_id"
        case answerSoFar = "answer_so_far"
        case logTail = "log_tail"
        case answerDeltaSequence = "answer_delta_seq"
        case answerGeneration = "answer_generation"
        case answerStreaming = "answer_streaming"
        case proposalID = "proposal_id"
        case proposalStatus = "proposal_status"
        case finishReason = "finish_reason"
        case toolCalls = "tool_calls"
        case agentRun = "agent_run"
        case researchShadow = "research_shadow"
        case researchDecision = "research_decision"
        case specialistDispatch = "specialist_dispatch"
        case orchestration
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        jobID = try values.decode(String.self, forKey: .jobID)
        sessionID = try values.decode(String.self, forKey: .sessionID)
        status = try values.decode(String.self, forKey: .status)
        answer = try values.decodeIfPresent(String.self, forKey: .answer)
        answerSoFar = try values.decodeIfPresent(String.self, forKey: .answerSoFar)
        logTail = try values.decodeIfPresent(String.self, forKey: .logTail)
        answerDeltaSequence = try values.decodeFlexibleIntIfPresent(forKey: .answerDeltaSequence)
        answerGeneration = try values.decodeFlexibleIntIfPresent(forKey: .answerGeneration)
        answerStreaming = try values.decodeIfPresent(Bool.self, forKey: .answerStreaming) ?? false
        events = (try values.decodeIfPresent([ChatEventEnvelope].self, forKey: .events) ?? []).compactMap(\.event)
        error = try values.decodeIfPresent(String.self, forKey: .error)
        artifact = try values.decodeIfPresent(ChatArtifact.self, forKey: .artifact)
        clarification = try values.decodeIfPresent(ChatClarification.self, forKey: .clarification)
            ?? values.decodeIfPresent(ChatClarification.self, forKey: .askUser)
        proposalID = try values.decodeIfPresent(Int.self, forKey: .proposalID)
        proposalStatus = try values.decodeIfPresent(String.self, forKey: .proposalStatus)
        partial = try values.decodeIfPresent(Bool.self, forKey: .partial) ?? false
        finishReason = try values.decodeIfPresent(String.self, forKey: .finishReason)
        model = try values.decodeIfPresent(String.self, forKey: .model)
        toolCalls = try values.decodeIfPresent([JSONValue].self, forKey: .toolCalls) ?? []
        usage = try values.decodeIfPresent([String: JSONValue].self, forKey: .usage)
        agentRun = try values.decodeIfPresent([String: JSONValue].self, forKey: .agentRun)
        orchestration = try values.decodeIfPresent([String: JSONValue].self, forKey: .orchestration)
        researchShadow = try values.decodeIfPresent([String: JSONValue].self, forKey: .researchShadow)
        researchDecision = try values.decodeIfPresent([String: JSONValue].self, forKey: .researchDecision)
        specialistDispatch = try values.decodeIfPresent([String: JSONValue].self, forKey: .specialistDispatch)
    }

    var runTraceID: String? {
        agentRun?["trace_id"]?.stringValue
            ?? orchestration?["trace_id"]?.stringValue
    }
}

struct AutomationRejectRequest: Encodable, Sendable, Equatable {
    let reason: String?
}

struct ChatStopResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let sessionID: String
    let status: String

    enum CodingKeys: String, CodingKey {
        case ok, status
        case sessionID = "session_id"
    }
}

struct ChatSessionSummary: Decodable, Sendable, Equatable, Identifiable {
    let id: String
    let name: String?
    let title: String
    let updatedAt: String?
    let isPinned: Bool
    let isArchived: Bool
    let lastMessagePreview: String?
    let isAutomation: Bool
    let status: String?

    enum CodingKeys: String, CodingKey {
        case id, name, title, status
        case updatedAt = "updated_at"
        case isPinned = "is_pinned"
        case isArchived = "is_archived"
        case lastMessagePreview = "last_message_preview"
        case isAutomation = "is_automation"
    }
}

struct ChatSessionPatchRequest: Encodable, Sendable, Equatable {
    let name: String?
    let isPinned: Bool?
    let isArchived: Bool?

    enum CodingKeys: String, CodingKey {
        case name
        case isPinned = "is_pinned"
        case isArchived = "is_archived"
    }
}

struct ChatHistoryMessage: Decodable, Sendable, Equatable {
    let messageID: String?
    let role: String
    let content: String
    let events: [ChatEvent]
    let artifact: ChatArtifact?
    let createdAt: String?

    enum CodingKeys: String, CodingKey {
        case id, role, content, events, artifact
        case createdAt = "created_at"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        if let stringID = try? values.decode(String.self, forKey: .id) {
            messageID = stringID
        } else if let integerID = try? values.decode(Int.self, forKey: .id) {
            messageID = String(integerID)
        } else {
            messageID = nil
        }
        role = try values.decode(String.self, forKey: .role)
        content = try values.decodeIfPresent(String.self, forKey: .content) ?? ""
        events = (try values.decodeIfPresent([ChatEventEnvelope].self, forKey: .events) ?? []).compactMap(\.event)
        artifact = try values.decodeIfPresent(ChatArtifact.self, forKey: .artifact)
        createdAt = try values.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct ChatSessionHistory: Decodable, Sendable, Equatable {
    let sessionID: String
    let status: String
    let jobID: String?
    let messages: [ChatHistoryMessage]

    enum CodingKeys: String, CodingKey {
        case status, messages
        case sessionID = "session_id"
        case jobID = "job_id"
    }
}

struct CaptchaResponse: Decodable, Sendable, Equatable {
    let captchaID: String
    let captchaImage: String

    enum CodingKeys: String, CodingKey {
        case captchaID = "captcha_id"
        case captchaImage = "captcha_image"
    }
}

struct LoginRequest: Encodable, Sendable, Equatable {
    let email: String
    let password: String
    let captchaID: String
    let captchaText: String

    enum CodingKeys: String, CodingKey {
        case email = "email_or_username"
        case password
        case captchaID = "captcha_id"
        case captchaText = "captcha_text"
    }
}

struct RegistrationRequest: Encodable, Sendable, Equatable {
    let email: String
    let password: String
    let passwordConfirm: String
    let captchaID: String
    let captchaText: String
    let timezone: String?

    enum CodingKeys: String, CodingKey {
        case email, password, timezone
        case passwordConfirm = "password_confirm"
        case captchaID = "captcha_id"
        case captchaText = "captcha_text"
    }
}

struct RegistrationPendingResponse: Decodable, Sendable, Equatable {
    let sent: Bool
    let email: String
    let registerToken: String

    enum CodingKeys: String, CodingKey {
        case sent, email
        case registerToken = "register_token"
    }
}

struct RegistrationVerifyRequest: Encodable, Sendable, Equatable {
    let email: String
    let code: String
    let registerToken: String

    enum CodingKeys: String, CodingKey {
        case email, code
        case registerToken = "register_token"
    }
}

struct EmailCaptchaRequest: Encodable, Sendable, Equatable {
    let email: String
    let captchaID: String
    let captchaText: String

    enum CodingKeys: String, CodingKey {
        case email
        case captchaID = "captcha_id"
        case captchaText = "captcha_text"
    }
}

struct EmailCodeResponse: Decodable, Sendable, Equatable {
    let sent: Bool
}

struct EmailCodeVerifyRequest: Encodable, Sendable, Equatable {
    let email: String
    let code: String
}

struct EmailChangeRequest: Encodable, Sendable, Equatable {
    let email: String
    let captchaID: String
    let captchaText: String

    enum CodingKeys: String, CodingKey {
        case email
        case captchaID = "captcha_id"
        case captchaText = "captcha_text"
    }
}

struct EmailChangeVerifyRequest: Encodable, Sendable, Equatable {
    let email: String
    let code: String
}

struct EmailChangeVerifyResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let email: String
}

struct PasswordResetRequest: Encodable, Sendable, Equatable {
    let email: String
    let code: String
    let newPassword: String

    enum CodingKeys: String, CodingKey {
        case email, code
        case newPassword = "new_password"
    }
}

struct AuthResponse: Decodable, Sendable, Equatable {
    let id: Int
    let email: String?
    let username: String
    let token: String
    let balance: Int?
}

struct UserPreferences: Decodable, Sendable, Equatable {
    let theme: String?
    let language: String?
    let timezone: String?
    let agentPersona: String?

    enum CodingKeys: String, CodingKey {
        case theme, language, timezone
        case agentPersona = "agent_persona"
    }
}

struct UserPreferencesPatch: Encodable, Sendable, Equatable {
    let theme: String?
    let language: String?
    let timezone: String?
    let agentPersona: String?

    enum CodingKeys: String, CodingKey {
        case theme, language, timezone
        case agentPersona = "agent_persona"
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(theme, forKey: .theme)
        try container.encodeIfPresent(language, forKey: .language)
        try container.encodeIfPresent(timezone, forKey: .timezone)
        if let agentPersona {
            try container.encode(agentPersona, forKey: .agentPersona)
        } else {
            try container.encodeNil(forKey: .agentPersona)
        }
    }
}

struct UserProfilePatchRequest: Encodable, Sendable, Equatable {
    let displayName: String
    let avatarType: String
    let avatarText: String
    let avatarColor: String
    let preferences: UserPreferencesPatch

    enum CodingKeys: String, CodingKey {
        case displayName = "display_name"
        case avatarType = "avatar_type"
        case avatarText = "avatar_text"
        case avatarColor = "avatar_color"
        case preferences
    }
}

struct PointsSummary: Decodable, Sendable, Equatable {
    let balance: Int
    let totalGranted: Int
    let totalConsumed: Int
    let rechargeTotal: Int

    enum CodingKeys: String, CodingKey {
        case balance
        case totalGranted = "total_granted"
        case totalConsumed = "total_consumed"
        case rechargeTotal = "recharge_total"
    }
}

struct PointsTransaction: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let delta: Int
    let type: String
    let modelKey: String?
    let tokensInput: Int?
    let tokensOutput: Int?
    let points: Int?
    let referenceID: String?
    let note: String?
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id, delta, type, points, note
        case modelKey = "model_key"
        case tokensInput = "tokens_input"
        case tokensOutput = "tokens_output"
        case referenceID = "ref_id"
        case createdAt = "created_at"
    }
}

struct PointsTransactionsResponse: Decodable, Sendable, Equatable {
    let items: [PointsTransaction]
    let total: Int
    let page: Int
    let pageSize: Int

    enum CodingKeys: String, CodingKey {
        case items, total, page
        case pageSize = "page_size"
    }
}

struct ShareSummary: Decodable, Sendable, Equatable, Identifiable {
    let token: String
    let title: String
    let status: String
    let createdAt: String
    let messageCount: Int

    var id: String { token }
    var isActive: Bool { ["active", "open"].contains(status.lowercased()) }

    enum CodingKeys: String, CodingKey {
        case token, title, status
        case createdAt = "created_at"
        case messageCount = "message_count"
    }
}

struct ShareCreateRequest: Encodable, Sendable, Equatable {
    let sessionID: String
    let messageIDs: [String]

    enum CodingKeys: String, CodingKey {
        case sessionID = "session_id"
        case messageIDs = "message_ids"
    }
}

struct ShareCreateResponse: Decodable, Sendable, Equatable {
    let token: String
    let urlPath: String

    enum CodingKeys: String, CodingKey {
        case token
        case urlPath = "url_path"
    }
}

struct ChannelClaimEnvelope: Decodable, Sendable, Equatable {
    let code: String
    let data: ChannelClaimCode
}

struct ChannelClaimCode: Decodable, Sendable, Equatable {
    let code: String
    let expiresAt: String
    let expiresIn: Int

    enum CodingKeys: String, CodingKey {
        case code
        case expiresAt = "expires_at"
        case expiresIn = "expires_in"
    }
}

struct PasswordUpdateRequest: Encodable, Sendable, Equatable {
    let oldPassword: String?
    let newPassword: String

    enum CodingKeys: String, CodingKey {
        case oldPassword = "old_password"
        case newPassword = "new_password"
    }
}

struct OperationOKResponse: Decodable, Sendable, Equatable {
    let ok: Bool
}

struct AvatarUploadResponse: Decodable, Sendable, Equatable {
    let ok: Bool
    let avatarURL: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case avatarURL = "avatar_url"
    }
}

struct UserProfile: Decodable, Sendable, Equatable, Identifiable {
    let id: Int
    let username: String
    let email: String?
    let hasPassword: Bool?
    let role: String?
    let balance: Int?
    let displayName: String?
    let avatarType: String?
    let avatarText: String?
    let avatarColor: String?
    let avatarURL: String?
    let avatarFileQS: String?
    let googleSub: String?
    let preferences: UserPreferences?

    init(
        id: Int,
        username: String,
        email: String?,
        hasPassword: Bool?,
        role: String?,
        balance: Int?,
        displayName: String?,
        avatarType: String?,
        avatarText: String?,
        avatarColor: String?,
        avatarURL: String?,
        avatarFileQS: String? = nil,
        googleSub: String? = nil,
        preferences: UserPreferences?
    ) {
        self.id = id
        self.username = username
        self.email = email
        self.hasPassword = hasPassword
        self.role = role
        self.balance = balance
        self.displayName = displayName
        self.avatarType = avatarType
        self.avatarText = avatarText
        self.avatarColor = avatarColor
        self.avatarURL = avatarURL
        self.avatarFileQS = avatarFileQS
        self.googleSub = googleSub
        self.preferences = preferences
    }

    enum CodingKeys: String, CodingKey {
        case id, username, email, role, balance, preferences
        case hasPassword = "has_password"
        case displayName = "display_name"
        case avatarType = "avatar_type"
        case avatarText = "avatar_text"
        case avatarColor = "avatar_color"
        case avatarURL = "avatar_url"
        case avatarFileQS = "avatar_file_qs"
        case googleSub = "google_sub"
    }

    var resolvedDisplayName: String {
        let displayName = displayName?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return displayName.isEmpty ? username : displayName
    }

    var resolvedAvatarText: String {
        let text = avatarText?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !text.isEmpty { return String(text.prefix(2)).uppercased() }
        return String(resolvedDisplayName.prefix(2)).uppercased()
    }

    static let preview = UserProfile(
        id: 15,
        username: "ben.wangzj@gmail.com",
        email: "ben.wangzj@gmail.com",
        hasPassword: true,
        role: "user",
        balance: 4_547,
        displayName: "benking",
        avatarType: "text",
        avatarText: "BE",
        avatarColor: "#C9271D",
        avatarURL: nil,
        preferences: UserPreferences(
            theme: "light",
            language: "zh",
            timezone: "Asia/Shanghai",
            agentPersona: nil
        )
    )
}
