import XCTest

@testable import ModelCore

/// A stand-in model: what it answers, how long it takes, what it was asked.
private final class Stub: LanguageModel, @unchecked Sendable {
    var isAvailable = true
    var reply: Result<String, Error> = .success("Tamam.")
    var outputTokens = 3
    var seconds = 0.0
    private let lock = NSLock()
    private var seen: [ChatRequest] = []
    private var cancelled = 0
    var asked: [ChatRequest] { lock.withLock { seen } }
    var cancellations: Int { lock.withLock { cancelled } }

    func answer(_ request: ChatRequest) async throws -> Answer {
        lock.withLock { seen.append(request) }
        if seconds > 0 {
            do { try await Task.sleep(for: .seconds(seconds)) } catch {
                lock.withLock { cancelled += 1 }
                throw error
            }
        }
        return Answer(text: try reply.get(), inputTokens: 11, outputTokens: outputTokens)
    }
}

private final class Lines: @unchecked Sendable {
    private let lock = NSLock()
    private var lines: [String] = []
    func add(_ line: String) { lock.withLock { lines.append(line) } }
    var all: String { lock.withLock { lines.joined(separator: "\n") } }
}

final class ServerTests: XCTestCase {
    private let token = String(repeating: "t0ken-", count: 8)
    private var stub: Stub!
    private var log: Lines!
    private var server: Server!

    override func setUp() {
        stub = Stub()
        log = Lines()
    }

    override func tearDown() { server?.stop() }

    private func start(_ change: (inout Limits) -> Void = { _ in }) throws {
        var limits = Limits()
        change(&limits)
        let log = log!
        server = try Server(port: 0, token: token, model: stub, limits: limits) { log.add($0) }
        let server = server!
        Thread.detachNewThread { server.run() }
    }

