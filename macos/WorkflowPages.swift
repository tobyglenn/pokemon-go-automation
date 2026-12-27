import SwiftUI

// MARK: - Workflow input and targeting

enum WorkflowInput {
    static func selectedTargets(_ selected: TargetResolution) -> TargetResolution {
        guard !selected.devices.isEmpty && selected.cliDeviceArgs.isEmpty else { return selected }
        return TargetResolution(
            devices: selected.devices, summary: selected.summary, warning: selected.warning,
            cliDeviceArgs: ["--devices"] + selected.devices.map(\.name)
        )
    }

    // Starter, Play and the daily routines enumerate the private registry.
    // Unregistered USB devices are supported by other workers such as Gifts.
    static func registeredTargets(_ selected: TargetResolution) -> TargetResolution {
        let devices = selected.devices.filter { !$0.unregistered && $0.enabled }
        guard devices.count != selected.devices.count else { return selected }
        return TargetResolution(
            devices: devices,
            summary: devices.isEmpty ? "Select a configured phone." : "\(devices.count) configured phones selected",
            warning: "These routines skip unregistered USB devices.",
            cliDeviceArgs: devices.isEmpty ? [] : ["--devices"] + devices.map(\.name)
        )
    }

    static func validNumber(_ text: String, in range: ClosedRange<Int> = 1...Int.max, optional: Bool = false) -> Bool {
        if text.isEmpty { return optional }
        guard let value = Int(text) else { return false }
        return range.contains(value)
    }

    static func validFriendSource(mode: String, code: String, file: String) -> Bool {
        switch mode {
        case "single":
            let digits = code.filter { !$0.isWhitespace && $0 != "-" }
            return digits.count == 12 && digits.allSatisfy { $0.isASCII && $0.isNumber }
        case "file":
            return !file.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case "public":
            return true
        default:
            return false
        }
    }

    // The Android worker takes one --devices flag per name. The fleet dispatcher
    // groups adjacent names under one flag, so route each remote phone separately.
    static func removalBatches(_ devices: [FleetDevice]) -> [[FleetDevice]] {
        let local = devices.filter(\.isOnLocalMac)
        return (local.isEmpty ? [] : [local]) + devices.filter { !$0.isOnLocalMac }.map { [$0] }
    }

    static func removalArgs(_ devices: [FleetDevice], hearts: Int, limit: String, wholeList: Bool, confirm: Bool) -> [String] {
        var args = devices.flatMap { ["--devices", $0.name] }
        if devices.contains(where: { !$0.isOnLocalMac }) { args.append("--allmachines") }
        args += ["--hearts", String(hearts), "--limit", limit]
        if wholeList { args.append("--whole-list") }
        if confirm { args.append("--confirm-remove") }
        return args
    }

    // These workers open devices on the local USB bus and only recognize registry names.
    static func localTargets(_ selected: TargetResolution) -> TargetResolution {
        let phones = selected.devices.filter { $0.isOnLocalMac && $0.enabled && !$0.unregistered }
        return TargetResolution(
            devices: phones,
            summary: phones.isEmpty ? "Select a configured phone on this Mac." : "\(phones.count) selected on this Mac",
            warning: phones.count < selected.devices.count ? "Only configured phones attached to this Mac can run this command." : nil,
            cliDeviceArgs: phones.isEmpty ? [] : ["--devices"] + phones.map(\.name)
        )
    }

    static func cleanupTargets(_ local: TargetResolution, roles: DeviceRoles, sweep: Bool) -> TargetResolution {
        guard !sweep, let receiver = roles.receiver else { return local }
        let donors = local.devices.filter { (roles.aliases[$0.name] ?? $0.name) != (roles.aliases[receiver] ?? receiver) }
        return TargetResolution(
            devices: donors,
            summary: donors.isEmpty ? "Select a donor phone attached to this Mac." : "\(donors.count) local donor phones",
            warning: donors.count == local.devices.count ? local.warning : "Donor cleanup skips the receiver and its alternate handsets.",
            cliDeviceArgs: donors.isEmpty ? [] : ["--devices"] + donors.map(\.name)
        )
    }

    static func transferArgs(
        _ targets: TargetResolution, all: Bool, count: String, cap: String? = nil, keepRare: Bool = false
    ) -> [String]? {
        guard !targets.devices.isEmpty else { return nil }
        var args = ["--devices"] + targets.devices.map(\.name)
        if all {
            args.append("--all")
            if let cap {
                guard validNumber(cap) else { return nil }
                args += ["--max-transfers", cap]
            }
        } else {
            guard validNumber(count) else { return nil }
            args += ["--count", count]
        }
        if keepRare { args.append("--keep-rare") }
        return args
    }

    static func raidPrepArgs(
        _ targets: TargetResolution, phase: String, term: String, targetCP: String, tag: String
    ) -> [String]? {
        let term = term.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty, !targets.devices.isEmpty else { return nil }
        var args = targets.cliDeviceArgs + ["--phase", phase, "--term", term]
        if phase == "evolve" { args += ["--evolve-count", "1"] }
        if phase == "mega_evolve" { args.append("--mega-evolve") }
        if phase == "power_up" || phase == "all" {
            guard validNumber(targetCP, optional: phase == "all") else { return nil }
            if !targetCP.isEmpty { args += ["--target-cp", targetCP] }
        }
        if phase == "tag" || phase == "all" {
            let tag = tag.trimmingCharacters(in: .whitespacesAndNewlines)
            if !tag.isEmpty { args += ["--tag", tag] }
        }
        return args
    }

    static func validDailyPairs(_ devices: [FleetDevice]) -> Bool {
        guard !devices.isEmpty, Set(devices.map(\.identifier)).count == devices.count,
              devices.allSatisfy({ $0.connected && $0.attachedMachine?.isEmpty == false }) else { return false }
        return Dictionary(grouping: devices, by: \.attachedMachine).values.allSatisfy { $0.count == 2 }
    }

    // Account-scoped workflows map alternate handsets to the primary trainer.
    static func accountNames(_ devices: [FleetDevice], roles: DeviceRoles) -> [String] {
        var seen = Set<String>()
        return devices.map { roles.aliases[$0.name] ?? $0.name }.filter { seen.insert($0).inserted }
    }

    // trading_accounts.transports prefers an attached primary phone. Don't
    // silently redirect an explicitly selected alternate to an unchecked primary.
    static func accountTargets(_ selected: TargetResolution, pool: [FleetDevice], roles: DeviceRoles) -> TargetResolution {
        guard !selected.devices.isEmpty else { return selected }
        let grouped = Dictionary(grouping: pool.filter { $0.enabled && !$0.unregistered }) {
            roles.aliases[$0.name] ?? $0.name
        }
        let selectedNames = Set(selected.devices.map(\.name))
        var phones: [FleetDevice] = []
        for account in accountNames(selected.devices, roles: roles) {
            guard let group = grouped[account] else { continue }
            let primary = group.first { $0.name == account }
            guard let phone = primary ?? (group.count == 1 ? group.first : nil),
                  selectedNames.contains(phone.name) else {
                let problem = primary == nil
                    ? "Multiple alternate handsets are connected for \(account). Attach its primary or use one alternate."
                    : "Select the connected primary phone for \(account) to use this account."
                return TargetResolution(devices: [], summary: problem, warning: nil, cliDeviceArgs: [])
            }
            phones.append(phone)
        }
        let accounts = accountNames(phones, roles: roles)
        return TargetResolution(
            devices: phones, summary: phones.isEmpty ? "Select a configured phone." : "\(phones.count) selected accounts",
            warning: phones.count == selected.devices.count ? selected.warning : "These commands use one configured phone per account.",
            cliDeviceArgs: accounts.isEmpty ? [] : ["--devices"] + accounts
        )
    }

    static func priorityExclusions(_ selected: [String], known: [FleetDevice], roles: DeviceRoles) -> [String] {
        var included = Set(selected)
        if let receiver = roles.receiver { included.insert(roles.aliases[receiver] ?? receiver) }
        let excluded = accountNames(known.filter { $0.enabled && !$0.unregistered }, roles: roles)
            .filter { !included.contains($0) }
        return excluded.isEmpty ? [] : ["--exclude-devices"] + excluded
    }

    static func proposalArgs(_ selected: [String], allInScope: [String]) -> [String]? {
        if selected.count == 2 { return ["--propose-guaranteed"] + selected }
        if selected.count > 2 && Set(selected) == Set(allInScope) { return ["--propose-guaranteed"] }
        return nil
    }

    static func supportsFinishNight(_ mode: String) -> Bool {
        mode == "full" || mode == "collect-all-only"
    }

    static func validStarter(mode: String, steps: Set<StarterStep>, includeTrade: Bool, berries: String) -> Bool {
        guard validNumber(berries, in: 0...3) else { return false }
        if mode == "only" { return !steps.isEmpty }
        if mode == "skip" {
            return StarterStep.allCases.contains { !steps.contains($0) && ($0 != .trade || includeTrade) }
        }
        return mode == "all"
    }
}

@MainActor
protocol WorkflowPage: View {
    var model: PoGOFleetModel { get }
    var openActivity: () -> Void { get }
}

extension WorkflowPage {
    // A missing --devices selector normally means the whole fleet. A cleared
    // selection must never expand to that default, even on check and dry-run.
    func launch(
        _ title: String, _ script: String, _ args: [String], _ targets: TargetResolution,
        scope: FleetRunScope? = nil
    ) {
        guard !targets.devices.isEmpty else {
            model.errorBanner = targets.summary
            return
        }
        submit(title, script, args, names: targets.devices.map(\.name), scope: scope)
    }

