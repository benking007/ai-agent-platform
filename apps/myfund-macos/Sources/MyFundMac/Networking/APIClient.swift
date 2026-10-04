import Foundation

enum HTTPMethod: String, Sendable {
    case get = "GET"
    case post = "POST"
    case put = "PUT"
    case patch = "PATCH"
    case delete = "DELETE"
}

enum APIError: Error, LocalizedError, Sendable, Equatable {
    case invalidURL(String)
    case transport(String)
    case timedOut
    case cancelled
    case unauthorized(String)
    case maintenance(String)
    case server(status: Int, message: String)
    case decoding(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL:
            "请求地址无效"
        case let .transport(message):
            "网络请求失败：\(message)"
        case .timedOut:
            "请求超时，请稍后重试"
        case .cancelled:
            "请求已取消"
        case let .unauthorized(message), let .maintenance(message):
            message
        case let .server(_, message):
            message
        case let .decoding(message):
            "服务响应暂时无法解析：\(message)"
        }
    }
}

actor APIClient {
    private let baseURL: URL
    private let session: URLSession
    private let encoder: JSONEncoder
    private let decoder: JSONDecoder
    private var bearerToken: String?
    private var bearerGeneration = 0

    init(baseURL: URL, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.session = session
        self.encoder = JSONEncoder()
        self.decoder = JSONDecoder()
    }

    func setBearerToken(_ token: String?) {
        bearerGeneration += 1
        bearerToken = token?.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func isCurrentBearerGeneration(_ generation: Int) -> Bool { generation == bearerGeneration }

    func request<Response: Decodable & Sendable>(
        _ path: String,
        method: HTTPMethod = .get,
        authenticated: Bool = true,
        timeout: TimeInterval = 30
    ) async throws -> Response {
        try await requestData(
            path,
            method: method,
            body: nil,
            authenticated: authenticated,
            timeout: timeout
        )
    }

    func request<Response: Decodable & Sendable, Body: Encodable & Sendable>(
        _ path: String,
        method: HTTPMethod,
        body: Body,
        authenticated: Bool = true,
        timeout: TimeInterval = 30
    ) async throws -> Response {
        let bodyData: Data
        do {
            bodyData = try encoder.encode(body)
        } catch {
            throw APIError.decoding("请求编码失败")
        }
        return try await requestData(
            path,
            method: method,
            body: bodyData,
            authenticated: authenticated,
            timeout: timeout
        )
    }

    func requestNoContent(
        _ path: String,
        method: HTTPMethod,
        authenticated: Bool = true,
        timeout: TimeInterval = 30
    ) async throws {
        _ = try await performRequest(
            path,
            method: method,
            body: nil,
            authenticated: authenticated,
            timeout: timeout
        )
    }

    func download(
        _ path: String,
        authenticated: Bool = true,
        timeout: TimeInterval = 60
    ) async throws -> Data {
        try await performRequest(
            path,
            method: .get,
            body: nil,
            authenticated: authenticated,
            timeout: timeout
        )
    }

    func uploadChatAttachment(fileURL: URL) async throws -> ChatUploadResponse {
        let resource = try fileURL.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
        guard resource.isRegularFile == true else {
            throw APIError.transport("请选择一个普通文件")
        }
        if let size = resource.fileSize, size > 20 * 1024 * 1024 {
            throw APIError.server(status: 413, message: "文件超过 20MB 上限")
        }

        let data: Data
        do {
            data = try Data(contentsOf: fileURL, options: .mappedIfSafe)
        } catch {
            throw APIError.transport("无法读取所选文件")
        }
        guard !data.isEmpty else {
            throw APIError.server(status: 400, message: "文件为空")
        }
        guard data.count <= 20 * 1024 * 1024 else {
            throw APIError.server(status: 413, message: "文件超过 20MB 上限")
        }

        let boundary = "MyFundBoundary-\(UUID().uuidString)"
        let filename = fileURL.lastPathComponent.replacingOccurrences(of: "\"", with: "_")
        let mimeType = Self.mimeType(for: fileURL.pathExtension)
        var body = Data()
        body.appendUTF8("--\(boundary)\r\n")
        body.appendUTF8("Content-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n")
        body.appendUTF8("Content-Type: \(mimeType)\r\n\r\n")
        body.append(data)
        body.appendUTF8("\r\n--\(boundary)--\r\n")

        let responseData = try await performRequest(
            APIEndpoint.chatUpload,
            method: .post,
            body: body,
            authenticated: true,
            timeout: 90,
            contentType: "multipart/form-data; boundary=\(boundary)"
        )
        do {
            return try decoder.decode(ChatUploadResponse.self, from: responseData)
        } catch {
            throw APIError.decoding(error.localizedDescription)
        }
    }

    func uploadAvatar(fileURL: URL) async throws -> AvatarUploadResponse {
        let resource = try fileURL.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
        guard resource.isRegularFile == true else {
            throw APIError.transport("请选择一个普通图片文件")
        }
        if let size = resource.fileSize, size > 5 * 1024 * 1024 {
            throw APIError.server(status: 413, message: "头像文件超过 5MB 上限")
        }
        let allowedExtensions = ["png", "jpg", "jpeg", "webp"]
        guard allowedExtensions.contains(fileURL.pathExtension.lowercased()) else {
            throw APIError.server(status: 415, message: "头像仅支持 PNG、JPEG 或 WebP")
        }

        let data: Data
        do {
            data = try Data(contentsOf: fileURL, options: .mappedIfSafe)
        } catch {
            throw APIError.transport("无法读取所选头像")
        }
        guard !data.isEmpty else { throw APIError.server(status: 400, message: "头像文件为空") }
        guard data.count <= 5 * 1024 * 1024 else {
            throw APIError.server(status: 413, message: "头像文件超过 5MB 上限")
        }

        let boundary = "MyFundAvatarBoundary-\(UUID().uuidString)"
        let filename = fileURL.lastPathComponent.replacingOccurrences(of: "\"", with: "_")
        var body = Data()
        body.appendUTF8("--\(boundary)\r\n")
        body.appendUTF8("Content-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n")
        body.appendUTF8("Content-Type: \(Self.mimeType(for: fileURL.pathExtension))\r\n\r\n")
        body.append(data)
        body.appendUTF8("\r\n--\(boundary)--\r\n")

        let responseData = try await performRequest(
            APIEndpoint.userAvatar,
            method: .post,
            body: body,
            authenticated: true,
            timeout: 60,
            contentType: "multipart/form-data; boundary=\(boundary)"
        )
        do {
            return try decoder.decode(AvatarUploadResponse.self, from: responseData)
        } catch {
            throw APIError.decoding(error.localizedDescription)
        }
    }

    func recognizeHoldingsImage(fileURL: URL) async throws -> HoldingOCRResponse {
        let resource = try fileURL.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
        guard resource.isRegularFile == true else {
            throw APIError.transport("请选择一个普通图片文件")
        }
        if let size = resource.fileSize, size > 20 * 1024 * 1024 {
            throw APIError.server(status: 413, message: "截图超过 20MB 上限")
        }
        let allowedExtensions = ["png", "jpg", "jpeg", "webp", "gif", "heic"]
        guard allowedExtensions.contains(fileURL.pathExtension.lowercased()) else {
            throw APIError.server(status: 415, message: "仅支持常见图片格式")
        }
        let data: Data
        do {
            data = try Data(contentsOf: fileURL, options: .mappedIfSafe)
        } catch {
            throw APIError.transport("无法读取所选截图")
        }
        guard !data.isEmpty else { throw APIError.server(status: 400, message: "截图文件为空") }
        guard data.count <= 20 * 1024 * 1024 else {
            throw APIError.server(status: 413, message: "截图超过 20MB 上限")
        }

        let boundary = "MyFundHoldingsOCRBoundary-\(UUID().uuidString)"
        let filename = fileURL.lastPathComponent.replacingOccurrences(of: "\"", with: "_")
        var body = Data()
        body.appendUTF8("--\(boundary)\r\n")
        body.appendUTF8("Content-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\n")
        body.appendUTF8("Content-Type: \(Self.mimeType(for: fileURL.pathExtension))\r\n\r\n")
        body.append(data)
        body.appendUTF8("\r\n--\(boundary)--\r\n")

        let responseData = try await performRequest(
            APIEndpoint.holdingOCR,
            method: .post,
            body: body,
            authenticated: true,
            timeout: 120,
            contentType: "multipart/form-data; boundary=\(boundary)"
        )
        do {
            return try decoder.decode(HoldingOCRResponse.self, from: responseData)
        } catch {
            throw APIError.decoding(error.localizedDescription)
        }
    }

    private func requestData<Response: Decodable & Sendable>(
        _ path: String,
        method: HTTPMethod,
        body: Data?,
        authenticated: Bool,
        timeout: TimeInterval
    ) async throws -> Response {
        let data = try await performRequest(
            path,
            method: method,
            body: body,
            authenticated: authenticated,
            timeout: timeout
        )

        do {
            return try decoder.decode(Response.self, from: data)
        } catch {
            throw APIError.decoding(error.localizedDescription)
        }
    }

    private func performRequest(
        _ path: String,
        method: HTTPMethod,
        body: Data?,
        authenticated: Bool,
        timeout: TimeInterval,
        contentType: String? = nil
    ) async throws -> Data {
        guard let url = URL(string: path, relativeTo: baseURL)?.absoluteURL else {
            throw APIError.invalidURL(path)
        }

        var request = URLRequest(url: url, timeoutInterval: timeout)
        let requestBearerGeneration = bearerGeneration
        request.httpMethod = method.rawValue
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue(contentType ?? "application/json", forHTTPHeaderField: "Content-Type")
        }
        if authenticated, let bearerToken, !bearerToken.isEmpty {
            request.setValue("Bearer \(bearerToken)", forHTTPHeaderField: "Authorization")
        }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError {
            switch error.code {
            case .timedOut:
                throw APIError.timedOut
            case .cancelled:
                throw APIError.cancelled
            default:
                throw APIError.transport(error.localizedDescription)
            }
        } catch is CancellationError {
            throw APIError.cancelled
        } catch {
            throw APIError.transport(error.localizedDescription)
        }

        guard let http = response as? HTTPURLResponse else {
            throw APIError.transport("未收到有效的 HTTP 响应")
        }
        guard (200 ... 299).contains(http.statusCode) else {
            let message = Self.errorMessage(from: data, status: http.statusCode)
            if http.statusCode == 401 {
                if authenticated, requestBearerGeneration == bearerGeneration {
                    await MainActor.run {
                        NotificationCenter.default.post(
                            name: .myFundSessionExpired,
                            object: message,
                            userInfo: ["bearerGeneration": requestBearerGeneration]
                        )
                    }
                }
                throw APIError.unauthorized(message)
            }
            if http.statusCode == 503, message.contains("维护") {
                throw APIError.maintenance(message)
            }
            throw APIError.server(status: http.statusCode, message: message)
        }
        return data
    }

    private nonisolated static func mimeType(for pathExtension: String) -> String {
        switch pathExtension.lowercased() {
        case "png": "image/png"
        case "jpg", "jpeg": "image/jpeg"
        case "gif": "image/gif"
        case "webp": "image/webp"
        case "pdf": "application/pdf"
        case "md": "text/markdown"
        case "txt": "text/plain"
        case "csv": "text/csv"
        case "tsv": "text/tab-separated-values"
        case "json": "application/json"
        case "doc": "application/msword"
        case "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        case "xls": "application/vnd.ms-excel"
        case "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        default: "application/octet-stream"
        }
    }

    nonisolated static func errorMessage(from data: Data, status: Int) -> String {
        guard
            let object = try? JSONSerialization.jsonObject(with: data),
            let dictionary = object as? [String: Any]
        else {
            return "请求失败（HTTP \(status)）"
        }

        for key in ["message", "error", "detail"] {
            if let value = dictionary[key] as? String, !value.isEmpty { return value }
            if let value = dictionary[key] as? [String: Any] {
                for nestedKey in ["message", "error", "detail"] {
                    if let nested = value[nestedKey] as? String, !nested.isEmpty { return nested }
                }
            }
            if let values = dictionary[key] as? [[String: Any]],
               let first = values.first,
               let value = (first["msg"] ?? first["message"]) as? String,
               !value.isEmpty {
                return value
            }
        }
        return "请求失败（HTTP \(status)）"
    }
}

private extension Data {
    mutating func appendUTF8(_ value: String) {
        append(contentsOf: value.utf8)
    }
}
