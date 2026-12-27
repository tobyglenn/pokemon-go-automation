import AppKit
import CryptoKit
import Darwin
import Foundation
import os

struct BridgeError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct DiscoveredBonjourPeer: Equatable {
    let serviceName: String
    let machine: String
    let hostname: String
    let url: String
    let port: Int
    let tokenHint: String
}

/// Publishes this Mac's `_pogo-fleet._tcp` Bonjour service and discovers peer Macs running PoGO Fleet.
final class BonjourPeerMonitor: NSObject, NetServiceBrowserDelegate, NetServiceDelegate {
    private let serviceType = "_pogo-fleet._tcp."
    private var publisher: NetService?
    private var browser: NetServiceBrowser?
    private var resolving: [String: NetService] = [:]
    private var resolved: [String: DiscoveredBonjourPeer] = [:]
    private var pendingUpdate: DispatchWorkItem?
    private let onPeersChanged: ([DiscoveredBonjourPeer]) -> Void

    init(onPeersChanged: @escaping ([DiscoveredBonjourPeer]) -> Void) {
        self.onPeersChanged = onPeersChanged
        super.init()
    }

    func startAdvertising(machine: String, hostname: String, port: Int, version: String, tokenHint: String) {
        stopAdvertising()
        let serviceName = hostname.isEmpty ? "PoGO-Fleet-\(machine)" : "\(hostname)-\(machine)"
        let service = NetService(domain: "local.", type: serviceType, name: serviceName, port: Int32(port))
        let txt: [String: Data] = [
            "machine": Data(machine.utf8),
            "hostname": Data(hostname.utf8),
            "version": Data(version.utf8),
            "hint": Data(tokenHint.utf8),
        ]
        service.setTXTRecord(NetService.data(fromTXTRecord: txt))
        service.delegate = self
        service.publish()
        publisher = service
    }

    func stopAdvertising() {
        publisher?.delegate = nil
        publisher?.stop()
        publisher = nil
    }

    func startBrowsing(using next: NetServiceBrowser = NetServiceBrowser()) {
        stopBrowsing()
        next.delegate = self
        browser = next
        next.searchForServices(ofType: serviceType, inDomain: "local.")
    }

    func stopBrowsing() {
        pendingUpdate?.cancel()
        pendingUpdate = nil
        browser?.delegate = nil
        browser?.stop()
        browser = nil
        for service in resolving.values {
            service.delegate = nil
            service.stop()
        }
        resolving.removeAll()
        resolved.removeAll()
    }

    private func publishPeers() {
        // Bonjour typically resolves multiple Macs together. A single callback avoids
        // a full round of fleet probes for every individual reply.
        guard pendingUpdate == nil else { return }
        let update = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.pendingUpdate = nil
            self.onPeersChanged(self.resolved.values.sorted { $0.serviceName < $1.serviceName })
        }
        pendingUpdate = update
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(100), execute: update)
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didFind service: NetService, moreComing: Bool) {
        guard browser === self.browser else { return }
        if let previous = resolving[service.name] {
            guard previous !== service else { return }
            previous.delegate = nil
            previous.stop()
        }
        resolving[service.name] = service
        service.delegate = self
        service.resolve(withTimeout: 6.0)
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didRemove service: NetService, moreComing: Bool) {
        guard browser === self.browser else { return }
        if let pending = resolving.removeValue(forKey: service.name) {
            pending.delegate = nil
            pending.stop()
        }
        if resolved.removeValue(forKey: service.name) != nil {
            publishPeers()
        }
    }

    func netServiceDidResolveAddress(_ sender: NetService) {
        // A late callback from an old browse or a removed service must not resurrect that peer.
        guard resolving[sender.name] === sender else { return }
        resolving.removeValue(forKey: sender.name)
        sender.delegate = nil
        let txtDict: [String: String]
        if let raw = sender.txtRecordData() {
            txtDict = NetService.dictionary(fromTXTRecord: raw).mapValues {
                String(decoding: $0, as: UTF8.self)
            }
        } else {
            txtDict = [:]
        }
        let host = Self.preferredAddress(from: sender) ?? sender.hostName?.trimmingCharacters(in: CharacterSet(charactersIn: ".")) ?? ""
        guard !host.isEmpty, (1...65535).contains(sender.port) else { return }
        let peer = DiscoveredBonjourPeer(
            serviceName: sender.name,
            machine: txtDict["machine"] ?? "",
            hostname: txtDict["hostname"] ?? host,
            url: "http://\(host):\(sender.port)",
            port: sender.port,
            tokenHint: txtDict["hint"] ?? ""
        )
        guard resolved[sender.name] != peer else { return }
        resolved[sender.name] = peer
        publishPeers()
    }

    func netService(_ sender: NetService, didNotResolve errorDict: [String: NSNumber]) {
        guard resolving[sender.name] === sender else { return }
        resolving.removeValue(forKey: sender.name)
        sender.delegate = nil
    }

    private static func preferredAddress(from service: NetService) -> String? {
        guard let addresses = service.addresses else { return nil }
        for data in addresses {
            let ip: String? = data.withUnsafeBytes { raw in
                guard raw.count >= MemoryLayout<sockaddr_in>.size else { return nil }
                let sa = raw.loadUnaligned(as: sockaddr_in.self)
                if sa.sin_family == UInt8(AF_INET) {
                    var addr = sa.sin_addr
                    var buf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
                    if inet_ntop(AF_INET, &addr, &buf, socklen_t(INET_ADDRSTRLEN)) != nil {
                        let candidate = String(decoding: buf.prefix { $0 != 0 }.map(UInt8.init(bitPattern:)), as: UTF8.self)
                        if !candidate.hasPrefix("169.254.") {
                            return candidate
                        }
                    }
                }
                return nil
            }
            if let ip { return ip }
        }
        return nil
    }
}