    func submit(
        _ title: String, _ script: String, _ args: [String],
        names: [String] = [], scope: FleetRunScope? = nil
    ) {
        guard model.bridgeRunning else {
            model.errorBanner = "Start the local bridge in Fleet & Setup."
            return
        }
        model.launchWorkflow(title: title, script: script, args: args, targetDevices: names, scopeOverride: scope)
        openActivity()
    }
}

// Compare only routing identity, not changing display labels or busy indicators.
struct WorkflowSelection: Equatable {
    private struct Phone: Equatable {
        let name: String
        let identifier: String
        let host: String?
    }

    private let phones: [Phone]
    private let scope: FleetRunScope
    private let selected: Set<String>

    init(devices: [FleetDevice], scope: FleetRunScope, selected: Set<String>) {
        phones = devices.map { Phone(name: $0.name, identifier: $0.identifier, host: $0.attachedMachine) }
            .sorted { $0.name < $1.name }
        self.scope = scope
        self.selected = selected
    }

    @MainActor init(_ model: PoGOFleetModel) {
        self.init(devices: model.inScopeConnectedDevices, scope: model.runScope, selected: model.selectedDeviceNames)
    }
}

struct ConfirmWorkflowButton: View {
    let label: String
    let message: String
    let model: PoGOFleetModel
    let targets: TargetResolution
    let action: () -> Void

    private struct Pending {
        let selection: WorkflowSelection
        let question: String
        let message: String
        let action: () -> Void
    }

    @State private var pending: Pending?

    var body: some View {
        Button("\(label)…") {
            pending = Pending(
                selection: WorkflowSelection(model),
                question: "\(label) on \(targets.devices.map(\.name).joined(separator: ", "))?",
                message: message, action: action
            )
        }
        .buttonStyle(PoGODestructiveButtonStyle())
        .disabled(targets.devices.isEmpty || !model.bridgeRunning)
        .confirmationDialog(
            pending?.question ?? "",
            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
            titleVisibility: .visible,
            presenting: pending
        ) { snapshot in
            Button(label, role: .destructive) {
                guard model.bridgeRunning, snapshot.selection == WorkflowSelection(model) else {
                    model.errorBanner = "The fleet or selection changed. Check the target phones and confirm again."
                    return
                }
                snapshot.action()
            }
            Button("Cancel", role: .cancel) {}
        } message: { snapshot in
            Text(snapshot.message)
        }
    }
}

// MARK: - Reusable Target Preview & Workflow Card

struct TargetPreviewBar: View {
    let title: String
    let resolution: TargetResolution

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                PoGOBallMark(
                    size: 20,
                    topColor: resolution.devices.isEmpty ? PoGOTheme.sunriseOrange : PoGOTheme.ballRed,
                    centerColor: resolution.devices.isEmpty ? PoGOTheme.sunriseOrange : PoGOTheme.mapMint
                )
                Text("\(title): \(resolution.summary)")
                    .font(.system(size: 13.5, weight: .bold, design: .rounded))
            }
            if !resolution.devices.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ForEach(resolution.devices) { dev in
                            let color = dev.isIOS ? PoGOTheme.pokeStopBlue : PoGOTheme.mapTeal
                            HStack(spacing: 5) {
                                Image(systemName: dev.isIOS ? "iphone" : "candybarphone")
                                    .font(.system(size: 10.5, weight: .bold))
                                Text(dev.name)
                                    .font(.system(size: 12, weight: .bold, design: .rounded))
                                Text("· \(dev.attachedMachine ?? "local")")
                                    .font(.system(size: 11, weight: .medium, design: .rounded))
                                    .opacity(0.8)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4.5)
                            .background(color.opacity(0.16), in: Capsule())
                            .overlay(Capsule().strokeBorder(color.opacity(0.35), lineWidth: 0.8))
                            .foregroundStyle(color)
                        }
                    }
                }
            }
            if let warning = resolution.warning {
                Label(warning, systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 12, weight: .medium, design: .rounded))
                    .foregroundStyle(PoGOTheme.sunriseOrange)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(13)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            LinearGradient(
                colors: [PoGOTheme.mapMint.opacity(0.10), PoGOTheme.pokeStopBlue.opacity(0.08)],
                startPoint: .leading,
                endPoint: .trailing
            ),
            in: RoundedRectangle(cornerRadius: 13, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .strokeBorder((resolution.devices.isEmpty ? PoGOTheme.sunriseOrange : PoGOTheme.mapMint).opacity(0.35), lineWidth: 1.1)
        }
    }
}

struct WorkflowCard<Content: View>: View {
    @Environment(\.pogoPalette) private var palette
    let title: String
    let command: String
    let summary: String
    var startScreen: String = "Map (auto-navigates)"
    var requiresSpecificScreen: Bool = false
    var icon: String = "bolt.fill"
    var accent: Color = PoGOTheme.mapTeal
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 10) {
                PoGOIconMedallion(icon: icon, color: accent, size: 30)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.system(size: 16.5, weight: .bold, design: .rounded))
                    PoGOPillBadge(
                        text: "Start on: \(startScreen)",
                        color: requiresSpecificScreen ? PoGOTheme.sunriseOrange : PoGOTheme.mapTeal,
                        icon: requiresSpecificScreen ? "hand.point.up.left.fill" : "map.fill"
                    )
                }
                Spacer()
                Text(command)
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(accent.opacity(0.12), in: Capsule())
                    .foregroundStyle(accent)
            }
            Text(summary)
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            LinearGradient(
                colors: [palette.cardSurface, accent.opacity(0.06)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            ),
            in: RoundedRectangle(cornerRadius: 15, style: .continuous)
        )
        .overlay(alignment: .leading) {
            UnevenRoundedRectangle(topLeadingRadius: 15, bottomLeadingRadius: 15)
                .fill(accent)
                .frame(width: 4.5)
        }
        .overlay {
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .strokeBorder(accent.opacity(0.22), lineWidth: 1)
        }
    }
}

// MARK: - 1. Daily & Play Page

struct DailyPlayPage: WorkflowPage {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void

    @State private var starterStepMode = "all"
    @State private var starterSteps: Set<StarterStep> = []
    @State private var starterIncludeTrade = false
    @State private var starterReplayGBL = false
    @State private var starterNoSleep = false
    @State private var starterNoLateJoin = false
    @State private var starterBerries = "3"

    @State private var enderMode = "full"
    @State private var enderNoMeltan = false

    @State private var buddySkipBattle = false
    @State private var buddyBerries = "3"

    @State private var playSpend = ""

    @State private var catchMode = "auto"
    @State private var catchCount = ""
    @State private var catchThrows = ""
    @State private var catchBerry = "default"
    @State private var catchNoNanab = false
    @State private var catchNoSleep = false
    @State private var catchAITune = false

    @State private var researchMode = "full"
    @State private var researchNoSleep = false

    @State private var meltanSkipSend = false
    @State private var meltanIfDue = false
    @State private var meltanNoSleep = false

    var body: some View {
        let selectedTargets = WorkflowInput.registeredTargets(model.resolveTargets(for: .selectableDevices()))
        let joinTargets = WorkflowInput.localTargets(selectedTargets)
        let allScopeTargets = model.resolveTargets(for: .allInScope)
        let accounts = WorkflowInput.accountTargets(
            selectedTargets, pool: model.inScopeConnectedDevices, roles: model.localStatus?.roles ?? .empty
        )
        let researchTargets = researchMode == "claim-all" ? selectedTargets : accounts
        let canStart = WorkflowInput.validStarter(
            mode: starterStepMode, steps: starterSteps, includeTrade: starterIncludeTrade, berries: starterBerries
        )
        let canCatch = WorkflowInput.validNumber(catchCount, optional: true) && WorkflowInput.validNumber(catchThrows, optional: true)

        LazyVStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Daily & Play",
                subtitle: "Morning starter, evening ender, buddy hearts, screen-driven play, catching, research, and Meltan boxes.",
                icon: "sun.max.fill",
                gradient: PoGOTheme.dailyGradient
            )
            TargetPreviewBar(title: "Selected Connected Devices", resolution: selectedTargets)

