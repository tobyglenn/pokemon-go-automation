import Foundation

/// Peer discovery and status collection. Use a stable preference order even when
/// the same Mac answers over several addresses in a different order each time.
struct FleetPolling {
    struct Endpoint: Sendable {
        let url: String
        let source: String
        let expectedMachine: String?
    }

    struct Result: Sendable {
        let endpoint: Endpoint
        let health: HostHealth?
        let status: HostStatus?
        let error: String?
        var mismatch: Bool { error == "unauthorized" }
    }

    static func origin(_ input: String, port: Int) -> String? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !trimmed.contains(where: { $0.isWhitespace }) else { return nil }
        let address = trimmed.contains("://") ? trimmed : "http://\(trimmed)"
        guard var parts = URLComponents(string: address),
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil,
              (parts.path.isEmpty || parts.path == "/"), parts.query == nil, parts.fragment == nil,
              (1...65535).contains(parts.port ?? port) else { return nil }
        parts.scheme = scheme
        parts.host = host.lowercased()
        parts.path = ""
        // A manually supplied HTTPS URL can refer to a standard TLS reverse proxy.
        if parts.port == nil { parts.port = scheme == "https" ? 443 : port }
        return parts.string
    }

    static func candidates(
        local: HostStatus, bonjour: [DiscoveredBonjourPeer], saved: [String]
    ) -> [Endpoint] {
        var endpoints: [Endpoint] = []
        var seen = Set<String>()
        func add(_ input: String, _ source: String, _ expected: String? = nil) {
            guard let url = origin(input, port: local.port), seen.insert(url).inserted else { return }
            endpoints.append(Endpoint(url: url, source: source, expectedMachine: expected))
        }
        for item in bonjour.sorted(by: { $0.url < $1.url }) where item.machine != local.machine {
            add(item.url, "Bonjour", item.machine.isEmpty ? nil : item.machine)
        }
        for url in saved { add(url, "Saved peer") }
        for machine in local.configuredMachines where !machine.local {
            for host in machine.hostnames {
                let name = host.trimmingCharacters(in: CharacterSet(charactersIn: ". "))
                guard !name.isEmpty else { continue }
                add(name.contains(".") || name.contains(":") ? name : "\(name).local", "LAN mDNS", machine.name)
            }
        }
        return endpoints
    }

    static func probe(
        _ endpoints: [Endpoint], service: FleetBridgeService, token: String,
        refreshURLs: Set<String>
    ) async -> [Result] {
        let hint = FleetBridgeService.tokenHint(token)
        return await withTaskGroup(of: (Int, Result).self) { group in
            for (index, endpoint) in endpoints.enumerated() {
                group.addTask {
                    var health: HostHealth?
                    do {
                        let info = try await service.fetchHealth(baseURL: endpoint.url)
                        if let expected = endpoint.expectedMachine, info.machine != expected {
                            throw BridgeError("A different fleet station answered.")
                        }
                        health = info
                        guard info.tokenHint == hint else { throw BridgeError("unauthorized") }
                        let status: HostStatus
                        if refreshURLs.contains(endpoint.url) {
                            status = try await service.refreshDevices(baseURL: endpoint.url, token: token)
                        } else {
                            status = try await service.fetchStatus(baseURL: endpoint.url, token: token, fast: true)
                        }
                        guard status.machine == info.machine, status.hostname == info.hostname else {
                            throw BridgeError("The station changed during the scan.")
                        }
                        return (index, Result(endpoint: endpoint, health: info, status: status, error: nil))
                    } catch {
                        return (index, Result(endpoint: endpoint, health: health, status: nil, error: error.localizedDescription))
                    }
                }
            }
            var hits: [(Int, Result)] = []
            for await hit in group { hits.append(hit) }
            return hits.sorted { $0.0 < $1.0 }.map(\.1)
        }
    }

    static func stations(local: HostStatus, localURL: String, results: [Result]) -> ([PeerComputer], [String: HostStatus]) {
        var byMachine: [String: Result] = [:]
        for result in results {
            guard let key = result.health?.machine, !key.isEmpty, key != local.machine else { continue }
            if let existing = byMachine[key], existing.status != nil || result.status == nil { continue }
            byMachine[key] = result
        }
        func online(_ status: HostStatus, _ url: String, _ source: String, local: Bool = false) -> PeerComputer {
            PeerComputer(
                machine: status.machine, hostname: status.hostname, url: url, isLocal: local,
                online: true, authMismatch: false, version: status.version,
                adbReady: status.adbReady, appiumReady: status.appiumReady,
                connectedCount: status.devices.filter(\.connected).count,
                activeJobCount: status.jobs.filter(\.isRunning).count, activeWorkerCount: status.activeWorkers.count,
                lastError: status.probeErrors.first, discoveredVia: source
            )
        }
        var computers = [online(local, localURL, "This Mac", local: true)]
        var statuses: [String: HostStatus] = [:]
        var seen = Set([local.machine])
        func record(_ name: String, fallback: String) {
            guard seen.insert(name).inserted else { return }
            let hit = byMachine[name]
            if let hit, let status = hit.status {
                statuses[name] = status
                computers.append(online(status, hit.endpoint.url, hit.endpoint.source))
                return
            }
            let mismatch = hit?.mismatch ?? false
            let error = mismatch ? "Fleet token mismatch. Pair this Mac in Fleet & Setup."
                : hit?.error ?? "Launch PoGO Fleet on \(fallback) to include its phones."
            computers.append(PeerComputer(
                machine: name, hostname: hit?.health?.hostname ?? fallback, url: hit?.endpoint.url ?? "",
                isLocal: false, online: false, authMismatch: mismatch, version: hit?.health?.version ?? "",
                adbReady: false, appiumReady: false, connectedCount: 0, activeJobCount: 0, activeWorkerCount: 0,
                lastError: error, discoveredVia: hit?.endpoint.source ?? "Configured"
            ))
        }
        for machine in local.configuredMachines where !machine.local {
            record(machine.name, fallback: machine.hostnames.first ?? machine.name)
        }
        for name in byMachine.keys.sorted() { record(name, fallback: name) }
        return (computers, statuses)
    }
}
