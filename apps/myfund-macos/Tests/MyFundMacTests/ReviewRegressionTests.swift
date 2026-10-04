import Foundation
import XCTest
@testable import MyFundMac

// Deterministic local network-race regressions; no live services or credentials.
private final class ReviewURLProtocol: URLProtocol, @unchecked Sendable {
    struct Reply: Sendable {
        var status = 200
        var json: String
        var delay: Double = 0
    }
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) -> Reply)?
    private let lock = NSLock()
    private var cancelled = false

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let reply = Self.handler!(request)
        DispatchQueue.global().asyncAfter(deadline: .now() + reply.delay) { [self] in
            lock.lock()
            defer { lock.unlock() }
            guard !cancelled else { return }
            let response = HTTPURLResponse(url: request.url!, statusCode: reply.status,
                httpVersion: "HTTP/1.1", headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(reply.json.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
    }
    override func stopLoading() {
        lock.lock()
        cancelled = true
        lock.unlock()
    }
}

private final class ReviewTokenStore: TokenStore, @unchecked Sendable {
    private let lock = NSLock()
    private var token: String? = "synthetic-review-token"
    func readToken() throws -> String? {
        XCTAssertFalse(Thread.isMainThread, "Keychain read must not block the UI thread")
        return lock.withLock { token }
    }
    func writeToken(_ value: String) throws {
        XCTAssertFalse(Thread.isMainThread, "Keychain write must not block the UI thread")
        lock.withLock { token = value }
    }
    func deleteToken() throws {
        XCTAssertFalse(Thread.isMainThread, "Keychain delete must not block the UI thread")
        lock.withLock { token = nil }
    }
}

final class ReviewRegressionTests: XCTestCase {
    private func client() -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ReviewURLProtocol.self]
        return APIClient(baseURL: URL(string: "https://review.invalid/api/")!,
            session: URLSession(configuration: config))
    }

    @MainActor
    func testFailedSecondSubmitMustNotRetryPreviousJob() async {
        ReviewURLProtocol.handler = { request in
            switch request.url!.path {
            case "/api/chat/sessions/session-1":
                return .init(json: #"{"session_id":"session-1","status":"done","job_id":"job-old","messages":[{"role":"user","content":"first"},{"role":"assistant","content":"first answer"}]}"#)
            case "/api/chat":
                return .init(status: 422, json: #"{"detail":"new request rejected"}"#)
            case "/api/chat/jobs/job-old":
                return .init(json: #"{"job_id":"job-old","session_id":"session-1","status":"done","answer":"first answer","events":[]}"#)
            default: return .init(status: 404, json: "{}")
            }
        }
        let api = client()
        let model = ChatViewModel()
        await model.loadSession("session-1", apiClient: api, preview: false)
        await model.send("second", model: "auto", apiClient: api, preview: false)
        await model.retryCurrentOperation(apiClient: api, preview: false)
        XCTAssertEqual(model.messages.map(\.content), ["first", "first answer", "second"],
            "Retrying a failed second submit must not append the old first answer")
    }

    @MainActor
    func testLatestArtifactSelectionMustWin() async {
        ReviewURLProtocol.handler = { request in
            let first = request.url!.absoluteString.contains("first.md")
            return .init(json: first
                ? #"{"name":"first.md","ext":"md","size":1,"content":"FIRST","is_binary":false}"#
                : #"{"name":"second.md","ext":"md","size":1,"content":"SECOND","is_binary":false}"#,
                delay: first ? 0.25 : 0)
        }
        let api = client()
        let model = ArtifactsViewModel()
        let first = ArtifactNode(name: "first.md", path: "analysis/first.md", type: "file", ext: "md", kind: "analysis", size: 1, mtime: 0, children: nil)
        let second = ArtifactNode(name: "second.md", path: "analysis/second.md", type: "file", ext: "md", kind: "analysis", size: 1, mtime: 0, children: nil)
        let old = Task { await model.select(first, apiClient: api, preview: false) }
        while model.selection == nil { await Task.yield() }
        await model.select(second, apiClient: api, preview: false)
        await old.value
        XCTAssertEqual(model.selection?.path, second.path)
        XCTAssertEqual(model.document?.name, second.name, "Visible content must match highlighted file")
    }

    @MainActor
    func testLatestWatchlistGroupMustWin() async {
        ReviewURLProtocol.handler = { request in
            let url = request.url!
            if url.path.contains("fund") {
                return .init(json: #"{"items":[],"stale":false}"#)
            }
            let first = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?
                .first(where: { $0.name == "group_id" })?.value == "1"
            return .init(json: first
                ? #"{"items":[{"id":1,"symbol":"FIRST","name":"first"}],"stale":false}"#
                : #"{"items":[{"id":2,"symbol":"SECOND","name":"second"}],"stale":false}"#,
                delay: first ? 0.25 : 0)
        }
        let api = client()
        let model = WatchlistViewModel()
        let old = Task { await model.switchGroup(1, apiClient: api, preview: false) }
        while model.selectedGroupID != 1 { await Task.yield() }
        await model.switchGroup(2, apiClient: api, preview: false)
        await old.value
        XCTAssertEqual(model.selectedGroupID, 2)
        XCTAssertEqual(model.quotes.first?.symbol, "SECOND", "Group label and rows must agree")
    }

    @MainActor
    func testSignOutMustInvalidateInFlightRestore() async throws {
        ReviewURLProtocol.handler = { _ in
            .init(json: #"{"id":1,"username":"review","email":"review@example.invalid"}"#, delay: 0.25)
        }
        let model = AuthSession(apiClient: client(), tokenStore: ReviewTokenStore())
        let restore = Task { await model.restoreIfNeeded() }
        try await Task.sleep(for: .milliseconds(30))
        model.signOut()
        await restore.value
        XCTAssertEqual(model.phase, .signedOut, "Old restore response must not authenticate after explicit sign-out")
        XCTAssertNil(model.user)
    }

    @MainActor
    func testOldUnauthorizedResponseMustNotExpireNewSession() async throws {
        ReviewURLProtocol.handler = { request in
            if request.url!.path == "/api/slow-old-session" {
                return .init(status: 401, json: #"{"detail":"old token expired"}"#, delay: 0.25)
            }
            if request.url!.path == "/api/auth/login" {
                return .init(json: #"{"id":2,"username":"new-user","token":"new-synthetic-token"}"#)
            }
            return .init(json: #"{"id":2,"username":"new-user"}"#)
        }
        let api = client()
        let model = AuthSession(apiClient: api, tokenStore: ReviewTokenStore(), previewUser: .preview)
        let observer = NotificationCenter.default.addObserver(forName: .myFundSessionExpired, object: nil, queue: .main) { notification in
            let reason = notification.object as? String
            Task { @MainActor in await model.expireSession(reason: reason) }
        }
        defer { NotificationCenter.default.removeObserver(observer) }
        await api.setBearerToken("old-synthetic-token")
        let old = Task {
            let _: OperationOKResponse? = try? await api.request("slow-old-session")
        }
        try await Task.sleep(for: .milliseconds(30))
        let signedIn = await model.signIn(email: "new@example.invalid", password: "synthetic", captchaID: "synthetic", captchaText: "test")
        XCTAssertTrue(signedIn)
        await old.value
        try await Task.sleep(for: .milliseconds(30))
        XCTAssertEqual(model.phase, .authenticated, "Late 401 for old token must not invalidate newly authenticated session")
        XCTAssertEqual(model.user?.username, "new-user")
    }

    @MainActor
    func testStopBeforeSubmitResponseMustCancelServerJob() async throws {
        nonisolated(unsafe) var stopped = false
        ReviewURLProtocol.handler = { request in
            if request.url!.path == "/api/chat" {
                return .init(json: #"{"job_id":"late-job","session_id":"late-session","model":"auto"}"#, delay: 0.25)
            }
            stopped = true
            return .init(json: #"{"ok":true,"session_id":"late-session","status":"stopped"}"#)
        }
        let api = client()
        let model = ChatViewModel()
        let send = Task { await model.send("review", model: "auto", apiClient: api, preview: false) }
        while !model.isRunning { await Task.yield() }
        await model.stop(apiClient: api, preview: false)
        await send.value
        XCTAssertFalse(model.isRunning)
        XCTAssertTrue(stopped, "The late-created server job must receive a stop request")
        XCTAssertFalse(model.isStopping)
        XCTAssertNil(model.errorMessage)
        XCTAssertTrue(model.messages.last?.content.contains("服务端已确认") == true)
    }

    @MainActor
    func testFailedRemoteStopMustRemainVisible() async throws {
        ReviewURLProtocol.handler = { request in
            if request.url!.path == "/api/chat" {
                return .init(json: #"{"job_id":"job-1","session_id":"session-1","model":"auto"}"#)
            }
            if request.url!.path.contains("/jobs/") {
                return .init(json: #"{"job_id":"job-1","session_id":"session-1","status":"running","events":[]}"#)
            }
            return .init(status: 503, json: #"{"detail":"stop failed"}"#)
        }
        let api = client()
        let model = ChatViewModel()
        let send = Task { await model.send("review", model: "auto", apiClient: api, preview: false) }
        while model.sessionID == nil { await Task.yield() }
        await model.stop(apiClient: api, preview: false)
        await send.value
        XCTAssertNotNil(model.errorMessage, "UI must not report stopped with no warning when server stop fails")
        XCTAssertTrue(model.canRetryCurrentOperation)
        XCTAssertFalse(model.isStopping)
        ReviewURLProtocol.handler = { request in
            if request.url!.path.hasSuffix("/stop") {
                return .init(json: #"{"ok":true,"session_id":"session-1","status":"stopped"}"#)
            }
            return .init(status: 404, json: "{}")
        }
        await model.retryCurrentOperation(apiClient: api, preview: false)
        XCTAssertNil(model.errorMessage)
        XCTAssertFalse(model.canRetryCurrentOperation)
        XCTAssertTrue(model.messages.last?.content.contains("服务端已确认") == true)
    }

    @MainActor
    func testSwitchingInlineArtifactDuringLoadMustLoadNewPath() async {
        ReviewURLProtocol.handler = { request in
            let first = request.url!.absoluteString.contains("first.md")
            return .init(json: first
                ? #"{"name":"first.md","ext":"md","size":1,"content":"FIRST","is_binary":false}"#
                : #"{"name":"second.html","ext":"html","size":1,"content":"SECOND","is_binary":false}"#,
                delay: first ? 0.25 : 0)
        }
        let api = client()
        let model = ChatArtifactPreviewViewModel()
        let old = Task { await model.load(path: "analysis/first.md", apiClient: api, preview: false) }
        while !model.isLoading { await Task.yield() }
        await model.load(path: "analysis/second.html", apiClient: api, preview: false)
        await old.value
        XCTAssertEqual(model.document?.name, "second.html", "Switching tabs while loading must not silently skip the new tab")
    }

    @MainActor
    func testRunMustNotSilentlyExecuteSavedPromptAfterDraftChanges() async throws {
        let taskJSON = #"{"id":42,"name":"review-task","task_type":"CUSTOM","schedule_type":"none","schedule_value":"","enabled":false,"status":"paused","prompt":"OLD"}"#
        ReviewURLProtocol.handler = { request in
            if request.url!.path == "/api/automations/42" { return .init(json: taskJSON) }
            if request.url!.path.hasSuffix("/run") { return .init(json: #"{"ok":true,"message":"started saved OLD version"}"#) }
            return .init(status: 404, json: "{}")
        }
        let task = try JSONDecoder().decode(AutomationTask.self, from: Data(taskJSON.utf8))
        let model = WorkflowEditorViewModel(task: task)
        let api = client()
        await model.load(apiClient: api, preview: false)
        model.promptText = "NEW"
        // A dirty editor must either require Save before Run or explicitly offer
        // running the saved version. Current canRun has no dirty-state check.
        XCTAssertFalse(model.canRun, "Running without saving must not silently ignore the visible draft")
    }
}