            WorkflowCard(
                title: "Start the Day",
                command: "starter.py",
                summary: "GO Plus, buddy care, Blanche training battle, special trade, free Mega Evolutions, gym berries, bag cleanup, research claims, gifts, GBL, and a second buddy round.",
                icon: "sunrise.fill",
                accent: PoGOTheme.sunriseOrange
            ) {
                Picker("Steps", selection: $starterStepMode) {
                    Text("Default steps").tag("all")
                    Text("Only selected (--only)").tag("only")
                    Text("Skip selected (--skip)").tag("skip")
                }
                .pickerStyle(.segmented)

                if starterStepMode != "all" {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 105), spacing: 6)], spacing: 6) {
                        ForEach(StarterStep.allCases) { step in
                            Toggle(step.label, isOn: Binding(
                                get: { starterSteps.contains(step) },
                                set: { on in
                                    if on { starterSteps.insert(step) } else { starterSteps.remove(step) }
                                }
                            ))
                            .toggleStyle(.button)
                            .controlSize(.small)
                        }
                    }
                }

                HStack(spacing: 16) {
                    if starterStepMode != "only" {
                        Toggle("Include trades (--trade)", isOn: $starterIncludeTrade)
                            .disabled(starterStepMode == "skip" && starterSteps.contains(.trade))
                    }
                    Toggle("Replay GBL (--replay-gbl)", isOn: $starterReplayGBL)
                    Toggle("Keep screens on", isOn: $starterNoSleep)
                    Toggle("No late join", isOn: $starterNoLateJoin)
                }
                .font(.callout)
                if !canStart {
                    Text("Choose at least one step to run and enter a berry count from 0 to 3.")
                        .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }

                HStack(spacing: 8) {
                    Text("Berries:").font(.callout)
                    TextField("3", text: $starterBerries).textFieldStyle(.roundedBorder).frame(width: 50)
                    Spacer()
                    Button("Plan") {
                        launch("Starter (Plan)", "starter.py", starterArgs(selectedTargets) + ["--plan"], selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
                    .disabled(!canStart || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                    Button("Dry Run") {
                        launch("Starter (Dry Run)", "starter.py", starterArgs(selectedTargets) + ["--dry-run"], selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!canStart || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                    Button("Join This Mac") {
                        let names = joinTargets.devices.map(\.name)
                        guard !names.isEmpty else { return }
                        model.launchWorkflow(
                            title: "Join Starter (\(names.joined(separator: ", ")))",
                            script: "starter.py",
                            args: ["--join"] + names,
                            targetDevices: names,
                            scopeOverride: .local
                        )
                        openActivity()
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    .help("Join a running Starter on this Mac with \(joinTargets.devices.map(\.name).joined(separator: ", ")).")
                    .disabled(joinTargets.devices.isEmpty || !model.bridgeRunning)
                    Button("Run Starter") {
                        launch("Start the Day", "starter.py", starterArgs(selectedTargets), selectedTargets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                    .disabled(!canStart || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "End the Day",
                command: "ender.py",
                summary: "The full evening run transfers eligible Pokémon, tags 98Plus, trades, cares for buddies, exchanges gifts and opens due Meltan boxes. Ender uses every phone in the active scope.",
                icon: "moon.stars.fill",
                accent: PoGOTheme.stardustIndigo
            ) {
                TargetPreviewBar(title: "Ender Targets", resolution: allScopeTargets)
                HStack(spacing: 14) {
                    Picker("Mode", selection: $enderMode) {
                        Text("Full Evening").tag("full")
                        Text("Prep First (--with-prep)").tag("with-prep")
                        Text("Trades Only (--trades-only)").tag("trades-only")
                        Text("Review Only (--review-only)").tag("review-only")
                        Text("GO Plus Only (--goplus-only)").tag("goplus-only")
                    }
                    .frame(width: 260)
                    if enderMode == "full" || enderMode == "with-prep" {
                        Toggle("Skip Meltan Box (--no-meltan)", isOn: $enderNoMeltan)
                    }
                }
                HStack(spacing: 8) {
                    Button("Plan") {
                        launch("Ender (Plan)", "ender.py", enderArgs() + ["--plan"], allScopeTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.stardustIndigo))
                    if enderMode == "review-only" || enderMode == "goplus-only" {
                        Button("Run Ender") {
                            launch("End the Day", "ender.py", enderArgs(), allScopeTargets)
                        }
                        .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.storageGradient))
                        .disabled(allScopeTargets.devices.isEmpty || !model.bridgeRunning)
                    } else {
                        ConfirmWorkflowButton(
                            label: "Run Ender",
                            message: model.runScope.enderConfirmation,
                            model: model, targets: allScopeTargets
                        ) { [args = enderArgs()] in
                            launch("End the Day", "ender.py", args, allScopeTargets)
                        }
                    }
                }
            }

            WorkflowCard(
                title: "Buddy Hearts",
                command: "buddy.py",
                summary: "Feed berries, take snapshot, pet buddy, and optionally battle Blanche for Battle Together.",
                icon: "heart.fill",
                accent: PoGOTheme.giftPink
            ) {
                HStack(spacing: 8) {
                    Text("Berries:")
                    TextField("3", text: $buddyBerries).textFieldStyle(.roundedBorder).frame(width: 50)
                    Toggle("Skip training battle", isOn: $buddySkipBattle)
                    Spacer()
                    Button("Plan") {
                        launch("Buddy (Plan)", "buddy.py", buddyArgs(selectedTargets) + ["--plan"], selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.giftPink))
                    .disabled(!WorkflowInput.validNumber(buddyBerries, in: 0...3))
                    Button("Dry Run") {
                        launch("Buddy (Dry Run)", "buddy.py", buddyArgs(selectedTargets) + ["--dry-run"], selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!WorkflowInput.validNumber(buddyBerries, in: 0...3))
                    Button("Run Buddy") {
                        launch("Buddy Hearts", "buddy.py", buddyArgs(selectedTargets), selectedTargets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(!WorkflowInput.validNumber(buddyBerries, in: 0...3) || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Play Whatever Is On Screen",
                command: "play.py",
                summary: "Inspects each phone's current screen and starts GBL, gym berries, gifts, or reward catching automatically.",
                startScreen: "GBL, Gym Defender, Friends, or Reward/Encounter",
                requiresSpecificScreen: true,
                icon: "sparkles",
                accent: PoGOTheme.pokeStopBlue
            ) {
                HStack(spacing: 8) {
                    Text("Gym berry budget (--spend):")
                    TextField("Optional", text: $playSpend).textFieldStyle(.roundedBorder).frame(width: 85)
                    Spacer()
                    Button("Plan (Read Screens)") {
                        var args = selectedTargets.cliDeviceArgs + ["--plan"]
                        if let n = Int(playSpend), n > 0 { args += ["--spend", String(n)] }
                        launch("Play (Plan)", "play.py", args, selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!WorkflowInput.validNumber(playSpend, optional: true))
                    Button("Run Play") {
                        var args = selectedTargets.cliDeviceArgs
                        if let n = Int(playSpend), n > 0 { args += ["--spend", String(n)] }
                        launch("Play On Screen", "play.py", args, selectedTargets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.tradingGradient))
                    .disabled(!WorkflowInput.validNumber(playSpend, optional: true) || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Catch Rewards & Encounters",
                command: "catch.py",
                summary: "Catches award queues, GO Pass / Event Pass orange Pokémon tiles, research CLAIM buttons, or hand-opened wild encounters.",
                startScreen: "Award Card, GO Pass, Research CLAIM, or Wild Encounter",
                requiresSpecificScreen: true,
                icon: "scope",
                accent: PoGOTheme.ballRed
            ) {
                HStack(spacing: 12) {
                    Picker("Mode", selection: $catchMode) {
                        Text("Auto (read screen)").tag("auto")
                        Text("Award queue").tag("award")
                        Text("GO Pass").tag("pass")
                        Text("Research CLAIM").tag("research")
                        Text("Wild Encounter").tag("encounter")
                    }
                    .frame(width: 205)
                    Picker("Berry", selection: $catchBerry) {
                        Text("Default").tag("default")
                        Text("Nanab").tag("nanab")
                        Text("Pinap").tag("pinap")
                        Text("Razz").tag("razz")
                    }
                    .frame(width: 145)
                    .disabled(catchNoNanab)
                    Text("Count:")
                    TextField("All", text: $catchCount).textFieldStyle(.roundedBorder).frame(width: 55)
                    Text("Throws:")
                    TextField("Auto", text: $catchThrows).textFieldStyle(.roundedBorder).frame(width: 60)
                }
                HStack(spacing: 8) {
                    Toggle("No berries", isOn: $catchNoNanab)
                    Toggle("Keep screens on", isOn: $catchNoSleep)
                    if catchMode == "encounter" {
                        Toggle("AI Throw Tune (\(model.aiBackend))", isOn: $catchAITune)
                            .disabled(model.aiBackend == "off")
                    }
                    Spacer()
                    Button("Dry Run") {
                        launch("Catch (Dry Run)", "catch.py", catchArgs(selectedTargets) + ["--dry-run"], selectedTargets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.ballRed))
                    .disabled(!canCatch)
                    Button("Run Catch") {
                        launch("Catch Rewards", "catch.py", catchArgs(selectedTargets), selectedTargets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: LinearGradient(colors: [PoGOTheme.ballRed, PoGOTheme.ballCoral], startPoint: .topLeading, endPoint: .bottomTrailing)))
                    .disabled(!canCatch || selectedTargets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Research Power-Up & Claims",
                command: "research.py",
                summary: "Completes TODAY power-up tasks using your strongest raid attackers (never past level 40) and claims rewards.",
                icon: "binoculars.fill",
                accent: PoGOTheme.luckyGold
            ) {
                if researchTargets.devices != selectedTargets.devices {
                    TargetPreviewBar(title: "Research targets", resolution: researchTargets)
                }
                HStack(spacing: 8) {
                    Picker("Action", selection: $researchMode) {
                        Text("Power up & claim").tag("full")
                        Text("Claim all TODAY (--claim-all)").tag("claim-all")
                        Text("Claim non-field (--claim-only)").tag("claim-only")
                    }
                    .frame(width: 275)
                    Toggle("Keep screens on", isOn: $researchNoSleep)
                    Spacer()
                    // Older workers execute --claim-all even if --plan is also present.
                    if researchMode != "claim-all" {
                        Button("Plan (Read Tasks)") {
                            launch("Research (Plan)", "research.py", researchArgs(researchTargets) + ["--plan"], researchTargets)
                        }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.luckyGold))
                    }
                    Button("Run Research") {
                        launch("Research", "research.py", researchArgs(researchTargets), researchTargets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(researchTargets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Meltan Mystery Box",
                command: "meltan.py",
                summary: "Sends one safe spare shiny per due phone to Pokémon HOME, reconnects GO Plus, and opens every Mystery Box together.",
                icon: "shippingbox.fill",
                accent: PoGOTheme.raidPurple
            ) {
                if accounts.devices != selectedTargets.devices {
                    TargetPreviewBar(title: "Meltan targets", resolution: accounts)
                }
                HStack(spacing: 8) {
                    Toggle("Only due (--if-due)", isOn: $meltanIfDue)
                    Toggle("Skip HOME send", isOn: $meltanSkipSend)
                    Toggle("Keep screens on", isOn: $meltanNoSleep)
                    Spacer()
                    Button("Plan") {
                        launch("Meltan (Plan)", "meltan.py", meltanArgs(accounts) + ["--plan"], accounts)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.raidPurple))
                    if meltanSkipSend {
                        Button("Run Meltan") {
                            launch("Meltan Mystery Box", "meltan.py", meltanArgs(accounts), accounts)
                        }
                        .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.storageGradient))
                        .disabled(accounts.devices.isEmpty || !model.bridgeRunning)
                    } else {
                        ConfirmWorkflowButton(
                            label: "Run Meltan",
                            message: "This permanently sends a shiny from each eligible phone to Pokémon HOME on \(model.localStatus?.roles?.homeDevice ?? "the configured HOME phone"). GO Plus reconnects across the active scope.",
                            model: model, targets: accounts
                        ) { [args = meltanArgs(accounts)] in
                            launch("Meltan Mystery Box", "meltan.py", args, accounts)
                        }
                    }
                }
            }
        }
    }

    private func starterArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if starterStepMode == "only" && !starterSteps.isEmpty {
            args += ["--only"] + StarterStep.allCases.filter { starterSteps.contains($0) }.map(\.rawValue)
        } else if starterStepMode == "skip" && !starterSteps.isEmpty {
            args += ["--skip"] + StarterStep.allCases.filter { starterSteps.contains($0) }.map(\.rawValue)
        }
        if starterIncludeTrade && starterStepMode != "only" && !(starterStepMode == "skip" && starterSteps.contains(.trade)) {
            args.append("--trade")
        }
        if starterReplayGBL { args.append("--replay-gbl") }
        if starterNoSleep { args.append("--no-sleep") }
        if starterNoLateJoin { args.append("--no-late-join") }
        if let b = Int(starterBerries), b != 3, b >= 0 { args += ["--berries", String(b)] }
        return args
    }

    private func enderArgs() -> [String] {
        var args: [String] = []
        switch enderMode {
        case "with-prep": args.append("--with-prep")
        case "trades-only": args.append("--trades-only")
        case "review-only": args.append("--review-only")
        case "goplus-only": args.append("--goplus-only")
        default: break
        }
        if enderNoMeltan && (enderMode == "full" || enderMode == "with-prep") { args.append("--no-meltan") }
        return args
    }

    private func buddyArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if buddySkipBattle { args += ["--skip", "battle"] }
        if let b = Int(buddyBerries), b != 3, b >= 0 { args += ["--berries", String(b)] }
        return args
    }

    private func catchArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if catchMode != "auto" { args += ["--mode", catchMode] }
        if let c = Int(catchCount), c > 0 { args += ["--count", String(c)] }
        if let t = Int(catchThrows), t > 0 { args += ["--throws", String(t)] }
        if catchBerry != "default" && !catchNoNanab { args += ["--berry", catchBerry] }
        if catchNoNanab { args.append("--no-nanab") }
        if catchNoSleep { args.append("--no-sleep") }
        if catchMode == "encounter" && catchAITune && model.aiBackend != "off" {
            args.append("--sol-tune")
        }
        return args
    }

    private func researchArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if researchMode == "claim-all" { args.append("--claim-all") }
        else if researchMode == "claim-only" { args.append("--claim-only") }
        if researchNoSleep { args.append("--no-sleep") }
        return args
    }

    private func meltanArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if meltanIfDue { args.append("--if-due") }
        if meltanSkipSend { args.append("--skip-send") }
        if meltanNoSleep { args.append("--no-sleep") }
        return args
    }

}

// MARK: - 2. Gifts, GBL & Friends Page

struct SocialGBLPage: WorkflowPage {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void

    @State private var giftAll = true
    @State private var giftCount = "10"
    @State private var giftMaxCycles = "100"
    @State private var giftOnly = false
    @State private var giftSpend = ""

    @State private var berrySpend = "10"

    @State private var gblCount = "5"
    @State private var gblAllotment = "25"

    @State private var battleDeviceA = ""
    @State private var battleDeviceB = ""
    @State private var battleCount = "1"
    @State private var battleFirst = false

    @State private var friendSourceMode = "public"
    @State private var friendCount = "100"
    @State private var friendSourceURL = ""
    @State private var friendCode = ""
    @State private var friendCodesFile = ""

    @State private var removeHearts = 0
    @State private var removeLimit = "20"
    @State private var removeWholeList = false

    var body: some View {
        let targets = WorkflowInput.selectedTargets(model.resolveTargets(for: .selectableDevices()))
        let androidTargets = model.resolveTargets(for: .selectableDevices(androidOnly: true))
        let pairResolution = model.resolveTargets(for: .sameHostPair(battleDeviceA, battleDeviceB))
        let validFriends = WorkflowInput.validFriendSource(mode: friendSourceMode, code: friendCode, file: friendCodesFile)
            && (friendSourceMode == "single" || WorkflowInput.validNumber(friendCount))
        let validGifts = WorkflowInput.validNumber(giftAll ? giftMaxCycles : giftCount)
            && (giftOnly || WorkflowInput.validNumber(giftSpend, optional: true))
        let validPair = pairResolution.warning == nil && WorkflowInput.validDailyPairs(pairResolution.devices)
            && WorkflowInput.validNumber(battleCount)

        LazyVStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Gifts, GBL & Friends",
                subtitle: "Exchange gifts, feed gym defenders, battle in GO Battle League, and auto-fetch trainer codes.",
                icon: "gift.fill",
                gradient: PoGOTheme.socialGradient
            )
            TargetPreviewBar(title: "Selected Connected Devices", resolution: targets)

            WorkflowCard(
                title: "Add Friends",
                command: "add_friends.py",
                summary: "Automatically fetches fresh trainer codes from pokemongofriendcodes.com, navigates from Map/Profile/Friends to Add Friend automatically, and skips codes already sent.",
                startScreen: "Map, Friends, or Add Friend (auto-navigates)",
                icon: "person.badge.plus",
                accent: PoGOTheme.mapTeal
            ) {
                Picker("Code Source", selection: $friendSourceMode) {
                    Text("Auto-Fetch Public").tag("public")
                    Text("Single Code").tag("single")
                    Text("Codes File").tag("file")
                }
                .pickerStyle(.segmented)

                if friendSourceMode != "single" {
                    HStack(spacing: 8) {
                        Text("Requests per phone:")
                        TextField("100", text: $friendCount).textFieldStyle(.roundedBorder).frame(width: 65)
                        ForEach(["10", "25", "50", "100"], id: \.self) { preset in
                            Button(preset) { friendCount = preset }
                                .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                        }
                        Spacer()
                    }
                }

                if friendSourceMode == "public" {
                    HStack(spacing: 8) {
                        Image(systemName: "globe")
                            .foregroundStyle(PoGOTheme.mapTeal)
                        Text("Pulls live codes from https://pokemongofriendcodes.com/ (custom URL optional):")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    TextField("Default: https://pokemongofriendcodes.com/", text: $friendSourceURL)
                        .textFieldStyle(.roundedBorder)
                } else if friendSourceMode == "single" {
                    TextField("12-digit trainer code (e.g. 1234 5678 9012)", text: $friendCode)
                        .textFieldStyle(.roundedBorder)
                } else {
                    TextField("File name in config dir (e.g. trainer-codes.txt) or full path", text: $friendCodesFile)
                        .textFieldStyle(.roundedBorder)
                }
                if !validFriends {
                    Text("Enter a positive request count and provide a 12-digit code or file for the selected source.")
                        .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }

                HStack(spacing: 8) {
                    Button("Check Screen") {
                        launch("Add Friends (Check)", "add_friends.py", addFriendsArgs(targets) + ["--check"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Plan (Fetch & Preview)") {
                        launch("Add Friends (Plan)", "add_friends.py", addFriendsArgs(targets) + ["--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    Button("Run Add Friends") {
                        launch("Add Friends", "add_friends.py", addFriendsArgs(targets), targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(targets.devices.isEmpty || !model.bridgeRunning)
                }
                .disabled(!validFriends)
            }

            WorkflowCard(
                title: "Gifts & Gym Berries",
                command: "gift.py",
                summary: "Opens/sends gifts on the friends list; phones parked on a gym defender screen feed berries unless Gifts Only is checked.",
                startScreen: "Friends List, Map, or Gym Defender",
                requiresSpecificScreen: true,
                icon: "gift.fill",
                accent: PoGOTheme.giftPink
            ) {
                HStack(spacing: 12) {
                    Toggle("All (--all)", isOn: $giftAll)
                    if !giftAll {
                        Text("Count:")
                        TextField("10", text: $giftCount).textFieldStyle(.roundedBorder).frame(width: 60)
                    } else {
                        Text("Max cycles:")
                        TextField("100", text: $giftMaxCycles).textFieldStyle(.roundedBorder).frame(width: 65)
                    }
                    Toggle("Gifts only", isOn: $giftOnly)
                    Text("Gym spend:")
                    TextField("Auto", text: $giftSpend).textFieldStyle(.roundedBorder).frame(width: 60)
                        .disabled(giftOnly)
                }
                HStack(spacing: 8) {
                    Button("Plan") {
                        launch("Gifts (Plan)", "gift.py", giftArgs(targets) + ["--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.giftPink))
                    Button("Run Gifts") {
                        launch("Gifts", "gift.py", giftArgs(targets), targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.socialGradient))
                    .disabled(targets.devices.isEmpty || !model.bridgeRunning)
                }
                .disabled(!validGifts)
            }

            WorkflowCard(
                title: "Gym Berries Only",
                command: "scripts/berry.py",
                summary: "Feeds gym defenders on phones parked on a gym feeding screen without falling back to gifts.",
                startScreen: "Gym Defender Feeding Screen",
                requiresSpecificScreen: true,
                icon: "leaf.fill",
                accent: PoGOTheme.mapMint
            ) {
                HStack(spacing: 8) {
                    Text("Berry budget (--spend):")
                    TextField("10", text: $berrySpend).textFieldStyle(.roundedBorder).frame(width: 70)
                    Spacer()
                    Button("Check") {
                        launch("Berries (Check)", "scripts/berry.py", targets.cliDeviceArgs + ["--check"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Plan") {
                        launch("Berries (Plan)", "scripts/berry.py", berryArgs(targets) + ["--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    .disabled(!WorkflowInput.validNumber(berrySpend))
                    Button("Run Berries") {
                        launch("Gym Berries", "scripts/berry.py", berryArgs(targets), targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(!WorkflowInput.validNumber(berrySpend) || targets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "GO Battle League",
                command: "gbl.py / gbl_day.py",
                summary: "Play a GBL set or supervise multiple sets up to a battle limit. The in-game daily allowance can vary.",
                startScreen: "Map or GBL Screen",
                icon: "bolt.shield.fill",
                accent: PoGOTheme.stardustIndigo
            ) {
                HStack(spacing: 10) {
                    Text("Set battles:")
                    TextField("5", text: $gblCount).textFieldStyle(.roundedBorder).frame(width: 55)
                    Button("Check") {
                        launch("GBL (Check)", "gbl.py", targets.cliDeviceArgs + ["--check"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Plan") {
                        launch("GBL (Plan)", "gbl.py", targets.cliDeviceArgs + ["--count", gblCount, "--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.stardustIndigo))
                    .disabled(!WorkflowInput.validNumber(gblCount))
                    Button("Run GBL Set") {
                        launch("GBL Set (\(gblCount))", "gbl.py", targets.cliDeviceArgs + ["--count", gblCount], targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: LinearGradient(colors: [PoGOTheme.stardustIndigo, PoGOTheme.pokeStopBlue], startPoint: .topLeading, endPoint: .bottomTrailing)))
                    .disabled(!WorkflowInput.validNumber(gblCount) || targets.devices.isEmpty || !model.bridgeRunning)
                }
                Divider()
                HStack(spacing: 10) {
                    Text("Day battle limit:")
                    TextField("25", text: $gblAllotment).textFieldStyle(.roundedBorder).frame(width: 55)
                    Spacer()
                    Button("Run GBL Day") {
                        launch("Full Day GBL", "gbl_day.py", targets.cliDeviceArgs + ["--allotment", gblAllotment], targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.socialGradient))
                    .disabled(!WorkflowInput.validNumber(gblAllotment) || targets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Friendly Battle Pair",
                command: "scripts/battle.py",
                summary: "Run paired friendly battles between two calibrated phones attached to the same computer.",
                startScreen: "Friend Profile (--first) or Battle Screen",
                requiresSpecificScreen: true,
                icon: "figure.fencing",
                accent: PoGOTheme.sunriseOrange
            ) {
                HStack(spacing: 10) {
                    Picker("Phone A", selection: $battleDeviceA) {
                        Text("Select…").tag("")
                        ForEach(model.inScopeConnectedDevices) { dev in
                            Text("\(dev.name) (\(dev.attachedMachine ?? "local"))").tag(dev.name)
                        }
                    }
                    Picker("Phone B", selection: $battleDeviceB) {
                        Text("Select…").tag("")
                        ForEach(model.inScopeConnectedDevices) { dev in
                            Text("\(dev.name) (\(dev.attachedMachine ?? "local"))").tag(dev.name)
                        }
                    }
                    Text("Count:")
                    TextField("1", text: $battleCount).textFieldStyle(.roundedBorder).frame(width: 50)
                }
                if let warn = pairResolution.warning {
                    Text(warn).font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }
                HStack(spacing: 8) {
                    Toggle("Start from friend Battle button", isOn: $battleFirst)
                    Spacer()
                    Button("Plan") {
                        launch("Battle (Plan)", "scripts/battle.py", battleArgs(pairResolution) + ["--plan"], pairResolution)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
                    .disabled(!validPair || !model.bridgeRunning)
                    Button("Dry Run") {
                        launch("Battle (Dry Run)", "scripts/battle.py", battleArgs(pairResolution) + ["--dry-run"], pairResolution)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!validPair || !model.bridgeRunning)
                    Button("Run Battle") {
                        launch("Friendly Battle", "scripts/battle.py", battleArgs(pairResolution), pairResolution)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                    .disabled(!validPair || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Remove Inactive Friends (Android)",
                command: "remove_friends.py",
                summary: "Lists or removes friends who sent no gift, carry no halo, and sit at or under the chosen heart count.",
                startScreen: "Friends List (sorted lowest friendship first)",
                requiresSpecificScreen: true,
                icon: "person.badge.minus",
                accent: PoGOTheme.ballRed
            ) {
                TargetPreviewBar(title: "Selected Android phones", resolution: androidTargets)
                HStack(spacing: 10) {
                    Picker("Max hearts", selection: $removeHearts) {
                        ForEach(0...3, id: \.self) { h in Text("≤ \(h) hearts").tag(h) }
                    }
                    .frame(width: 150)
                    Text("Limit:")
                    TextField("20", text: $removeLimit).textFieldStyle(.roundedBorder).frame(width: 55)
                    Toggle("Whole list", isOn: $removeWholeList)
                    Spacer()
                }
                HStack(spacing: 8) {
                    Button("List Only (Safe)") {
                        removeFriends(androidTargets, confirm: false)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(androidTargets.devices.isEmpty || !model.bridgeRunning)
                    ConfirmWorkflowButton(
                        label: "Remove Friends",
                        message: "This permanently removes up to \(removeLimit) friends per phone with at most \(removeHearts) heart(s), no gift, and no halo.",
                        model: model, targets: androidTargets
                    ) {
                        removeFriends(androidTargets, confirm: true)
                    }
                }
                .disabled(!WorkflowInput.validNumber(removeLimit))
            }
        }
        .onAppear {
            if battleDeviceA.isEmpty, let first = model.inScopeConnectedDevices.first { battleDeviceA = first.name }
            if battleDeviceB.isEmpty, model.inScopeConnectedDevices.count >= 2 { battleDeviceB = model.inScopeConnectedDevices[1].name }
        }
    }

    private func giftArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if giftAll {
            args.append("--all")
            if let m = Int(giftMaxCycles), m > 0 { args += ["--max-cycles", String(m)] }
        } else {
            args += ["--count", giftCount.isEmpty ? "1" : giftCount]
        }
        if giftOnly { args.append("--gifts-only") }
        if !giftOnly, let s = Int(giftSpend), s > 0 { args += ["--spend", String(s)] }
        return args
    }

    private func berryArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if let s = Int(berrySpend), s > 0 { args += ["--spend", String(s)] }
        return args
    }

    private func battleArgs(_ res: TargetResolution) -> [String] {
        var args = res.cliDeviceArgs
        if let c = Int(battleCount), c > 0 { args += ["--count", String(c)] }
        if battleFirst { args.append("--first") }
        return args
    }

    private func addFriendsArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        args += ["--count", friendSourceMode == "single" ? "1" : friendCount]
        if friendSourceMode == "public" {
            let url = friendSourceURL.trimmingCharacters(in: .whitespacesAndNewlines)
            if !url.isEmpty { args += ["--source-url", url] }
        } else if friendSourceMode == "single" {
            let code = friendCode.trimmingCharacters(in: .whitespacesAndNewlines)
            args += ["--code", code]
        } else if friendSourceMode == "file" {
            let file = friendCodesFile.trimmingCharacters(in: .whitespacesAndNewlines)
            args += ["--codes-file", file]
        }
        return args
    }

    private func removeFriends(_ targets: TargetResolution, confirm: Bool) {
        guard !targets.devices.isEmpty, WorkflowInput.validNumber(removeLimit) else { return }
        for batch in WorkflowInput.removalBatches(targets.devices) {
            let args = WorkflowInput.removalArgs(
                batch, hearts: removeHearts, limit: removeLimit, wholeList: removeWholeList, confirm: confirm
            )
            model.launchWorkflow(
                title: confirm ? "Remove Friends" : "Remove Friends (List)",
                script: "remove_friends.py", args: args, targetDevices: batch.map(\.name),
                scopeOverride: batch[0].isOnLocalMac ? .local : model.runScope
            )
        }
        openActivity()
    }

}

// MARK: - 3. Trading Page

struct TradingPage: WorkflowPage {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void

    @State private var priorityTrades = "100"
    @State private var priorityShinyFirst = false

    @State private var specialCount = "1"
    @State private var specialAll = false
    @State private var specialIgnoreToday = false
    @State private var specialMaxDust = "40000"

    @State private var collectTrades = "100"
    @State private var collectMode = "full"
    @State private var collectFinishNight = false
    @State private var proposalID = ""

    @State private var dailyTrades = "100"
    @State private var dailyCoreOnly = false
    @State private var dailyReuseCounts = false

    @State private var tradeA = ""
    @State private var tradeB = ""
    @State private var tradeCount = "100"
    @State private var tradeFromSelection = false

    var body: some View {
        let selectable = WorkflowInput.selectedTargets(model.resolveTargets(for: .selectableDevices()))
        let pairRes = model.resolveTargets(for: .sameHostPair(tradeA, tradeB))
        let roles = model.localStatus?.roles ?? .empty
        let roster = WorkflowInput.accountTargets(selectable, pool: model.inScopeConnectedDevices, roles: roles)
        let accounts = WorkflowInput.accountNames(roster.devices, roles: roles)
        let exclusions = WorkflowInput.priorityExclusions(accounts, known: model.allDevices, roles: roles)
        let allAccounts = WorkflowInput.accountNames(model.inScopeConnectedDevices, roles: roles)
        let receiver = roles.receiver.map { roles.aliases[$0] ?? $0 }
        let receiverMissing = receiver.map { allAccounts.contains($0) && !accounts.contains($0) } ?? false
        let validRoster = accounts.count >= 2 && !receiverMissing && model.bridgeRunning
        let validPriority = validRoster && WorkflowInput.validNumber(priorityTrades, in: 1...100)
        let validSpecial = validRoster && (receiver.map { accounts.contains($0) } ?? true)
            && (specialAll || WorkflowInput.validNumber(specialCount)) && WorkflowInput.validNumber(specialMaxDust, in: 0...Int.max)
        let validDaily = WorkflowInput.validDailyPairs(selectable.devices) && WorkflowInput.validNumber(dailyTrades, in: 1...100)
        let validDirect = pairRes.warning == nil && WorkflowInput.validDailyPairs(pairRes.devices) && WorkflowInput.validNumber(tradeCount)
        let proposal = WorkflowInput.proposalArgs(accounts, allInScope: allAccounts)

        LazyVStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Fleet Trading",
                subtitle: "Receiver-first priority trades, shiny special trades, Lucky Dex collection, and direct same-host pairs.",
                icon: "arrow.left.arrow.right.circle.fill",
                gradient: PoGOTheme.tradingGradient
            )
            TargetPreviewBar(title: "Participating accounts", resolution: roster)
            if receiverMissing && !roster.devices.isEmpty {
                Text("Include the connected receiver for receiver-first, special and collector trades.")
                    .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
            }

            WorkflowCard(
                title: "Receiver-First Priority Trades",
                command: "priority_trade.py",
                summary: "Fills XXL/XXS, ReceiverLucky, and ReceiverPerfect for the receiver while the other two phones trade in parallel across online Macs.",
                icon: "crown.fill",
                accent: PoGOTheme.luckyGold
            ) {
                HStack(spacing: 8) {
                    Text("Daily cap:")
                    TextField("100", text: $priorityTrades).textFieldStyle(.roundedBorder).frame(width: 65)
                    Toggle("Shiny gaps first (--shiny-first)", isOn: $priorityShinyFirst)
                    Spacer()
                    Button("Plan") {
                        launch("Priority Trade (Plan)", "priority_trade.py", priorityArgs(exclusions) + ["--plan"], roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.luckyGold))
                    .disabled(!validPriority)
                    Button("Run Priority Trades") {
                        launch("Priority Trades", "priority_trade.py", priorityArgs(exclusions), roster)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                    .disabled(!validPriority)
                }
            }

            WorkflowCard(
                title: "Daily Special Trade",
                command: "special_trade.py",
                summary: "Fills the receiver's shiny Dex gaps with a spare legendary from any connected partner across online Macs.",
                icon: "sparkle",
                accent: PoGOTheme.pokeStopBlue
            ) {
                HStack(spacing: 12) {
                    Toggle("All remaining today (--all)", isOn: $specialAll)
                    if !specialAll {
                        Text("Count:")
                        TextField("1", text: $specialCount).textFieldStyle(.roundedBorder).frame(width: 50)
                    }
                    Toggle("Check live (--ignore-today)", isOn: $specialIgnoreToday)
                    Text("Max dust:")
                    TextField("40000", text: $specialMaxDust).textFieldStyle(.roundedBorder).frame(width: 80)
                }
                HStack(spacing: 8) {
                    Button("List Targets") {
                        submit("Special Trade (List)", "special_trade.py", ["--list"])
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Plan") {
                        launch("Special Trade (Plan)", "special_trade.py", specialArgs(roster) + ["--plan"], roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    .disabled(!validSpecial)
                    Button("Run Special Trade") {
                        launch("Special Trade", "special_trade.py", specialArgs(roster), roster)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.tradingGradient))
                    .disabled(!validSpecial)
                }
            }

            WorkflowCard(
                title: "Collector & Guaranteed Lucky Trades",
                command: "collect_trades.py",
                summary: "Collects Lucky Dex gaps and exchanges valuable spares across hosts; supports quoting and approving Guaranteed Lucky Friends trades.",
                icon: "star.circle.fill",
                accent: PoGOTheme.mapTeal
            ) {
                HStack(spacing: 12) {
                    Picker("Mode", selection: $collectMode) {
                        Text("Full Collector").tag("full")
                        Text("Targets Only").tag("targets-only")
                        Text("XXL/XXS Size Only").tag("size-only")
                        Text("Collect-All Only").tag("collect-all-only")
                        Text("Rolycoly Only").tag("rolycoly-only")
                    }
                    .frame(width: 200)
                    Text("Cap:")
                    TextField("100", text: $collectTrades).textFieldStyle(.roundedBorder).frame(width: 60)
                    Toggle("Finish Night (--finish-night)", isOn: $collectFinishNight)
                        .disabled(!WorkflowInput.supportsFinishNight(collectMode))
                        .onChange(of: collectMode) { _, mode in
                            if !WorkflowInput.supportsFinishNight(mode) { collectFinishNight = false }
                        }
                }
                HStack(spacing: 8) {
                    Button("Plan") {
                        launch("Collect Trades (Plan)", "collect_trades.py", collectArgs(roster) + ["--plan"], roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    Button("Dry Run") {
                        launch("Collect Trades (Dry Run)", "collect_trades.py", collectArgs(roster) + ["--dry-run"], roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(collectFinishNight)
                    Button("Run Collector") {
                        launch("Collect Trades", "collect_trades.py", collectArgs(roster), roster)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                }
                .disabled(!validRoster || !WorkflowInput.validNumber(collectTrades, in: 1...100))
                Divider()
                Text("Select two accounts to quote that pair, or select all to use configured pairs. Approval uses the saved proposal ID and its original pair.")
                    .font(.caption).foregroundStyle(.secondary)
                HStack(spacing: 8) {
                    Button("Plan Guaranteed") {
                        guard let proposal else { return }
                        launch("Guaranteed Proposals (Plan)", "collect_trades.py", proposal + ["--plan"], roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.luckyGold))
                    .disabled(proposal == nil || !model.bridgeRunning)
                    Button("Live Quote") {
                        guard let proposal else { return }
                        launch("Guaranteed Proposals", "collect_trades.py", proposal, roster)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
                    .disabled(proposal == nil || !model.bridgeRunning)
                    TextField("Proposal ID", text: $proposalID).textFieldStyle(.roundedBorder).frame(width: 145)
                    Button("Approve") {
                        let id = proposalID.trimmingCharacters(in: .whitespacesAndNewlines)
                        submit("Approve Guaranteed \(id)", "collect_trades.py", ["--approve-guaranteed", id])
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                    .disabled(proposalID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !model.bridgeRunning)
                    Button("Decline") {
                        let id = proposalID.trimmingCharacters(in: .whitespacesAndNewlines)
                        submit("Decline Guaranteed \(id)", "collect_trades.py", ["--decline-guaranteed", id])
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.ballRed))
                    .disabled(proposalID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Daily High-Value Trades",
                command: "daily_trade.py",
                summary: "Runs up to 100 daily IV/XL-reroll trades per attached same-host pair using 98Plus coverage and raid/Mega rankings.",
                icon: "arrow.triangle.2.circlepath",
                accent: PoGOTheme.stardustIndigo
            ) {
                if roster.devices != selectable.devices {
                    TargetPreviewBar(title: "Daily trade phones", resolution: selectable)
                }
                if !validDaily {
                    Text("Select exactly two phones on each participating Mac and enter a cap from 1 to 100.")
                        .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }
                HStack(spacing: 8) {
                    Text("Trades:")
                    TextField("100", text: $dailyTrades).textFieldStyle(.roundedBorder).frame(width: 65)
                    Toggle("Core 45 families", isOn: $dailyCoreOnly)
                    Toggle("Reuse counts", isOn: $dailyReuseCounts)
                    Spacer()
                    Button("Plan") {
                        launch("Daily Trade (Plan)", "daily_trade.py", dailyArgs(selectable) + ["--plan"], selectable)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.stardustIndigo))
                    .disabled(!validDaily || !model.bridgeRunning)
                    Button("Dry Run") {
                        launch("Daily Trade (Dry Run)", "daily_trade.py", dailyArgs(selectable) + ["--dry-run"], selectable)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!validDaily || !model.bridgeRunning)
                    Button("Run Daily Trade") {
                        launch("Daily Trade", "daily_trade.py", dailyArgs(selectable), selectable)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(!validDaily || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Direct Pair Trade Loop",
                command: "trade.py",
                summary: "Repeatedly trades whatever selection is prepared on two phones attached to the same computer.",
                startScreen: "Friend Profile (or Trade Selection with --selection)",
                requiresSpecificScreen: true,
                icon: "repeat.circle.fill",
                accent: PoGOTheme.giftPink
            ) {
                HStack(spacing: 10) {
                    Picker("Phone A", selection: $tradeA) {
                        Text("Select…").tag("")
                        ForEach(model.inScopeConnectedDevices) { dev in
                            Text("\(dev.name) (\(dev.attachedMachine ?? "local"))").tag(dev.name)
                        }
                    }
                    Picker("Phone B", selection: $tradeB) {
                        Text("Select…").tag("")
                        ForEach(model.inScopeConnectedDevices) { dev in
                            Text("\(dev.name) (\(dev.attachedMachine ?? "local"))").tag(dev.name)
                        }
                    }
                    Text("Count:")
                    TextField("100", text: $tradeCount).textFieldStyle(.roundedBorder).frame(width: 60)
                }
                if let warn = pairRes.warning {
                    Text(warn).font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }
                HStack(spacing: 8) {
                    Toggle("Start from selection screen (--selection)", isOn: $tradeFromSelection)
                    Spacer()
                    Button("Plan") {
                        launch("Trade Pair (Plan)", "trade.py", directTradeArgs(pairRes) + ["--plan"], pairRes)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.giftPink))
                    .disabled(!validDirect || !model.bridgeRunning)
                    Button("Dry Run") {
                        launch("Trade Pair (Dry Run)", "trade.py", directTradeArgs(pairRes) + ["--dry-run"], pairRes)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!validDirect || !model.bridgeRunning)
                    Button("Run Direct Trade") {
                        launch("Trade \(tradeA) ↔ \(tradeB)", "trade.py", directTradeArgs(pairRes), pairRes)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.socialGradient))
                    .disabled(!validDirect || !model.bridgeRunning)
                }
            }
        }
        .onAppear {
            if tradeA.isEmpty, let first = model.inScopeConnectedDevices.first { tradeA = first.name }
            if tradeB.isEmpty, model.inScopeConnectedDevices.count >= 2 { tradeB = model.inScopeConnectedDevices[1].name }
        }
    }

    private func priorityArgs(_ exclusions: [String]) -> [String] {
        var args = exclusions + ["--trades", priorityTrades]
        if priorityShinyFirst { args.append("--shiny-first") }
        return args
    }

    private func specialArgs(_ res: TargetResolution) -> [String] {
        var args = res.cliDeviceArgs
        if specialAll { args.append("--all") }
        else if let c = Int(specialCount), c > 0 { args += ["--count", String(c)] }
        if specialIgnoreToday { args.append("--ignore-today") }
        args += ["--max-stardust", specialMaxDust]
        return args
    }

    private func collectArgs(_ res: TargetResolution) -> [String] {
        var args = ["--from"] + res.devices.map(\.name) + ["--trades", collectTrades]
        switch collectMode {
        case "targets-only": args.append("--targets-only")
        case "size-only": args.append("--size-only")
        case "rolycoly-only": args.append("--rolycoly-only")
        case "collect-all-only": args.append("--collect-all-only")
        default: break
        }
        if collectFinishNight && WorkflowInput.supportsFinishNight(collectMode) { args.append("--finish-night") }
        return args
    }

    private func dailyArgs(_ res: TargetResolution) -> [String] {
        var args = res.cliDeviceArgs
        if let n = Int(dailyTrades), n > 0 { args += ["--trades", String(n)] }
        if dailyCoreOnly { args.append("--core-only") }
        if dailyReuseCounts { args.append("--reuse-counts") }
        return args
    }

    private func directTradeArgs(_ res: TargetResolution) -> [String] {
        var args = res.cliDeviceArgs
        if let n = Int(tradeCount), n > 0 { args += ["--count", String(n)] }
        if tradeFromSelection { args.append("--selection") }
        return args
    }

}

// MARK: - 4. Storage & Raids Page

struct StorageRaidsPage: WorkflowPage {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void

    @State private var favPrepareTrades = false
    @State private var favKeepOne = ""

    @State private var cleanMode = "low-water"
    @State private var cleanForce = false

    @State private var raidFull = true
    @State private var raidResume = false

    @State private var raidPrepPhase = "all"
    @State private var raidPrepTerm = ""
    @State private var raidPrepTargetCP = ""
    @State private var raidPrepTag = ""

    @State private var clearCount = "5"
    @State private var clearAll = false
    @State private var clearKeepRare = false

    @State private var trashCount = "1"
    @State private var trashAll = false
    @State private var trashMax = "500"

    @State private var tagDevice = ""
    @State private var livingDexMode = "full"
    @State private var spareSpecies = "zacian,zamazenta,mewtwo"
    @State private var spareLimit = ""

    var body: some View {
        let targets = WorkflowInput.selectedTargets(model.resolveTargets(for: .selectableDevices()))
        let local = WorkflowInput.localTargets(targets)
        let roles = model.localStatus?.roles ?? .empty
        let cleanup = WorkflowInput.cleanupTargets(local, roles: roles, sweep: cleanMode == "sweep-traded")
        let tagPhones = model.inScopeConnectedDevices.filter { $0.isOnLocalMac && $0.enabled && !$0.unregistered }
        let singleTarget = model.resolveTargets(for: .singleDevice(tagDevice))
        let canTag = tagPhones.contains(where: { $0.name == tagDevice }) && model.bridgeRunning
        let canTagSpares = canTag && WorkflowInput.validNumber(spareLimit, optional: true)
            && !spareSpecies.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let prepArgs = WorkflowInput.raidPrepArgs(
            local, phase: raidPrepPhase, term: raidPrepTerm, targetCP: raidPrepTargetCP, tag: raidPrepTag
        )
        let clearArgs = WorkflowInput.transferArgs(targets, all: clearAll, count: clearCount, keepRare: clearKeepRare)
        let trashArgs = WorkflowInput.transferArgs(targets, all: trashAll, count: trashCount, cap: trashMax)
        let keep = favKeepOne.trimmingCharacters(in: .whitespacesAndNewlines)
        let canSync = keep.isEmpty || ((keep == "all" || WorkflowInput.validNumber(keep)) && targets.devices.count == 1
            && WorkflowInput.accountNames(targets.devices, roles: roles).first == roles.receiver)

        LazyVStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Storage & Raids",
                subtitle: "Saved search favorites, donor storage cleanup, raid candy planning, audited transfers, and Living Dex tagging.",
                icon: "flame.fill",
                gradient: PoGOTheme.storageGradient
            )
            TargetPreviewBar(title: "Selected Connected Devices", resolution: targets)

            WorkflowCard(
                title: "Saved Storage Searches",
                command: "storage_favorites.py",
                summary: "Synchronizes shared and account-specific favorite searches (98%, SafeTrash, ReceiverLucky, ToPower, Far/Local trade lists).",
                icon: "magnifyingglass.circle.fill",
                accent: PoGOTheme.pokeStopBlue
            ) {
                HStack(spacing: 8) {
                    Toggle("Prepare trades", isOn: $favPrepareTrades)
                    Text("KeepOne:")
                    TextField("e.g. 20 or all", text: $favKeepOne).textFieldStyle(.roundedBorder).frame(width: 110)
                    Spacer()
                    Button("Plan") {
                        launch("Storage Favorites (Plan)", "storage_favorites.py", favArgs(targets) + ["--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!canSync)
                    Button("Sync Favorites") {
                        launch("Sync Storage Favorites", "storage_favorites.py", favArgs(targets), targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.tradingGradient))
                    .disabled(!canSync || targets.devices.isEmpty || !model.bridgeRunning)
                }
                if !canSync {
                    Text("KeepOne needs one receiver handset and a positive count or “all”.")
                        .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }
            }

            WorkflowCard(
                title: "Donor Storage Clean & Traded Sweep (This Mac)",
                command: "storage_clean.py",
                summary: "Cleaning permanently transfers eligible Pokémon. The traded 0–2★ sweep also runs on a selected receiver.",
                icon: "sparkles.rectangle.stack.fill",
                accent: PoGOTheme.mapTeal
            ) {
                TargetPreviewBar(title: "Cleanup targets", resolution: cleanup)
                HStack(spacing: 8) {
                    Picker("Mode", selection: $cleanMode) {
                        Text("Low-water donor clean").tag("low-water")
                        Text("Traded 0–2★ sweep (--sweep-traded)").tag("sweep-traded")
                        Text("After-trades rescue (--after-trades)").tag("after-trades")
                    }
                    .frame(width: 280)
                    Toggle("Force", isOn: $cleanForce)
                    Spacer()
                    Button("Plan") {
                        launch("Storage Clean (Plan)", "storage_clean.py", cleanArgs(cleanup) + ["--plan"], cleanup, scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    .disabled(cleanup.devices.isEmpty || !model.bridgeRunning)
                    ConfirmWorkflowButton(
                        label: "Run Clean",
                        message: "This permanently transfers eligible Pokémon using the \(cleanMode) policy.\(cleanForce ? " Force is on." : "")",
                        model: model, targets: cleanup
                    ) { [args = cleanArgs(cleanup)] in
                        launch("Storage Clean", "storage_clean.py", args, cleanup, scope: .local)
                    }
                }
            }

            WorkflowCard(
                title: "Raid Candy Planner & Storage Scan",
                command: "raidspend.py",
                summary: "Read-only storage scan (`--scan`) and per-type raid attacker candy & XL planning.",
                icon: "flame.fill",
                accent: PoGOTheme.sunriseOrange
            ) {
                HStack(spacing: 8) {
                    Toggle("Include own-candy plan (--full)", isOn: $raidFull)
                    Toggle("Resume scan (--resume)", isOn: $raidResume)
                    Spacer()
                    Button("Generate Report") {
                        var args = targets.cliDeviceArgs
                        if raidFull { args.append("--full") }
                        submit("Raid Spend Report", "raidspend.py", args, names: targets.devices.map(\.name))
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
                    Button("Scan Connected Phones") {
                        var args = targets.cliDeviceArgs + ["--scan"]
                        if raidResume { args.append("--resume") }
                        launch("Raid Storage Scan", "raidspend.py", args, targets)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                    .disabled(targets.devices.isEmpty || !model.bridgeRunning)
                }
            }

            WorkflowCard(
                title: "Supervised Raid Prep (This Mac)",
                command: "scripts/raid_prep.py",
                summary: "Supervised evolutions, level-40-capped power-ups (zero Rare Candy/XL), tagging, and Mega Evolution.",
                icon: "bolt.circle.fill",
                accent: PoGOTheme.raidPurple
            ) {
                TargetPreviewBar(title: "Raid prep targets", resolution: local)
                HStack(spacing: 10) {
                    Picker("Phase", selection: $raidPrepPhase) {
                        Text("Power Up + Tag").tag("all")
                        Text("Evolve Once").tag("evolve")
                        Text("Power Up").tag("power_up")
                        Text("Tag").tag("tag")
                        Text("Mega Evolve").tag("mega_evolve")
                    }
                    .frame(width: 160)
                    TextField("Search term (e.g. 98Plus&Lucario)", text: $raidPrepTerm).textFieldStyle(.roundedBorder)
                    if raidPrepPhase == "power_up" || raidPrepPhase == "all" {
                        TextField("Target CP", text: $raidPrepTargetCP).textFieldStyle(.roundedBorder).frame(width: 85)
                    }
                    if raidPrepPhase == "tag" || raidPrepPhase == "all" {
                        TextField("Tag (mega)", text: $raidPrepTag).textFieldStyle(.roundedBorder).frame(width: 85)
                    }
                }
                HStack(spacing: 8) {
                    Button("Plan") {
                        guard let prepArgs else { return }
                        launch("Raid Prep (Plan)", "scripts/raid_prep.py", prepArgs + ["--plan"], local, scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.raidPurple))
                    Button("Run Raid Prep") {
                        guard let prepArgs else { return }
                        launch("Raid Prep", "scripts/raid_prep.py", prepArgs, local, scope: .local)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.storageGradient))
                }
                .disabled(prepArgs == nil || !model.bridgeRunning)
            }

            WorkflowCard(
                title: "Safe Audited Clearing",
                command: "clear_pokemon.py",
                summary: "Audits your clearing list against Lucky Dex gaps, evolutions, Megas, and raid attackers with full Vision-OCR verification.",
                icon: "checkmark.shield.fill",
                accent: PoGOTheme.ballRed
            ) {
                HStack(spacing: 12) {
                    Toggle("All matching", isOn: $clearAll)
                    if !clearAll {
                        Text("Count:")
                        TextField("5", text: $clearCount).textFieldStyle(.roundedBorder).frame(width: 60)
                    }
                    Toggle("Keep rare (--keep-rare)", isOn: $clearKeepRare)
                }
                HStack(spacing: 8) {
                    Button("Review Audit") {
                        submit("Clear Audit Review", "clear_pokemon.py", ["--review"] + (clearKeepRare ? ["--keep-rare"] : []), scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Plan") {
                        launch("Clear (Plan)", "clear_pokemon.py", targets.cliDeviceArgs + ["--plan"] + (clearKeepRare ? ["--keep-rare"] : []), targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    Button("Dry Run") {
                        launch("Clear (Dry Run)", "clear_pokemon.py", targets.cliDeviceArgs + ["--dry-run"] + (clearKeepRare ? ["--keep-rare"] : []), targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.luckyGold))
                    Button("Open Filter") {
                        launch("Clear (Open Filter)", "clear_pokemon.py", targets.cliDeviceArgs + ["--open"] + (clearKeepRare ? ["--keep-rare"] : []), targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.stardustIndigo))
                    .disabled(targets.devices.isEmpty || !model.bridgeRunning)
                    Spacer()
                    ConfirmWorkflowButton(
                        label: "Transfer Matches",
                        message: "Permanently transfer \(clearAll ? "all eligible matches up to the safety cap" : "up to \(clearCount) matches") per phone.\(clearKeepRare ? " The rare-species filter is on." : "")",
                        model: model, targets: targets
                    ) {
                        guard let clearArgs else { return }
                        launch("Clear Pokémon (Transfer)", "clear_pokemon.py", clearArgs + ["--confirm-delete"], targets)
                    }
                    .disabled(clearArgs == nil)
                }
            }

            WorkflowCard(
                title: "LuckyTrash Transfers",
                command: "luckytrash.py",
                summary: "Transfers Pokémon from a deliberately prepared on-screen filtered selection. Always review `--plan` first.",
                startScreen: "Verified Filtered Storage List (manual safety check)",
                requiresSpecificScreen: true,
                icon: "trash.circle.fill",
                accent: PoGOTheme.ballRed
            ) {
                HStack(spacing: 10) {
                    Toggle("All (--all)", isOn: $trashAll)
                    if !trashAll {
                        Text("Count:")
                        TextField("1", text: $trashCount).textFieldStyle(.roundedBorder).frame(width: 60)
                    } else {
                        Text("Cap:")
                        TextField("500", text: $trashMax).textFieldStyle(.roundedBorder).frame(width: 65)
                    }
                    Spacer()
                    Button("Plan") {
                        guard let trashArgs else { return }
                        launch("LuckyTrash (Plan)", "luckytrash.py", trashArgs + ["--plan"], targets)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(trashArgs == nil || !model.bridgeRunning)
                    ConfirmWorkflowButton(
                        label: "Transfer",
                        message: "Permanently transfer up to \(trashAll ? trashMax : trashCount) Pokémon from the prepared selection on each phone.",
                        model: model, targets: targets
                    ) {
                        guard let trashArgs else { return }
                        launch("LuckyTrash Transfer", "luckytrash.py", trashArgs + ["--confirm-delete"], targets)
                    }
                    .disabled(trashArgs == nil)
                }
            }

            WorkflowCard(
                title: "Living Dex & Spare Legendary Tagging (This Mac)",
                command: "scripts/tag_living_dex.py / scripts/tag_spare_legendaries.py",
                summary: "Tag sole-copy species `dontrade` on one Living Dex phone, or appraise 3★ legendaries into `ToTrade` / `SilverBottlePot`.",
                icon: "tag.fill",
                accent: PoGOTheme.luckyGold
            ) {
                HStack {
                    Picker("Target phone", selection: $tagDevice) {
                        Text("Select…").tag("")
                        ForEach(tagPhones) { dev in
                            Text(dev.name).tag(dev.name)
                        }
                    }
                    .frame(width: 240)
                    Picker("Living Dex mode", selection: $livingDexMode) {
                        Text("Full scan + tag").tag("full")
                        Text("Scan only").tag("scan-only")
                        Text("Tag from checkpoint").tag("tag-only")
                    }
                    .frame(width: 190)
                }
                HStack(spacing: 8) {
                    Button("Living Dex Plan") {
                        launch("Living Dex (Plan)", "scripts/tag_living_dex.py", livingDexArgs() + ["--plan"], singleTarget, scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.luckyGold))
                    Button("Dry Run") {
                        launch("Living Dex (Dry Run)", "scripts/tag_living_dex.py", livingDexArgs() + ["--dry-run"], singleTarget, scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Run Living Dex") {
                        launch("Tag Living Dex", "scripts/tag_living_dex.py", livingDexArgs(), singleTarget, scope: .local)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.dailyGradient))
                }
                .disabled(!canTag || singleTarget.devices.first?.isAndroid != true)
                if singleTarget.devices.first?.isIOS == true {
                    Text("Living Dex scanning requires Android. Spare tagging also supports iPhone.")
                        .font(.caption).foregroundStyle(PoGOTheme.sunriseOrange)
                }
                Divider()
                HStack(spacing: 8) {
                    TextField("Species (comma-separated)", text: $spareSpecies).textFieldStyle(.roundedBorder)
                    TextField("Limit", text: $spareLimit).textFieldStyle(.roundedBorder).frame(width: 65)
                    Button("Dry Run") {
                        launch("Spare Legendaries (Dry Run)", "scripts/tag_spare_legendaries.py", spareArgs() + ["--dry-run"], singleTarget, scope: .local)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!canTagSpares)
                    Button("Tag Spares") {
                        launch("Tag Spare Legendaries", "scripts/tag_spare_legendaries.py", spareArgs(), singleTarget, scope: .local)
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(!canTagSpares)
                }
            }
        }
        .onAppear {
            if tagDevice.isEmpty, let receiver = roles.receiver, tagPhones.contains(where: { $0.name == receiver }) {
                tagDevice = receiver
            }
        }
        .onChange(of: tagPhones.map(\.name)) { _, names in
            if !names.contains(tagDevice) { tagDevice = "" }
        }
    }

    private func favArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if favPrepareTrades { args.append("--prepare-trades") }
        let keep = favKeepOne.trimmingCharacters(in: .whitespacesAndNewlines)
        if !keep.isEmpty { args += ["--keep-one", keep] }
        return args
    }

    private func cleanArgs(_ targets: TargetResolution) -> [String] {
        var args = targets.cliDeviceArgs
        if cleanMode == "sweep-traded" { args.append("--sweep-traded") }
        else if cleanMode == "after-trades" { args.append("--after-trades") }
        if cleanForce { args.append("--force") }
        return args
    }

    private func livingDexArgs() -> [String] {
        var args: [String] = []
        if !tagDevice.isEmpty { args += ["--device", tagDevice] }
        if livingDexMode == "scan-only" { args.append("--scan-only") }
        else if livingDexMode == "tag-only" { args.append("--tag-only") }
        return args
    }

    private func spareArgs() -> [String] {
        var args: [String] = []
        if !tagDevice.isEmpty { args += ["--device", tagDevice] }
        if !spareSpecies.isEmpty { args += ["--species", spareSpecies] }
        if let l = Int(spareLimit), l > 0 { args += ["--limit", String(l)] }
        return args
    }

}
