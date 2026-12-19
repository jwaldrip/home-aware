import Foundation

/// Keeps the request, and its token, on the address the user chose.
public final class NoRedirects: NSObject, URLSessionTaskDelegate {
    public func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest
    ) async -> URLRequest? {
        nil
    }
}

/// The single Home Assistant call the scan app makes: ask Home Aware to pulse
/// one light that is currently off. The token stays in memory, is never
/// logged and never appears in errors or exports.
public struct HomeAssistantClient: Sendable {
    public enum Failure: Error, Equatable, Sendable {
        case badURL
        case missingToken
        case badEntity
        case refused(status: Int, message: String)
        case unexpectedResponse(Int)
        case network(String)

        public var message: String {
            switch self {
            case .badURL:
                return
                    "Enter the HTTPS address of your Home Assistant, for example https://homeassistant.example:8123."
            case .missingToken:
                return
                    "Paste a long-lived access token from an administrator's Home Assistant profile."
            case .badEntity: return "Enter one light entity ID, such as light.kitchen_ceiling."
            case .refused(let status, let message):
                let hint =
                    status == 401 || status == 403
                    ? " Check that the token belongs to an administrator." : ""
                return "Home Assistant declined (\(status)): \(message)\(hint)"
            case .unexpectedResponse(let status):
                return "Home Assistant answered with an unexpected response (\(status))."
            case .network(let m): return "Could not reach Home Assistant: \(m)"
            }
        }
    }

    public let base: URL
    let token: String
    public let timeout: TimeInterval

    /// Validates the address: HTTPS, a host, no credentials, query or fragment.
    public static func make(url: String, token: String, timeout: TimeInterval = 20) -> Result<
        HomeAssistantClient, Failure
    > {
        let trimmed = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let components = URLComponents(string: trimmed),
            components.scheme?.lowercased() == "https",
            let host = components.host, !host.isEmpty, components.user == nil,
            components.password == nil,
            components.query == nil, components.fragment == nil, let base = components.url
        else { return .failure(.badURL) }
        let t = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, !t.contains(where: { $0.isWhitespace || $0.isNewline }) else {
            return .failure(.missingToken)
        }
        return .success(HomeAssistantClient(base: base, token: t, timeout: timeout))
    }

    public func identifyRequest(entityID: String) throws -> URLRequest {
        guard LightEntity.isValid(entityID) else { throw Failure.badEntity }
        var url = base
        url.append(path: "api/home_aware/atlas/identify")
        var request = URLRequest(
            url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: timeout)
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["entity_id": entityID])
        return request
    }

    /// Returns once Home Aware reports the pulse finished (`202 {started:true}`).
    /// `configuration` exists for tests; the app uses an ephemeral session.
    public func identify(entityID: String, configuration: URLSessionConfiguration = .ephemeral)
        async throws
    {
        let request = try identifyRequest(entityID: entityID)
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.timeoutIntervalForRequest = timeout
        configuration.timeoutIntervalForResource = timeout
        let session = URLSession(configuration: configuration)
        defer { session.finishTasksAndInvalidate() }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request, delegate: NoRedirects())
        } catch let error as URLError {
            throw Failure.network(
                error.code == .timedOut ? "the request timed out" : error.localizedDescription)
        }
        try Self.interpret(data: data, response: response)
    }

    public static func interpret(data: Data, response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse else { throw Failure.unexpectedResponse(0) }
        if (300..<400).contains(http.statusCode) {
            throw Failure.refused(
                status: http.statusCode,
                message: "the address redirects elsewhere; enter the final Home Assistant address")
        }
        let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        if (200..<300).contains(http.statusCode) {
            guard object?["started"] as? Bool == true else {
                throw Failure.unexpectedResponse(http.statusCode)
            }
            return
        }
        let raw =
            object?["error"] as? String
            ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
        throw Failure.refused(
            status: http.statusCode, message: PlainText.clean(raw, fallback: "no reason given"))
    }
}
