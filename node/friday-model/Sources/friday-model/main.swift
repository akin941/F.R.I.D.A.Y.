import Foundation
import ModelCore

// friday-model check   prints whether the on-device model can be used (JSON)
// friday-model serve   serves it on 127.0.0.1:$FRIDAY_MODEL_PORT
//
// Started by `make friday` only (deploy/host/friday_model.py). The token comes in
// the environment, never on the command line.

setvbuf(stdout, nil, _IOLBF, 0)

func fail(_ message: String) -> Never {
    print("friday-model: \(message)")
    exit(2)
}

switch CommandLine.arguments.dropFirst().first {
case "check":
    let json = try JSONSerialization.data(withJSONObject: AppleModel().report, options: .sortedKeys)
    print(String(decoding: json, as: UTF8.self))
case "serve":
    let environment = ProcessInfo.processInfo.environment
    let token = environment["FRIDAY_MODEL_TOKEN"] ?? ""
    unsetenv("FRIDAY_MODEL_TOKEN")
    guard token.utf8.count >= 32, token.utf8.allSatisfy({ $0 > 0x20 && $0 < 0x7f }) else {
        fail("no usable token")
    }
    guard let port = UInt16(environment["FRIDAY_MODEL_PORT"] ?? ""), port >= 1024 else {
        fail("no usable port")
    }
    do {
        let server = try Server(port: port, token: token, model: AppleModel()) { line in
            print("\(Date().ISO8601Format()) \(line)")
        }
        print("\(Date().ISO8601Format()) listening on 127.0.0.1:\(server.port)")
        server.run()
    } catch {
        fail("cannot listen on 127.0.0.1:\(port)")
    }
default:
    fail("use: friday-model check | serve")
}
