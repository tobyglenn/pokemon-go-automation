import Foundation

struct ConfiguredMachineInfo: Codable, Equatable, Identifiable {
    let name: String
    let local: Bool
    let hostnames: [String]
    let hasSSH: Bool

    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, local, hostnames
        case hasSSH = "has_ssh"
    }
}

struct DeviceRoles: Codable, Equatable {
    let receiver: String?
    let homeDevice: String?
    let aliases: [String: String]

    enum CodingKeys: String, CodingKey {
        case receiver
        case homeDevice = "home_device"
        case aliases
    }

    static let empty = DeviceRoles(receiver: nil, homeDevice: nil, aliases: [:])
}

struct DeviceSnapshot: Codable, Equatable, Identifiable {
    let name: String
    let platform: String
    let identifier: String
    let enabled: Bool
    let connected: Bool
    let connectionState: String
    let model: String
    let configuredMachine: String
    let attachedMachine: String?
    let mismatched: Bool
    let busy: Bool
    let lockHolder: String?
    let unregistered: Bool
    let operations: [String: String]

    var id: String { "\(name)::\(identifier)" }

    enum CodingKeys: String, CodingKey {
        case name, platform, identifier, enabled, connected, model, mismatched, busy, unregistered, operations
        case connectionState = "connection_state"
        case configuredMachine = "configured_machine"
        case attachedMachine = "attached_machine"
        case lockHolder = "lock_holder"
    }
}

struct ActiveWorkerInfo: Codable, Equatable, Identifiable {
    let id: String
    let origin: String
    let summary: String
    let startedAt: TimeInterval
    let pid: Int?

    enum CodingKeys: String, CodingKey {
        case id, origin, summary, pid
        case startedAt = "started_at"
    }
}

struct FleetJob: Codable, Equatable, Identifiable {
    let id: String
    let title: String
    let script: String
    let args: [String]
    let scope: String
    let targetDevices: [String]
    let machine: String
    let status: String
    let returncode: Int?
    let startedAt: TimeInterval
    let endedAt: TimeInterval?
    let pid: Int?
    let logSize: Int

    var isRunning: Bool { status == "running" }

    var startDate: Date { Date(timeIntervalSince1970: startedAt) }

    var durationText: String {
        let end = endedAt ?? Date().timeIntervalSince1970
        let seconds = max(0, Int(end - startedAt))
        if seconds < 60 { return "\(seconds)s" }
        let minutes = seconds / 60
        let rem = seconds % 60
        if minutes < 60 { return "\(minutes)m \(rem)s" }
        return "\(minutes / 60)h \(minutes % 60)m"
    }

    enum CodingKeys: String, CodingKey {
        case id, title, script, args, scope, machine, status, returncode, pid
        case targetDevices = "target_devices"
        case startedAt = "started_at"
        case endedAt = "ended_at"
        case logSize = "log_size"
    }
}

struct HostHealth: Codable, Equatable {
    let ok: Bool
    let service: String
    let machine: String
    let hostname: String
    let version: String
    let port: Int
    let tokenHint: String

    enum CodingKeys: String, CodingKey {
        case ok, service, machine, hostname, version, port
        case tokenHint = "token_hint"
    }
}

struct AIBackendInfo: Codable, Equatable, Identifiable {
    let id: String
    let title: String
    let available: Bool
    let path: String?
}

struct HostStatus: Codable, Equatable {
    let machine: String
    let hostname: String
    let version: String
    let port: Int
    let pid: Int
    let projectDir: String
    let python: String
    let configDir: String
    let stateDir: String
    let configuredMachines: [ConfiguredMachineInfo]
    let adbPath: String
    let adbReady: Bool
    let appiumReady: Bool
    let appiumLauncher: String?
    let devices: [DeviceSnapshot]
    let jobs: [FleetJob]
    let activeWorkers: [ActiveWorkerInfo]
    let probeErrors: [String]
    let roles: DeviceRoles?
    let tokenHint: String?
    let knownPeers: [String]?
    let aiBackend: String?
    let aiBackends: [AIBackendInfo]?
    var updatedAt: TimeInterval

    enum CodingKeys: String, CodingKey {
        case machine, hostname, version, port, pid, python, devices, jobs, roles
        case projectDir = "project_dir"
        case configDir = "config_dir"
        case stateDir = "state_dir"
        case configuredMachines = "configured_machines"
        case adbPath = "adb_path"
        case adbReady = "adb_ready"
        case appiumReady = "appium_ready"
        case appiumLauncher = "appium_launcher"
        case activeWorkers = "active_workers"
        case probeErrors = "probe_errors"
        case tokenHint = "token_hint"
        case knownPeers = "known_peers"
        case aiBackend = "ai_backend"
        case aiBackends = "ai_backends"
        case updatedAt = "updated_at"
    }
}

struct JobStartResponse: Codable {
    let ok: Bool
    let job: FleetJob?
    let error: String?
}

struct JobLogResponse: Codable {
    let ok: Bool
    let job: FleetJob?
    let text: String?
    let nextOffset: Int?
    let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, job, text, error
        case nextOffset = "next_offset"
    }
}

struct SessionLogEntry: Codable, Identifiable, Equatable {
    let name: String
    let size: Int
    let modified: TimeInterval

    var id: String { name }
    var date: Date { Date(timeIntervalSince1970: modified) }
}

struct SessionLogsListResponse: Codable {
    let ok: Bool
    let logs: [SessionLogEntry]
}

struct SessionLogContentResponse: Codable {
    let ok: Bool
    let name: String?
    let text: String?
    let error: String?
}