/// A fleet endpoint is a direct connection. Never replay a command at a redirect target.
private final class BridgeSessionDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

/// Manages local checkout discovery, private bridge credentials, local bridge daemon, and authenticated HTTP requests.
final class FleetBridgeService: Sendable {
    static let defaultPort = 8795

    let configDir: URL
    let stateDir: URL
    let localTransportOnly: Bool
    let bundledWorkflows: URL?
    var checkoutPreference: String { bundledWorkflows == nil ? "pogo.checkoutPath" : "pogo.standaloneCheckout" }
    private let session: URLSession
    private let quickSession: URLSession
    private let peerHints = OSAllocatedUnfairLock(initialState: [String: String]())

    @MainActor private(set) var configurationError: String?
    private struct LocalBridge {
        let baseURL: String
        let token: String
        let pid: pid_t
        let process: Process?
    }

    @MainActor private var localBridge: LocalBridge?
    @MainActor private var exitingBridge: LocalBridge?
    @MainActor private var lifecycleRevision = 0
    @MainActor var bridgeProcess: Process? { localBridge?.process }
    @MainActor var ownsBridge: Bool { bridgeProcess != nil }
    @MainActor var attachedToBridge: Bool { localBridge != nil && !ownsBridge }
    @MainActor var localBaseURL: String? { localBridge?.baseURL }

