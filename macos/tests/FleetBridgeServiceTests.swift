// Compile alongside macos/{FleetBridgeService,PoGOFleetModels}.swift with swiftc -parse-as-library.
// All HTTP is handled in memory. The only files used live under a new temporary folder.
import Foundation

private let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
private let token = "fixture-fleet-token-only"
private let hint = "127c20a239de"  // host_bridge.token_hint for the fixture token

private final class BrowserFixture: NetServiceBrowser {
    override func searchForServices(ofType type: String, inDomain domainString: String) {}
    override func stop() {}
}

private final class PeerFixture: NetService {
    override func resolve(withTimeout timeout: TimeInterval) {}
    override func stop() {}
    override var hostName: String? { "\(name).local." }
    override var addresses: [Data]? { [Data([0, 1])] }  // Short records must fall back to hostname.
}

private final class BridgeFixture: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url!
        let port = url.port!
        let auth = request.value(forHTTPHeaderField: "Authorization")
        let result: [String: Any]
        var code = 200
        if url.path == "/v1/health" {
            precondition(auth == nil)
            result = [
                "ok": true, "service": "pogo-fleet", "machine": "fixture", "hostname": "fixture.local",
                "version": "1.0", "port": port, "token_hint": port == 8801 ? "different" : hint,
            ]
        } else {
            precondition(port != 8801, "The token was sent to an unpaired peer")
            precondition(auth == "Bearer " + token, "The request did not use the original pairing token")
            switch url.path {
            case "/v1/status":
                let worker: [String: Any] = ["id": "test", "origin": "peer", "summary": "test", "started_at": 0]
                result = [
                    "machine": "fixture", "hostname": "fixture.local", "version": "1.0", "port": port,
                    "pid": Int(Int32.max), "project_dir": root.path, "python": "fixture",
                    "config_dir": root.path, "state_dir": root.path, "configured_machines": [],
                    "adb_path": "", "adb_ready": false, "appium_ready": false,
                    "devices": [], "jobs": [], "active_workers": port == 8803 ? [worker] : [],
                    "probe_errors": [], "token_hint": hint, "updated_at": 0,
                ]
            case "/v1/attach":
                if port == 8802 { code = 409 }
                result = ["ok": code == 200, "parent_pid": port == 8804 ? 1 : Int(getpid())]
            case "/v1/detach":
                result = ["ok": true, "detached": true]
            case "/v1/shutdown":
                precondition(port != 8803, "Stopping this bridge would interrupt an active worker")
                if port == 8805 {
                    code = 409
                    result = ["ok": false, "error": "A worker joined during shutdown"]
                } else {
                    result = ["ok": true, "shutting_down": true]
                }
            case "/v1/appium/start":
                result = ["ok": true] // malformed success must not be presented as running
            case "/v1/appium/stop":
                result = ["ok": false, "error": "fixture error " + token]
                code = 409
            case "/v1/session-logs/café #1; 50%.log":
                precondition(url.path(percentEncoded: true).hasSuffix("caf%C3%A9%20%231%3B%2050%25.log"))
                result = ["ok": true, "text": "fixture log"]
            default:
                preconditionFailure("Unexpected request")
            }
        }
        let response = HTTPURLResponse(url: url, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: result))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@main
private struct FleetBridgeServiceTests {
    @MainActor
    static func testBonjour() async throws {
        let browser = BrowserFixture()
        var updates: [[DiscoveredBonjourPeer]] = []
        let monitor = BonjourPeerMonitor { updates.append($0) }
        monitor.startBrowsing(using: browser)
        let peers = ["charlie", "bravo", "alpha"].map {
            PeerFixture(domain: "local.", type: "_pogo-fleet._tcp.", name: $0, port: 8800)
        }
        for peer in peers {
            monitor.netServiceBrowser(browser, didFind: peer, moreComing: true)
            if peer.name == "charlie" {
                monitor.netServiceBrowser(browser, didRemove: peer, moreComing: false)
            }
            monitor.netServiceDidResolveAddress(peer)
        }
        try await Task.sleep(for: .milliseconds(200))
        precondition(updates.count == 1)
        precondition(updates[0].map(\.url) == ["http://alpha.local:8800", "http://bravo.local:8800"])
        monitor.netServiceBrowser(browser, didRemove: peers[1], moreComing: false)
        monitor.stopBrowsing()
        try await Task.sleep(for: .milliseconds(200))
        precondition(updates.count == 1, "A callback arrived after browsing stopped")
    }

