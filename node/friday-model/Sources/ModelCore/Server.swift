import Foundation

/// A small HTTP/1.1 server on 127.0.0.1: one request per connection, one model
/// call at a time. Plain sockets, so that the address it binds is the one below
/// and nothing announces it on the network.
public final class Server: @unchecked Sendable {
    public struct CannotListen: Error { public let errno: Int32 }

    private let model: LanguageModel
    private let limits: Limits
    private let log: @Sendable (String) -> Void
    private let gate: Gate
    private let listener: Int32
    public let port: UInt16

    private let lock = NSLock()
    private var connections = 0
    private var answering = false
    private var stopped = false

    /// `port` 0 takes a free one (tests).
    public init(
        port: UInt16, token: String, model: LanguageModel, limits: Limits = Limits(),
        log: @escaping @Sendable (String) -> Void
    ) throws {
        self.model = model
        self.limits = limits
        self.log = log
        let descriptor = socket(AF_INET, SOCK_STREAM, 0)
        guard descriptor >= 0 else { throw CannotListen(errno: errno) }
        var on: Int32 = 1
        let size = socklen_t(MemoryLayout<Int32>.size)
        setsockopt(descriptor, SOL_SOCKET, SO_REUSEADDR, &on, size)
        _ = fcntl(descriptor, F_SETFD, FD_CLOEXEC)
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = port.bigEndian
        address.sin_addr.s_addr = INADDR_LOOPBACK.bigEndian
        var length = socklen_t(MemoryLayout<sockaddr_in>.size)
        let bound = withUnsafeMutablePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(descriptor, $0, length) == 0 && listen(descriptor, 16) == 0
                    && getsockname(descriptor, $0, &length) == 0
            }
        }
        guard bound else {
            let code = errno
            close(descriptor)
            throw CannotListen(errno: code)
        }
        listener = descriptor
        self.port = UInt16(bigEndian: address.sin_port)
        gate = Gate(port: self.port, token: token)
    }

    /// Accepts until `stop()`.
    public func run() {
        while true {
            let client = accept(listener, nil, nil)
            if client < 0 {
                if lock.withLock({ stopped }) { return }
                // Out of descriptors, or a caller that left: do not spin.
                if errno != EINTR { usleep(50_000) }
                continue
            }
            let admitted = lock.withLock { () -> Bool in
                guard connections < limits.connections else { return false }
                connections += 1
                return true
            }
            guard admitted else {
                close(client)
                continue
            }
            Thread.detachNewThread { [self] in
                serve(client)
                close(client)
                lock.withLock { connections -= 1 }
            }
        }
    }

    public func stop() {
        lock.withLock { stopped = true }
        shutdown(listener, SHUT_RDWR)
        close(listener)
    }

    // MARK: - one connection

    private func serve(_ client: Int32) {
        var on: Int32 = 1
        let size = socklen_t(MemoryLayout<Int32>.size)
        setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &on, size)
        _ = fcntl(client, F_SETFD, FD_CLOEXEC)
        _ = fcntl(client, F_SETFL, O_NONBLOCK)
        let started = Date()
        var status = 200
        var note = ""
        do {
            let (body, detail) = try respond(client, deadline: started + limits.readSeconds)
            note = detail
            send(client, 200, body)
        } catch {
            // An error that is not ours carries text of its own: never pass it on.
            let refused = error as? Refused ?? .failed
            status = refused.status
            note = refused.code
            send(client, refused.status, ["error": ["code": refused.code, "message": refused.code]])
        }
        // Numbers and fixed words only: no prompt, no answer, no header.
        let milliseconds = Int(Date().timeIntervalSince(started) * 1000)
        log("\(status) \(note) \(milliseconds)ms")
    }

    private func respond(_ client: Int32, deadline: Date) throws -> ([String: Any], String) {
        let (head, rest) = try readHead(client, deadline)
        try gate.check(head)
        switch head.path {
        case "/v1/models":
            guard head.method == "GET" else { throw Refused.method }
            let models = model.isAvailable ? [["id": modelName, "object": "model"]] : []
            return (["object": "list", "data": models], "models")
        case "/v1/chat/completions":
            guard head.method == "POST" else { throw Refused.method }
            let type = try head.only("content-type")?.lowercased() ?? ""
            guard type.split(separator: ";").first == "application/json" else {
                throw Refused.notJSON
            }
            let body = try readBody(client, head, rest, deadline)
            let request = try ChatRequest(json: body)
            let answer = try answer(request, for: client)
            return (
                Self.completion(request, answer),
                "chat in=\(answer.inputTokens) out=\(answer.outputTokens)"
            )
        default:
            throw Refused.unknownPath
        }
    }

    private static func completion(_ request: ChatRequest, _ answer: Answer) -> [String: Any] {
        [
            "id": "chatcmpl-\(UUID().uuidString.lowercased())",
            "object": "chat.completion",
            "created": Int(Date().timeIntervalSince1970),
            "model": modelName,
            "choices": [
                [
                    "index": 0,
                    "message": ["role": "assistant", "content": answer.text],
                    // The framework cuts at the limit without saying so.
                    "finish_reason": answer.outputTokens >= request.maxTokens ? "length" : "stop",
                ] as [String: Any]
            ],
            "usage": [
                "prompt_tokens": answer.inputTokens,
                "completion_tokens": answer.outputTokens,
                "total_tokens": answer.inputTokens + answer.outputTokens,
            ],
        ]
    }

    // MARK: - the model

    private final class Outcome: @unchecked Sendable {
        let done = DispatchSemaphore(value: 0)
        var result: Result<Answer, Error> = .failure(Refused.failed)
    }

    private func answer(_ request: ChatRequest, for client: Int32) throws -> Answer {
        guard model.isAvailable else { throw Refused.unavailable }
        let free = lock.withLock { () -> Bool in
            guard !answering else { return false }
            answering = true
            return true
        }
        guard free else { throw Refused.busy }
        let outcome = Outcome()
        let task = Task.detached { [self] in
            do {
                outcome.result = .success(try await model.answer(request))
            } catch {
                outcome.result = .failure(error)
            }
            // Free only once the model has really stopped, also after a timeout.
            lock.withLock { answering = false }
            outcome.done.signal()
        }
        let deadline = Date() + limits.answerSeconds
        while outcome.done.wait(timeout: .now() + 0.2) == .timedOut {
            if Date() >= deadline || callerLeft(client) {
                task.cancel()
                throw Refused.timeout
            }
        }
        let answer = try outcome.result.get()
        guard answer.text.contains(where: { !$0.isWhitespace }) else { throw Refused.empty }
        guard !Refusals.isRefusal(answer.text) else { throw Refused.refusal }
        return answer
    }

    private func callerLeft(_ client: Int32) -> Bool {
        var byte: UInt8 = 0
        let count = recv(client, &byte, 1, MSG_PEEK)
        return count == 0 || (count < 0 && errno != EAGAIN && errno != EINTR)
    }

    // MARK: - bytes

    /// More bytes before the deadline, at most `most`; empty when the caller left.
    private func read(_ client: Int32, most: Int, _ deadline: Date) throws -> Data {
        var buffer = [UInt8](repeating: 0, count: min(most, 16 * 1024))
        while true {
            let left = deadline.timeIntervalSinceNow
            guard left > 0 else { throw Refused.slow }
            var wanted = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
            let ready = poll(&wanted, 1, Int32(min(left * 1000, 60_000)) + 1)
            if ready <= 0 { continue }
            let count = recv(client, &buffer, buffer.count, 0)
            if count >= 0 { return Data(buffer[0..<count]) }
            guard errno == EAGAIN || errno == EINTR else { throw Refused.malformed }
        }
    }

    private func readHead(_ client: Int32, _ deadline: Date) throws -> (Head, Data) {
        let end = Data("\r\n\r\n".utf8)
        var bytes = Data()
        while true {
            if let found = bytes.range(of: end) {
                guard found.lowerBound <= limits.headBytes else { throw Refused.longHead }
                guard let text = String(data: bytes[..<found.lowerBound], encoding: .utf8) else {
                    throw Refused.malformed
                }
                return (try Head(text), Data(bytes[found.upperBound...]))
            }
            guard bytes.count < limits.headBytes else { throw Refused.longHead }
            let more = try read(client, most: 16 * 1024, deadline)
            guard !more.isEmpty else { throw Refused.malformed }
            bytes.append(more)
        }
    }

    private func readBody(
        _ client: Int32, _ head: Head, _ rest: Data, _ deadline: Date
    ) throws -> Data {
        guard head.headers["transfer-encoding"] == nil, let text = try head.only("content-length")
        else { throw Refused.noLength }
        guard !text.isEmpty, text.allSatisfy({ $0.isASCII && $0.isNumber }) else {
            throw Refused.malformed
        }
        // Refused by what it announces: nothing of a larger body is read.
        guard let length = Int(text), length <= limits.bodyBytes else { throw Refused.tooLarge }
        var body = rest
        while body.count < length {
            let more = try read(client, most: length - body.count, deadline)
            guard !more.isEmpty else { throw Refused.malformed }
            body.append(more)
        }
        guard body.count == length else { throw Refused.malformed }
        return body
    }

    private func send(_ client: Int32, _ status: Int, _ body: [String: Any]) {
        let json = (try? JSONSerialization.data(withJSONObject: body)) ?? Data("{}".utf8)
        var head = "HTTP/1.1 \(status) \(status == 200 ? "OK" : "Refused")\r\n"
        head += "Content-Type: application/json\r\nContent-Length: \(json.count)\r\n"
        head += "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
        if status == 429 { head += "Retry-After: 1\r\n" }
        head += "Connection: close\r\n\r\n"
        let bytes = [UInt8](Data(head.utf8) + json)
        let deadline = Date() + 5
        var sent = 0
        while sent < bytes.count, Date() < deadline {
            let count = bytes[sent...].withUnsafeBytes {
                Darwin.send(client, $0.baseAddress, $0.count, 0)
            }
            if count > 0 {
                sent += count
            } else if count < 0, errno == EAGAIN || errno == EINTR {
                var wanted = pollfd(fd: client, events: Int16(POLLOUT), revents: 0)
                _ = poll(&wanted, 1, 500)
            } else {
                return
            }
        }
        // Closing with unread bytes would reset the connection before the caller
        // has read the refusal: take what is already here, within limits.
        shutdown(client, SHUT_WR)
        var scratch = [UInt8](repeating: 0, count: 16 * 1024)
        let quiet = Date() + 1
        while Date() < quiet {
            var wanted = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
            guard poll(&wanted, 1, 200) > 0, recv(client, &scratch, scratch.count, 0) > 0 else {
                return
            }
        }
    }
}
