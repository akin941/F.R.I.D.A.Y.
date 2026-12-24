// NoProfileSpike: throwaway probe for spike/p23-node-signing (ADR-013, D12).
// Not friday-node. One operation per run, one line of result. It only touches
// Keychain items of service "p23-signing-spike", and turns Keychain user
// interaction off first: a call that would show a dialog returns an error.
// Build and sign through run.sh only.

import AVFoundation
import AppKit
import ApplicationServices
import CryptoKit
import Foundation
import LocalAuthentication
import Security

let service = "p23-signing-spike"
var args = Array(CommandLine.arguments.dropFirst())

// `open` gives no stdout: `--out <file>` writes the result there instead.
var outPath: String?
if args.count >= 2, args[0] == "--out" {
    outPath = args[1]
    args.removeFirst(2)
}

func finish(_ text: String) -> Never {
    if let outPath {
        try? (text + "\n").write(toFile: outPath, atomically: true, encoding: .utf8)
    } else {
        print(text)
    }
    exit(0)
}

func describe(_ status: OSStatus) -> String {
    "\(status) \(SecCopyErrorMessageString(status, nil) as String? ?? "")"
}

func arg(_ index: Int) -> String {
    guard args.count > index else { finish("usage error: argument \(index) missing") }
    return args[index]
}

func fileQuery(_ account: String) -> [String: Any] {
    [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: service,
        kSecAttrAccount as String: account,
        kSecUseDataProtectionKeychain as String: false,
    ]
}

func dataProtectionQuery(_ account: String, group: String?) -> [String: Any] {
    var query = fileQuery(account)
    query[kSecUseDataProtectionKeychain as String] = true
    if let group { query[kSecAttrAccessGroup as String] = group }
    return query
}

func read(_ base: [String: Any]) -> String {
    var query = base
    query[kSecReturnData as String] = true
    query[kSecMatchLimit as String] = kSecMatchLimitOne
    var out: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &out)
    guard status == errSecSuccess, let data = out as? Data else { return "read: \(describe(status))" }
    return "read OK: \(String(decoding: data, as: UTF8.self))"
}

func itemAccess(_ account: String) -> SecAccess? {
    var query = fileQuery(account)
    query[kSecReturnRef as String] = true
    var out: CFTypeRef?
    guard SecItemCopyMatching(query as CFDictionary, &out) == errSecSuccess, let out else { return nil }
    var access: SecAccess?
    SecKeychainItemCopyAccess(out as! SecKeychainItem, &access)
    return access
}

func aclList(_ access: SecAccess) -> [SecACL] {
    var list: CFArray?
    SecAccessCopyACLList(access, &list)
    return (list as? [SecACL]) ?? []
}

func aclContents(_ acl: SecACL) -> (apps: [SecTrustedApplication]?, description: String) {
    var apps: CFArray?
    var description: CFString?
    var prompt = SecKeychainPromptSelector()
    SecACLCopyContents(acl, &apps, &description, &prompt)
    return (apps as? [SecTrustedApplication], description as String? ?? "")
}

