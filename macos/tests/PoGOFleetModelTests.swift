// Run with macos/test-app.sh. All requests use an in-memory URLProtocol.
import Combine
import Foundation
import os

private let testDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
private let fixtureToken = "fixture-fleet-token-only"

private struct Scenario {
    var requests: [String: Int] = [:]
    var remoteConnected = true
    var duplicate = false
    var mismatched = false
    var localUnavailable = false
    var hasWorker = false
    var syncFails = true
    var output = "first\n"
    var jobPresent = true
    var delay = false
}

private let fixture = OSAllocatedUnfairLock(initialState: Scenario())

private final class Station: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url!
        let endpoint = url.path
        let local = url.host == "127.0.0.1"
        let machine = local ? "desk" : "peer"
        let state = fixture.withLock { state in
            state.requests[machine + endpoint, default: 0] += 1
            return state
        }
        var status = 200
        var reply: [String: Any]
        let hint = state.mismatched && !local ? "mismatch" : FleetBridgeService.tokenHint(fixtureToken)
        let info: [String: Any] = [
            "machine": machine, "hostname": machine, "version": "test", "port": 8745, "token_hint": hint,
        ]
        if endpoint != "/v1/health" {
            precondition(request.value(forHTTPHeaderField: "Authorization") == "Bearer " + fixtureToken)
            precondition(!state.mismatched || local, "Do not send a token to an unpaired station")
        }

        switch endpoint {
        case "/v1/health":
            reply = info
            reply["ok"] = true
            reply["service"] = "pogo-fleet"
        case "/v1/attach":
            reply = ["ok": true, "parent_pid": Int(getpid())]
        case "/v1/detach":
            reply = ["ok": true]
        case "/v1/peers":
            if state.syncFails { status = 500 }
            reply = ["ok": status == 200]
        case "/v1/status", "/v1/refresh":
            if local && state.localUnavailable { status = 503 }
            let hosts: [[String: Any]] = ["desk", "peer"].map {
                ["name": $0, "local": $0 == machine, "hostnames": [$0], "has_ssh": true]
            }
            let devices: [[String: Any]] = ["red", "blue", "gray", "usb"].map { name in
                let remote = name == "blue"
                let connected = remote ? (!local && state.remoteConnected) : (local || (state.duplicate && name == "red"))
                return [
                    "name": name, "identifier": "id-\(name)", "platform": remote ? "ios" : "android",
                    "connected": connected, "enabled": name != "gray", "model": "fixture",
                    "connection_state": connected ? "device" : "not_attached", "unregistered": name == "usb",
                    "configured_machine": remote ? "peer" : "desk", "busy": false, "mismatched": false,
                    "operations": [String: String](),
                ]
            }
            let job: [String: Any] = [
                "id": "sample", "script": "starter.py", "title": "Plan", "args": ["--plan"], "scope": "local",
                "status": "succeeded", "started_at": 1, "ended_at": 2, "machine": machine, "target_devices": ["red"],
                "log_size": state.output.utf8.count,
            ]
            let worker: [String: Any] = ["id": "worker", "origin": "peer", "summary": "fixture", "started_at": 0]
            reply = info
            reply.merge([
                "pid": Int(Int32.max), "project_dir": testDir.path, "config_dir": testDir.path,
                "state_dir": testDir.path, "python": "fixture", "adb_path": "fixture", "adb_ready": true,
                "appium_ready": false, "configured_machines": hosts, "devices": devices, "probe_errors": [],
                "jobs": local && state.jobPresent ? [job] : [], "active_workers": local && state.hasWorker ? [worker] : [],
                "updated_at": Date().timeIntervalSince1970, "ai_backend": "off",
            ], uniquingKeysWith: { _, new in new })
        case "/v1/jobs/sample/log":
            let offset = Int(URLComponents(url: url, resolvingAgainstBaseURL: false)!.queryItems![0].value!)!
            reply = ["ok": true, "text": String(decoding: state.output.utf8.dropFirst(offset), as: UTF8.self),
                     "next_offset": state.output.utf8.count]
        case "/v1/session-logs":
            reply = ["ok": true, "logs": ["first.log", "other.log"].map { ["name": $0, "size": 50, "modified": 1] }]
        case "/v1/session-logs/first.log", "/v1/session-logs/other.log":
            reply = ["ok": true, "text": url.lastPathComponent]
        default:
            preconditionFailure("Unexpected request \(endpoint)")
        }

        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!
        let data = try! JSONSerialization.data(withJSONObject: reply)
        let send: @Sendable () -> Void = { [self] in
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        }
        if state.delay && (endpoint == "/v1/status" || endpoint.hasSuffix("/first.log")) {
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.08, execute: send)
        } else {
            send()
        }
    }
}

