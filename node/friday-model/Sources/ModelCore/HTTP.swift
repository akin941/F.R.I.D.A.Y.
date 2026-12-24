import Foundation

/// The limits of one server. Tests make them smaller.
public struct Limits: Sendable {
    public var headBytes = 16 * 1024
    /// The model's context is 8,192 tokens; more text than this cannot fit.
    public var bodyBytes = 256 * 1024
    public var connections = 8
    /// From the accepted connection to the last byte of the request.
    public var readSeconds = 10.0
    /// Below the gateway's own read timeout (60 s), so the caller gets an answer.
    public var answerSeconds = 45.0

    public init() {}
}

/// Every way a request ends without an answer: a status and a fixed code. The
/// model's own words never travel in one.
public struct Refused: Error, Equatable, Sendable {
    public let status: Int
    public let code: String

    init(_ status: Int, _ code: String) {
        self.status = status
        self.code = code
    }

    // The request
    static let malformed = Refused(400, "malformed")
    static let unsupported = Refused(400, "unsupported")
    static let noToken = Refused(401, "token")
    static let host = Refused(403, "host")
    static let browser = Refused(403, "browser")
    static let unknownPath = Refused(404, "path")
    static let unknownModel = Refused(404, "model")
    static let method = Refused(405, "method")
    static let slow = Refused(408, "slow_request")
    static let noLength = Refused(411, "length")
    static let tooLarge = Refused(413, "too_large")
    static let notJSON = Refused(415, "content_type")
    static let longHead = Refused(431, "head_too_large")
    // The model. 422 and 408 are final for the caller; 429 and 5xx may be retried.
    public static let contextFull = Refused(413, "context_full")
    public static let refusal = Refused(422, "refusal")
    public static let guardrail = Refused(422, "guardrail")
    public static let language = Refused(422, "language")
    public static let empty = Refused(422, "empty")
    public static let timeout = Refused(408, "timeout")
    public static let busy = Refused(429, "busy")
    public static let failed = Refused(500, "failed")
    public static let unavailable = Refused(503, "unavailable")
}

struct Head {
    let method: String
    let path: String
    /// Lower-case names; a repeated header keeps every value.
    let headers: [String: [String]]

    /// `text` is everything before the empty line. Strict: this server has one
    /// client, and a request that needs guessing is refused.
    init(_ text: String) throws {
        var lines = text.components(separatedBy: "\r\n")
        let request = lines.removeFirst().components(separatedBy: " ")
        guard request.count == 3, request[2] == "HTTP/1.1" || request[2] == "HTTP/1.0",
            request[1].hasPrefix("/")
        else { throw Refused.malformed }
        method = request[0]
        path = request[1]
        var found: [String: [String]] = [:]
        for line in lines {
            guard let colon = line.firstIndex(of: ":"), colon != line.startIndex else {
                throw Refused.malformed
            }
            let name = line[..<colon]
            guard name.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_") })
            else { throw Refused.malformed }
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            // A bare CR or LF, or any other control character.
            guard !value.unicodeScalars.contains(where: { $0.value < 0x20 && $0 != "\t" }) else {
                throw Refused.malformed
            }
            found[name.lowercased(), default: []].append(value)
        }
        headers = found
    }

    /// The one value of a header; nil without one. Repeated is malformed.
    func only(_ name: String) throws -> String? {
        let values = headers[name] ?? []
        guard values.count <= 1 else { throw Refused.malformed }
        return values.first
    }
}

/// Who may ask. In this order: the name the caller used for this server (DNS
/// rebinding), a browser page, then the token.
struct Gate {
    let hosts: Set<String>
    let token: [UInt8]

    init(port: UInt16, token: String) {
        // The containers reach the Mac's loopback as host.docker.internal.
        hosts = Set(
            ["127.0.0.1", "localhost", "host.docker.internal"].map { "\($0):\(port)" })
        self.token = Array("Bearer \(token)".utf8)
    }

    func check(_ head: Head) throws {
        guard let host = try head.only("host"), hosts.contains(host.lowercased()) else {
            throw Refused.host
        }
        // Friday's gateway sends neither; every browser sends at least one.
        guard head.headers["origin"] == nil, head.headers["sec-fetch-site"] == nil else {
            throw Refused.browser
        }
        guard Self.same(Array((try head.only("authorization") ?? "").utf8), token) else {
            throw Refused.noToken
        }
    }

    /// Compares without telling through its time where the first difference is.
    static func same(_ one: [UInt8], _ other: [UInt8]) -> Bool {
        var difference = one.count ^ other.count
        for index in 0..<other.count {
            difference |= Int((index < one.count ? one[index] : 0) ^ other[index])
        }
        return difference == 0
    }
}
