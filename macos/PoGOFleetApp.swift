import AppKit
import SwiftUI

@main
struct PoGOFleetApp: App {
    @NSApplicationDelegateAdaptor(PoGOFleetDelegate.self) private var delegate

    var body: some Scene {
        Window("PoGO Fleet", id: "main") {
            RootView(model: delegate.model)
                .frame(minWidth: 960, minHeight: 680)
        }
        .defaultSize(width: 1160, height: 820)
    }
}

@MainActor
final class PoGOFleetDelegate: NSObject, NSApplicationDelegate {
    let model = PoGOFleetModel()
    private var detachOnTerminate = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        model.startOnLaunch()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        let running = model.localRunningJobs
        if running.isEmpty && (model.hasPendingLaunch || model.localStatus?.activeWorkers.isEmpty == false) {
            detachOnTerminate = true
            return .terminateNow
        }
        if !running.isEmpty {
            let alert = NSAlert()
            alert.messageText = "\(running.count) automation\(running.count == 1 ? "" : "s") running on this Mac"
            alert.informativeText =
                "Running: " + running.map(\.job.title).joined(separator: ", ") +
                ".\n\nYou can quit the window while keeping the automation running in the background (relaunch PoGO Fleet anytime to reconnect), or stop the run now."
            alert.alertStyle = .warning
            alert.addButton(withTitle: "Keep Open")
            alert.addButton(withTitle: "Quit UI (Keep Running)")
            alert.addButton(withTitle: "Quit & Stop Local Runs")
            switch alert.runModal() {
            case .alertFirstButtonReturn:
                return .terminateCancel
            case .alertSecondButtonReturn:
                detachOnTerminate = true
                return .terminateNow
            default:
                detachOnTerminate = false
                return .terminateNow
            }
        }
        detachOnTerminate = false
        return .terminateNow
    }

    func applicationWillTerminate(_ notification: Notification) {
        if detachOnTerminate {
            model.detachAndShutdownUI()
        } else {
            model.shutdown()
        }
    }
}

enum SidebarPage: String, CaseIterable, Identifiable {
    case controlRoom = "Control Room"
    case daily = "Daily & Play"
    case socialGbl = "Gifts, GBL & Friends"
    case trading = "Trading"
    case storageRaids = "Storage & Raids"
    case activity = "Activity & Logs"
    case fleetSetup = "Fleet & Setup"
    case settings = "Settings"

    var id: Self { self }

    var icon: String {
        switch self {
        case .controlRoom: "location.north.circle.fill"
        case .daily: "sun.max.fill"
        case .socialGbl: "gift.fill"
        case .trading: "arrow.left.arrow.right.circle.fill"
        case .storageRaids: "flame.fill"
        case .activity: "waveform.path.ecg"
        case .fleetSetup: "antenna.radiowaves.left.and.right"
        case .settings: "gearshape.fill"
        }
    }

    var accent: Color {
        switch self {
        case .controlRoom: PoGOTheme.ballRed
        case .daily: PoGOTheme.sunriseOrange
        case .socialGbl: PoGOTheme.giftPink
        case .trading: PoGOTheme.luckyGold
        case .storageRaids: PoGOTheme.raidPurple
        case .activity: PoGOTheme.mapMint
        case .fleetSetup: PoGOTheme.pokeStopBlue
        case .settings: PoGOTheme.stardustIndigo
        }
    }
}

struct RootView: View {
    @ObservedObject var model: PoGOFleetModel
    @State private var page: SidebarPage? = .controlRoom
    @AppStorage("pogo.backgroundPalette") private var paletteRaw: String = AppBackgroundPalette.emerald.rawValue
    @AppStorage("pogo.appearanceMode") private var appearanceRaw: String = AppAppearanceMode.system.rawValue

    private var palette: AppBackgroundPalette {
        AppBackgroundPalette(rawValue: paletteRaw) ?? .emerald
    }

    private var appearance: AppAppearanceMode {
        AppAppearanceMode(rawValue: appearanceRaw) ?? .system
    }

