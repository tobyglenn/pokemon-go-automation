import AppKit
import Foundation
import SwiftUI

struct TrackedJob: Identifiable, Equatable {
    var job: FleetJob
    let hostURL: String
    let hostLabel: String
    var id: String { "\(job.machine)::\(job.id)" }
}

/// Only the visible job needs an in-memory copy. Offsets are bridge byte
/// positions, independent of the amount of text retained for the console.
struct JobLogBuffer: Equatable {
    static let limit = 2 * 1024 * 1024
    let id: String
    private(set) var text = ""
    private(set) var offset = 0
    private(set) var isTail = false

    mutating func append(_ chunk: String, nextOffset: Int) {
        if nextOffset < offset || nextOffset - offset > chunk.utf8.count {
            text = ""
            isTail = nextOffset > chunk.utf8.count
        }
        text.append(chunk)
        offset = nextOffset
        if text.utf8.count > Self.limit {
            let bytes = text.utf8.suffix(Self.limit * 3 / 4).drop(while: { $0 & 0xc0 == 0x80 })
            text = String(decoding: bytes, as: UTF8.self)
            isTail = true
        }
    }
}

@MainActor
final class PoGOFleetModel: ObservableObject {
    let service: FleetBridgeService
    private let defaults: UserDefaults
    private var bonjour: BonjourPeerMonitor?

    @Published private(set) var checkoutPath: String
    @Published private(set) var bridgePort: Int
    @Published private(set) var fleetToken: String
    @Published private(set) var savedPeerURLs: [String]
    @Published private(set) var aiBackend: String = "auto"
    @Published private(set) var runScope: FleetRunScope = .appFleet

    @Published private(set) var bridgeRunning = false
    @Published private(set) var startingBridge = false
    @Published private(set) var refreshing = false
    @Published private(set) var localStatus: HostStatus?
    @Published private(set) var peerComputers: [PeerComputer] = []
    @Published private(set) var allDevices: [FleetDevice] = []
    @Published private(set) var selectedDeviceNames: Set<String> = []
    @Published private(set) var trackedJobs: [TrackedJob] = []
    @Published var selectedJobID: String?
    @Published private(set) var logBuffer: JobLogBuffer?
    @Published private(set) var logError = ""
    private var visibleLogID: String?
    private var fetchingLogIDs: Set<String> = []

    @Published private(set) var sessionLogs: [SessionLogEntry] = []
    @Published var selectedSessionLogName: String?
    @Published private(set) var selectedSessionLogText: String = ""
    @Published private(set) var sessionLogError = ""
    private var sessionListRevision = 0
    private var sessionReadRevision = 0

    @Published var notice: String = ""
    @Published var errorBanner: String = ""
    @Published var busyAction: String?
    @Published private(set) var changingSettings = false
    private var pendingLaunches = 0
    private var explicitSelection: [String: String]?
    private var bonjourPeers: [DiscoveredBonjourPeer] = []
    private var pollTask: Task<Void, Never>?
    private var pendingPoll: Task<Void, Never>?
    private var followUpNeeded = false
    private var scanRequested = false
    private var bridgeRevision = 0
    private var failedEndpoints: [String: ContinuousClock.Instant] = [:]
    private var lastSyncedPeerPayload: [String: [String: String]]?
    private var lastConnectionError: String?
    private var lastSyncError: String?

    init(service: FleetBridgeService = FleetBridgeService(), defaults: UserDefaults = .standard) {
        self.service = service
        self.defaults = defaults
        let cfg = service.loadOrCreateBridgeConfig()
        let savedPath = defaults.string(forKey: service.checkoutPreference) ?? ""
        checkoutPath = service.detectCheckoutPath(saved: savedPath)
        bridgePort = cfg.port
        fleetToken = cfg.token
        savedPeerURLs = cfg.peers
        aiBackend = cfg.aiBackend ?? "auto"
        if service.localTransportOnly {
            runScope = .local
        } else if let rawScope = defaults.string(forKey: "pogo.runScope"),
           let parsed = FleetRunScope(rawValue: rawScope) {
            runScope = parsed
        }
        if let issue = service.configurationError { errorBanner = issue }
    }

    var localBaseURL: String { "http://127.0.0.1:\(bridgePort)" }
    var connectedDevices: [FleetDevice] { allDevices.filter(\.connected) }
    var offlineDevices: [FleetDevice] { allDevices.filter { !$0.connected } }
    var inScopeConnectedDevices: [FleetDevice] {
        allDevices.filter { $0.canTarget && (runScope != .local || $0.isOnLocalMac) }
    }
    var activeRunningJobs: [TrackedJob] { trackedJobs.filter { $0.job.isRunning } }
    var localRunningJobs: [TrackedJob] { activeRunningJobs.filter { $0.hostURL == localBaseURL } }
    var hasPendingLaunch: Bool { pendingLaunches > 0 }
    var onlinePeerComputers: [PeerComputer] {
        peerComputers.filter { !$0.isLocal && $0.online && !$0.authMismatch }
    }

