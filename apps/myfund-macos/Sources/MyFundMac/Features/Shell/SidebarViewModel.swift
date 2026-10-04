import Foundation

@MainActor
final class SidebarViewModel: ObservableObject {
    @Published private(set) var sessions: [ChatSessionSummary] = []
    @Published private(set) var isLoading = false
    @Published private(set) var mutatingSessionIDs: Set<String> = []
    @Published var errorMessage: String?

    func load(apiClient: APIClient, preview: Bool) async {
        if preview {
            sessions = Self.previewSessions
            return
        }
        isLoading = true
        defer { isLoading = false }
        do {
            let response: [ChatSessionSummary] = try await apiClient.request(APIEndpoint.chatSessions)
            sessions = Array(response.prefix(12))
        } catch {
            // 会话侧栏是辅助导航；主页面会独立呈现网络错误。
        }
    }

    func matchingSessions(query: String) -> [ChatSessionSummary] {
        let normalized = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { return sessions }
        return sessions.filter { session in
            [session.name, session.title, session.lastMessagePreview]
                .compactMap { $0 }
                .contains { $0.localizedCaseInsensitiveContains(normalized) }
        }
    }

    func rename(_ session: ChatSessionSummary, name: String, apiClient: APIClient, preview: Bool) async -> Bool {
        let normalized = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty, normalized.count <= 128 else {
            errorMessage = normalized.isEmpty ? "会话名称不能为空" : "会话名称最多 128 个字符"
            return false
        }
        return await patch(
            session,
            request: ChatSessionPatchRequest(name: normalized, isPinned: nil, isArchived: nil),
            previewName: normalized,
            previewPinned: session.isPinned,
            previewArchived: session.isArchived,
            apiClient: apiClient,
            preview: preview
        )
    }

    func togglePin(_ session: ChatSessionSummary, apiClient: APIClient, preview: Bool) async {
        _ = await patch(
            session,
            request: ChatSessionPatchRequest(name: nil, isPinned: !session.isPinned, isArchived: nil),
            previewName: session.name,
            previewPinned: !session.isPinned,
            previewArchived: session.isArchived,
            apiClient: apiClient,
            preview: preview
        )
    }

    func archive(_ session: ChatSessionSummary, apiClient: APIClient, preview: Bool) async {
        _ = await patch(
            session,
            request: ChatSessionPatchRequest(name: nil, isPinned: nil, isArchived: true),
            previewName: session.name,
            previewPinned: session.isPinned,
            previewArchived: true,
            apiClient: apiClient,
            preview: preview
        )
    }

    @discardableResult
    func delete(_ session: ChatSessionSummary, apiClient: APIClient, preview: Bool) async -> Bool {
        guard !mutatingSessionIDs.contains(session.id) else { return false }
        mutatingSessionIDs.insert(session.id)
        errorMessage = nil
        defer { mutatingSessionIDs.remove(session.id) }
        do {
            if !preview {
                try await apiClient.requestNoContent(APIEndpoint.chatSession(session.id), method: .delete)
            }
            sessions.removeAll { $0.id == session.id }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    private func patch(
        _ session: ChatSessionSummary,
        request: ChatSessionPatchRequest,
        previewName: String?,
        previewPinned: Bool,
        previewArchived: Bool,
        apiClient: APIClient,
        preview: Bool
    ) async -> Bool {
        guard !mutatingSessionIDs.contains(session.id) else { return false }
        mutatingSessionIDs.insert(session.id)
        errorMessage = nil
        defer { mutatingSessionIDs.remove(session.id) }
        do {
            let updated: ChatSessionSummary
            if preview {
                updated = ChatSessionSummary(
                    id: session.id,
                    name: previewName,
                    title: previewName?.isEmpty == false ? previewName! : session.title,
                    updatedAt: session.updatedAt,
                    isPinned: previewPinned,
                    isArchived: previewArchived,
                    lastMessagePreview: session.lastMessagePreview,
                    isAutomation: session.isAutomation,
                    status: session.status
                )
            } else {
                updated = try await apiClient.request(
                    APIEndpoint.chatSession(session.id),
                    method: .patch,
                    body: request
                )
            }
            if updated.isArchived {
                sessions.removeAll { $0.id == updated.id }
            } else if let index = sessions.firstIndex(where: { $0.id == updated.id }) {
                sessions[index] = updated
                sessions.sort {
                    if $0.isPinned != $1.isPinned { return $0.isPinned && !$1.isPinned }
                    return ($0.updatedAt ?? "") > ($1.updatedAt ?? "")
                }
            }
            return true
        } catch {
            errorMessage = error.localizedDescription
            return false
        }
    }

    private static let previewSessions = [
        ChatSessionSummary(id: "preview-holiday", name: nil, title: "十年国庆节外盘表现", updatedAt: "2026-10-01 15:30:00", isPinned: false, isArchived: false, lastMessagePreview: "港股、美股国庆期间表现", isAutomation: false, status: "done"),
        ChatSessionSummary(id: "preview-gold", name: nil, title: "黄金与美债相关性", updatedAt: "2026-10-01 14:10:00", isPinned: false, isArchived: false, lastMessagePreview: "分析黄金与美债收益率", isAutomation: false, status: "done"),
        ChatSessionSummary(id: "preview-watchlist", name: nil, title: "分析我的自选股", updatedAt: "2026-10-01 12:00:00", isPinned: false, isArchived: false, lastMessagePreview: "自选股综合分析", isAutomation: false, status: "done"),
        ChatSessionSummary(id: "preview-hk", name: nil, title: "港股科技估值扫描", updatedAt: "2026-10-01 10:35:00", isPinned: false, isArchived: false, lastMessagePreview: "正在扫描港股科技板块", isAutomation: false, status: "running"),
    ]
}