    init(
        environment env: [String: String] = ProcessInfo.processInfo.environment,
        resources: URL? = Bundle.main.resourceURL,
        sessionConfiguration: () -> URLSessionConfiguration = { .ephemeral }
    ) {
        let workflows = resources?.appendingPathComponent("Workflows")
        bundledWorkflows = workflows.flatMap {
            FileManager.default.isReadableFile(atPath: $0.appendingPathComponent("sources/host_bridge.py").path) ? $0 : nil
        }
        let home = FileManager.default.homeDirectoryForCurrentUser
        localTransportOnly = env["POGO_FLEET_TRANSPORT"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "local"
        if let customCfg = env["POGO_CONFIG_DIR"], !customCfg.isEmpty {
            configDir = URL(fileURLWithPath: (customCfg as NSString).expandingTildeInPath)
        } else {
            configDir = home.appendingPathComponent(".config/pokemon-go-automation")
        }
        if let customState = env["POGO_STATE_DIR"], !customState.isEmpty {
            stateDir = URL(fileURLWithPath: (customState as NSString).expandingTildeInPath)
        } else {
            stateDir = home.appendingPathComponent(".local/state/pokemon-go-automation")
        }

        func makeSession(request: TimeInterval, resource: TimeInterval) -> URLSession {
            let config = sessionConfiguration()
            config.timeoutIntervalForRequest = request
            config.timeoutIntervalForResource = resource
            config.urlCache = nil
            config.urlCredentialStorage = nil
            config.httpShouldSetCookies = false
            return URLSession(configuration: config, delegate: BridgeSessionDelegate(), delegateQueue: nil)
        }
        // The host allows up to 15 s for Appium startup, in addition to connection and scan time.
        session = makeSession(request: 20, resource: 30)
        quickSession = makeSession(request: 2.5, resource: 4)
    }

    deinit {
        session.invalidateAndCancel()
        quickSession.invalidateAndCancel()
    }

    /// Matches host_bridge.token_hint. A mismatch means the peer should never receive our token.
    static func tokenHint(_ token: String) -> String {
        SHA256.hash(data: Data(token.utf8)).prefix(6).map { String(format: "%02x", $0) }.joined()
    }

    var phoneProfilesURL: URL { configDir.appendingPathComponent("pokemon-fleet.yaml") }

    func createFirstProfiles(_ phones: [DeviceSnapshot]) throws {
        guard !phones.isEmpty, phones.allSatisfy({
            $0.platform == "android" && $0.connected && $0.unregistered && !$0.busy &&
            !$0.identifier.isEmpty && !$0.identifier.contains(":") && !$0.identifier.hasPrefix("emulator-")
        }) else { throw BridgeError("Connect and authorize Android phones first.") }
        var devices = [String: Any]()
        for phone in phones {
            let model = phone.model.replacingOccurrences(of: "[^A-Za-z0-9]+", with: "-", options: .regularExpression)
            let name = (model.isEmpty ? "Android" : model) + "-" + Self.tokenHint(phone.identifier).prefix(8)
            guard devices[name] == nil else { throw BridgeError("Duplicate phone. Scan again.") }
            let operations = Dictionary(uniqueKeysWithValues: ["gifts","berries","gbl","battle","raidscan"].map { ($0, [String:String]()) })
            devices[name] = ["platform":"android", "enabled":true, "serial":phone.identifier, "operations":operations] as [String:Any]
        }
        let data = try JSONSerialization.data(withJSONObject: ["version":1, "devices":devices], options:[.prettyPrinted,.sortedKeys])
        let temp = configDir.appendingPathComponent(".new-phones-" + UUID().uuidString)
        try data.write(to: temp, options: .withoutOverwriting)
        defer { try? FileManager.default.removeItem(at:temp) }
        try FileManager.default.setAttributes([.posixPermissions:0o600], ofItemAtPath:temp.path)
        // Atomic create only. Never replace an operator's existing fleet.
        try FileManager.default.linkItem(at:temp, to:phoneProfilesURL)
    }

    var bridgeConfigURL: URL { configDir.appendingPathComponent("fleet-bridge.json") }
    var bridgeLogURL: URL { stateDir.appendingPathComponent("fleet/host-bridge.log") }
    var appVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "1.0.0"
    }

    private static func validToken(_ value: String) -> Bool {
        // Python's Bearer authentication compares ASCII strings after stripping whitespace.
        value.count >= 16 && value.utf8.allSatisfy { (32...126).contains($0) } &&
            value == value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func existingSettings() throws -> [String: Any]? {
        let data: Data
        do {
            data = try Data(contentsOf: bridgeConfigURL)
        } catch CocoaError.fileReadNoSuchFile {
            return nil
        }
        guard let settings = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw BridgeError("Invalid fleet-bridge.json. Correct the settings and reopen PoGO Fleet.")
        }
        return settings
    }