    func startOnLaunch() {
        guard pollTask == nil else { return }
        if !service.localTransportOnly {
            bonjour = BonjourPeerMonitor { [weak self] peers in
                Task { @MainActor in
                    guard let self, self.bonjourPeers != peers else { return }
                    self.bonjourPeers = peers
                    self.failedEndpoints.removeAll()
                    await self.pollAllHosts(afterChange: true)
                }
            }
            bonjour?.startBrowsing()
        }
        pollTask = Task { [weak self] in
            await self?.startLocalBridge()
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(2.5)) } catch { return }
                guard let self else { return }
                await self.pollAllHosts()
            }
        }
    }

    private func invalidateRequests() {
        bridgeRevision += 1
        pendingPoll?.cancel()
        pendingPoll = nil
        followUpNeeded = false
        scanRequested = false
        refreshing = false
        failedEndpoints.removeAll()
        lastSyncedPeerPayload = nil
        sessionListRevision += 1
        sessionReadRevision += 1
    }

    private func stopMonitoring() {
        pollTask?.cancel()
        pollTask = nil
        invalidateRequests()
        bonjour?.stopAdvertising()
        bonjour?.stopBrowsing()
        bonjour = nil
    }

    func shutdown() {
        stopMonitoring()
        service.stopLocalBridge(token: fleetToken)
    }

    func detachAndShutdownUI() {
        stopMonitoring()
        service.detachLocalBridge(token: fleetToken)
    }

    func startLocalBridge() async {
        guard !startingBridge, !bridgeRunning else { return }
        startingBridge = true
        errorBanner = ""
        invalidateRequests()
        let revision = bridgeRevision
        defer { startingBridge = false }
        do {
            let status = try await service.startLocalBridge(
                checkoutPath: checkoutPath, port: bridgePort, token: fleetToken
            )
            guard revision == bridgeRevision, !Task.isCancelled else { return }
            bridgeRunning = true
            // A bundled runtime moves when the user drags the app out of the disk image.
            if checkoutPath == service.bundledWorkflows?.path {
                defaults.removeObject(forKey: service.checkoutPreference)
            } else {
                defaults.set(checkoutPath, forKey: service.checkoutPreference)
            }
            bonjour?.startAdvertising(
                machine: status.machine, hostname: status.hostname,
                port: status.port, version: status.version, tokenHint: status.tokenHint ?? ""
            )
            // An attachment already returns a complete status. Don't fetch it twice.
            await pollAllHosts(initial: status)
        } catch {
            guard revision == bridgeRevision else { return }
            bridgeRunning = false
            errorBanner = error.localizedDescription
        }
    }

    @Published private(set) var installingAndroidTools = false

    var firstAndroidPhones: [DeviceSnapshot] {
        guard !FileManager.default.fileExists(atPath:service.phoneProfilesURL.path),
              ProcessInfo.processInfo.environment["POGO_FLEET_CONFIG"] == nil else { return [] }
        return localStatus?.devices.filter {
            $0.connected && $0.unregistered && !$0.busy && $0.platform == "android" &&
            !$0.identifier.contains(":") && !$0.identifier.hasPrefix("emulator-") && !$0.identifier.contains("._adb-tls-")
        } ?? []
    }

    func downloadAndroidTools() {
        guard !installingAndroidTools else { return }
        installingAndroidTools = true
        let python = service.pythonExecutable(in: checkoutPath)
        let folder = checkoutPath
        let state = service.stateDir.path
        let config = service.configDir.path
        Task {
            defer { installingAndroidTools = false }
            do {
                try await Task.detached(priority: .userInitiated) {
                    let task = Process()
                    task.executableURL = URL(fileURLWithPath: python)
                    task.currentDirectoryURL = URL(fileURLWithPath: folder)
                    task.arguments = ["-B", "-s", "-c", "from sources.platform_tools import ensure_adb; ensure_adb()"]
                    var environment = ProcessInfo.processInfo.environment
                    for key in ["PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH", "VIRTUAL_ENV"] {
                        environment.removeValue(forKey: key)
                    }
                    environment["POGO_STATE_DIR"] = state
                    environment["POGO_CONFIG_DIR"] = config
                    task.environment = environment
                    task.standardInput = FileHandle.nullDevice
                    task.standardOutput = FileHandle.nullDevice
                    task.standardError = FileHandle.nullDevice
                    try task.run()
                    task.waitUntilExit()
                    guard task.terminationStatus == 0 else {
                        throw NSError(domain: "PoGOFleet", code: 1, userInfo: [
                            NSLocalizedDescriptionKey: "Android tools could not be downloaded or verified. Check your connection and try again."
                        ])
                    }
                }.value
                errorBanner = ""
                notice = "Android tools ready. Connect your phone and allow USB debugging."
                refreshNow()
            } catch {
                errorBanner = error.localizedDescription
            }
        }
    }

    func refreshNow() {
        guard !refreshing, bridgeRunning, !changingSettings else { return }
        refreshing = true
        Task {
            defer { refreshing = false }
            await pollAllHosts(refresh: true)
        }
    }

    /// The timer, Bonjour, app activation and command completions can overlap.
    /// Share a poll, but run once more after a mutation or explicit rescan.
    func pollAllHosts(afterChange: Bool = false, refresh: Bool = false, initial: HostStatus? = nil) async {
        guard !Task.isCancelled, !changingSettings || initial != nil,
              bridgeRunning || (!startingBridge && service.localBaseURL != nil) else { return }
        if let pendingPoll {
            followUpNeeded = followUpNeeded || afterChange || refresh
            scanRequested = scanRequested || refresh
            await pendingPoll.value
            return
        }
        let revision = bridgeRevision
        let poll = Task { [weak self] in
            guard let self else { return }
            var seed = initial
            var scan = refresh || self.scanRequested
            repeat {
                self.followUpNeeded = false
                self.scanRequested = false
                await self.collectStatus(initial: seed, refresh: scan)
                guard !Task.isCancelled, revision == self.bridgeRevision else { return }
                seed = nil
                scan = self.scanRequested
            } while self.followUpNeeded
            self.pendingPoll = nil
        }
        pendingPoll = poll
        await poll.value
    }

    private func readLocal(initial: HostStatus?, refresh: Bool) async throws -> HostStatus {
        if let initial, initial.updatedAt > 0 { return initial }
        // The newly launched bridge can answer before the first USB survey has
        // finished. Join its scan instead of showing "no phones" for a poll cycle.
        if initial != nil { return try await service.refreshDevices(baseURL: localBaseURL, token: fleetToken) }
        if refresh { return try await service.refreshDevices(baseURL: localBaseURL, token: fleetToken) }
        return try await service.fetchStatus(baseURL: localBaseURL, token: fleetToken, fast: true)
    }

    private func collectStatus(initial: HostStatus?, refresh: Bool) async {
        let prior = initial ?? localStatus
        let now = ContinuousClock.now
        let candidates: [FleetPolling.Endpoint] = service.localTransportOnly ? [] : prior.map {
            FleetPolling.candidates(local: $0, bonjour: bonjourPeers, saved: savedPeerURLs)
        } ?? []
        let endpoints = candidates.filter { endpoint in
            refresh || (failedEndpoints[endpoint.url] ?? now) <= now
        }
        let refreshURLs = refresh ? Set(onlinePeerComputers.map(\.url)) : []
        async let peers = FleetPolling.probe(endpoints, service: service, token: fleetToken, refreshURLs: refreshURLs)
        let local: HostStatus
        do {
            local = try await readLocal(initial: initial, refresh: refresh)
            guard !Task.isCancelled else { return }
            if let prior, prior.pid != local.pid {
                throw BridgeError("The bridge process changed. Start the bridge again to reconnect.")
            }
        } catch {
            guard !Task.isCancelled else { return }
            let failure = "Local bridge: \(error.localizedDescription)"
            if errorBanner != failure { errorBanner = failure }
            lastConnectionError = failure
            if bridgeRunning {
                bridgeRunning = false
                peerComputers = []
                allDevices = []
                selectedDeviceNames = []
                bonjour?.stopAdvertising()
            }
            return
        }
        if !bridgeRunning {
            bridgeRunning = true
            bonjour?.startAdvertising(machine: local.machine, hostname: local.hostname, port: local.port,
                                      version: local.version, tokenHint: local.tokenHint ?? "")
        }
        if errorBanner == lastConnectionError { errorBanner = "" }
        lastConnectionError = nil
        // Publish the first local snapshot immediately, even if a peer is asleep.
        if localStatus == nil && !endpoints.isEmpty { applySnapshot(local, results: []) }
        let results = await peers
        guard !Task.isCancelled else { return }
        let currentURLs = Set(candidates.map(\.url))
        failedEndpoints = failedEndpoints.filter { $0.value > now && currentURLs.contains($0.key) }
        for hit in results {
            if hit.health == nil {
                failedEndpoints[hit.endpoint.url] = .now + .seconds(15)
            } else {
                failedEndpoints.removeValue(forKey: hit.endpoint.url)
            }
        }
        applySnapshot(local, results: results)
        if refresh, let problem = results.first(where: { refreshURLs.contains($0.endpoint.url) && $0.status == nil }) {
            errorBanner = "Could not scan \(problem.endpoint.expectedMachine ?? "a peer"): \(problem.error ?? "offline")"
        }
        let payload = peersForBridge()
        if !service.localTransportOnly, payload != lastSyncedPeerPayload {
            do {
                try await service.syncPeers(baseURL: localBaseURL, token: fleetToken, peers: payload)
                guard !Task.isCancelled else { return }
                lastSyncedPeerPayload = payload
                if errorBanner == lastSyncError { errorBanner = "" }
                lastSyncError = nil
            } catch {
                guard !Task.isCancelled else { return }
                let message = "Could not sync fleet stations: \(error.localizedDescription)"
                lastSyncError = message
                if errorBanner != message { errorBanner = message }
            }
        }
        await pollActiveJobLogs()
    }

    private func peersForBridge() -> [String: [String: String]] {
        Dictionary(uniqueKeysWithValues: onlinePeerComputers.map {
            ($0.machine, ["url": $0.url, "hostname": $0.hostname])
        })
    }

    private func applySnapshot(_ local: HostStatus, results: [FleetPolling.Result]) {
        let (computers, statuses) = FleetPolling.stations(local: local, localURL: localBaseURL, results: results)
        // A scan timestamp alone has no visible effect. Avoid invalidating every SwiftUI page.
        var previous = localStatus
        previous?.updatedAt = local.updatedAt
        if previous != local { localStatus = local }
        if let backend = local.aiBackend, backend != aiBackend, !changingSettings { aiBackend = backend }
        if peerComputers != computers { peerComputers = computers }
        mergeDevices(local: local, peers: statuses)
        mergeJobs(local: local, peers: computers, peerStatuses: statuses)
    }

    private func mergeDevices(local: HostStatus, peers: [String: HostStatus]) {
        let roles = local.roles ?? .empty
        let configured = Set(local.configuredMachines.map(\.name))
        let registry = Dictionary(local.devices.map { ($0.name, $0) }, uniquingKeysWith: { first, _ in first })
        var byName: [String: FleetDevice] = [:]
        var namesByIdentifier: [String: String] = [:]

        func roleLabel(for name: String) -> String? {
            var tags: [String] = []
            if let receiver = roles.receiver, !receiver.isEmpty,
               (roles.aliases[name] ?? name) == (roles.aliases[receiver] ?? receiver) {
                tags.append("Receiver")
            }
            if roles.homeDevice == name { tags.append("HOME") }
            return tags.isEmpty ? nil : tags.joined(separator: " · ")
        }

        func ingest(_ host: HostStatus, isLocal: Bool) {
            for snap in host.devices {
                if let existing = byName[snap.name] {
                    if !snap.connected { continue }
                    if existing.connected {
                        byName[snap.name]?.routingIssue = "Multiple connections reported for the same name. Check cable ownership."
                        continue
                    }
                }
                var issue: String?
                if snap.connected {
                    if !isLocal && !configured.contains(host.machine) {
                        issue = "Add this station to the fleet configuration to run workflows here."
                    } else if !isLocal && !snap.unregistered && registry[snap.name]?.identifier != snap.identifier {
                        issue = "Device configuration differs between Macs."
                    } else if snap.identifier.isEmpty || snap.name.isEmpty || snap.name == "all" || snap.name.hasPrefix("-") {
                        issue = "Check the device name and identifier in the fleet configuration."
                    } else if let other = namesByIdentifier[snap.identifier], other != snap.name {
                        issue = "Multiple names refer to the same phone. Check the fleet configuration."
                        byName[other]?.routingIssue = issue
                    }
                    namesByIdentifier[snap.identifier] = snap.name
                }
                byName[snap.name] = FleetDevice(
                    name: snap.name, platform: snap.platform, identifier: snap.identifier,
                    enabled: snap.enabled && (registry[snap.name]?.enabled ?? true),
                    connected: snap.connected, connectionState: snap.connectionState,
                    model: snap.model, configuredMachine: snap.configuredMachine,
                    attachedMachine: snap.connected ? host.machine : nil,
                    attachedHostname: snap.connected ? host.hostname : nil,
                    isOnLocalMac: snap.connected && isLocal, mismatched: snap.mismatched,
                    busy: snap.busy, lockHolder: snap.lockHolder, unregistered: snap.unregistered,
                    roleTag: roleLabel(for: snap.name), operations: snap.operations, routingIssue: issue
                )
            }
        }

        ingest(local, isLocal: true)
        for name in peers.keys.sorted() {
            if let peer = peers[name] { ingest(peer, isLocal: false) }
        }
        let merged = byName.values.sorted { lhs, rhs in
            if lhs.connected != rhs.connected { return lhs.connected }
            if lhs.isOnLocalMac != rhs.isOnLocalMac { return lhs.isOnLocalMac }
            return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
        }
        if allDevices != merged { allDevices = merged }

        // Respect Clear, manual subsets and disconnected/reconnected phones. A
        // replacement with the same alias does not inherit an explicit choice.
        let selected = Set(merged.filter { device in
            guard device.canTarget else { return false }
            if let explicitSelection { return explicitSelection[device.name] == device.identifier }
            return !device.unregistered
        }.map(\.name))
        if selected != selectedDeviceNames { selectedDeviceNames = selected }
    }

    private func mergeJobs(local: HostStatus, peers: [PeerComputer], peerStatuses: [String: HostStatus]) {
        var combined = local.jobs.map { TrackedJob(job: $0, hostURL: localBaseURL, hostLabel: local.hostname) }
        for peer in peers where !peer.isLocal && peer.online && !peer.authMismatch {
            if let st = peerStatuses[peer.machine] {
                combined.append(contentsOf: st.jobs.map { TrackedJob(job: $0, hostURL: peer.url, hostLabel: st.hostname) })
            }
        }
        combined.sort {
            $0.job.startedAt == $1.job.startedAt ? $0.id < $1.id : $0.job.startedAt > $1.job.startedAt
        }
        if trackedJobs != combined { trackedJobs = combined }
        if !combined.contains(where: { $0.id == selectedJobID }), selectedJobID != combined.first?.id {
            selectedJobID = combined.first?.id
        }
        if let buffer = logBuffer, !combined.contains(where: { $0.id == buffer.id }) {
            logBuffer = nil
        }
    }

    func showLiveLog(_ id: String?) async {
        visibleLogID = id
        if logBuffer?.id != id { logBuffer = nil }
        if !logError.isEmpty { logError = "" }
        await pollActiveJobLogs()
    }

    func hideLiveLog() { visibleLogID = nil }

    func pollActiveJobLogs() async {
        guard let id = visibleLogID, id == selectedJobID, bridgeRunning, !Task.isCancelled,
              let tracked = trackedJobs.first(where: { $0.id == id }),
              !fetchingLogIDs.contains(id) else { return }
        var buffer = logBuffer.flatMap { $0.id == id ? $0 : nil } ?? JobLogBuffer(id: id)
        if buffer.offset > tracked.job.logSize { buffer = JobLogBuffer(id: id) }
        guard tracked.job.logSize > buffer.offset else { return }
        let revision = bridgeRevision
        fetchingLogIDs.insert(id)
        defer { fetchingLogIDs.remove(id) }
        do {
            let response = try await service.fetchJobLog(
                baseURL: tracked.hostURL, token: fleetToken, jobID: tracked.job.id, offset: buffer.offset
            )
            guard !Task.isCancelled, revision == bridgeRevision, selectedJobID == id, visibleLogID == id,
                  trackedJobs.contains(where: { $0.id == id && $0.hostURL == tracked.hostURL }) else { return }
            guard let next = response.nextOffset, next >= 0 else { throw BridgeError("Invalid log position.") }
            buffer.append(response.text ?? "", nextOffset: next)
            if logBuffer != buffer { logBuffer = buffer }
            if !logError.isEmpty { logError = "" }
        } catch {
            guard !Task.isCancelled, revision == bridgeRevision, visibleLogID == id else { return }
            let message = "Could not read output: \(error.localizedDescription)"
            if message != logError { logError = message }
        }
    }

    // MARK: - Device Selection & Target Resolution

    func setRunScope(_ scope: FleetRunScope) {
        guard !service.localTransportOnly, scope != runScope else { return }
        runScope = scope
        defaults.set(scope.rawValue, forKey: "pogo.runScope")
    }

    private func selectDevices(_ names: Set<String>) {
        explicitSelection = Dictionary(uniqueKeysWithValues: allDevices.compactMap {
            names.contains($0.name) && $0.canTarget ? ($0.name, $0.identifier) : nil
        })
        if selectedDeviceNames != names { selectedDeviceNames = names }
    }

    func toggleDevice(_ name: String) {
        guard inScopeConnectedDevices.contains(where: { $0.name == name }) else { return }
        var names = selectedDeviceNames
        if !names.insert(name).inserted { names.remove(name) }
        selectDevices(names)
    }

    func selectAllConnected() { selectDevices(Set(inScopeConnectedDevices.map(\.name))) }
    func selectLocalConnected() { selectDevices(Set(inScopeConnectedDevices.filter(\.isOnLocalMac).map(\.name))) }
    func clearSelection() { selectDevices([]) }

    /// Resolve visible targets and CLI flags. A host reached only by SSH has no live app inventory.
    func resolveTargets(for policy: WorkflowTargetPolicy) -> TargetResolution {
        let pool = inScopeConnectedDevices
        let offlinePeers = peerComputers.filter { !$0.isLocal && !$0.online }
        let offlinePeerNote: String? = (runScope == .appFleet && !offlinePeers.isEmpty)
            ? "\(offlinePeers.map(\.hostname).joined(separator: ", ")) offline — launch PoGO Fleet there to include its phones."
            : nil

        switch policy {
        case .selectableDevices(let androidOnly):
            let eligible = androidOnly ? pool.filter { $0.isAndroid } : pool
            let chosen = eligible.filter { selectedDeviceNames.contains($0.name) }
            if chosen.isEmpty {
                let reason = eligible.isEmpty
                    ? (androidOnly ? "No connected Android phones in scope." : "No connected phones in scope.")
                    : "Select at least one connected phone above."
                return TargetResolution(devices: [], summary: reason, warning: offlinePeerNote, cliDeviceArgs: [])
            }
            let cliArgs = ["--devices"] + chosen.map(\.name)
            var warn = offlinePeerNote
            if androidOnly && pool.contains(where: { $0.isIOS && selectedDeviceNames.contains($0.name) }) {
                warn = "Android-only command — selected iPhones will be skipped."
            }
            let busyNames = chosen.filter(\.busy).map(\.name)
            if !busyNames.isEmpty {
                warn = "Currently locked/busy: \(busyNames.joined(separator: ", "))"
            }
            return TargetResolution(
                devices: chosen,
                summary: "Will run on \(chosen.count) connected device\(chosen.count == 1 ? "" : "s")",
                warning: warn,
                cliDeviceArgs: cliArgs
            )

        case .allInScope:
            let pool = pool.filter { !$0.unregistered }
            if pool.isEmpty {
                return TargetResolution(
                    devices: [],
                    summary: "No connected phones in active scope.",
                    warning: offlinePeerNote,
                    cliDeviceArgs: []
                )
            }
            var warnings = [offlinePeerNote, runScope.enderSSHNotice].compactMap { $0 }
            if pool.contains(where: { !selectedDeviceNames.contains($0.name) }) {
                warnings.append("Ender includes unchecked phones. Choose This Mac Only to limit it to this computer.")
            }
            let busyNames = pool.filter(\.busy).map(\.name)
            if !busyNames.isEmpty {
                warnings.append("Currently locked/busy: \(busyNames.joined(separator: ", "))")
            }
            return TargetResolution(
                devices: pool,
                summary: "\(pool.count) visible device\(pool.count == 1 ? "" : "s") in \(runScope.title)",
                warning: warnings.isEmpty ? nil : warnings.joined(separator: " "),
                cliDeviceArgs: []
            )

        case .excludableDevices:
            let chosen = pool.filter { selectedDeviceNames.contains($0.name) }
            let excluded = pool.filter { !selectedDeviceNames.contains($0.name) }
            if chosen.count < 2 {
                return TargetResolution(
                    devices: [],
                    summary: pool.isEmpty ? "No connected phones in scope." : "Select at least two connected phones for trading.",
                    warning: offlinePeerNote,
                    cliDeviceArgs: []
                )
            }
            let cliArgs = excluded.isEmpty ? [] : ["--exclude-devices"] + excluded.map(\.name)
            let warn = offlinePeerNote
            return TargetResolution(
                devices: chosen,
                summary: "Will run across \(chosen.count) connected device\(chosen.count == 1 ? "" : "s")",
                warning: warn,
                cliDeviceArgs: cliArgs
            )

        case .sameHostPair(let first, let second):
            guard let aName = first, let bName = second, !aName.isEmpty, !bName.isEmpty else {
                return TargetResolution(
                    devices: [],
                    summary: "Choose two connected phones on the same computer.",
                    warning: nil,
                    cliDeviceArgs: []
                )
            }
            if aName == bName {
                return TargetResolution(
                    devices: [],
                    summary: "Choose two different phones.",
                    warning: "A phone cannot pair with itself.",
                    cliDeviceArgs: []
                )
            }
            let a = pool.first { $0.name == aName }
            let b = pool.first { $0.name == bName }
            guard let devA = a, let devB = b else {
                return TargetResolution(
                    devices: [a, b].compactMap { $0 },
                    summary: "Both paired phones must be connected.",
                    warning: "Connect both phones before starting.",
                    cliDeviceArgs: ["--pair", aName, bName]
                )
            }
            if devA.attachedMachine == nil || devA.attachedMachine != devB.attachedMachine || devA.identifier == devB.identifier {
                return TargetResolution(
                    devices: [devA, devB],
                    summary: "Pair locality mismatch",
                    warning: "\(devA.name) is on \(devA.hostBadge) while \(devB.name) is on \(devB.hostBadge). Plug both into the same computer for direct trade/battle.",
                    cliDeviceArgs: ["--pair", devA.name, devB.name]
                )
            }
            return TargetResolution(
                devices: [devA, devB],
                summary: "Paired on \(devA.hostBadge): \(devA.name) ↔ \(devB.name)",
                warning: nil,
                cliDeviceArgs: ["--pair", devA.name, devB.name]
            )

        case .singleDevice(let chosenName):
            guard let name = chosenName, !name.isEmpty else {
                return TargetResolution(devices: [], summary: "Select a device.", warning: nil, cliDeviceArgs: [])
            }
            let match = pool.first { $0.name == name }
            return TargetResolution(
                devices: match.map { [$0] } ?? [],
                summary: match != nil ? "Will run on \(name) (\(match!.hostBadge))" : "\(name) is currently offline",
                warning: match == nil ? "Connect \(name) before running live." : nil,
                cliDeviceArgs: ["--device", name]
            )
        }
    }

    // MARK: - Launching & Stopping Workflows

    func launchWorkflow(
        title: String,
        script: String,
        args: [String],
        targetDevices: [String],
        scopeOverride: FleetRunScope? = nil
    ) {
        guard bridgeRunning, !changingSettings else {
            errorBanner = "Local host bridge is not running. Start it in Fleet & Setup."
            return
        }
        let scope = service.localTransportOnly ? .local : (scopeOverride ?? runScope)
        let peersPayload = peersForBridge()
        pendingLaunches += 1
        notice = ""
        errorBanner = ""
        Task {
            defer { pendingLaunches -= 1 }
            do {
                let job = try await service.startJob(
                    baseURL: localBaseURL,
                    token: fleetToken,
                    script: script,
                    args: args,
                    title: title,
                    scope: scope,
                    targetDevices: targetDevices,
                    peers: peersPayload
                )
                let tracked = TrackedJob(
                    job: job,
                    hostURL: localBaseURL,
                    hostLabel: localStatus?.hostname ?? "This Mac"
                )
                if !trackedJobs.contains(where: { $0.id == tracked.id }) { trackedJobs.insert(tracked, at: 0) }
                selectedJobID = tracked.id
                notice = "Started \(title)"
                await pollAllHosts(afterChange: true)
            } catch {
                errorBanner = error.localizedDescription
            }
        }
    }

    func stopJob(_ tracked: TrackedJob, force: Bool = false) {
        Task {
            do {
                try await service.stopJob(baseURL: tracked.hostURL, token: fleetToken, jobID: tracked.job.id, force: force)
                notice = force ? "Force-stopped \(tracked.job.title)" : "Stopping \(tracked.job.title)…"
                await pollAllHosts(afterChange: true)
            } catch {
                errorBanner = error.localizedDescription
            }
        }
    }

    func controlAppium(start: Bool) {
        guard bridgeRunning, !changingSettings else { return }
        busyAction = start ? "Starting Appium…" : "Stopping Appium…"
        Task {
            defer { busyAction = nil }
            do {
                let ready = try await service.controlAppium(baseURL: localBaseURL, token: fleetToken, start: start)
                notice = ready ? "Appium is running on 127.0.0.1:4723." : "Appium stopped."
                await pollAllHosts(afterChange: true)
            } catch {
                errorBanner = error.localizedDescription
            }
        }
    }

    // MARK: - Saved logs

    func refreshSessionLogs() async {
        guard bridgeRunning else { return }
        sessionListRevision += 1
        let revision = sessionListRevision
        do {
            let list = try await service.listSessionLogs(baseURL: localBaseURL, token: fleetToken)
            guard !Task.isCancelled, revision == sessionListRevision else { return }
            if sessionLogs != list { sessionLogs = list }
            if !list.contains(where: { $0.name == selectedSessionLogName }) {
                selectedSessionLogName = list.first?.name
                selectedSessionLogText = ""
                sessionLogError = ""
            } else {
                await readSelectedSessionLog()
            }
        } catch {
            guard !Task.isCancelled, revision == sessionListRevision else { return }
            sessionLogError = "Could not list logs: \(error.localizedDescription)"
        }
    }

    func readSelectedSessionLog() async {
        sessionReadRevision += 1
        let revision = sessionReadRevision
        guard bridgeRunning, let filename = selectedSessionLogName else {
            selectedSessionLogText = ""
            return
        }
        do {
            let text = try await service.readSessionLog(
                baseURL: localBaseURL, token: fleetToken, filename: filename
            )
            guard !Task.isCancelled, revision == sessionReadRevision, filename == selectedSessionLogName else { return }
            sessionLogError = ""
            if selectedSessionLogText != text { selectedSessionLogText = text }
        } catch {
            guard !Task.isCancelled, revision == sessionReadRevision, filename == selectedSessionLogName else { return }
            selectedSessionLogText = ""
            sessionLogError = "Could not read log: \(error.localizedDescription)"
        }
    }

    func selectSessionLog(_ name: String?) {
        guard name != selectedSessionLogName else { return }
        selectedSessionLogName = name
        selectedSessionLogText = ""
        sessionLogError = ""
    }

    // MARK: - Fleet configuration

    func copyFleetToken() {
        guard !fleetToken.isEmpty else {
            errorBanner = service.configurationError ?? "The fleet token is unavailable."
            return
        }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(fleetToken, forType: .string)
        notice = "Fleet token copied. Paste it on another Mac in Fleet & Setup to pair."
    }

    private func saveSettings(peers: [String]? = nil, token: String? = nil, backend: String? = nil) -> Bool {
        let settings = BridgeConfigFile(
            token: token ?? fleetToken, port: bridgePort, peers: peers ?? savedPeerURLs, aiBackend: backend ?? aiBackend
        )
        guard service.saveBridgeConfig(settings) else {
            errorBanner = service.configurationError ?? "Could not save bridge settings."
            return false
        }
        errorBanner = ""
        return true
    }

    func setAIBackend(_ backend: String) {
        guard !changingSettings, aiBackend != backend else { return }
        guard bridgeRunning else {
            if saveSettings(backend: backend) { aiBackend = backend }
            return
        }
        // The bridge persists its own setting. Don't race that write with a second
        // copy from Swift or show the selection before it has been accepted.
        changingSettings = true
        Task {
            defer { changingSettings = false }
            do {
                try await service.setAIBackend(baseURL: localBaseURL, token: fleetToken, backend: backend)
                aiBackend = backend
                errorBanner = ""
                notice = "AI provider set to \(backend)."
            } catch {
                errorBanner = error.localizedDescription
            }
        }
    }

    func applyFleetToken(_ newToken: String) {
        let trimmed = newToken.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count >= 16, trimmed.utf8.allSatisfy({ (32...126).contains($0) }) else {
            errorBanner = "Use a fleet token with at least 16 printable characters."
            return
        }
        guard trimmed != fleetToken else { return }
        changeBridgeSettings(token: trimmed)
    }

    func addSavedPeer(_ rawURL: String) {
        guard !changingSettings else { return }
        guard let url = FleetPolling.origin(rawURL, port: bridgePort) else {
            errorBanner = "Enter a peer hostname and port without a path, login or query."
            return
        }
        guard !savedPeerURLs.contains(url) else { return }
        updateSavedPeers(savedPeerURLs + [url])
    }

    func removeSavedPeer(_ url: String) {
        guard !changingSettings else { return }
        updateSavedPeers(savedPeerURLs.filter { $0 != url })
    }

    private func updateSavedPeers(_ peers: [String]) {
        guard saveSettings(peers: peers) else { return }
        savedPeerURLs = peers
        failedEndpoints.removeAll()
        Task { await pollAllHosts(afterChange: true) }
    }

    func updateCheckoutPath(_ newPath: String) {
        let path = (newPath.trimmingCharacters(in: .whitespacesAndNewlines) as NSString).expandingTildeInPath
        let file = URL(fileURLWithPath: path).appendingPathComponent("sources/host_bridge.py")
        guard path.hasPrefix("/"), FileManager.default.isReadableFile(atPath: file.path) else {
            errorBanner = "Choose an automation checkout containing sources/host_bridge.py."
            return
        }
        changeBridgeSettings(path: path)
    }

    private func changeBridgeSettings(path: String? = nil, token: String? = nil) {
        guard !startingBridge, !changingSettings, !refreshing, busyAction == nil, !hasPendingLaunch,
              localRunningJobs.isEmpty, localStatus?.activeWorkers.isEmpty != false else {
            errorBanner = "Wait for local jobs, workers and scans to finish before restarting the bridge."
            return
        }
        changingSettings = true
        Task {
            defer { changingSettings = false }
            let oldPath = checkoutPath
            let oldToken = fleetToken
            let wasRunning = bridgeRunning
            do {
                // Ask the server to check again atomically. It may have accepted a
                // worker since the last status update.
                try await service.stopLocalBridgeForRestart()
            } catch {
                if service.localBaseURL == nil { bridgeRunning = false }
                errorBanner = error.localizedDescription
                return
            }
            invalidateRequests()
            bonjour?.stopAdvertising()
            bridgeRunning = false
            localStatus = nil
            peerComputers = []
            allDevices = []
            trackedJobs = []
            selectedJobID = nil
            logBuffer = nil
            sessionLogs = []
            selectSessionLog(nil)
            if let token {
                guard saveSettings(token: token) else {
                    let failure = errorBanner
                    if wasRunning, service.loadOrCreateBridgeConfig().token == oldToken {
                        await startLocalBridge()
                    }
                    errorBanner = failure
                    return
                }
                fleetToken = token
            }
            if let path { checkoutPath = path }
            await startLocalBridge()
            if bridgeRunning {
                notice = "Local bridge restarted."
                return
            }
            let failure = errorBanner
            guard wasRunning, !oldToken.isEmpty else { return }
            if token != nil {
                guard saveSettings(token: oldToken) else { return }
                fleetToken = oldToken
            }
            checkoutPath = oldPath
            await startLocalBridge()
            if bridgeRunning { errorBanner = "Restored the previous settings. \(failure)" }
        }
    }

    func revealInFinder(_ url: URL) {
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }
}
