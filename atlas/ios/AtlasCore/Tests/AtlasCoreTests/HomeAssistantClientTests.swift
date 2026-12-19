import XCTest

@testable import AtlasCore

/// Answers requests locally; no network is used.
final class StubProtocol: URLProtocol {
    nonisolated(unsafe) static var requests: [URLRequest] = []
    nonisolated(unsafe) static var bodies: [Data] = []

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.requests.append(request)
        if let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            Self.bodies.append(data)
        } else {
            Self.bodies.append(request.httpBody ?? Data())
        }
        let url = request.url!
        func respond(_ status: Int, _ json: String, headers: [String: String] = [:]) {
            let response = HTTPURLResponse(
                url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(json.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
        switch url.host {
        case "ok.example": respond(202, #"{"started": true}"#)
        case "held.example":
            respond(409, #"{"error": "Room is on a manual hold. Resume automation first."}"#)
        case "redirect.example":
            let target = URLRequest(
                url: URL(string: "https://elsewhere.example/api/home_aware/atlas/identify")!)
            let response = HTTPURLResponse(
                url: url, statusCode: 302, httpVersion: "HTTP/1.1",
                headerFields: ["Location": target.url!.absoluteString])!
            client?.urlProtocol(self, wasRedirectedTo: target, redirectResponse: response)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocolDidFinishLoading(self)
        default: respond(500, "not json")
        }
    }

    override func stopLoading() {}
}

final class HomeAssistantClientTests: XCTestCase {
    override func setUp() {
        StubProtocol.requests = []
        StubProtocol.bodies = []
    }

    func config() -> URLSessionConfiguration {
        let c = URLSessionConfiguration.ephemeral
        c.protocolClasses = [StubProtocol.self]
        return c
    }

    func client(_ host: String) throws -> HomeAssistantClient {
        try HomeAssistantClient.make(url: "https://\(host):8123", token: "test-token").get()
    }

    func testAddressAndTokenValidation() {
        XCTAssertEqual(
            failure(HomeAssistantClient.make(url: "http://ha.example", token: "t")), .badURL)
        XCTAssertEqual(
            failure(HomeAssistantClient.make(url: "https://user:pw@ha.example", token: "t")),
            .badURL)
        XCTAssertEqual(
            failure(HomeAssistantClient.make(url: "https://ha.example/?x=1", token: "t")), .badURL)
        XCTAssertEqual(
            failure(HomeAssistantClient.make(url: "https://ha.example", token: "  ")), .missingToken
        )
        XCTAssertEqual(
            failure(HomeAssistantClient.make(url: "https://ha.example", token: "a b")),
            .missingToken)
        XCTAssertNil(
            failure(HomeAssistantClient.make(url: " https://ha.example:8123 ", token: "t")))
    }

    func testRequestShape() throws {
        let request = try client("ha.example").identifyRequest(entityID: "light.kitchen")
        XCTAssertEqual(
            request.url?.absoluteString, "https://ha.example:8123/api/home_aware/atlas/identify")
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer test-token")
        XCTAssertEqual(
            try JSONSerialization.jsonObject(with: request.httpBody!) as? [String: String],
            ["entity_id": "light.kitchen"])
        XCTAssertThrowsError(try client("ha.example").identifyRequest(entityID: "switch.kitchen")) {
            XCTAssertEqual($0 as? HomeAssistantClient.Failure, .badEntity)
        }
    }

    func testAcceptedPulse() async throws {
        try await client("ok.example").identify(entityID: "light.kitchen", configuration: config())
        XCTAssertEqual(StubProtocol.requests.count, 1)
    }

    func testRefusalCarriesTheServerReasonWithoutTheToken() async throws {
        do {
            try await client("held.example").identify(
                entityID: "light.kitchen", configuration: config())
            XCTFail("expected refusal")
        } catch let f as HomeAssistantClient.Failure {
            XCTAssertEqual(
                f,
                .refused(status: 409, message: "Room is on a manual hold. Resume automation first.")
            )
            XCTAssertFalse(f.message.contains("test-token"))
        }
    }

    func testRedirectsAreNotFollowed() async throws {
        do {
            try await client("redirect.example").identify(
                entityID: "light.kitchen", configuration: config())
            XCTFail("expected refusal")
        } catch let f as HomeAssistantClient.Failure {
            guard case .refused(302, _) = f else { return XCTFail("got \(f)") }
        }
        XCTAssertFalse(
            StubProtocol.requests.contains { $0.url?.host == "elsewhere.example" },
            "the token must not follow a redirect")
    }

    func testUnexpectedSuccessBodyAndServerError() async throws {
        let ok = HTTPURLResponse(
            url: URL(string: "https://x.example")!, statusCode: 202, httpVersion: nil,
            headerFields: nil)!
        XCTAssertThrowsError(try HomeAssistantClient.interpret(data: Data("{}".utf8), response: ok))
        {
            XCTAssertEqual($0 as? HomeAssistantClient.Failure, .unexpectedResponse(202))
        }
        do {
            try await client("broken.example").identify(
                entityID: "light.kitchen", configuration: config())
            XCTFail("expected refusal")
        } catch let f as HomeAssistantClient.Failure {
            guard case .refused(500, _) = f else { return XCTFail("got \(f)") }
        }
    }

    func failure(_ r: Result<HomeAssistantClient, HomeAssistantClient.Failure>)
        -> HomeAssistantClient.Failure?
    {
        if case .failure(let f) = r { return f }
        return nil
    }
}