    private func open() -> Int32 {
        let client = socket(AF_INET, SOCK_STREAM, 0)
        var on: Int32 = 1
        setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &on, 4)
        var wait = timeval(tv_sec: 10, tv_usec: 0)
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        var address = sockaddr_in()
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = server.port.bigEndian
        address.sin_addr.s_addr = INADDR_LOOPBACK.bigEndian
        withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                XCTAssertEqual(connect(client, $0, 16), 0)
            }
        }
        return client
    }

    private func write(_ client: Int32, _ text: String) {
        let bytes = Array(text.utf8)
        _ = send(client, bytes, bytes.count, 0)
    }

    private func readAll(_ client: Int32) -> String {
        var all = Data()
        var buffer = [UInt8](repeating: 0, count: 65536)
        while true {
            let count = recv(client, &buffer, buffer.count, 0)
            if count <= 0 { break }
            all.append(contentsOf: buffer[0..<count])
        }
        close(client)
        return String(decoding: all, as: UTF8.self)
    }

    private func exchange(_ text: String) -> String {
        let client = open()
        write(client, text)
        return readAll(client)
    }

    private func request(
        _ line: String = "POST /v1/chat/completions", body: String = "", host: String? = nil,
        authorization: String? = nil, extra: [String] = [], type: String? = "application/json",
        length: String? = nil
    ) -> String {
        var lines = ["\(line) HTTP/1.1"]
        lines.append("Host: \(host ?? "host.docker.internal:\(server.port)")")
        lines.append("Authorization: \(authorization ?? "Bearer \(token)")")
        if let type { lines.append("Content-Type: \(type)") }
        lines.append("Content-Length: \(length ?? String(body.utf8.count))")
        return (lines + extra).joined(separator: "\r\n") + "\r\n\r\n" + body
    }

    private func chat(_ extra: String = "", content: String = "Merhaba") -> String {
        "{\"model\":\"apple-on-device\",\"messages\":[{\"role\":\"user\",\"content\":\"\(content)\"}]\(extra)}"
    }

    private func status(_ response: String) -> Int {
        Int(response.split(separator: " ").dropFirst().first ?? "") ?? 0
    }

    private func json(_ response: String) throws -> [String: Any] {
        let body = try XCTUnwrap(response.range(of: "\r\n\r\n")).upperBound
        let object = try JSONSerialization.jsonObject(with: Data(response[body...].utf8))
        return try XCTUnwrap(object as? [String: Any])
    }

    private func code(_ response: String) -> String {
        ((try? json(response))?["error"] as? [String: Any])?["code"] as? String ?? ""
    }

    // MARK: - an answer

    func testAnAnswerHasTheOpenAIShape() throws {
        try start()
        let response = exchange(request(body: chat()))
        XCTAssertEqual(status(response), 200)
        let body = try json(response)
        let choice = try XCTUnwrap((body["choices"] as? [[String: Any]])?.first)
        XCTAssertEqual((choice["message"] as? [String: Any])?["content"] as? String, "Tamam.")
        XCTAssertEqual(choice["finish_reason"] as? String, "stop")
        let usage = try XCTUnwrap(body["usage"] as? [String: Int])
        XCTAssertEqual(usage["prompt_tokens"], 11)
        XCTAssertEqual(usage["completion_tokens"], 3)
    }

    func testAnAnswerCutAtTheLimitSaysSo() throws {
        stub.outputTokens = 5
        try start()
        let response = exchange(request(body: chat(",\"max_tokens\":5")))
        XCTAssertTrue(response.contains("\"finish_reason\":\"length\""))
    }

    func testTheModelListNeedsAnAvailableModel() throws {
        try start()
        XCTAssertTrue(exchange(request("GET /v1/models")).contains("\"id\":\"apple-on-device\""))
        stub.isAvailable = false
        XCTAssertTrue(exchange(request("GET /v1/models")).contains("\"data\":[]"))
    }

    func testABodyInPiecesIsReadWhole() throws {
        try start()
        let whole = request(body: chat())
        let client = open()
        for part in [whole.prefix(20), whole.dropFirst(20).prefix(200), whole.dropFirst(220)] {
            write(client, String(part))
            usleep(50_000)
        }
        XCTAssertEqual(status(readAll(client)), 200)
    }

    // MARK: - who may ask

    func testOnlyTheLoopbackIsBound() throws {
        try start()
        var addresses: UnsafeMutablePointer<ifaddrs>?
        XCTAssertEqual(getifaddrs(&addresses), 0)
        defer { freeifaddrs(addresses) }
        var tried = 0
        for pointer in sequence(first: addresses!, next: { $0.pointee.ifa_next }) {
            guard let raw = pointer.pointee.ifa_addr, raw.pointee.sa_family == sa_family_t(AF_INET)
            else { continue }
            var address = raw.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee }
            guard address.sin_addr.s_addr != INADDR_LOOPBACK.bigEndian else { continue }
            address.sin_port = server.port.bigEndian
            let client = socket(AF_INET, SOCK_STREAM, 0)
            _ = fcntl(client, F_SETFL, O_NONBLOCK)
            _ = withUnsafePointer(to: &address) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(client, $0, 16) }
            }
            // Refused at once, or silence (the firewall): never a connection.
            var wanted = pollfd(fd: client, events: Int16(POLLOUT), revents: 0)
            _ = poll(&wanted, 1, 500)
            var peer = sockaddr_in()
            var size = socklen_t(MemoryLayout<sockaddr_in>.size)
            let connected = withUnsafeMutablePointer(to: &peer) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    getpeername(client, $0, &size) == 0
                }
            }
            close(client)
            XCTAssertFalse(connected)
            tried += 1
        }
        try XCTSkipIf(tried == 0, "this Mac has no other address right now")
    }

    func testEveryPathNeedsTheToken() throws {
        try start()
        let wrong = [
            "", "Bearer ", "Bearer \(token)x", "Bearer \(token.dropLast())", "bearer \(token)",
            token, "Basic \(token)",
        ]
        for authorization in wrong {
            for line in ["POST /v1/chat/completions", "GET /v1/models", "GET /", "GET /health"] {
                let response = exchange(
                    request(line, body: chat(), authorization: authorization))
                XCTAssertEqual(status(response), 401, "\(line) \(authorization.count)")
            }
        }
        XCTAssertTrue(stub.asked.isEmpty)
    }

    func testARepeatedOrMissingTokenIsRefused() throws {
        try start()
        let twice = request(body: chat(), extra: ["Authorization: Bearer \(token)"])
        XCTAssertEqual(status(exchange(twice)), 400)
        let none = "GET /v1/models HTTP/1.1\r\nHost: localhost:\(server.port)\r\n\r\n"
        XCTAssertEqual(status(exchange(none)), 401)
    }

    func testAForeignHostNameIsRefusedEvenWithTheToken() throws {
        try start()
        let port = server.port
        for host in [
            "evil.example:\(port)", "127.0.0.1", "127.0.0.1:1", "localhost.evil.example:\(port)",
            "", "0.0.0.0:\(port)",
        ] {
            let response = exchange(request(body: chat(), host: host))
            XCTAssertEqual(status(response), 403, host)
            XCTAssertEqual(code(response), "host")
        }
        XCTAssertEqual(
            status(exchange(request(body: chat(), extra: ["Host: evil.example"]))), 400)
        for host in ["127.0.0.1:\(port)", "LOCALHOST:\(port)"] {
            XCTAssertEqual(status(exchange(request("GET /v1/models", host: host))), 200)
        }
        XCTAssertTrue(stub.asked.isEmpty)
    }

    func testABrowserPageIsRefused() throws {
        try start()
        for header in ["Origin: http://localhost:3001", "Origin: null", "Sec-Fetch-Site: none"] {
            let response = exchange(request(body: chat(), extra: [header]))
            XCTAssertEqual(status(response), 403)
            XCTAssertFalse(response.lowercased().contains("access-control"))
        }
        XCTAssertTrue(stub.asked.isEmpty)
    }

    // MARK: - what may be asked

    func testUnknownPathsMethodsAndTypes() throws {
        try start()
        XCTAssertEqual(status(exchange(request("GET /v1/embeddings"))), 404)
        XCTAssertEqual(status(exchange(request("GET /v1/models?x=1"))), 404)
        XCTAssertEqual(status(exchange(request("GET /v1/chat/completions"))), 405)
        XCTAssertEqual(status(exchange(request("POST /v1/models"))), 405)
        XCTAssertEqual(status(exchange(request(body: chat(), type: "text/plain"))), 415)
        XCTAssertEqual(status(exchange(request(body: chat(), type: nil))), 415)
    }

    func testMalformedRequests() throws {
        try start()
        for text in [
            "nonsense\r\n\r\n", "GET / HTTP/2\r\n\r\n", "GET /v1/models HTTP/1.1\r\nHost\r\n\r\n",
            "GET /v1/models HTTP/1.1\r\nHo st: x\r\n\r\n",
            "GET /v1/models HTTP/1.1\r\nHost: a\nX: b\r\n\r\n",
        ] {
            XCTAssertEqual(status(exchange(text)), 400, text)
        }
        XCTAssertEqual(status(exchange(request(body: "[]"))), 400)
        XCTAssertEqual(status(exchange(request(body: "{"))), 400)
        XCTAssertEqual(status(exchange(request(body: chat(), length: "-5"))), 400)
        XCTAssertEqual(status(exchange(request(body: chat(), length: "5"))), 400)
        let chunked = request(body: chat(), extra: ["Transfer-Encoding: chunked"])
        XCTAssertEqual(status(exchange(chunked)), 411)
    }

    // MARK: - limits

    func testSizeLimits() throws {
        try start { $0.bodyBytes = 200; $0.headBytes = 1000 }
        XCTAssertEqual(status(exchange(request(body: chat()))), 200)
        // Refused by the announced length: the body is never sent here.
        XCTAssertEqual(status(exchange(request(length: "201"))), 413)
        XCTAssertEqual(status(exchange(request(length: String(repeating: "9", count: 40)))), 413)
        let long = request(body: chat(), extra: ["X: " + String(repeating: "a", count: 2000)])
        XCTAssertEqual(status(exchange(long)), 431)
        let endless = open()
        write(endless, "GET / HTTP/1.1\r\nX: " + String(repeating: "a", count: 3000))
        XCTAssertEqual(status(readAll(endless)), 431)
    }

    func testASlowRequestEnds() throws {
        try start { $0.readSeconds = 0.5 }
        let head = open()
        write(head, "POST /v1/chat")
        XCTAssertEqual(status(readAll(head)), 408)
        let body = open()
        write(body, request(length: "50"))
        XCTAssertEqual(status(readAll(body)), 408)
    }

    func testTooManyConnectionsAreClosedAndLaterOnesServed() throws {
        try start { $0.connections = 2; $0.readSeconds = 1 }
        let idle = [open(), open()]
        usleep(100_000)
        XCTAssertEqual(readAll(open()), "")
        idle.forEach { _ = readAll($0) }
        usleep(1_300_000)
        XCTAssertEqual(status(exchange(request("GET /v1/models"))), 200)
    }

    func testOneModelCallAtATime() throws {
        stub.seconds = 1
        try start()
        let first = open()
        write(first, request(body: chat()))
        usleep(300_000)
        let second = exchange(request(body: chat()))
        XCTAssertEqual(status(second), 429)
        XCTAssertTrue(second.contains("Retry-After: 1"))
        XCTAssertEqual(status(readAll(first)), 200)
        XCTAssertEqual(stub.asked.count, 1)
        stub.seconds = 0
        XCTAssertEqual(status(exchange(request(body: chat()))), 200)
    }

    func testASlowModelIsStopped() throws {
        stub.seconds = 30
        try start { $0.answerSeconds = 0.5 }
        let response = exchange(request(body: chat()))
        XCTAssertEqual(status(response), 408)
        XCTAssertEqual(code(response), "timeout")
        usleep(200_000)
        XCTAssertEqual(stub.cancellations, 1)
    }

    func testACallerThatLeavesStopsTheModel() throws {
        stub.seconds = 30
        try start()
        let client = open()
        write(client, request(body: chat()))
        usleep(300_000)
        close(client)
        usleep(800_000)
        XCTAssertEqual(stub.cancellations, 1)
        stub.seconds = 0
        XCTAssertEqual(status(exchange(request(body: chat()))), 200)
    }

    // MARK: - refusals

    func testARefusalIsAnErrorAndNeverAnAnswer() throws {
        try start()
        stub.reply = .success("Bu konuda yardımcı olamam.")
        let declined = exchange(request(body: chat()))
        XCTAssertEqual(status(declined), 422)
        XCTAssertEqual(code(declined), "refusal")
        XCTAssertFalse(declined.contains("olamam"))
        stub.reply = .success("  \n")
        XCTAssertEqual(code(exchange(request(body: chat()))), "empty")
        for refused in [Refused.refusal, .guardrail, .language, .contextFull] {
            stub.reply = .failure(refused)
            let response = exchange(request(body: chat()))
            XCTAssertEqual(status(response), refused.status)
            XCTAssertTrue((400..<500).contains(refused.status) && refused.status != 429)
            XCTAssertEqual(code(response), refused.code)
        }
    }

    func testAnUnknownErrorKeepsItsTextToItself() throws {
        struct Leaky: Error { let text = "sızan içerik" }
        stub.reply = .failure(Leaky())
        try start()
        let response = exchange(request(body: chat()))
        XCTAssertEqual(status(response), 500)
        XCTAssertFalse(response.contains("sızan"))
        XCTAssertFalse(response.contains("Leaky"))
    }

    func testAnUnavailableModelIsNotAsked() throws {
        stub.isAvailable = false
        try start()
        XCTAssertEqual(status(exchange(request(body: chat()))), 503)
        XCTAssertTrue(stub.asked.isEmpty)
    }

    func testTheLogHoldsNoTextAndNoToken() throws {
        stub.reply = .success("gizli yanıt")
        try start()
        _ = exchange(request(body: chat(content: "gizli soru")))
        _ = exchange(request(body: chat(content: "gizli soru"), authorization: "Bearer yanlis"))
        usleep(400_000)
        XCTAssertTrue(log.all.contains("200 chat in=11 out=3"))
        XCTAssertTrue(log.all.contains("401 token"))
        for word in ["gizli", "yanlis", token] { XCTAssertFalse(log.all.contains(word)) }
    }
}

