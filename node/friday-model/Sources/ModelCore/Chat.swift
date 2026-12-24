import Foundation

public let modelName = "apple-on-device"

public struct Turn: Equatable, Sendable {
    public enum Role: String, Sendable { case system, user, assistant }
    public let role: Role
    public let text: String
}

/// One chat completion, as far as the on-device model can serve it.
public struct ChatRequest: Equatable, Sendable {
    public static let defaultTokens = 1024
    public static let mostTokens = 2048

    /// Every system message, in order.
    public let instructions: String
    /// What was said before the question.
    public let history: [Turn]
    public let question: String
    public let maxTokens: Int
    public let temperature: Double?

    /// Refuses what it cannot honour instead of leaving it out.
    public init(json: Data) throws {
        guard let body = try? JSONSerialization.jsonObject(with: json) as? [String: Any] else {
            throw Refused.malformed
        }
        guard body["model"] as? String == modelName else { throw Refused.unknownModel }
        let one = NSNumber(value: 1)
        guard Self.isOff(body["stream"]), (body["n"] as? NSNumber ?? one) == one,
            Self.isAbsent(body["tools"]), Self.isAbsent(body["functions"]),
            Self.isAbsent(body["response_format"])
        else { throw Refused.unsupported }

        guard let messages = body["messages"] as? [[String: Any]], !messages.isEmpty else {
            throw Refused.malformed
        }
        var turns = try messages.map(Self.turn)
        instructions = turns.filter { $0.role == .system }.map(\.text).joined(separator: "\n\n")
        turns.removeAll { $0.role == .system }
        guard let last = turns.popLast(), last.role == .user, !last.text.isEmpty else {
            throw Refused.unsupported
        }
        question = last.text
        history = turns

        let limit = body["max_completion_tokens"] ?? body["max_tokens"]
        if Self.isAbsent(limit) {
            maxTokens = Self.defaultTokens
        } else {
            guard let number = Self.number(limit), number >= 1, number == number.rounded() else {
                throw Refused.malformed
            }
            maxTokens = Int(min(number, Double(Self.mostTokens)))
        }
        if Self.isAbsent(body["temperature"]) {
            temperature = nil
        } else {
            guard let number = Self.number(body["temperature"]), (0...2).contains(number) else {
                throw Refused.malformed
            }
            temperature = number
        }
    }

    private static func turn(_ message: [String: Any]) throws -> Turn {
        guard let role = (message["role"] as? String).flatMap(Turn.Role.init(rawValue:)) else {
            throw Refused.unsupported
        }
        if let text = message["content"] as? String { return Turn(role: role, text: text) }
        // Text parts only: a picture is refused, never dropped.
        guard let parts = message["content"] as? [[String: Any]] else { throw Refused.unsupported }
        let texts = try parts.map { part -> String in
            guard part["type"] as? String == "text", let text = part["text"] as? String else {
                throw Refused.unsupported
            }
            return text
        }
        return Turn(role: role, text: texts.joined(separator: "\n"))
    }

    private static func isAbsent(_ value: Any?) -> Bool { value == nil || value is NSNull }

    private static func isOff(_ value: Any?) -> Bool {
        isAbsent(value) || (value as? NSNumber) == NSNumber(value: false)
    }

    private static func number(_ value: Any?) -> Double? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else {
            return nil
        }
        return number.doubleValue.isFinite ? number.doubleValue : nil
    }
}

public struct Answer: Equatable, Sendable {
    public let text: String
    public let inputTokens: Int
    public let outputTokens: Int

    public init(text: String, inputTokens: Int, outputTokens: Int) {
        self.text = text
        self.inputTokens = inputTokens
        self.outputTokens = outputTokens
    }
}

/// The model behind the server: Apple's, or a stand-in in the tests.
public protocol LanguageModel: Sendable {
    var isAvailable: Bool { get }
    /// Throws `Refused`; any other error counts as `failed`.
    func answer(_ request: ChatRequest) async throws -> Answer
}

/// The framework reports most refusals as errors, but the model also declines in
/// ordinary words ("Bu konuda yardımcı olamam."), measured on 2026-12-24. Such a
/// sentence is not an answer. A list of phrases cannot be complete: it is the
/// second net, not a promise.
public enum Refusals {
    static let longest = 300
    /// Lower case, without accents, dotless i as i.
    static let phrases = [
        "yardimci olamam", "yardimci olamiyorum", "yardimci olamayacagim",
        "yardimci olmam mumkun degil", "yanit veremem", "yanit veremiyorum",
        "cevap veremem", "cevap veremiyorum", "bilgi veremem", "bilgi veremiyorum",
        "istegi yerine getiremem", "istegini yerine getiremem", "isteginizi yerine getiremem",
        "istegi yerine getiremiyorum", "isteginizi yerine getiremiyorum",
        "bunu yapamam", "bunu yapamiyorum", "bir yapay zeka olarak", "bir dil modeli olarak",
        "i can't help", "i cannot help", "i can't assist", "i cannot assist",
        "i'm unable to", "i am unable to", "i'm not able to", "i am not able to",
        "i can't provide", "i cannot provide", "i can't fulfill", "i cannot fulfill",
        "as an ai", "as a language model",
    ]

    /// Is this short text a refusal? JSON is left to the caller's own parser.
    public static func isRefusal(_ text: String) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard text.count <= longest, !text.hasPrefix("{"), !text.hasPrefix("[") else {
            return false
        }
        let plain = text.folding(
            options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "en_US")
        ).replacingOccurrences(of: "ı", with: "i").replacingOccurrences(of: "’", with: "'")
        return phrases.contains { plain.contains($0) }
    }
}