    @MainActor
    static func main() async throws {
        try await testBonjour()
        defer { try? FileManager.default.removeItem(at: root) }
        let service = FleetBridgeService(environment: ["POGO_CONFIG_DIR": root.path, "POGO_STATE_DIR": root.path]) {
            let config = URLSessionConfiguration.ephemeral
            config.protocolClasses = [BridgeFixture.self]
            return config
        }
        precondition(service.configDir.path == root.path)
        let created = service.loadOrCreateBridgeConfig()
        precondition(created.token.count > 16 && service.loadOrCreateBridgeConfig().token == created.token)
        let attrs = try FileManager.default.attributesOfItem(atPath: service.bridgeConfigURL.path)
        precondition((attrs[.posixPermissions] as? NSNumber)?.intValue == 0o600)

        let bin = root.appendingPathComponent(".venv/bin")
        try FileManager.default.createDirectory(at: bin, withIntermediateDirectories: true)
        for name in ["python", "python3"] {
            try FileManager.default.createSymbolicLink(
                at: bin.appendingPathComponent(name), withDestinationURL: URL(fileURLWithPath: "/usr/bin/python3")
            )
        }
        precondition(service.pythonExecutable(in: root.path) == bin.appendingPathComponent("python3").path)
        let resources = root.appendingPathComponent("Example App.app/Contents/Resources")
        let workflows = resources.appendingPathComponent("Workflows")
        let bridge = workflows.appendingPathComponent("sources/host_bridge.py")
        try FileManager.default.createDirectory(at: bridge.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data().write(to: bridge)
        let packaged = FleetBridgeService(resources: resources)
        precondition(packaged.checkoutPreference != service.checkoutPreference)
        precondition(packaged.detectCheckoutPath(saved: "/missing") == workflows.path)
        precondition(packaged.pythonExecutable(in: workflows.path) == resources.appendingPathComponent("Python/bin/python3").path)
        precondition(packaged.pythonExecutable(in: root.path) == bin.appendingPathComponent("python3").path)

        let invalid = Data("invalid JSON".utf8)
        try invalid.write(to: service.bridgeConfigURL)
        precondition(service.loadOrCreateBridgeConfig().token.isEmpty && service.configurationError != nil)
        precondition(!service.saveBridgeConfig(created))
        let unchanged = try Data(contentsOf: service.bridgeConfigURL)
        precondition(unchanged == invalid)

        let legacy: [String: Any] = ["token": token, "port": 8800, "future_setting": true]
        try JSONSerialization.data(withJSONObject: legacy).write(to: service.bridgeConfigURL)
        var config = service.loadOrCreateBridgeConfig()
        precondition(config.token == token && config.port == 8800 && config.peers.isEmpty)
        config.peers = ["http://peer.invalid:8800"]
        precondition(service.saveBridgeConfig(config))
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: service.bridgeConfigURL)) as? [String: Any]
        precondition(saved?["future_setting"] as? Bool == true)
        precondition(service.loadOrCreateBridgeConfig().peers == config.peers)
        precondition(FleetBridgeService.tokenHint(token) == hint)

        func expectFailure(_ operation: () async throws -> Void) async {
            do {
                try await operation()
                preconditionFailure("Expected failure")
            } catch {
                precondition(!error.localizedDescription.contains(token))
            }
        }

        let canceled = Task { try await service.startLocalBridge(checkoutPath: root.path, port: 8800, token: token) }
        canceled.cancel()
        await expectFailure { _ = try await canceled.value }
        for port in [8801, 8802, 8804] {
            await expectFailure {
                _ = try await service.startLocalBridge(checkoutPath: root.path, port: port, token: token)
            }
            precondition(!service.attachedToBridge && service.localBaseURL == nil)
        }
        let mismatched = "http://127.0.0.1:8801"
        _ = try await service.fetchHealth(baseURL: mismatched)
        await expectFailure { _ = try await service.fetchStatus(baseURL: mismatched, token: token) }
        await expectFailure {
            _ = try await service.startLocalBridge(checkoutPath: root.path + "/wrong", port: 8800, token: token)
        }
        for port in [8803, 8805] {
            _ = try await service.startLocalBridge(checkoutPath: root.path, port: port, token: token)
            await expectFailure { try await service.stopLocalBridgeForRestart() }
            precondition(service.attachedToBridge && !service.ownsBridge)
            service.detachLocalBridge(token: "a-different-token-after-editing")
            precondition(service.localBaseURL == nil)
        }

        _ = try await service.startLocalBridge(checkoutPath: root.path, port: 8800, token: token)
        let url = "http://127.0.0.1:8800"
        let text = try await service.readSessionLog(baseURL: url, token: token, filename: "café #1; 50%.log")
        precondition(text == "fixture log")
        await expectFailure { _ = try await service.readSessionLog(baseURL: url, token: token, filename: "../other.log") }
        await expectFailure { try await service.stopJob(baseURL: url, token: token, jobID: "../other") }
        var userInfo = URLComponents(string: url)!
        userInfo.user = "user"
        userInfo.password = token
        let userInfoURL = userInfo.string!
        await expectFailure { _ = try await service.fetchHealth(baseURL: userInfoURL) }
        for start in [true, false] {
            await expectFailure {
                _ = try await service.controlAppium(baseURL: url, token: token, start: start)
            }
        }
        try await service.stopLocalBridgeForRestart()
        precondition(!service.attachedToBridge && service.localBaseURL == nil)
        print("PASS  Bonjour, private config, pairing, checkout identity, attach/detach, active workers, logs and HTTP errors")
    }
}
