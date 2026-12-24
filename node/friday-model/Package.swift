// swift-tools-version: 6.0
// friday-model: Apple's on-device language model behind a loopback-only,
// OpenAI-compatible chat endpoint (Phase 23 D13, ADR-023). Apple frameworks
// only; no third-party dependency. ModelCore never imports FoundationModels,
// so its tests run against a stand-in model.
import PackageDescription

let package = Package(
    name: "friday-model",
    platforms: [.macOS("27.0")],
    products: [.executable(name: "friday-model", targets: ["friday-model"])],
    targets: [
        .target(name: "ModelCore", swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(
            name: "friday-model", dependencies: ["ModelCore"],
            swiftSettings: [.swiftLanguageMode(.v5)]),
        .testTarget(
            name: "ModelCoreTests", dependencies: ["ModelCore"],
            swiftSettings: [.swiftLanguageMode(.v5)]),
    ]
)