@main @MainActor
private struct PoGOFleetModelTests {
    static func count(_ key: String) -> Int { fixture.withLock { $0.requests[key, default: 0] } }

    static func testInput() throws {
        let arguments = try CommandArguments.split(#"--tag "new friends" --term 'test 1' --path some\ folder "" "#)
        precondition(arguments == ["--tag", "new friends", "--term", "test 1", "--path", "some folder", ""])
        precondition((try? CommandArguments.split("'unfinished")) == nil)
        precondition(FleetPolling.origin(" MAC.local/ ", port: 1234) == "http://mac.local:1234")
        precondition(FleetPolling.origin("https://mac.local", port: 1234) == "https://mac.local:443")
        for bad in ["host/path", "http://host:70000", "http://user@host", "http://host?a", "x y", ""] {
            precondition(FleetPolling.origin(bad, port: 1234) == nil)
        }
        var buffer = JobLogBuffer(id: "job")
        let huge = String(repeating: "🎁", count: JobLogBuffer.limit / 4) + "abc"
        buffer.append(huge, nextOffset: huge.utf8.count)
        precondition(buffer.isTail && buffer.text.utf8.count <= JobLogBuffer.limit)
        precondition(!buffer.text.contains("�") && buffer.text.hasSuffix("abc"))
        buffer.append("more", nextOffset: buffer.offset + 99)
        precondition(buffer.isTail && buffer.text == "more")
    }

    static func main() async throws {
        try testInput()
        let domain = "fleet-test-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: domain)!
        defer {
            defaults.removePersistentDomain(forName: domain)
            try? FileManager.default.removeItem(at: testDir)
        }
        let script = testDir.appendingPathComponent("sources/host_bridge.py")
        try FileManager.default.createDirectory(at: script.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data().write(to: script)
        defaults.set(testDir.path, forKey: "pogo.checkoutPath")
        let service = FleetBridgeService(environment: ["POGO_CONFIG_DIR": testDir.path, "POGO_STATE_DIR": testDir.path]) {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.protocolClasses = [Station.self]
            return cfg
        }
        let config = BridgeConfigFile(token: fixtureToken, port: 8745, peers: ["http://peer.local:8745"], aiBackend: "off")
        precondition(service.saveBridgeConfig(config))
        let model = PoGOFleetModel(service: service, defaults: defaults)
        await model.startLocalBridge()
        precondition(model.bridgeRunning && model.onlinePeerComputers.count == 1, model.errorBanner)
        let firstPhones = model.firstAndroidPhones
        precondition(firstPhones.map(\.name) == ["usb"])
        try service.createFirstProfiles(firstPhones)
        let savedPhones = try Data(contentsOf:service.phoneProfilesURL)
        precondition(String(decoding:savedPhones, as:UTF8.self).contains("id-usb"))
        precondition(model.firstAndroidPhones.isEmpty)
        do {
            try service.createFirstProfiles(firstPhones)
            preconditionFailure("A preexisting profile must never be replaced")
        } catch {}
        try FileManager.default.removeItem(at:service.phoneProfilesURL)
        precondition(model.selectedDeviceNames == ["red", "blue"])
        precondition(model.connectedDevices.allSatisfy { $0.roleTag == nil })
        precondition(model.resolveTargets(for: .selectableDevices()).cliDeviceArgs == ["--devices", "red", "blue"])
        precondition(model.resolveTargets(for: .sameHostPair("red", "blue")).warning != nil)
        precondition(model.resolveTargets(for: .sameHostPair("red", "red")).devices.isEmpty)
        model.setRunScope(.sshFleet)
        let sshPreview = model.resolveTargets(for: .allInScope)
        precondition(sshPreview.warning?.contains("reachable only by SSH") == true)
        precondition(model.runScope.enderConfirmation.contains("reachable only by SSH"))
        precondition(sshPreview.cliDeviceArgs.isEmpty && sshPreview.devices.map(\.name) == ["red", "blue"])
        model.setRunScope(.local)
        precondition(model.resolveTargets(for: .allInScope).devices.map(\.name) == ["red"])
        precondition(!model.runScope.enderConfirmation.contains("SSH"))
        model.setRunScope(.appFleet)
        precondition(model.resolveTargets(for: .allInScope).warning == nil)
        precondition(count("desk/v1/peers") == 1 && count("desk/v1/session-logs") == 0)
        fixture.withLock { $0.syncFails = false }
        await model.pollAllHosts()
        precondition(count("desk/v1/peers") == 2, "Retry failed peer sync")
        precondition(model.errorBanner.isEmpty, "Clear the error after a successful retry")

        var changes = 0
        let watcher = model.objectWillChange.sink { changes += 1 }
        let previous = count("desk/v1/status")
        fixture.withLock { $0.delay = true }
        await withTaskGroup(of: Void.self) { group in
            for _ in 0..<8 { group.addTask { await model.pollAllHosts() } }
        }
        precondition(count("desk/v1/status") == previous + 1, "Overlapping requests should coalesce")
        precondition(changes == 0, "Timestamp-only polls invalidated SwiftUI")
        watcher.cancel()
        fixture.withLock { $0.delay = false }
        await model.pollAllHosts(refresh: true)
        precondition(count("desk/v1/refresh") == 1 && count("peer/v1/refresh") == 1)
        precondition(count("desk/v1/jobs/sample/log") == 0)
        await model.showLiveLog(model.selectedJobID)
        precondition(model.logBuffer?.text == "first\n")
        await model.pollActiveJobLogs()
        precondition(count("desk/v1/jobs/sample/log") == 1)
        fixture.withLock { $0.output += "café\n" }
        await model.pollAllHosts()
        precondition(model.logBuffer?.text == "first\ncafé\n")
        model.hideLiveLog()
        fixture.withLock { $0.output += "hidden\n" }
        await model.pollAllHosts()
        precondition(count("desk/v1/jobs/sample/log") == 2)
        fixture.withLock { $0.jobPresent = false }
        await model.pollAllHosts()
        precondition(model.logBuffer == nil && model.selectedJobID == nil)

        model.clearSelection()
        fixture.withLock { $0.remoteConnected = false }
        await model.pollAllHosts()
        fixture.withLock { $0.remoteConnected = true }
        await model.pollAllHosts()
        precondition(model.selectedDeviceNames.isEmpty)
        model.toggleDevice("gray")
        precondition(model.selectedDeviceNames.isEmpty)
        model.selectLocalConnected()
        precondition(!model.selectedDeviceNames.contains("blue") && !model.selectedDeviceNames.contains("gray"))
        fixture.withLock { $0.duplicate = true }
        await model.pollAllHosts()
        precondition(!model.inScopeConnectedDevices.contains { $0.name == "red" })
        fixture.withLock { $0.duplicate = false; $0.mismatched = true }
        await model.pollAllHosts()
        precondition(model.onlinePeerComputers.isEmpty && model.peerComputers.last?.authMismatch == true)
        fixture.withLock { $0.mismatched = false; $0.localUnavailable = true }
        await model.pollAllHosts()
        precondition(!model.bridgeRunning && model.inScopeConnectedDevices.isEmpty)
        fixture.withLock { $0.localUnavailable = false }
        await model.pollAllHosts()
        precondition(model.bridgeRunning && model.onlinePeerComputers.count == 1)
        await model.refreshSessionLogs()
        precondition(model.selectedSessionLogName == "first.log")
        fixture.withLock { $0.delay = true }
        let late = Task { await model.readSelectedSessionLog() }
        try await Task.sleep(for: .milliseconds(10))
        model.selectSessionLog("other.log")
        await model.readSelectedSessionLog()
        await late.value
        precondition(model.selectedSessionLogText == "other.log")
        fixture.withLock { $0.delay = false; $0.hasWorker = true }
        // A worker joined after the model's last poll. The bridge must catch it.
        model.applyFleetToken("fixture-replacement-token")
        while model.changingSettings { try await Task.sleep(for: .milliseconds(5)) }
        precondition(model.bridgeRunning && model.fleetToken == fixtureToken)
        precondition(service.loadOrCreateBridgeConfig().token == fixtureToken)
        precondition(model.errorBanner.contains("workers"))
        model.detachAndShutdownUI()
        print("PASS Fleet polling, reconnects, selection, jobs, logs, input and idle-only restart")
    }
}