    @MainActor
    func loadOrCreateBridgeConfig() -> BridgeConfigFile {
        configurationError = nil
        do {
            if let settings = try existingSettings() {
                // Older bridges may not yet have stored peers or the AI backend. Never replace
                // a paired token just because an unrelated setting is missing or invalid.
                guard let token = settings["token"] as? String, Self.validToken(token) else {
                    throw BridgeError("Invalid fleet token in fleet-bridge.json. Check the file or use a valid token in Fleet & Setup.")
                }
                let port = settings["port"] as? Int ?? Self.defaultPort
                return BridgeConfigFile(
                    token: token, port: (1024...65535).contains(port) ? port : Self.defaultPort,
                    peers: (settings["peers"] as? [Any])?.compactMap { $0 as? String } ?? [],
                    aiBackend: settings["ai_backend"] as? String ?? "auto"
                )
            }
            var bytes = [UInt8](repeating: 0, count: 32)
            guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
                throw BridgeError("Could not generate a fleet token. Reopen PoGO Fleet to try again.")
            }
            let token = Data(bytes).base64EncodedString()
                .replacingOccurrences(of: "+", with: "-")
                .replacingOccurrences(of: "/", with: "_")
                .replacingOccurrences(of: "=", with: "")
            let created = BridgeConfigFile(token: token, port: Self.defaultPort, peers: [], aiBackend: "auto")
            try writeSettings(created, preserving: [:])
            return created
        } catch {
            configurationError = "Could not load fleet-bridge.json. \(error.localizedDescription)"
            return BridgeConfigFile(token: "", port: Self.defaultPort, peers: [], aiBackend: "auto")
        }
    }

    @MainActor @discardableResult
    func saveBridgeConfig(_ config: BridgeConfigFile) -> Bool {
        do {
            guard Self.validToken(config.token) else {
                throw BridgeError("Use a fleet token with at least 16 printable ASCII characters.")
            }
            try writeSettings(config, preserving: existingSettings() ?? [:])
            configurationError = nil
            return true
        } catch {
            configurationError = "Could not save fleet-bridge.json. \(error.localizedDescription)"
            return false
        }
    }

    private func writeSettings(_ config: BridgeConfigFile, preserving existing: [String: Any]) throws {
        let fm = FileManager.default
        try fm.createDirectory(at: configDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        var settings = existing
        settings["token"] = config.token
        settings["port"] = config.port
        settings["peers"] = config.peers
        settings["ai_backend"] = config.aiBackend
        let data = try JSONSerialization.data(withJSONObject: settings, options: [.prettyPrinted, .sortedKeys])
        // Create the private file with mode 0600 from its first byte, including during rotation.
        let tmp = configDir.appendingPathComponent(".fleet-bridge-\(UUID().uuidString).tmp")
        let fd = Darwin.open(tmp.path, O_CREAT | O_WRONLY | O_EXCL | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        defer { try? fm.removeItem(at: tmp) }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        try handle.write(contentsOf: data)
        try handle.close()
        if Darwin.rename(tmp.path, bridgeConfigURL.path) != 0 {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
    }

    func detectCheckoutPath(saved: String) -> String {
        let fm = FileManager.default
        var candidates: [String] = []
        if !saved.isEmpty { candidates.append(saved) }
        if let bundledWorkflows { candidates.append(bundledWorkflows.path) }
        if let marker = Bundle.main.url(forResource: "default-checkout", withExtension: "txt"),
           let text = try? String(contentsOf: marker, encoding: .utf8) {
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { candidates.append(trimmed) }
        }
        let home = fm.homeDirectoryForCurrentUser.path
        candidates.append("\(home)/pokemon-go-automation")
        candidates.append("\(home)/Apps/pokemon-go-automation")
        for candidate in candidates {
            let expanded = (candidate as NSString).expandingTildeInPath
            let marker = URL(fileURLWithPath: expanded).appendingPathComponent("sources/host_bridge.py").path
            if fm.fileExists(atPath: marker) {
                return expanded
            }
        }
        return saved.isEmpty ? "\(home)/pokemon-go-automation" : saved
    }

    func pythonExecutable(in checkoutPath: String) -> String {
        if let bundledWorkflows, checkoutPath == bundledWorkflows.path {
            return bundledWorkflows.deletingLastPathComponent().appendingPathComponent("Python/bin/python3").path
        }
        let fm = FileManager.default
        // The macOS developer-tools shim looks up the invoked basename. Running it as
        // "python" can open an installer dialog even when Python 3 is already installed.
        let bin = URL(fileURLWithPath: checkoutPath).appendingPathComponent(".venv/bin")
        for name in ["python3", "python"] {
            let executable = bin.appendingPathComponent(name)
            if name == "python", executable.resolvingSymlinksInPath().path == "/usr/bin/python3" { continue }
            if fm.isExecutableFile(atPath: executable.path) { return executable.path }
        }
        for fallback in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"] {
            if fm.isExecutableFile(atPath: fallback) { return fallback }
        }
        return "/usr/bin/python3"
    }

    private func validateLocalStatus(_ status: HostStatus, checkout: String, port: Int) throws -> pid_t {
        func canonical(_ path: String) -> String {
            URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().path
        }
        guard status.port == port, let pid = pid_t(exactly: status.pid), pid > 1 else {
            throw BridgeError("The local bridge returned an invalid process or port.")
        }
        guard canonical(status.projectDir) == canonical(checkout),
              canonical(status.configDir) == canonical(configDir.path),
              canonical(status.stateDir) == canonical(stateDir.path) else {
            throw BridgeError("Port \(port) belongs to a bridge using a different checkout or settings folder. Check Fleet & Setup.")
        }
        return pid
    }

    private func localStatus(baseURL: String, token: String) async throws -> HostStatus {
        let health = try await fetchHealth(baseURL: baseURL)
        guard health.tokenHint == Self.tokenHint(token) else {
            throw BridgeError("The running local bridge uses a different fleet token. Check Fleet & Setup.")
        }
        return try await fetchStatus(baseURL: baseURL, token: token, fast: true)
    }

    @MainActor
    private func checkLifecycle(_ revision: Int) throws {
        try Task.checkCancellation()
        guard lifecycleRevision == revision else { throw CancellationError() }
    }

    @MainActor
    private func waitForExit() async throws {
        guard let previous = exitingBridge else { return }
        // An attached bridge accepts /shutdown before the listener releases its port.
        let deadline = ContinuousClock.now + .seconds(5)
        while previous.process?.isRunning ?? (Darwin.kill(previous.pid, 0) == 0) {
            guard ContinuousClock.now < deadline else {
                throw BridgeError("The previous bridge is still shutting down. Try restarting it again shortly.")
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        if exitingBridge?.pid == previous.pid { exitingBridge = nil }
    }

    @MainActor
    func startLocalBridge(checkoutPath rawCheckoutPath: String, port: Int, token: String) async throws -> HostStatus {
        if let configurationError { throw BridgeError(configurationError) }
        guard Self.validToken(token), (1024...65535).contains(port) else {
            throw BridgeError("Check the fleet token and port in Fleet & Setup.")
        }
        let checkoutPath = (rawCheckoutPath as NSString).expandingTildeInPath
        lifecycleRevision += 1
        let revision = lifecycleRevision
        try await waitForExit()
        try checkLifecycle(revision)
        let baseURL = "http://127.0.0.1:\(port)"
        // A prior UI can leave a busy bridge behind. Only claim it after an authenticated
        // status from the same checkout and a successful acknowledgement of our parent PID.
        let existing: HostStatus?
        do {
            existing = try await localStatus(baseURL: baseURL, token: token)
        } catch let error as URLError where error.code == .cannotConnectToHost {
            existing = nil
        }
        try checkLifecycle(revision)
        if let existing {
            let pid = try validateLocalStatus(existing, checkout: checkoutPath, port: port)
            if localBridge?.pid == pid { return existing }
            let data = try await request(
                baseURL: baseURL, path: "/v1/attach", method: "POST", token: token,
                body: ["parent_pid": Int(getpid())], fast: true
            )
            try checkLifecycle(revision)
            guard let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  reply["ok"] as? Bool == true, reply["parent_pid"] as? Int == Int(getpid()) else {
                throw BridgeError("The running bridge did not confirm attachment.")
            }
            localBridge = LocalBridge(baseURL: baseURL, token: token, pid: pid, process: nil)
            return existing
        }

        guard bridgeProcess?.isRunning != true else {
            throw BridgeError("The existing bridge is still starting. Try again shortly.")
        }
        let proc = try await launchBridge(checkoutPath: checkoutPath, port: port)
        guard lifecycleRevision == revision else {
            if proc.isRunning { proc.interrupt() }
            throw CancellationError()
        }
        localBridge = LocalBridge(baseURL: baseURL, token: token, pid: proc.processIdentifier, process: proc)
        let deadline = ContinuousClock.now + .seconds(12)
        do {
            while proc.isRunning, ContinuousClock.now < deadline {
                try checkLifecycle(revision)
                do {
                    let status = try await localStatus(baseURL: baseURL, token: token)
                    try checkLifecycle(revision)
                    let pid = try validateLocalStatus(status, checkout: checkoutPath, port: port)
                    guard pid == proc.processIdentifier, proc.isRunning else {
                        throw BridgeError("Another process answered on fleet port \(port).")
                    }
                    return status
                } catch let error as URLError where [.cannotConnectToHost, .networkConnectionLost, .timedOut].contains(error.code) {
                    try await Task.sleep(for: .milliseconds(150))
                }
            }
            let output = (try? String(contentsOf: bridgeLogURL, encoding: .utf8))?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let detail = proc.isRunning ? "Host bridge did not respond on port \(port)." : "Host bridge exited during startup."
            let redacted = output.replacingOccurrences(of: token, with: "[redacted]")
            throw BridgeError(redacted.isEmpty ? detail : String(redacted.suffix(4096)))
        } catch {
            if bridgeProcess === proc { stopLocalBridge() }
            throw error
        }
    }

    // File access, environment preparation and launching Python run off the main actor.
    private func launchBridge(checkoutPath: String, port: Int) async throws -> Process {
        let fm = FileManager.default
        let bridgeScript = URL(fileURLWithPath: checkoutPath).appendingPathComponent("sources/host_bridge.py")
        guard fm.fileExists(atPath: bridgeScript.path) else {
            throw BridgeError("Could not find sources/host_bridge.py in \(checkoutPath). Set the checkout path in Fleet & Setup.")
        }

        let logDir = bridgeLogURL.deletingLastPathComponent()
        try fm.createDirectory(at: logDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try Data().write(to: bridgeLogURL, options: .atomic)
        try fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: bridgeLogURL.path)
        let logHandle = try FileHandle(forWritingTo: bridgeLogURL)
        defer { try? logHandle.close() }

        let py = pythonExecutable(in: checkoutPath)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: py)
        proc.currentDirectoryURL = URL(fileURLWithPath: checkoutPath)
        proc.arguments = [
            "-u", "-m", "sources.host_bridge",
            "--listen", localTransportOnly ? "127.0.0.1" : "0.0.0.0",
            "--port", String(port),
            "--parent-pid", String(getpid()),
            "--host-version", appVersion,
            "--config-file", bridgeConfigURL.path,
        ]
        var env = ProcessInfo.processInfo.environment
        if checkoutPath == bundledWorkflows?.path {
            for key in ["PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX", "VIRTUAL_ENV", "PYTHONSAFEPATH"] {
                env.removeValue(forKey: key)
            }
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONNOUSERSITE"] = "1"
        }
        let home = fm.homeDirectoryForCurrentUser.path
        let siblingSDK = URL(fileURLWithPath: checkoutPath).deletingLastPathComponent()
            .appendingPathComponent("sdk/platform-tools").path
        let pathParts = [
            siblingSDK,
            "\(home)/sdk/platform-tools",
            "\(home)/Library/Android/sdk/platform-tools",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
            env["PATH"] ?? "",
            stateDir.appendingPathComponent("android-sdk/platform-tools").path,
        ].filter { !$0.isEmpty }
        env["PATH"] = pathParts.joined(separator: ":")
        env["POGO_CONFIG_DIR"] = configDir.path
        env["POGO_STATE_DIR"] = stateDir.path
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = logHandle
        proc.standardError = logHandle

        try Task.checkCancellation()
        try proc.run()
        return proc
    }

    // applicationWillTerminate cannot await a task. Keep the last loopback request
    // bounded, and use the bridge's original token even if settings just changed.
    private func sendSyncLifecyclePost(_ bridge: LocalBridge, path: String) {
        guard peerHints.withLock({ $0[bridge.baseURL] }) == Self.tokenHint(bridge.token),
              let url = URL(string: bridge.baseURL + path) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 1.5
        req.setValue("Bearer \(bridge.token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        let sem = DispatchSemaphore(value: 0)
        let task = quickSession.dataTask(with: req) { _, _, _ in sem.signal() }
        task.resume()
        if sem.wait(timeout: .now() + 1.5) == .timedOut { task.cancel() }
    }

    /// Only used from applicationWillTerminate when the user chose to keep work running.
    @MainActor
    func detachLocalBridge(token _: String) {
        lifecycleRevision += 1
        guard let current = localBridge else { return }
        localBridge = nil
        sendSyncLifecyclePost(current, path: "/v1/detach")
    }

    /// Quit and stop is explicit. Signal only our own Process, or the previously attached bridge.
    /// A subsequent start waits asynchronously for this process to release its port.
    @MainActor
    func stopLocalBridge(token _: String = "") {
        lifecycleRevision += 1
        guard let current = localBridge else { return }
        localBridge = nil
        exitingBridge = current
        if let process = current.process {
            if process.isRunning { process.interrupt() }
        } else {
            sendSyncLifecyclePost(current, path: "/v1/shutdown")
        }
    }

    /// Settings changes must not interrupt local jobs or remote work using this Mac.
    @MainActor
    func stopLocalBridgeForRestart() async throws {
        lifecycleRevision += 1
        let revision = lifecycleRevision
        guard let current = localBridge else { return }
        if current.process?.isRunning == false {
            localBridge = nil
            return
        }
        let status = try await fetchStatus(baseURL: current.baseURL, token: current.token, fast: true)
        try checkLifecycle(revision)
        guard status.pid == Int(current.pid) else {
            throw BridgeError("The local bridge changed. Reopen PoGO Fleet to reconnect.")
        }
        guard !status.jobs.contains(where: \.isRunning), status.activeWorkers.isEmpty else {
            throw BridgeError("Wait for local automations and peer workers to finish before restarting the bridge.")
        }
        let data = try await request(
            baseURL: current.baseURL, path: "/v1/shutdown", method: "POST", token: current.token,
            body: ["if_idle": true], fast: true
        )
        try checkLifecycle(revision)
        guard let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              reply["shutting_down"] as? Bool == true else {
            throw BridgeError("The local bridge did not confirm shutdown.")
        }
        localBridge = nil
        exitingBridge = current
        try await waitForExit()
    }

    // MARK: - HTTP Helpers

    private static func pathComponent(_ value: String) throws -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/;%")
        guard !value.isEmpty, value != ".", value != "..", !value.contains("/"), !value.contains("\\"),
              let encoded = value.addingPercentEncoding(withAllowedCharacters: allowed) else {
            throw BridgeError("Invalid bridge resource name.")
        }
        return encoded
    }

    private func request(
        baseURL: String,
        path: String,
        method: String = "GET",
        token: String? = nil,
        body: [String: Any]? = nil,
        fast: Bool = false
    ) async throws -> Data {
        // The Python stream transport also requires a direct host and port, without
        // URL credentials, a path prefix, or a query. Never echo an invalid URL.
        guard let origin = URLComponents(string: baseURL),
              let scheme = origin.scheme?.lowercased(), ["http", "https"].contains(scheme),
              origin.host?.isEmpty == false, origin.user == nil, origin.password == nil,
              origin.path.isEmpty || origin.path == "/", origin.query == nil, origin.fragment == nil,
              (1...65535).contains(origin.port ?? 80),
              let url = URL(string: baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + path) else {
            throw BridgeError("Invalid bridge address. Enter a hostname and port.")
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        if let token {
            guard Self.validToken(token) else { throw BridgeError("Invalid fleet token.") }
            let hint: String
            if let observed = peerHints.withLock({ $0[baseURL] }) {
                hint = observed
            } else {
                hint = try await fetchHealth(baseURL: baseURL).tokenHint
            }
            guard hint == Self.tokenHint(token) else { throw BridgeError("unauthorized") }
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let client = fast ? quickSession : session
        let (data, response) = try await client.data(for: req)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 { throw BridgeError("unauthorized") }
        guard code == 200 else {
            if let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               var detail = dict["error"] as? String, !detail.isEmpty {
                if let token { detail = detail.replacingOccurrences(of: token, with: "[redacted]") }
                throw BridgeError(String(detail.prefix(1024)))
            }
            throw BridgeError("Bridge request failed (HTTP \(code)).")
        }
        return data
    }

    func fetchHealth(baseURL: String) async throws -> HostHealth {
        let data = try await request(baseURL: baseURL, path: "/v1/health", fast: true)
        let health = try JSONDecoder().decode(HostHealth.self, from: data)
        guard health.ok && health.service == "pogo-fleet" else {
            throw BridgeError("The service at this address is not a PoGO Fleet bridge.")
        }
        peerHints.withLock { hints in
            if hints.count >= 128, hints[baseURL] == nil { hints.removeAll(keepingCapacity: true) }
            hints[baseURL] = health.tokenHint
        }
        return health
    }

    func fetchStatus(baseURL: String, token: String, fast: Bool = false) async throws -> HostStatus {
        let data = try await request(baseURL: baseURL, path: "/v1/status", token: token, fast: fast)
        return try JSONDecoder().decode(HostStatus.self, from: data)
    }

    func refreshDevices(baseURL: String, token: String) async throws -> HostStatus {
        let data = try await request(baseURL: baseURL, path: "/v1/refresh?sync=1", method: "POST", token: token, body: [:])
        return try JSONDecoder().decode(HostStatus.self, from: data)
    }

    func syncPeers(baseURL: String, token: String, peers: [String: [String: String]]) async throws {
        _ = try await request(
            baseURL: baseURL,
            path: "/v1/peers",
            method: "POST",
            token: token,
            body: ["peers": peers],
            fast: true
        )
    }

    func startJob(
        baseURL: String,
        token: String,
        script: String,
        args: [String],
        title: String,
        scope: FleetRunScope,
        targetDevices: [String],
        peers: [String: [String: String]]
    ) async throws -> FleetJob {
        let body: [String: Any] = [
            "script": script,
            "args": args,
            "title": title,
            "scope": scope.rawValue,
            "target_devices": targetDevices,
            "peers": peers,
        ]
        let data = try await request(baseURL: baseURL, path: "/v1/jobs", method: "POST", token: token, body: body)
        let decoded = try JSONDecoder().decode(JobStartResponse.self, from: data)
        guard decoded.ok, let job = decoded.job else {
            throw BridgeError(decoded.error ?? "The bridge did not confirm the job started.")
        }
        return job
    }

    func fetchJobLog(baseURL: String, token: String, jobID: String, offset: Int) async throws -> JobLogResponse {
        let id = try Self.pathComponent(jobID)
        let data = try await request(
            baseURL: baseURL,
            path: "/v1/jobs/\(id)/log?offset=\(max(0, offset))",
            token: token,
            fast: true
        )
        let response = try JSONDecoder().decode(JobLogResponse.self, from: data)
        guard response.ok else { throw BridgeError(response.error ?? "Could not read job log.") }
        return response
    }

    func stopJob(baseURL: String, token: String, jobID: String, force: Bool = false) async throws {
        let id = try Self.pathComponent(jobID)
        _ = try await request(
            baseURL: baseURL,
            path: "/v1/jobs/\(id)/stop",
            method: "POST",
            token: token,
            body: ["force": force]
        )
    }

    func setAIBackend(baseURL: String, token: String, backend: String) async throws {
        _ = try await request(
            baseURL: baseURL,
            path: "/v1/settings",
            method: "POST",
            token: token,
            body: ["ai_backend": backend]
        )
    }

    func controlAppium(baseURL: String, token: String, start: Bool) async throws -> Bool {
        let path = start ? "/v1/appium/start" : "/v1/appium/stop"
        let data = try await request(baseURL: baseURL, path: path, method: "POST", token: token, body: [:])
        guard let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              dict["ok"] as? Bool == true, let ready = dict["appium_ready"] as? Bool else {
            throw BridgeError("The bridge did not confirm the Appium state.")
        }
        return ready
    }

    func listSessionLogs(baseURL: String, token: String) async throws -> [SessionLogEntry] {
        let data = try await request(baseURL: baseURL, path: "/v1/session-logs", token: token)
        return try JSONDecoder().decode(SessionLogsListResponse.self, from: data).logs
    }

    func readSessionLog(baseURL: String, token: String, filename: String) async throws -> String {
        let encoded = try Self.pathComponent(filename)
        let data = try await request(baseURL: baseURL, path: "/v1/session-logs/\(encoded)", token: token)
        let res = try JSONDecoder().decode(SessionLogContentResponse.self, from: data)
        guard res.ok, let text = res.text else { throw BridgeError(res.error ?? "Could not read session log.") }
        return text
    }
}