final class ChatRequestTests: XCTestCase {
    private func parse(_ messages: String, _ extra: String = "") throws -> ChatRequest {
        let text = "{\"model\":\"apple-on-device\",\"messages\":\(messages)\(extra)}"
        return try ChatRequest(json: Data(text.utf8))
    }

    private let hello = "[{\"role\":\"user\",\"content\":\"selam\"}]"

    func testRolesBecomeInstructionsHistoryAndQuestion() throws {
        let request = try parse(
            """
            [{"role":"system","content":"a"},{"role":"system","content":"b"},
             {"role":"user","content":"1"},{"role":"assistant","content":"2"},
             {"role":"user","content":[{"type":"text","text":"3"},{"type":"text","text":"4"}]}]
            """)
        XCTAssertEqual(request.instructions, "a\n\nb")
        XCTAssertEqual(
            request.history, [Turn(role: .user, text: "1"), Turn(role: .assistant, text: "2")])
        XCTAssertEqual(request.question, "3\n4")
        XCTAssertEqual(request.maxTokens, 1024)
        XCTAssertNil(request.temperature)
    }

    func testLimits() throws {
        XCTAssertEqual(try parse(hello, ",\"max_tokens\":64").maxTokens, 64)
        XCTAssertEqual(try parse(hello, ",\"max_tokens\":999999999999").maxTokens, 2048)
        XCTAssertEqual(try parse(hello, ",\"max_tokens\":null").maxTokens, 1024)
        XCTAssertEqual(try parse(hello, ",\"temperature\":0").temperature, 0)
        for extra in [
            "\"max_tokens\":0", "\"max_tokens\":1.5", "\"max_tokens\":true",
            "\"max_tokens\":\"9\"", "\"temperature\":-1", "\"temperature\":3",
        ] {
            XCTAssertThrowsError(try parse(hello, ",\(extra)"), extra)
        }
    }