/// default: what SecItemAdd makes. strict: every authorization, encrypt
/// included, only for this app. any: every authorization for every app.
/// trust:<path>: this app and the app at <path>. only:<path>: just that app,
/// so the item's app list looks exactly like one that app made itself.
func makeAccess(_ mode: String) -> SecAccess? {
    var me: SecTrustedApplication?
    SecTrustedApplicationCreateFromPath(nil, &me)
    guard let me else { return nil }
    var trusted = [me]
    if mode.hasPrefix("trust:") {
        var other: SecTrustedApplication?
        let status = SecTrustedApplicationCreateFromPath(String(mode.dropFirst(6)), &other)
        guard status == errSecSuccess, let other else { return nil }
        trusted.append(other)
    }
    if mode.hasPrefix("only:") {
        var other: SecTrustedApplication?
        let status = SecTrustedApplicationCreateFromPath(String(mode.dropFirst(5)), &other)
        guard status == errSecSuccess, let other else { return nil }
        trusted = [other]
    }
    var access: SecAccess?
    guard SecAccessCreate(service as CFString, trusted as CFArray, &access) == errSecSuccess, let access else {
        return nil
    }
    if mode == "strict" || mode == "any" || mode.hasPrefix("only:") {
        for acl in aclList(access) {
            let auths = SecACLCopyAuthorizations(acl) as? [String] ?? []
            if auths.contains(kSecACLAuthorizationChangeACL as String) { continue }
            let apps: CFArray? = mode == "any" ? nil : trusted as CFArray
            let status = SecACLSetContents(acl, apps, service as CFString, SecKeychainPromptSelector())
            guard status == errSecSuccess else { return nil }
        }
    }
    return access
}

/// The path a trusted application entry names.
func appPath(_ app: SecTrustedApplication) -> String {
    var data: CFData?
    SecTrustedApplicationCopyData(app, &data)
    let text = String(decoding: (data as Data?) ?? Data(), as: UTF8.self)
    return URL(fileURLWithPath: text.filter { !$0.isWhitespace && $0 != "\0" }).lastPathComponent
}

func hexDecoded(_ text: String) -> String {
    var bytes: [UInt8] = []
    var index = text.startIndex
    while index < text.endIndex, let next = text.index(index, offsetBy: 2, limitedBy: text.endIndex) {
        guard let byte = UInt8(text[index..<next], radix: 16) else { return text }
        bytes.append(byte)
        index = next
    }
    guard let plist = try? PropertyListSerialization.propertyList(from: Data(bytes), format: nil) else { return text }
    return "\(plist)".split(whereSeparator: \.isWhitespace).joined(separator: " ")
}

func automationState() -> String {
    let target = NSAppleEventDescriptor(bundleIdentifier: "com.apple.systemevents")
    guard let desc = target.aeDesc else { return "?" }
    return "\(AEDeterminePermissionToAutomateTarget(desc, typeWildCard, typeWildCard, false))"
}

SecKeychainSetUserInteractionAllowed(false)