    var body: some View {
        NavigationSplitView {
            ZStack {
                palette.sidebarBackground.ignoresSafeArea()
                VStack(spacing: 0) {
                    sidebarBrandHeader
                    List(SidebarPage.allCases, selection: $page) { item in
                        HStack(spacing: 10) {
                            PoGOIconMedallion(icon: item.icon, color: item.accent, size: 24)
                            Text(item.rawValue)
                                .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                            Spacer()
                            if item == .controlRoom && !model.connectedDevices.isEmpty {
                                Text("\(model.connectedDevices.count)")
                                    .font(.system(size: 11, weight: .bold, design: .rounded).monospacedDigit())
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(PoGOTheme.mapMint.opacity(0.22), in: Capsule())
                                    .foregroundStyle(PoGOTheme.mapTeal)
                            } else if item == .activity && !model.activeRunningJobs.isEmpty {
                                Text("\(model.activeRunningJobs.count)")
                                    .font(.system(size: 11, weight: .bold, design: .rounded).monospacedDigit())
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(PoGOTheme.sunriseOrange.opacity(0.24), in: Capsule())
                                    .foregroundStyle(PoGOTheme.sunriseOrange)
                            }
                        }
                        .padding(.vertical, 4)
                        .tag(item)
                    }
                    .listStyle(.sidebar)
                    .scrollContentBackground(.hidden)
                }
            }
            .navigationSplitViewColumnWidth(min: 220, ideal: 238)
        } detail: {
            VStack(spacing: 0) {
                Group {
                    if page == .activity {
                        ActivityLogsPage(model: model)
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 22) {
                                switch page ?? .controlRoom {
                                case .controlRoom:
                                    ControlRoomPage(model: model, openActivity: { page = .activity })
                                case .daily:
                                    DailyPlayPage(model: model, openActivity: { page = .activity })
                                case .socialGbl:
                                    SocialGBLPage(model: model, openActivity: { page = .activity })
                                case .trading:
                                    TradingPage(model: model, openActivity: { page = .activity })
                                case .storageRaids:
                                    StorageRaidsPage(model: model, openActivity: { page = .activity })
                                case .activity:
                                    EmptyView()
                                case .fleetSetup:
                                    FleetSetupPage(model: model, openActivity: { page = .activity })
                                case .settings:
                                    PoGOSettingsPage(
                                        palette: Binding(
                                            get: { palette },
                                            set: { paletteRaw = $0.rawValue }
                                        ),
                                        appearance: Binding(
                                            get: { appearance },
                                            set: { appearanceRaw = $0.rawValue }
                                        )
                                    )
                                }
                            }
                            .frame(maxWidth: 920, alignment: .leading)
                            .padding(.horizontal, 28)
                            .padding(.vertical, 24)
                            .frame(maxWidth: .infinity, alignment: .center)
                        }
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                StatusFooterBar(model: model, openActivity: { page = .activity })
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(palette.detailGradient.ignoresSafeArea())
        }
        .environment(\.pogoPalette, palette)
        .preferredColorScheme(appearance.colorScheme)
        .tint(palette.accent)
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.pollAllHosts() }
        }
    }

    private var sidebarBrandHeader: some View {
        HStack(spacing: 10) {
            PoGOBallMark(size: 32)
            VStack(alignment: .leading, spacing: 1) {
                Text("PoGO Fleet")
                    .font(.system(size: 16, weight: .heavy, design: .rounded))
                HStack(spacing: 5) {
                    Circle()
                        .fill(model.bridgeRunning ? PoGOTheme.mapMint : PoGOTheme.ballRed)
                        .frame(width: 7, height: 7)
                    Text(model.bridgeRunning ? "\(model.connectedDevices.count) phone\(model.connectedDevices.count == 1 ? "" : "s") live" : "Bridge offline")
                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                        .foregroundStyle(.secondary)
                }
            }
            Spacer()
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .background(
            LinearGradient(
                colors: [PoGOTheme.pokeStopBlue.opacity(0.14), PoGOTheme.mapMint.opacity(0.10)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
        )
        .overlay(alignment: .bottom) { Divider() }
    }
}

func sectionLabel(_ title: String, icon: String? = nil, color: Color = PoGOTheme.mapTeal) -> some View {
    HStack(spacing: 7) {
        if let icon {
            Image(systemName: icon)
                .font(.system(size: 14, weight: .bold))
                .foregroundStyle(color)
        }
        Text(title)
            .font(.system(size: 16.5, weight: .bold, design: .rounded))
    }
}

// MARK: - Status Footer

struct StatusFooterBar: View {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            LinearGradient(
                colors: [PoGOTheme.ballRed.opacity(0.6), PoGOTheme.luckyGold.opacity(0.6), PoGOTheme.mapMint.opacity(0.7), PoGOTheme.pokeStopBlue.opacity(0.7)],
                startPoint: .leading,
                endPoint: .trailing
            )
            .frame(height: 2)

            HStack(spacing: 12) {
                Circle()
                    .fill(model.bridgeRunning ? PoGOTheme.mapMint : PoGOTheme.ballRed)
                    .frame(width: 9, height: 9)
                if !model.errorBanner.isEmpty {
                    Text(model.errorBanner)
                        .help(model.errorBanner)
                        .textSelection(.enabled)
                        .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                        .foregroundStyle(PoGOTheme.ballRed)
                        .lineLimit(1)
                        .truncationMode(.tail)
                } else if let busy = model.busyAction {
                    ProgressView().controlSize(.small)
                    Text(busy)
                        .font(.system(size: 12.5, weight: .medium, design: .rounded))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                } else if !model.notice.isEmpty {
                    Text(model.notice)
                        .font(.system(size: 12.5, weight: .medium, design: .rounded))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                } else {
                    let onlineCount = model.peerComputers.filter { $0.online && !$0.authMismatch }.count
                    let devCount = model.connectedDevices.count
                    Text("\(onlineCount) Mac\(onlineCount == 1 ? "" : "s") online · \(devCount) phone\(devCount == 1 ? "" : "s") connected · Scope: \(model.runScope.title)")
                        .font(.system(size: 12.5, weight: .medium, design: .rounded))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Spacer()
                if !model.activeRunningJobs.isEmpty {
                    Button {
                        openActivity()
                    } label: {
                        Label("\(model.activeRunningJobs.count) Active", systemImage: "bolt.circle.fill")
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
                }
                Button {
                    model.refreshNow()
                } label: {
                    Label(model.refreshing ? "Scanning…" : "Scan Devices", systemImage: "arrow.clockwise")
                }
                .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                .disabled(model.refreshing || !model.bridgeRunning || model.changingSettings)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 8)
            .background(.regularMaterial)
        }
    }
}

// MARK: - Control Room

struct ControlRoomPage: View {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void
    @Environment(\.pogoPalette) private var palette

    @State private var showOfflineDevices = false

    var body: some View {
        let onlineCount = model.peerComputers.filter { $0.online && !$0.authMismatch }.count

        VStack(alignment: .leading, spacing: 22) {
            PoGOHeroHeader(
                title: "Trainer Control Room",
                subtitle: "Live phones across every Mac running PoGO Fleet — see your exact targets before launching any run.",
                icon: "location.north.circle.fill",
                gradient: PoGOTheme.heroGradient
            ) {
                VStack(alignment: .trailing, spacing: 8) {
                    HStack(spacing: 8) {
                        heroStatPill(value: "\(onlineCount)", label: onlineCount == 1 ? "Mac" : "Macs", color: PoGOTheme.pokeStopBlue)
                        heroStatPill(value: "\(model.connectedDevices.count)", label: "Phones", color: PoGOTheme.mapMint)
                        heroStatPill(value: "\(model.activeRunningJobs.count)", label: "Running", color: PoGOTheme.luckyGold)
                    }
                    Picker("Fleet Scope", selection: Binding(
                        get: { model.runScope },
                        set: { model.setRunScope($0) }
                    )) {
                        ForEach(FleetRunScope.allCases) { scope in
                            Text(scope.title).tag(scope)
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.menu)
                    .disabled(model.service.localTransportOnly)
                    .frame(width: 185)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(.white.opacity(0.18), in: Capsule())
                    .colorScheme(.dark)
                }
            }

            if model.localStatus?.adbReady == false {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Connect an Android phone").font(.headline)
                    Text("PoGO Fleet can download and verify Google’s Android Platform Tools for this Mac. After installation, unlock your phone and allow USB debugging.")
                    HStack {
                        Link("Android SDK license", destination: URL(string: "https://developer.android.com/studio/terms")!)
                        Spacer()
                        Button(model.installingAndroidTools ? "Installing…" : "Accept license and install Android tools") {
                            model.downloadAndroidTools()
                        }
                        .disabled(model.installingAndroidTools || model.changingSettings)
                        .buttonStyle(.borderedProminent)
                    }
                }.padding().background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14))
            }
            if !model.firstAndroidPhones.isEmpty {
                let phones = model.firstAndroidPhones
                HStack {
                    Text("Ready for Starter: " + phones.map { $0.model.isEmpty ? "Android" : $0.model }.joined(separator: ", "))
                    Spacer()
                    Button("Create phone profiles") {
                        do {
                            try model.service.createFirstProfiles(phones)
                            model.notice = "Phone profiles created. Review your selections before running."
                            model.refreshNow()
                        } catch { model.errorBanner = error.localizedDescription }
                    }.buttonStyle(.borderedProminent)
                }.padding().background(.regularMaterial, in: RoundedRectangle(cornerRadius:14))
            }
            fleetComputersCard
            connectedDevicesCard
            quickLaunchCard

            if !model.activeRunningJobs.isEmpty {
                activeJobsCard
            }
        }
    }

    private func heroStatPill(value: String, label: String, color: Color) -> some View {
        VStack(spacing: 1) {
            Text(value)
                .font(.system(size: 16, weight: .heavy, design: .rounded).monospacedDigit())
                .foregroundStyle(.white)
            Text(label)
                .font(.system(size: 10, weight: .bold, design: .rounded))
                .foregroundStyle(.white.opacity(0.82))
        }
        .frame(minWidth: 56)
        .padding(.vertical, 6)
        .padding(.horizontal, 8)
        .background(color.opacity(0.32), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(.white.opacity(0.24), lineWidth: 1))
    }

    private var fleetComputersCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                sectionLabel("Fleet Stations", icon: "desktopcomputer", color: PoGOTheme.pokeStopBlue)
                Spacer()
                if model.startingBridge {
                    ProgressView().controlSize(.small)
                    Text("Starting local bridge…").font(.caption).foregroundStyle(.secondary)
                } else if model.bridgeRunning {
                    PoGOPillBadge(text: "App Fleet · Port \(model.bridgePort)", color: PoGOTheme.mapTeal, icon: "dot.radiowaves.left.and.right")
                } else {
                    Button("Start Bridge") {
                        Task { await model.startLocalBridge() }
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                }
            }

            if model.peerComputers.isEmpty {
                Text(model.startingBridge ? "Waiting for the local bridge…" : "Bridge unavailable. Check Fleet & Setup.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 270), spacing: 12)], spacing: 12) {
                    ForEach(model.peerComputers) { computer in
                        computerTile(computer)
                    }
                }
            }
        }
        .padding(16)
        .background(palette.cardSurface, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 15, style: .continuous).strokeBorder(PoGOTheme.pokeStopBlue.opacity(0.24), lineWidth: 1.2) }
    }

    private func computerTile(_ c: PeerComputer) -> some View {
        let accent: Color = c.authMismatch ? PoGOTheme.sunriseOrange : (c.online ? PoGOTheme.mapTeal : Color.secondary)

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                PoGOIconMedallion(icon: c.isLocal ? "macstudio.fill" : "laptopcomputer", color: accent, size: 28)
                VStack(alignment: .leading, spacing: 1) {
                    Text(c.displayLabel)
                        .font(.system(size: 13.5, weight: .bold, design: .rounded))
                    Text(c.discoveredVia)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                PoGOPillBadge(
                    text: c.isLocal ? "This Mac" : (c.authMismatch ? "Pairing needed" : (c.online ? "App Online" : "Offline")),
                    color: c.online ? PoGOTheme.mapTeal : .secondary
                )
            }
            if c.online && !c.authMismatch {
                HStack(spacing: 10) {
                    Label("\(c.connectedCount) phone\(c.connectedCount == 1 ? "" : "s")", systemImage: "iphone.gen2")
                        .foregroundStyle(c.connectedCount > 0 ? PoGOTheme.mapTeal : .secondary)
                    Label(c.adbReady ? "ADB" : "No ADB", systemImage: "cable.connector")
                        .foregroundStyle(c.adbReady ? Color.secondary : PoGOTheme.sunriseOrange)
                    Label(c.appiumReady ? "Appium" : "Appium off", systemImage: "bolt.fill")
                        .foregroundStyle(c.appiumReady ? PoGOTheme.pokeStopBlue : Color.secondary.opacity(0.7))
                }
                .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                if c.activeJobCount > 0 || c.activeWorkerCount > 0 {
                    PoGOPillBadge(
                        text: "\(c.activeJobCount) job(s) · \(c.activeWorkerCount) fleet worker(s)",
                        color: PoGOTheme.sunriseOrange,
                        icon: "bolt.circle.fill"
                    )
                }
            }
            if let msg = c.lastError {
                Text(msg)
                    .font(.caption)
                    .foregroundStyle(c.authMismatch ? PoGOTheme.sunriseOrange : .secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(accent.opacity(c.online ? 0.08 : 0.04), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(accent.opacity(c.online ? 0.28 : 0.14), lineWidth: 1) }
    }

    private var connectedDevicesCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center, spacing: 8) {
                sectionLabel("Connected Phones (\(model.connectedDevices.count))", icon: "iphone.radiowaves.left.and.right", color: PoGOTheme.mapTeal)
                Spacer()
                Button("All") { model.selectAllConnected() }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    .disabled(model.inScopeConnectedDevices.isEmpty)
                Button("This Mac") { model.selectLocalConnected() }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(!model.connectedDevices.contains(where: \.isOnLocalMac))
                Button("Clear") { model.clearSelection() }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: .secondary))
                    .disabled(model.selectedDeviceNames.isEmpty)
            }

            if model.connectedDevices.isEmpty {
                HStack(spacing: 12) {
                    PoGOIconMedallion(icon: "cable.connector.slash", color: .secondary, size: 36)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("No phones currently plugged in")
                            .font(.system(size: 14, weight: .bold, design: .rounded))
                        Text("Connect an Android or iPhone over USB on this Mac, or open PoGO Fleet on another configured Mac to see its phones here.")
                            .font(.callout)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(10)
            } else {
                VStack(spacing: 8) {
                    ForEach(model.connectedDevices) { device in
                        deviceRow(device)
                    }
                }
            }

            if !model.offlineDevices.isEmpty {
                DisclosureGroup(
                    "Offline configured phones (\(model.offlineDevices.count))",
                    isExpanded: $showOfflineDevices
                ) {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 260), spacing: 8)], spacing: 8) {
                        ForEach(model.offlineDevices) { device in
                            offlineDeviceRow(device)
                        }
                    }
                    .padding(.top, 8)
                }
                .font(.system(size: 13, weight: .semibold, design: .rounded))
                .foregroundStyle(.secondary)
            }
        }
        .padding(16)
        .background(palette.cardSurface, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 15, style: .continuous).strokeBorder(PoGOTheme.mapMint.opacity(0.28), lineWidth: 1.2) }
    }

    private func deviceRow(_ device: FleetDevice) -> some View {
        let inScope = device.canTarget && (model.runScope != .local || device.isOnLocalMac)
        let selected = model.selectedDeviceNames.contains(device.name) && inScope
        let platformColor: Color = device.isIOS ? PoGOTheme.pokeStopBlue : PoGOTheme.mapMint

        return HStack(spacing: 12) {
            Toggle(isOn: Binding(
                get: { selected },
                set: { _ in model.toggleDevice(device.name) }
            )) {
                EmptyView()
            }
            .toggleStyle(.checkbox)
            .accessibilityLabel("Target \(device.name)")
            .disabled(!inScope)

            PoGOIconMedallion(
                icon: device.isIOS ? "iphone" : "candybarphone",
                color: inScope ? platformColor : .secondary,
                size: 34
            )

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(device.name)
                        .font(.system(size: 14.5, weight: .bold, design: .rounded))
                    PoGOPillBadge(text: device.platform.uppercased(), color: platformColor)
                    PoGOPillBadge(text: device.hostBadge, color: PoGOTheme.stardustIndigo, icon: "desktopcomputer")
                    if let role = device.roleTag {
                        PoGOPillBadge(text: role, color: PoGOTheme.luckyGold, icon: "star.fill")
                    }
                    if device.unregistered {
                        PoGOPillBadge(text: "Unregistered", color: PoGOTheme.sunriseOrange)
                    }
                }
                HStack(spacing: 8) {
                    Text(device.statusText)
                        .font(.system(size: 12.5, weight: .medium, design: .rounded))
                        .foregroundStyle(device.busy ? PoGOTheme.sunriseOrange : .secondary)
                    Text("· \(device.shortIdentifier)")
                        .font(.caption.monospaced())
                        .foregroundStyle(.tertiary)
                }
            }
            Spacer()
            if !device.canTarget {
                PoGOPillBadge(text: device.enabled ? "Check setup" : "Disabled", color: .secondary)
            } else if device.busy {
                PoGOPillBadge(text: "In Use", color: PoGOTheme.sunriseOrange, icon: "lock.fill")
            } else if selected {
                PoGOPillBadge(text: "Targeted", color: PoGOTheme.mapTeal, icon: "checkmark.circle.fill")
            } else if !inScope {
                PoGOPillBadge(text: "Local Only", color: .secondary)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(
            (selected ? platformColor.opacity(0.08) : Color(nsColor: .windowBackgroundColor).opacity(0.6)),
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(selected ? platformColor.opacity(0.45) : Color.secondary.opacity(0.16), lineWidth: selected ? 1.4 : 1)
        }
        .opacity(inScope ? 1.0 : 0.55)
    }

    private func offlineDeviceRow(_ device: FleetDevice) -> some View {
        HStack(spacing: 10) {
            Image(systemName: device.isIOS ? "iphone" : "candybarphone")
                .font(.body)
                .frame(width: 22)
                .foregroundStyle(.tertiary)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(device.name).font(.system(size: 13, weight: .semibold, design: .rounded))
                    if let role = device.roleTag {
                        PoGOPillBadge(text: role, color: PoGOTheme.luckyGold)
                    }
                }
                Text("\(device.hostBadge) · \(device.shortIdentifier)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            Spacer()
        }
        .padding(9)
        .background(Color(nsColor: .windowBackgroundColor).opacity(0.5), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(Color.secondary.opacity(0.12)))
    }

    private var quickLaunchCard: some View {
        let starterTargets = WorkflowInput.registeredTargets(model.resolveTargets(for: .selectableDevices()))
        let enderTargets = model.resolveTargets(for: .allInScope)

        return VStack(alignment: .leading, spacing: 14) {
            sectionLabel("Quick Launch", icon: "bolt.fill", color: PoGOTheme.luckyGold)
            TargetPreviewBar(title: "Selected Targets", resolution: starterTargets)

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 360), spacing: 14)], spacing: 14) {
                QuickWorkflowTile(
                    title: "Start the Day",
                    subtitle: "starter.py · GO Plus, buddy, battle, special trade, mega, gym, bag, research, gifts, GBL, buddy 2",
                    startScreen: "Map (auto-recovers)",
                    icon: "sun.max.fill",
                    accent: PoGOTheme.sunriseOrange,
                    gradient: PoGOTheme.dailyGradient,
                    targetNote: deviceListText(starterTargets.devices),
                    onPlan: {
                        model.launchWorkflow(
                            title: "Starter (Plan)",
                            script: "starter.py",
                            args: starterTargets.cliDeviceArgs + ["--plan"],
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    onRun: {
                        model.launchWorkflow(
                            title: "Start the Day",
                            script: "starter.py",
                            args: starterTargets.cliDeviceArgs,
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    canRun: !starterTargets.devices.isEmpty && model.bridgeRunning
                )

                QuickWorkflowTile(
                    title: "End the Day",
                    subtitle: "ender.py · Trash sweep, 98Plus tag, priority trades, buddy, gifts, Meltan box, SafeTrash review",
                    startScreen: "Map (auto-recovers)",
                    icon: "moon.stars.fill",
                    accent: PoGOTheme.stardustIndigo,
                    gradient: LinearGradient(colors: [PoGOTheme.stardustIndigo, PoGOTheme.raidPurple], startPoint: .topLeading, endPoint: .bottomTrailing),
                    targetNote: [deviceListText(enderTargets.devices), model.runScope.enderSSHNotice].compactMap { $0 }.joined(separator: " "),
                    onPlan: {
                        model.launchWorkflow(
                            title: "Ender (Plan)",
                            script: "ender.py",
                            args: ["--plan"],
                            targetDevices: enderTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    onRun: {
                        model.launchWorkflow(
                            title: "End the Day",
                            script: "ender.py",
                            args: [],
                            targetDevices: enderTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    canRun: !enderTargets.devices.isEmpty && model.bridgeRunning,
                    confirmation: (model, enderTargets, model.runScope.enderConfirmation)
                )

                QuickWorkflowTile(
                    title: "Play On Screen",
                    subtitle: "play.py · Reads each phone's live screen and runs GBL, gym berries, gifts, or reward catching",
                    startScreen: "Park on target screen",
                    icon: "sparkles",
                    accent: PoGOTheme.pokeStopBlue,
                    gradient: PoGOTheme.tradingGradient,
                    targetNote: deviceListText(starterTargets.devices),
                    onPlan: {
                        model.launchWorkflow(
                            title: "Play (Plan)",
                            script: "play.py",
                            args: starterTargets.cliDeviceArgs + ["--plan"],
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    onRun: {
                        model.launchWorkflow(
                            title: "Play On Screen",
                            script: "play.py",
                            args: starterTargets.cliDeviceArgs,
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    canRun: !starterTargets.devices.isEmpty && model.bridgeRunning
                )

                QuickWorkflowTile(
                    title: "GO Plus Reconnect",
                    subtitle: "starter.py --only goplus · Reconnects Pokémon GO Plus on connected Android and iPhone devices",
                    startScreen: "Map",
                    icon: "dot.radiowaves.left.and.right",
                    accent: PoGOTheme.ballRed,
                    gradient: LinearGradient(colors: [PoGOTheme.ballRed, PoGOTheme.ballCoral], startPoint: .topLeading, endPoint: .bottomTrailing),
                    targetNote: deviceListText(starterTargets.devices),
                    onPlan: {
                        model.launchWorkflow(
                            title: "GO Plus (Plan)",
                            script: "starter.py",
                            args: starterTargets.cliDeviceArgs + ["--only", "goplus", "--plan"],
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    onRun: {
                        model.launchWorkflow(
                            title: "GO Plus Reconnect",
                            script: "starter.py",
                            args: starterTargets.cliDeviceArgs + ["--only", "goplus"],
                            targetDevices: starterTargets.devices.map(\.name)
                        )
                        openActivity()
                    },
                    canRun: !starterTargets.devices.isEmpty && model.bridgeRunning
                )
            }
        }
    }

    private var activeJobsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                sectionLabel("Active Runs", icon: "bolt.circle.fill", color: PoGOTheme.sunriseOrange)
                Spacer()
                Button("Open Activity & Logs") { openActivity() }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.sunriseOrange))
            }
            ForEach(model.activeRunningJobs) { tracked in
                HStack(spacing: 12) {
                    ProgressView().controlSize(.small)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(tracked.job.title).font(.system(size: 13.5, weight: .bold, design: .rounded))
                        TimelineView(.periodic(from: .now, by: 1)) { _ in
                            Text("\(tracked.hostLabel) · \(tracked.job.durationText) · \(tracked.job.targetDevices.isEmpty ? tracked.job.scope : tracked.job.targetDevices.joined(separator: ", "))")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    Spacer()
                    Button("Logs") {
                        model.selectedJobID = tracked.id
                        openActivity()
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Stop") {
                        model.stopJob(tracked)
                    }
                    .buttonStyle(PoGODestructiveButtonStyle())
                }
                .padding(12)
                .background(PoGOTheme.sunriseOrange.opacity(0.08), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(PoGOTheme.sunriseOrange.opacity(0.28)))
            }
        }
    }

    private func deviceListText(_ devices: [FleetDevice]) -> String {
        if devices.isEmpty { return "No connected devices targeted" }
        return "Will run on: " + devices.map { "\($0.name) (\($0.attachedMachine ?? "local"))" }.joined(separator: ", ")
    }
}

struct QuickWorkflowTile: View {
    @Environment(\.pogoPalette) private var palette
    let title: String
    let subtitle: String
    var startScreen: String = "Map"
    let icon: String
    let accent: Color
    let gradient: LinearGradient
    let targetNote: String
    let onPlan: () -> Void
    let onRun: () -> Void
    let canRun: Bool
    var confirmation: (model: PoGOFleetModel, targets: TargetResolution, message: String)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                PoGOIconMedallion(icon: icon, color: accent, size: 32)
                Text(title)
                    .font(.system(size: 16, weight: .bold, design: .rounded))
                Spacer()
                PoGOPillBadge(text: "Start: \(startScreen)", color: PoGOTheme.pokeStopBlue, icon: "iphone")
            }
            Text(subtitle)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Text(targetNote)
                .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                .foregroundStyle(canRun ? accent : .secondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 2)
            HStack(spacing: 8) {
                Button("Plan", action: onPlan)
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: accent))
                    .disabled(!canRun)
                if let confirmation {
                    ConfirmWorkflowButton(label: "Run Ender", message: confirmation.message, model: confirmation.model,
                                          targets: confirmation.targets, action: onRun)
                } else {
                    Button("Run", action: onRun)
                        .buttonStyle(PoGOPrimaryButtonStyle(gradient: gradient))
                        .disabled(!canRun)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, minHeight: 152, alignment: .leading)
        .background(
            LinearGradient(
                colors: [palette.cardSurface, accent.opacity(0.08)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            ),
            in: RoundedRectangle(cornerRadius: 15, style: .continuous)
        )
        .overlay(alignment: .top) {
            UnevenRoundedRectangle(topLeadingRadius: 15, topTrailingRadius: 15)
                .fill(gradient)
                .frame(height: 4)
        }
        .overlay {
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .strokeBorder(accent.opacity(0.24), lineWidth: 1)
        }
    }
}

// MARK: - Activity & Logs Page

struct ActivityLogsPage: View {
    @ObservedObject var model: PoGOFleetModel
    @State private var tab = 0
    @State private var newestFirst = true
    @State private var forceStop: TrackedJob?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            PoGOHeroHeader(
                title: "Activity & Logs",
                subtitle: "Live console output from running and recent automations across your fleet.",
                icon: "waveform.path.ecg",
                gradient: PoGOTheme.heroGradient
            ) {
                Picker("", selection: $tab) {
                    Text("Live Runs (\(model.trackedJobs.count))").tag(0)
                    Text("Saved Logs").tag(1)
                }
                .pickerStyle(.segmented)
                .frame(width: 240)
                .colorScheme(.dark)
            }
            .padding(.horizontal, 22)
            .padding(.top, 18)
            .padding(.bottom, 14)

            Divider()

            if tab == 0 {
                liveJobsSplit
            } else {
                savedLogsSplit
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .confirmationDialog(
            "Force stop this job?",
            isPresented: Binding(get: { forceStop != nil }, set: { if !$0 { forceStop = nil } }),
            titleVisibility: .visible, presenting: forceStop
        ) { job in
            Button("Force Stop", role: .destructive) {
                if let active = model.activeRunningJobs.first(where: { $0.id == job.id }) {
                    model.stopJob(active, force: true)
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: { job in
            Text("\(job.job.title) on \(job.hostLabel) will stop immediately. It may leave unfinished work.")
        }
    }

    private var orderToggleButton: some View {
        Button {
            newestFirst.toggle()
        } label: {
            Label(
                newestFirst ? "Newest Top" : "Oldest Top",
                systemImage: newestFirst ? "arrow.up.to.line" : "arrow.down.to.line"
            )
        }
        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
        .help(newestFirst ? "Showing newest log lines at the top. Click for oldest at top." : "Showing oldest log lines at the top. Click for newest at top.")
    }

    private var liveJobsSplit: some View {
        HSplitView {
            List(model.trackedJobs, selection: $model.selectedJobID) { tracked in
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 6) {
                        jobBadge(tracked.job.status)
                        Text(tracked.job.title)
                            .font(.system(size: 13, weight: .bold, design: .rounded))
                            .lineLimit(1)
                    }
                    TimelineView(.animation(minimumInterval: 1, paused: !tracked.job.isRunning)) { _ in
                        Text("\(tracked.hostLabel) · \(tracked.job.startDate.formatted(date: .omitted, time: .shortened)) · \(tracked.job.durationText)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    if !tracked.job.targetDevices.isEmpty {
                        Text(tracked.job.targetDevices.joined(separator: ", "))
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(PoGOTheme.mapTeal)
                            .lineLimit(1)
                    }
                }
                .padding(.vertical, 4)
                .tag(tracked.id)
            }
            .frame(minWidth: 220, idealWidth: 260, maxWidth: 320, maxHeight: .infinity)
            .task(id: model.selectedJobID) { await model.showLiveLog(model.selectedJobID) }
            .onDisappear { model.hideLiveLog() }

            Group {
                if let selected = model.trackedJobs.first(where: { $0.id == model.selectedJobID }) {
                    let buffer = model.logBuffer?.id == selected.id ? model.logBuffer : nil
                    let rawText = buffer?.text ?? ""

                    VStack(alignment: .leading, spacing: 0) {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 8) {
                                Text(selected.job.title)
                                    .font(.system(size: 15, weight: .bold, design: .rounded))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                statusPill(selected.job.status)
                                Spacer(minLength: 8)
                                if selected.job.isRunning {
                                    Button("Stop") { model.stopJob(selected) }
                                        .buttonStyle(PoGODestructiveButtonStyle())
                                    Button("Force Stop…") { forceStop = selected }
                                        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.ballRed))
                                }
                            }
                            HStack(spacing: 8) {
                                Text("Host: \(selected.hostLabel) · \(selected.job.script) \(selected.job.args.joined(separator: " "))")
                                    .font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                                Spacer(minLength: 8)
                                orderToggleButton
                                Button(buffer?.isTail == true ? "Copy Recent Output" : "Copy Output") {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(rawText, forType: .string)
                                    model.notice = "Copied output to clipboard."
                                }
                                .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                                .disabled(rawText.isEmpty)
                            }
                            if !model.logError.isEmpty {
                                Text(model.logError).font(.caption).foregroundStyle(PoGOTheme.ballRed)
                            } else if buffer?.isTail == true {
                                HStack {
                                    Text("Showing recent output. Full log saved on \(selected.hostLabel).")
                                        .font(.caption).foregroundStyle(.secondary)
                                    if selected.hostURL == model.localBaseURL {
                                        Button("Show Full Log") {
                                            model.revealInFinder(model.service.stateDir.appendingPathComponent("fleet/jobs/\(selected.job.id).log"))
                                        }
                                        .controlSize(.small)
                                    }
                                }
                            }
                        }
                        .padding(14)
                        Divider()
                        LogConsoleView(
                            text: rawText, documentKey: selected.id, newestFirst: newestFirst,
                            placeholder: selected.job.isRunning ? "Waiting for output…" : "No output."
                        )
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    }
                } else {
                    ContentUnavailableView(
                        "No Automation Selected",
                        systemImage: "terminal",
                        description: Text("Run any workflow or plan to stream its live output here.")
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var savedLogsSplit: some View {
        HSplitView {
            List(model.sessionLogs, selection: Binding(
                get: { model.selectedSessionLogName }, set: { model.selectSessionLog($0) }
            )) { entry in
                VStack(alignment: .leading, spacing: 3) {
                    Text(entry.name).font(.callout.monospaced()).lineLimit(1)
                    Text("\(entry.date.formatted(date: .abbreviated, time: .shortened)) · \(ByteCountFormatter.string(fromByteCount: Int64(entry.size), countStyle: .file))")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .padding(.vertical, 3)
                .tag(entry.name)
            }
            .frame(minWidth: 220, idealWidth: 260, maxWidth: 320, maxHeight: .infinity)
            .task(id: model.bridgeRunning) { await model.refreshSessionLogs() }
            .onChange(of: model.selectedSessionLogName) { _, _ in
                Task { await model.readSelectedSessionLog() }
            }

            VStack(alignment: .leading, spacing: 0) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(model.selectedSessionLogName ?? "Session Log")
                        .font(.system(size: 15, weight: .bold, design: .rounded))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    HStack(spacing: 8) {
                        orderToggleButton
                        Button("Copy Preview") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(model.selectedSessionLogText, forType: .string)
                            model.notice = "Copied saved log to clipboard."
                        }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                        .disabled(model.selectedSessionLogText.isEmpty)
                        Spacer(minLength: 8)
                        Button("Refresh List") { Task { await model.refreshSessionLogs() } }
                            .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                        Button("Open Logs Folder") {
                            model.revealInFinder(model.service.stateDir.appendingPathComponent("logs"))
                        }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    }
                }
                .padding(14)
                Divider()
                if !model.sessionLogError.isEmpty {
                    Text(model.sessionLogError).font(.caption).foregroundStyle(PoGOTheme.ballRed).padding(8)
                } else if let entry = model.sessionLogs.first(where: { $0.name == model.selectedSessionLogName }),
                          entry.size > 128_000 {
                    Text("Previewing the last 128 KB. Open the logs folder for the full file.")
                        .font(.caption).foregroundStyle(.secondary).padding(8)
                }
                LogConsoleView(
                    text: model.selectedSessionLogText,
                    documentKey: "session::\(model.selectedSessionLogName ?? "")",
                    newestFirst: newestFirst, placeholder: "Select a log file on the left."
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    @ViewBuilder
    private func jobBadge(_ status: String) -> some View {
        switch status {
        case "running", "interrupted":
            Circle().fill(PoGOTheme.sunriseOrange).frame(width: 9, height: 9)
        case "succeeded":
            Circle().fill(PoGOTheme.mapMint).frame(width: 9, height: 9)
        case "stopped":
            Circle().fill(Color.secondary).frame(width: 9, height: 9)
        default:
            Circle().fill(PoGOTheme.ballRed).frame(width: 9, height: 9)
        }
    }

    @ViewBuilder
    private func statusPill(_ status: String) -> some View {
        switch status {
        case "running": PoGOPillBadge(text: "RUNNING", color: PoGOTheme.sunriseOrange)
        case "interrupted": PoGOPillBadge(text: "INTERRUPTED", color: PoGOTheme.sunriseOrange)
        case "succeeded": PoGOPillBadge(text: "DONE", color: PoGOTheme.mapTeal)
        case "stopped": PoGOPillBadge(text: "STOPPED", color: .secondary)
        default: PoGOPillBadge(text: "FAILED", color: PoGOTheme.ballRed)
        }
    }
}

// MARK: - Fleet & Setup Page

struct FleetSetupPage: View {
    @ObservedObject var model: PoGOFleetModel
    let openActivity: () -> Void
    @Environment(\.pogoPalette) private var palette

    @State private var editableCheckout = ""
    @State private var tokenInput = ""
    @State private var manualPeerInput = ""
    @State private var customScript = "scripts/fleet.py"
    @State private var customArgs = "status"
    @State private var pendingCommand: PendingCommand?

    private struct PendingCommand {
        let title: String
        let script: String
        let arguments: [String]
        let scope: FleetRunScope
    }

    private let scriptChoices = [
        "scripts/fleet.py", "starter.py", "ender.py", "play.py", "buddy.py",
        "gift.py", "catch.py", "gbl.py", "gbl_day.py", "goplus.py",
        "trade.py", "daily_trade.py", "priority_trade.py", "special_trade.py",
        "collect_trades.py", "storage_favorites.py", "storage_clean.py",
        "raidspend.py", "research.py", "meltan.py", "add_friends.py",
        "remove_friends.py", "luckytrash.py", "clear_pokemon.py",
        "scripts/berry.py", "scripts/battle.py", "scripts/raid_prep.py",
        "scripts/tag_living_dex.py", "scripts/tag_spare_legendaries.py",
        "scripts/excellent_throw.py",
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Fleet & Lab Setup",
                subtitle: "Pair Macs running PoGO Fleet, manage Appium & ADB, pick your AI provider, and run diagnostics.",
                icon: "antenna.radiowaves.left.and.right",
                gradient: PoGOTheme.fleetGradient
            )

            // 1. Peer App Pairing & Scope
            setupCard(title: "1. App-to-App Fleet Pairing", icon: "link.circle.fill", accent: PoGOTheme.pokeStopBlue) {
                Text("Launch PoGO Fleet on each Mac you want in the fleet. Macs sharing the same fleet token discover each other automatically over Bonjour and route cross-host workflows directly through the running apps without SSH.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 10) {
                    Button("Copy Fleet Token") { model.copyFleetToken() }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    if let hint = model.localStatus?.tokenHint {
                        PoGOPillBadge(text: "Token ID: \(hint)", color: PoGOTheme.mapTeal, icon: "key.fill")
                    }
                }

                HStack {
                    SecureField("Paste fleet token from another Mac…", text: $tokenInput)
                        .textFieldStyle(.roundedBorder)
                    Button("Use Token") {
                        model.applyFleetToken(tokenInput)
                        tokenInput = ""
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle(gradient: PoGOTheme.fleetGradient))
                    .disabled(model.changingSettings || tokenInput.trimmingCharacters(in: .whitespacesAndNewlines).count < 16)
                }

                Divider()

                Text("Manual peer address (optional if Bonjour is blocked on your network)")
                    .font(.system(size: 12.5, weight: .semibold, design: .rounded))
                HStack {
                    TextField("e.g. peer-mac.local:8795", text: $manualPeerInput)
                        .textFieldStyle(.roundedBorder)
                    Button("Add Peer") {
                        model.addSavedPeer(manualPeerInput)
                        manualPeerInput = ""
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    .disabled(manualPeerInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                if !model.savedPeerURLs.isEmpty {
                    ForEach(model.savedPeerURLs, id: \.self) { url in
                        HStack {
                            Text(url).font(.callout.monospaced())
                            Spacer()
                            Button("Remove") { model.removeSavedPeer(url) }
                                .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.ballRed))
                        }
                    }
                }
            }

            // 2. Host Tools
            setupCard(title: "2. Checkout, ADB & Appium", icon: "wrench.and.screwdriver.fill", accent: PoGOTheme.mapTeal) {
                if let bundled = model.service.bundledWorkflows {
                    HStack {
                        Text(model.checkoutPath == bundled.path ? "Using built-in Python and workflows" : "Using an external checkout")
                        Spacer()
                        Button("Use Built-in Workflows") {
                            editableCheckout = bundled.path
                            model.updateCheckoutPath(bundled.path)
                        }
                        .disabled(model.checkoutPath == bundled.path || model.changingSettings)
                    }
                }
                HStack {
                    TextField("Checkout path", text: $editableCheckout)
                        .textFieldStyle(.roundedBorder)
                    Button("Apply & Restart Bridge") {
                        model.updateCheckoutPath(editableCheckout)
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                }
                if let local = model.localStatus {
                    Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 7) {
                        GridRow {
                            Text("Python").foregroundStyle(.secondary)
                            Text(local.python).font(.caption.monospaced()).textSelection(.enabled)
                        }
                        GridRow {
                            Text("ADB").foregroundStyle(.secondary)
                            Text(local.adbReady ? local.adbPath : "Not found (\(local.adbPath))")
                                .font(.caption.monospaced())
                                .foregroundStyle(local.adbReady ? Color.primary : PoGOTheme.sunriseOrange)
                        }
                        GridRow {
                            Text("Appium").foregroundStyle(.secondary)
                            HStack(spacing: 10) {
                                PoGOPillBadge(
                                    text: local.appiumReady ? "Ready on 127.0.0.1:4723" : "Offline",
                                    color: local.appiumReady ? PoGOTheme.mapTeal : .secondary
                                )
                                Button(local.appiumReady ? "Stop Idle Appium" : "Start Appium") {
                                    model.controlAppium(start: !local.appiumReady)
                                }
                                .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                                .disabled(model.busyAction != nil)
                            }
                        }
                    }
                    .font(.callout)
                }

                HStack(spacing: 8) {
                    Button("Fleet Status") {
                        model.launchWorkflow(title: "Fleet Status", script: "scripts/fleet.py", args: ["status"], targetDevices: [])
                        openActivity()
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.mapTeal))
                    Button("Check Cable Owners") {
                        model.launchWorkflow(title: "Fleet Owners", script: "scripts/fleet.py", args: ["owners"], targetDevices: [])
                        openActivity()
                    }
                    .buttonStyle(PoGOSecondaryButtonStyle(accent: PoGOTheme.pokeStopBlue))
                    Button("Config Folder") { model.revealInFinder(model.service.configDir) }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: .secondary))
                    Button("State Folder") { model.revealInFinder(model.service.stateDir) }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: .secondary))
                    Button("Bridge Log") { model.revealInFinder(model.service.bridgeLogURL) }
                        .buttonStyle(PoGOSecondaryButtonStyle(accent: .secondary))
                }
            }

            // 3. AI Provider
            setupCard(title: "3. AI Provider (Optional Features)", icon: "sparkles", accent: PoGOTheme.raidPurple) {
                Text("Daily routines, Add Friends (auto-fetched from pokemongofriendcodes.com), Gifts, GBL, Trading, and Storage are 100% deterministic and do not require AI. Choose which signed-in CLI to use for optional AI-assisted features such as Android encounter throw tuning (catch.py --sol-tune).")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)

                Picker("AI Provider", selection: Binding(
                    get: { model.aiBackend },
                    set: { model.setAIBackend($0) }
                )) {
                    Text("Auto (first installed CLI)").tag("auto")
                    Text("ChatGPT / OpenAI Codex CLI").tag("codex")
                    Text("Claude Code (Anthropic)").tag("claude")
                    Text("OpenAI Sol CLI").tag("sol")
                    Text("Gemini CLI").tag("gemini")
                    Text("Off (deterministic only)").tag("off")
                }
                .frame(maxWidth: 330)

                if let backends = model.localStatus?.aiBackends, !backends.isEmpty {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 225), spacing: 8)], spacing: 8) {
                        ForEach(backends) { item in
                            HStack(spacing: 8) {
                                Circle()
                                    .fill(item.available ? PoGOTheme.mapMint : Color.secondary.opacity(0.4))
                                    .frame(width: 9, height: 9)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(item.title).font(.system(size: 12, weight: .bold, design: .rounded))
                                    Text(item.available ? "Installed" : "Not installed on this Mac")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                            }
                            .padding(9)
                            .background(Color(nsColor: .windowBackgroundColor).opacity(0.7), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder((item.available ? PoGOTheme.mapMint : Color.secondary).opacity(0.24)))
                        }
                    }
                }
            }

            // 4. Custom Command Runner
            setupCard(title: "4. Custom CLI Command", icon: "terminal.fill", accent: PoGOTheme.ballRed) {
                Text("These arguments control the targets. Control Room checkboxes do not apply. Quote paths containing spaces. Without an explicit target, a command may run on every phone in scope.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                HStack {
                    Picker("Script", selection: $customScript) {
                        ForEach(scriptChoices, id: \.self) { script in
                            Text(script).tag(script)
                        }
                    }
                    .frame(width: 230)
                    TextField("Arguments (e.g. --plan --count 1)", text: $customArgs)
                        .textFieldStyle(.roundedBorder)
                    Button("Review…") {
                        do {
                            let arguments = try CommandArguments.split(customArgs)
                            pendingCommand = PendingCommand(
                                title: "\(customScript) \(customArgs)".trimmingCharacters(in: .whitespaces),
                                script: customScript, arguments: arguments, scope: model.runScope
                            )
                        } catch {
                            model.errorBanner = error.localizedDescription
                        }
                    }
                    .buttonStyle(PoGOPrimaryButtonStyle())
                    .disabled(!model.bridgeRunning)
                }
            }
        }
        .disabled(model.changingSettings)
        .onAppear { editableCheckout = model.checkoutPath }
        .onChange(of: customScript) { _, script in customArgs = script == "scripts/fleet.py" ? "status" : "" }
        .confirmationDialog(
            "Run this custom command?",
            isPresented: Binding(get: { pendingCommand != nil }, set: { if !$0 { pendingCommand = nil } }),
            titleVisibility: .visible, presenting: pendingCommand
        ) { command in
            Button("Run Command", role: .destructive) {
                guard model.bridgeRunning, command.scope == model.runScope else {
                    model.errorBanner = "Fleet scope changed. Review the command again."
                    return
                }
                model.launchWorkflow(title: command.title, script: command.script, args: command.arguments,
                                     targetDevices: [], scopeOverride: command.scope)
                openActivity()
            }
            Button("Cancel", role: .cancel) {}
        } message: { command in
            Text("\(command.title)\n\nScope: \(command.scope.title). Only the command arguments set the targets. Live commands can trade, transfer Pokémon or remove friends.")
        }
    }

    private func setupCard<Content: View>(
        title: String,
        icon: String,
        accent: Color,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 9) {
                PoGOIconMedallion(icon: icon, color: accent, size: 28)
                Text(title).font(.system(size: 16, weight: .bold, design: .rounded))
            }
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.cardSurface, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
        .overlay { RoundedRectangle(cornerRadius: 15, style: .continuous).strokeBorder(accent.opacity(0.24), lineWidth: 1.1) }
    }
}

// MARK: - Settings Page

struct PoGOSettingsPage: View {
    @Binding var palette: AppBackgroundPalette
    @Binding var appearance: AppAppearanceMode

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PoGOHeroHeader(
                title: "Settings",
                subtitle: "Customize PoGO Fleet's background color theme and Light/Dark appearance.",
                icon: "gearshape.fill",
                gradient: LinearGradient(
                    colors: [palette.accent, PoGOTheme.stardustIndigo],
                    startPoint: .topLeading,
                    endPoint: .bottomTrailing
                )
            )

            VStack(alignment: .leading, spacing: 14) {
                BackgroundThemePickerView(selectedPalette: $palette, appearanceMode: $appearance)
            }
            .padding(18)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(palette.cardSurface, in: RoundedRectangle(cornerRadius: 15, style: .continuous))
            .overlay { RoundedRectangle(cornerRadius: 15, style: .continuous).strokeBorder(palette.cardBorder, lineWidth: 1.2) }
        }
    }
}