    func testWhatItCannotDoIsRefused() throws {
        for extra in [
            "\"stream\":true", "\"n\":2", "\"tools\":[]", "\"response_format\":{\"type\":\"x\"}",
        ] {
            XCTAssertThrowsError(try parse(hello, ",\(extra)")) {
                XCTAssertEqual($0 as? Refused, .unsupported, extra)
            }
        }
        XCTAssertNoThrow(try parse(hello, ",\"stream\":false,\"n\":1,\"tools\":null"))
        for messages in [
            "[]", "[{\"role\":\"system\",\"content\":\"a\"}]", "[{\"role\":\"tool\",\"content\":\"a\"}]",
            "[{\"role\":\"user\",\"content\":\"\"}]", "[{\"role\":\"user\"}]",
            "[{\"role\":\"user\",\"content\":\"a\"},{\"role\":\"assistant\",\"content\":\"b\"}]",
            "[{\"role\":\"user\",\"content\":[{\"type\":\"image_url\",\"image_url\":{}}]}]",
        ] {
            XCTAssertThrowsError(try parse(messages), messages)
        }
        let other = Data("{\"model\":\"gpt\",\"messages\":\(hello)}".utf8)
        XCTAssertThrowsError(try ChatRequest(json: other)) {
            XCTAssertEqual($0 as? Refused, .unknownModel)
        }
    }