struct PeerComputer: Identifiable, Equatable {
    let machine: String
    let hostname: String
    let url: String
    let isLocal: Bool
    var online: Bool
    var authMismatch: Bool
    var version: String
    var adbReady: Bool
    var appiumReady: Bool
    var connectedCount: Int
    var activeJobCount: Int
    var activeWorkerCount: Int
    var lastError: String?
    var discoveredVia: String

    var id: String { machine }

    var displayLabel: String {
        if hostname.isEmpty || hostname.lowercased() == machine.lowercased() {
            return machine
        }
        return "\(hostname) (\(machine))"
    }
}

/// Unified device entry merged across this Mac and all online peer Macs.
struct FleetDevice: Identifiable, Equatable {
    let name: String
    let platform: String
    let identifier: String
    let enabled: Bool
    let connected: Bool
    let connectionState: String
    let model: String
    let configuredMachine: String
    let attachedMachine: String?
    let attachedHostname: String?
    let isOnLocalMac: Bool
    let mismatched: Bool
    let busy: Bool
    let lockHolder: String?
    let unregistered: Bool
    let roleTag: String?
    let operations: [String: String]

    var routingIssue: String? = nil

    var id: String { name }
    var canTarget: Bool { connected && enabled && routingIssue == nil }

    var isAndroid: Bool { platform == "android" }
    var isIOS: Bool { platform == "ios" }

    var shortIdentifier: String {
        if identifier.count <= 14 { return identifier }
        return String(identifier.prefix(8)) + "…" + String(identifier.suffix(4))
    }

    var hostBadge: String {
        if let host = attachedHostname, !host.isEmpty {
            return isOnLocalMac ? "This Mac · \(host)" : host
        }
        if let machine = attachedMachine, !machine.isEmpty {
            return isOnLocalMac ? "This Mac (\(machine))" : machine
        }
        if !configuredMachine.isEmpty {
            return "Configured: \(configuredMachine)"
        }
        return "Unassigned"
    }

    var statusText: String {
        if let routingIssue { return routingIssue }
        if !enabled { return "Disabled in the fleet configuration" }
        if connected {
            if let holder = lockHolder, busy {
                return "Busy · \(holder)"
            }
            if mismatched, let attached = attachedMachine {
                return "Connected on \(attached) (configured \(configuredMachine))"
            }
            return model.isEmpty ? "Connected" : "Connected · \(model)"
        }
        switch connectionState {
        case "unauthorized":
            return "Unauthorized — unlock phone and allow USB debugging"
        case "offline":
            return "USB Offline — reconnect cable"
        default:
            return "Not connected"
        }
    }
}

enum FleetRunScope: String, CaseIterable, Identifiable {
    case appFleet = "app_fleet"
    case local = "local"
    case sshFleet = "ssh_fleet"

    var id: String { rawValue }

    var enderSSHNotice: String? {
        self == .sshFleet ? "Ender may also use phones on Macs reachable only by SSH, even if they aren't listed here." : nil
    }

    var enderConfirmation: String {
        let message = "Ender uses every eligible phone in \(title), including unchecked phones. It can permanently transfer Pokémon and complete trades."
        return [message, enderSSHNotice].compactMap { $0 }.joined(separator: " ")
    }

    var title: String {
        switch self {
        case .appFleet: "All Online Apps"
        case .local: "This Mac Only"
        case .sshFleet: "Apps + SSH Fallback"
        }
    }

    var subtitle: String {
        switch self {
        case .appFleet: "Runs across this Mac and every other Mac running PoGO Fleet."
        case .local: "Runs only on devices plugged directly into this Mac (--local)."
        case .sshFleet: "Uses running PoGO Fleet apps first, falling back to SSH if configured."
        }
    }
}

enum StarterStep: String, CaseIterable, Identifiable {
    case goplus
    case buddy
    case battle
    case special
    case mega
    case gym
    case bag
    case research
    case gifts
    case trade
    case gbl
    case buddyAgain = "buddy-again"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .goplus: "GO Plus"
        case .buddy: "Buddy"
        case .battle: "Battle"
        case .special: "Special"
        case .mega: "Mega"
        case .gym: "Gym"
        case .bag: "Bag"
        case .research: "Research"
        case .gifts: "Gifts"
        case .trade: "Trade"
        case .gbl: "GBL"
        case .buddyAgain: "Buddy 2"
        }
    }
}

enum WorkflowTargetPolicy {
    /// Accepts `--devices <selected...>` (uses selected connected devices, or all connected in scope if all selected).
    case selectableDevices(androidOnly: Bool = false)
    /// Runs on every connected device in the active scope (e.g. `ender.py`, which takes `--local` only).
    case allInScope
    /// Supports `--exclude-devices` for unchecked connected devices (e.g. `priority_trade.py`, `collect_trades.py`).
    case excludableDevices
    /// Requires exactly two connected devices attached to the same computer (`trade.py`, `scripts/battle.py`).
    case sameHostPair(String?, String?)
    /// Single explicit device (`scripts/tag_living_dex.py`, `scripts/tag_spare_legendaries.py`).
    case singleDevice(String?)
}

struct TargetResolution: Equatable {
    let devices: [FleetDevice]
    let summary: String
    let warning: String?
    let cliDeviceArgs: [String]
}

struct BridgeConfigFile: Codable {
    var token: String
    var port: Int
    var peers: [String]
    var aiBackend: String?

    enum CodingKeys: String, CodingKey {
        case token, port, peers
        case aiBackend = "ai_backend"
    }
}
