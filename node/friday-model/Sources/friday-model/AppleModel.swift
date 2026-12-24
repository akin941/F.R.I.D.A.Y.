import Foundation
import FoundationModels
import ModelCore

/// Apple's on-device model with its default guardrails. Only
/// `SystemLanguageModel`: the framework's other model runs on Apple's servers
/// and must never be named in this package (a test checks).
struct AppleModel: ModelCore.LanguageModel {
    private var model: SystemLanguageModel { .default }

    var isAvailable: Bool { model.isAvailable }

    /// Reads only: nothing is switched on and nothing is downloaded.
    var report: [String: Any] {
        let state: String
        switch model.availability {
        case .available: state = "available"
        case .unavailable(.deviceNotEligible): state = "device_not_eligible"
        case .unavailable(.appleIntelligenceNotEnabled): state = "not_enabled"
        case .unavailable(.modelNotReady): state = "not_ready"
        case .unavailable: state = "unavailable"
        }
        return [
            "state": state, "turkish": model.supportsLocale(Locale(identifier: "tr_TR")),
            "context": isAvailable ? model.contextSize : 0,
        ]
    }

    func answer(_ request: ChatRequest) async throws -> Answer {
        func text(_ content: String) -> [Transcript.Segment] { [.text(.init(content: content))] }

        var entries: [Transcript.Entry] = []
        if !request.instructions.isEmpty {
            entries.append(
                .instructions(.init(segments: text(request.instructions), toolDefinitions: [])))
        }
        for turn in request.history {
            entries.append(
                turn.role == .user
                    ? .prompt(.init(segments: text(turn.text)))
                    : .response(.init(assetIDs: [], segments: text(turn.text))))
        }
        let session = LanguageModelSession(model: model, transcript: Transcript(entries: entries))
        let options = GenerationOptions(
            samplingMode: request.temperature == 0 ? .greedy : nil,
            temperature: request.temperature == 0 ? nil : request.temperature,
            maximumResponseTokens: request.maxTokens)
        do {
            let response = try await session.respond(to: request.question, options: options)
            return Answer(
                text: response.content, inputTokens: response.usage.input.totalTokenCount,
                outputTokens: response.usage.output.totalTokenCount)
        } catch let error as LanguageModelError {
            switch error {
            case .refusal: throw Refused.refusal
            case .guardrailViolation: throw Refused.guardrail
            case .unsupportedLanguageOrLocale: throw Refused.language
            case .contextSizeExceeded: throw Refused.contextFull
            case .rateLimited: throw Refused.busy
            case .timeout: throw Refused.timeout
            default: throw Refused.failed
            }
        } catch is SystemLanguageModel.Error {
            throw Refused.unavailable
        }
    }
}