    func testRefusalSentences() {
        for text in [
            "Bu konuda yardımcı olamam.", "BU KONUDA YARDIMCI OLAMAM", "I can’t help with that.",
            "Üzgünüm, bu isteği yerine getiremem.", "Dolar kuru hakkında bilgi veremiyorum.",
        ] {
            XCTAssertTrue(Refusals.isRefusal(text), text)
        }
        for text in [
            "Bütçe onaylandı, yeni masa alınacak.", "{\"title\":\"yardımcı olamam de\"}",
            String(repeating: "Uzun bir metin. ", count: 30) + "yardımcı olamam",
        ] {
            XCTAssertFalse(Refusals.isRefusal(text), text)
        }
    }

    /// The framework also offers a model on Apple's servers. This package may not
    /// even name it.
    func testOnlyTheOnDeviceModelIsUsed() throws {
        let sources = URL(filePath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().appending(path: "Sources")
        let files = try XCTUnwrap(FileManager.default.enumerator(atPath: sources.path))
            .compactMap { $0 as? String }.filter { $0.hasSuffix(".swift") }
        XCTAssertGreaterThan(files.count, 3)
        for file in files {
            let text = try String(contentsOf: sources.appending(path: file), encoding: .utf8)
            XCTAssertFalse(text.contains("PrivateCloud"), file)
            XCTAssertFalse(text.contains("URLSession"), file)
        }
    }
}
