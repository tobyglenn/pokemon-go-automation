// Compile with swiftc -parse-as-library and the macos/*.swift sources except PoGOFleetApp.swift.
// No model, bridge, phone connection or shell command is created by these checks.
import Foundation

@main
private struct WorkflowPagesTests {
    static func phone(
        _ name: String, host: String? = "local", identifier: String? = nil,
        enabled: Bool = true, unregistered: Bool = false, busy: Bool = false
    ) -> FleetDevice {
        FleetDevice(
            name: name, platform: "android", identifier: identifier ?? "test-\(name)",
            enabled: enabled, connected: true, connectionState: "device", model: "",
            configuredMachine: "", attachedMachine: host, attachedHostname: nil,
            isOnLocalMac: host == "local", mismatched: false, busy: busy, lockHolder: nil,
            unregistered: unregistered, roleTag: nil, operations: [:]
        )
    }

    static func targets(_ devices: [FleetDevice]) -> TargetResolution {
        TargetResolution(devices: devices, summary: "", warning: nil, cliDeviceArgs: [])
    }

    static func main() {
        let a = phone("a")
        let b = phone("b")
        let c = phone("c", host: "other")
        let d = phone("d", host: "other")
        let all = targets([a, b, c, d])
        let roles = DeviceRoles(receiver: "a", homeDevice: nil, aliases: ["alternate": "a"])
        let empty = targets([])
        precondition(WorkflowInput.selectedTargets(empty).devices.isEmpty)
        precondition(WorkflowInput.selectedTargets(all).cliDeviceArgs == ["--devices", "a", "b", "c", "d"])
        let local = WorkflowInput.localTargets(targets([
            a, b, c, d, phone("disabled", enabled: false), phone("other-usb", unregistered: true)
        ]))
        precondition(local.devices == [a, b] && local.cliDeviceArgs == ["--devices", "a", "b"])
        let withAlias = WorkflowInput.localTargets(targets([a, b, phone("alternate")]))
        precondition(WorkflowInput.cleanupTargets(withAlias, roles: roles, sweep: false).devices == [b])
        precondition(WorkflowInput.cleanupTargets(withAlias, roles: roles, sweep: true) == withAlias)

        let selected: Set<String> = ["a", "b"]
        func selection(_ devices: [FleetDevice], _ scope: FleetRunScope = .appFleet) -> WorkflowSelection {
            WorkflowSelection(devices: devices, scope: scope, selected: selected)
        }
        let snapshot = selection([a, b])
        precondition(snapshot == selection([phone("b", busy: true), a]))
        precondition(snapshot != selection([a, phone("b", host: "moved")]))
        precondition(snapshot != selection([a, phone("b", identifier: "replacement")]))
        precondition(snapshot != selection([a, b], .local))
        precondition(snapshot != selection([a, b, c]))
        precondition(snapshot != WorkflowSelection(devices: [a, b], scope: .appFleet, selected: ["a"]))

        precondition(!WorkflowInput.validStarter(mode: "only", steps: [], includeTrade: true, berries: "3"))
        precondition(WorkflowInput.validStarter(mode: "only", steps: [.buddy], includeTrade: false, berries: "0"))
        precondition(!WorkflowInput.validStarter(mode: "skip", steps: Set(StarterStep.allCases), includeTrade: true, berries: "2"))
        precondition(!WorkflowInput.validStarter(mode: "all", steps: [], includeTrade: false, berries: "4"))
        precondition(!WorkflowInput.validFriendSource(mode: "single", code: "", file: "example.txt"))
        precondition(WorkflowInput.validFriendSource(mode: "single", code: "1234 5678 9012", file: ""))
        precondition(!WorkflowInput.validFriendSource(mode: "single", code: "1234 5678 901x", file: ""))
        precondition(!WorkflowInput.validFriendSource(mode: "file", code: "", file: "  "))
        precondition(WorkflowInput.validFriendSource(mode: "file", code: "", file: "example.txt"))

        let batches = WorkflowInput.removalBatches(all.devices)
        precondition(batches == [[a, b], [c], [d]])
        let list = WorkflowInput.removalArgs(batches[0], hearts: 1, limit: "5", wholeList: false, confirm: false)
        precondition(list == ["--devices", "a", "--devices", "b", "--hearts", "1", "--limit", "5"])
        let remove = WorkflowInput.removalArgs(batches[1], hearts: 0, limit: "1", wholeList: true, confirm: true)
        precondition(remove == ["--devices", "c", "--allmachines", "--hearts", "0", "--limit", "1", "--whole-list", "--confirm-remove"])

        precondition(!WorkflowInput.validDailyPairs([]))
        precondition(!WorkflowInput.validDailyPairs([a, a]))
        precondition(!WorkflowInput.validDailyPairs([a, c]))
        precondition(!WorkflowInput.validDailyPairs([a, b, c]))
        precondition(!WorkflowInput.validDailyPairs([phone("x", host: nil), phone("y", host: nil)]))
        precondition(WorkflowInput.validDailyPairs([a, b, c, d]))
        precondition(WorkflowInput.accountNames(withAlias.devices, roles: roles) == ["a", "b"])
        let alias = phone("alternate")
        let primaryAttached = WorkflowInput.accountTargets(withAlias, pool: withAlias.devices, roles: roles)
        precondition(primaryAttached.devices == [a, b] && primaryAttached.cliDeviceArgs == ["--devices", "a", "b"])
        let onlyAlias = WorkflowInput.accountTargets(targets([alias]), pool: withAlias.devices, roles: roles)
        precondition(onlyAlias.devices.isEmpty && onlyAlias.cliDeviceArgs.isEmpty)
        let primaryAway = WorkflowInput.accountTargets(targets([alias]), pool: [alias, b], roles: roles)
        precondition(primaryAway.devices == [alias] && primaryAway.cliDeviceArgs == ["--devices", "a"])
        precondition(WorkflowInput.priorityExclusions(["a", "b"], known: [a, b, alias], roles: roles).isEmpty)
        precondition(WorkflowInput.priorityExclusions(["b", "d"], known: [a, b, alias, c, d], roles: roles) == ["--exclude-devices", "c"])
        let accounts = ["a", "b", "c", "d"]
        precondition(WorkflowInput.proposalArgs(["b", "c"], allInScope: accounts) == ["--propose-guaranteed", "b", "c"])
        precondition(WorkflowInput.proposalArgs(["b", "c", "d"], allInScope: accounts) == nil)
        precondition(WorkflowInput.proposalArgs(accounts, allInScope: accounts) == ["--propose-guaranteed"])
        precondition(!WorkflowInput.supportsFinishNight("size-only") && WorkflowInput.supportsFinishNight("full"))

        precondition(WorkflowInput.transferArgs(empty, all: true, count: "1") == nil)
        for invalid in ["", "0", "-1", "abc", "1.5", "--all"] {
            precondition(WorkflowInput.transferArgs(all, all: false, count: invalid) == nil)
            precondition(WorkflowInput.transferArgs(all, all: true, count: "1", cap: invalid) == nil)
        }
        let bounded = WorkflowInput.transferArgs(local, all: false, count: "5", keepRare: true)
        precondition(bounded == ["--devices", "a", "b", "--count", "5", "--keep-rare"])
        let capped = WorkflowInput.transferArgs(local, all: true, count: "", cap: "40")
        precondition(capped == ["--devices", "a", "b", "--all", "--max-transfers", "40"])

        func prep(_ phase: String, term: String = "example", cp: String = "") -> [String]? {
            WorkflowInput.raidPrepArgs(local, phase: phase, term: term, targetCP: cp, tag: "test")
        }
        precondition(prep("all", term: "   ") == nil && prep("power_up") == nil)
        precondition(prep("power_up", cp: "0") == nil)
        precondition(prep("power_up", cp: "2500")?.suffix(2) == ["--target-cp", "2500"])
        precondition(prep("evolve")?.suffix(2) == ["--evolve-count", "1"])
        precondition(prep("mega_evolve")?.last == "--mega-evolve")
        precondition(prep("tag")?.suffix(2) == ["--tag", "test"])
        print("PASS  Workflow inputs, target snapshots, local routing, pair selection, raid prep and transfer guards")
    }
}