switch args.first ?? "" {
case "launch":
    finish("launched")

case "file-add":
    var query = fileQuery(arg(1))
    query[kSecValueData as String] = Data(arg(2).utf8)
    let mode = args.count > 3 ? args[3] : "default"
    if mode != "default" {
        guard let access = makeAccess(mode) else { finish("add: could not build access \(mode)") }
        query[kSecAttrAccess as String] = access
    }
    finish("add(\(mode.prefix(5))): \(describe(SecItemAdd(query as CFDictionary, nil)))")

case "file-read":
    finish(read(fileQuery(arg(1))))

case "file-update":
    let change = [kSecValueData as String: Data(arg(2).utf8)]
    finish("update: \(describe(SecItemUpdate(fileQuery(arg(1)) as CFDictionary, change as CFDictionary)))")

case "file-delete":
    finish("delete: \(describe(SecItemDelete(fileQuery(arg(1)) as CFDictionary)))")

case "file-acl":
    guard let access = itemAccess(arg(1)) else { finish("acl: no item or no access") }
    let lines = aclList(access).map { acl -> String in
        let auths = (SecACLCopyAuthorizations(acl) as? [String] ?? [])
            .map { $0.replacingOccurrences(of: "ACLAuthorization", with: "") }.sorted().joined(separator: ",")
        let contents = aclContents(acl)
        let apps = contents.apps.map { "[" + $0.map(appPath).joined(separator: ",") + "]" } ?? "ANY app"
        let note = auths.contains("Partition") ? " " + hexDecoded(contents.description) : ""
        return "  [\(auths)] -> \(apps)\(note)"
    }
    finish("acl:\n" + lines.joined(separator: "\n"))

case "spawn-tcc":
    // Another program, started as this app's child: whose grants does it get?
    let child = Process()
    let pipe = Pipe()
    child.executableURL = URL(fileURLWithPath: arg(1))
    child.arguments = ["tcc"]
    child.standardOutput = pipe
    guard (try? child.run()) != nil else { finish("spawn failed") }
    let output = pipe.fileHandleForReading.readDataToEndOfFile()
    child.waitUntilExit()
    finish("child " + String(decoding: output, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines))

case "dp-add":
    var query = dataProtectionQuery(arg(1), group: args.count > 3 ? args[3] : nil)
    query[kSecValueData as String] = Data(arg(2).utf8)
    query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    finish("dp add: \(describe(SecItemAdd(query as CFDictionary, nil)))")

case "dp-read":
    finish("dp " + read(dataProtectionQuery(arg(1), group: args.count > 2 ? args[2] : nil)))

case "dp-delete":
    let query = dataProtectionQuery(arg(1), group: args.count > 2 ? args[2] : nil)
    finish("dp delete: \(describe(SecItemDelete(query as CFDictionary)))")

case "se-permanent":
    // A Secure Enclave key kept in the Keychain (needs the data protection keychain).
    let attributes: [String: Any] = [
        kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
        kSecAttrKeySizeInBits as String: 256,
        kSecAttrTokenID as String: kSecAttrTokenIDSecureEnclave,
        kSecPrivateKeyAttrs as String: [
            kSecAttrIsPermanent as String: true,
            kSecAttrApplicationTag as String: Data(service.utf8),
        ],
    ]
    var error: Unmanaged<CFError>?
    let key = SecKeyCreateRandomKey(attributes as CFDictionary, &error)
    finish("se permanent: \(key == nil ? "failed \(CFErrorGetCode(error!.takeRetainedValue()))" : "created")")

case "se-create":
    // CryptoKit: the key blob is ours to store; only this Mac's enclave can use it.
    do {
        let flags: SecAccessControlCreateFlags =
            args.count > 2 && args[2] == "touchid" ? [.privateKeyUsage, .userPresence] : [.privateKeyUsage]
        guard let control = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly, flags, nil)
        else { finish("se create: no access control") }
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(accessControl: control)
        try key.dataRepresentation.write(to: URL(fileURLWithPath: arg(1)), options: .atomic)
        finish("se create: OK, blob \(key.dataRepresentation.count) bytes")
    } catch { finish("se create: \(error)") }

case "se-use":
    // interactionNotAllowed: a key that needs Touch ID fails instead of asking.
    do {
        let context = LAContext()
        context.interactionNotAllowed = true
        let blob = try Data(contentsOf: URL(fileURLWithPath: arg(1)))
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(
            dataRepresentation: blob, authenticationContext: context)
        let peer = P256.KeyAgreement.PrivateKey()
        let here = try key.sharedSecretFromKeyAgreement(with: peer.publicKey)
        let there = try peer.sharedSecretFromKeyAgreement(with: key.publicKey)
        finish("se use: \(here == there ? "OK" : "MISMATCH")")
    } catch {
        let nsError = error as NSError
        finish("se use: refused \(nsError.domain) \(nsError.code)")
    }

case "la":
    // Only asks whether the sheet could be shown; never shows it.
    var error: NSError?
    let context = LAContext()
    let owner = context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error)
    let touch = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error)
    finish("la: deviceOwner=\(owner) biometrics=\(touch)")

case "tcc":
    // Reads state only; never requests.
    finish(
        "tcc: mic=\(AVCaptureDevice.authorizationStatus(for: .audio).rawValue)(3=granted,0=not asked)"
            + " ax=\(AXIsProcessTrusted()) screen=\(CGPreflightScreenCaptureAccess())"
            + " automation=\(automationState())(0=granted,-1744=not asked,-600=target not running)")

default:
    finish("unknown operation")
}
