"""Public commands fan out to the configured hosts; workers stay local."""
from __future__ import annotations
import json
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Callable, Sequence
from . import config_paths, device_owners, fleet_watchdog, pokemon_fleet

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ALL_MACHINES_FLAG = "--allmachines"
DEVICE_OPERATIONS = {"gifts", "berries", "gbl", "gbl_day", "delete", "trade", "battle"}
# `owners` surveys every computer from here; fanning it out would have each host
# answer for itself and hide the cross-host picture that is the whole point.
COORDINATOR_COMMANDS = {"owners"}

# A host that idle-sleeps is woken by the ssh config's ProxyCommand, and the
# wake itself is the slow part: about eleven seconds from magic packet to sshd
# answering.  Five seconds gave up in the middle of that and reported the Mac
# unreachable while it was busy coming back, so the fan-out dropped every phone
# on it.  Thirty clears a wake with room to spare; a host that is genuinely off
# still fails, just later.  Override per machine with `connect_timeout`.
SSH_CONNECT_TIMEOUT = 30

# Routing a command surveys the buses once; every device it names then reads the
# same answer, so a five-phone selection does not enumerate USB five times.
_DISCOVERY: "device_owners.Discovery | None" = None
_ANNOUNCED: set[str] = set()

def has_option(arguments: Sequence[str], option: str) -> bool:
    return any(value == option or value.startswith(f"{option}=") for value in arguments)


def _multi_option_values(arguments: Sequence[str], option: str) -> list[str] | None:
    values = list(arguments)
    result: list[str] | None = None
    index = 0
    while index < len(values):
        value = values[index]
        if value == option or value.startswith(option + "="):
            if result is None:
                result = []
            if "=" in value:
                result.append(value.split("=", 1)[1])
                index += 1
                continue
            index += 1
            while index < len(values) and not values[index].startswith("-"):
                result.append(values[index])
                index += 1
            continue
        index += 1
    return result

def _replace_multi_option(arguments: Sequence[str], option: str, values: Sequence[str]) -> list[str]:
    result: list[str] = []
    replaced = False
    index = 0
    arguments_list = list(arguments)
    while index < len(arguments_list):
        value = arguments_list[index]
        if value == option or value.startswith(option + "="):
            if not replaced:
                result.extend([option, *values])
                replaced = True
            if "=" in value:
                index += 1
                continue
            index += 1
            while index < len(arguments_list) and not arguments_list[index].startswith("-"):
                index += 1
            continue
        result.append(value)
        index += 1
    if not replaced:
        return [option, *values, *result]
    return result


VALUE_OPTIONS = {
    "--count",
    "--android-count",
    "--max-cycles",
    "--spend",
    "--spend-device",
    "--trace",
    "--output",
    "--step",
    "--start-step",
    "--config",
    "--max-transfers",
    "--delay-modifier",
    "--pair",
    "--battles",
}


def _extract_positional_devices(arguments: Sequence[str]) -> tuple[list[str], list[str]]:
    """Separate positional device names from flags/options when --devices is omitted."""
    devices: list[str] = []
    other: list[str] = []
    i = 0
    while i < len(arguments):
        arg = arguments[i]
        if arg.startswith("-"):
            other.append(arg)
            if "=" in arg:
                i += 1
                continue
            if arg in VALUE_OPTIONS and i + 1 < len(arguments) and not arguments[i + 1].startswith("-"):
                other.append(arguments[i + 1])
                i += 1
        elif arg in {"selection", "from-selection", "skip-trade-btn"}:
            other.append("--selection")
        else:
            devices.append(arg)
        i += 1
    return devices, other


def operation_arguments(operation: str, arguments: Sequence[str]) -> list[str]:
    """Apply safe public-command defaults while preserving explicit choices."""
    forwarded = list(arguments)
    if operation in DEVICE_OPERATIONS and not has_option(forwarded, "--devices") and not has_option(forwarded, "--pair"):
        positional_devices, options = _extract_positional_devices(forwarded)
        if positional_devices:
            if operation in {"trade", "battle"} and len(positional_devices) == 2:
                forwarded = ["--pair", *positional_devices, *options]
            else:
                forwarded = ["--devices", *positional_devices, *options]
        else:
            forwarded = ["--devices", "all", *options]
    if operation == "gifts":
        if not has_option(forwarded, "--count") and not has_option(forwarded, "--all"):
            forwarded.append("--all")
    if operation == "delete" and not has_option(forwarded, "--count") and not has_option(forwarded, "--all"):
        # The bare public command clears whatever each phone has filtered on
        # screen. Each worker still refuses a phone that is not on a
        # filtered storage list, so an idle phone is skipped, never emptied.
        forwarded.append("--all")
        if not has_option(forwarded, "--plan"):
            forwarded.append("--confirm-delete")
    return forwarded



def apply_registry_override(arguments: Sequence[str]) -> list[str]:
    """Choose the coordinator registry; remote hosts use their configured directory."""
    result = list(arguments)
    for index, value in enumerate(result):
        if value == "--config":
            if index + 1 == len(result):
                raise pokemon_fleet.FleetError("--config needs a fleet YAML path")
            os.environ["POGO_FLEET_CONFIG"] = str(Path(config_paths.expand_user_path(result[index + 1])).resolve())
            del result[index:index + 2]
            break
        if value.startswith("--config="):
            os.environ["POGO_FLEET_CONFIG"] = str(Path(config_paths.expand_user_path(value.split("=", 1)[1])).resolve())
            del result[index]
            break
    return result

def _transport_mode() -> str:
    return os.environ.get("POGO_FLEET_TRANSPORT", "").strip().lower()


def active_peer_bridges() -> dict[str, dict[str, str]]:
    """Peer PoGO Fleet app bridges published by the local macOS host app."""
    peers_file = os.environ.get("POGO_FLEET_PEERS_FILE", "").strip()
    if not peers_file:
        return {}
    path = Path(config_paths.expand_user_path(peers_file))
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw_peers = payload.get("peers") if isinstance(payload, dict) else None
    if not isinstance(raw_peers, dict):
        return {}
    default_token_file = payload.get("token_file") if isinstance(payload.get("token_file"), str) else ""
    result: dict[str, dict[str, str]] = {}
    for name, entry in raw_peers.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        url = entry.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        token_file = entry.get("token_file")
        result[name] = {
            "url": url.rstrip("/"),
            "token_file": token_file if isinstance(token_file, str) and token_file else default_token_file,
        }
    return result


def _peer_bridge_for(name: str, config: dict) -> dict[str, str] | None:
    peers = active_peer_bridges()
    if name in peers:
        return peers[name]
    url = config.get("bridge_url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        token_file = config.get("bridge_token_file")
        if not isinstance(token_file, str) or not token_file:
            token_file = os.environ.get("POGO_BRIDGE_CONFIG") or str(
                config_paths.private_config_dir() / "fleet-bridge.json"
            )
        return {"url": url.rstrip("/"), "token_file": str(config_paths.expand_user_path(token_file))}
    return None


def machine_configs() -> dict[str, dict]:
    path = config_paths.default_config("pokemon-fleet.yaml")
    root = pokemon_fleet.load_yaml(path)
    raw = root.get("machines")
    if raw is None:
        return {"local": {"local": True}}
    if not isinstance(raw, dict) or not raw:
        raise pokemon_fleet.FleetError("machines must be a nonempty mapping, or omit it for a single host")
    result = {}
    for name, config in raw.items():
        if not isinstance(name, str) or not name or not isinstance(config, dict):
            raise pokemon_fleet.FleetError("Each machine needs a name and configuration mapping")
        if config.get("enabled", True):
            result[name] = config
    if not result:
        raise pokemon_fleet.FleetError("No machines are enabled")
    mode = _transport_mode()
    if mode == "local":
        local = _local_machine(result)
        return {local: result[local]}
    if mode == "app":
        local = _local_machine(result)
        peers = active_peer_bridges()
        return {
            name: cfg
            for name, cfg in result.items()
            if name == local or name in peers or isinstance(cfg.get("bridge_url"), str)
        }
    return result

def local_machine(machines: dict[str, dict] | None = None) -> str:
    """This computer's configured machine name."""
    return _local_machine(machines)

def _local_machine(machines: dict[str, dict] | None = None) -> str:
    machines = machine_configs() if machines is None else machines
    override = os.environ.get("POGO_MACHINE")
    if override:
        if override not in machines:
            raise pokemon_fleet.FleetError("POGO_MACHINE does not name an enabled machine")
        return override
    hostname = socket.gethostname().split(".", 1)[0].lower()
    matches = [name for name, config in machines.items()
               if config.get("local") is True or hostname in
               [str(value).split(".", 1)[0].lower() for value in config.get("hostnames", [])]]
    if len(matches) != 1:
        raise pokemon_fleet.FleetError("Set POGO_MACHINE or configure exactly one matching machine hostname (or local: true)")
    return matches[0]

def apply_local_environment() -> None:
    """Prepend configured dependency directories without changing shell dotfiles."""
    if not config_paths.default_config("pokemon-fleet.yaml").is_file():
        return
    machines = machine_configs()
    local = _local_machine(machines)
    prefixes = machines[local].get("path_prefix", [])
    if not isinstance(prefixes, list) or not all(isinstance(value, str) for value in prefixes):
        raise pokemon_fleet.FleetError("machine.path_prefix must be a list of directories")
    if prefixes:
        entries = [str(config_paths.expand_user_path(value)) for value in prefixes]
        entries.extend(os.environ.get("PATH", "").split(os.pathsep))
        os.environ["PATH"] = os.pathsep.join(dict.fromkeys(entries))

def _discovery(machines: dict[str, dict]) -> "device_owners.Discovery":
    """One bus survey per command, shared by every device being routed."""
    global _DISCOVERY
    if _DISCOVERY is None or _DISCOVERY.machines is not machines:
        _DISCOVERY = device_owners.Discovery(machines)
    return _DISCOVERY

def _announce_route(name: str, machine: str, configured: str) -> None:
    """Say so when the cable disagrees with the registry, once per device."""
    if configured and configured != machine and name not in _ANNOUNCED:
        _ANNOUNCED.add(name)
        print(f"[route] {name} is attached to {machine}, not the configured {configured}", flush=True)

def _machine_for_device(name: str, machines: dict[str, dict]) -> str:
    if len(machines) == 1:
        return next(iter(machines))
    discovery = _discovery(machines)
    if name.startswith("android:"):
        serial = name.split(":", 1)[1].strip()
        return discovery.machine_holding("android", serial) or _local_machine(machines)
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    spec = fleet.devices.get(name)
    if spec is None:
        spec = next(
            (
                candidate
                for candidate in fleet.devices.values()
                if candidate.platform == "android" and candidate.identifier == name
            ),
            None,
        )
    if spec is None:
        if device_owners.discovery_enabled():
            local = _local_machine(machines)
            if discovery.snapshot(local, ("android",)).holds("android", name):
                return local
        raise pokemon_fleet.FleetError(f"Unknown configured device: {name}")
    configured = spec.config.get("machine")
    # The cable is the truth; `machine` is what to believe when no bus answered.
    attached = discovery.machine_for_spec(spec)
    if attached is not None:
        _announce_route(spec.name, attached, configured if isinstance(configured, str) else "")
        return attached
    if configured in machines:
        return configured
    raise pokemon_fleet.FleetError(
        f"Device {name} is not attached to any configured computer, and has no machine field "
        "to fall back on. Plug it in, or add `machine:` to its registry entry. "
        "`fleet.py owners` shows what each computer can see."
    )

def route_machine_arguments(arguments: Sequence[str], *, dynamic_all: bool = True) -> dict[str, list[str]]:
    machines = machine_configs()
    forwarded = list(arguments)
    pair = _multi_option_values(forwarded, "--pair")
    if pair is not None:
        if len(pair) != 2:
            raise pokemon_fleet.FleetError("--pair needs exactly two devices")
        owners = {_machine_for_device(name, machines) for name in pair}
        if len(owners) != 1:
            raise pokemon_fleet.FleetError("A trade or battle pair must be connected to the same host")
        return {owners.pop(): forwarded}
    devices = _multi_option_values(forwarded, "--devices")
    if devices is None:
        return {name: forwarded[:] for name in machines}
    if devices == ["all"]:
        if "--allow-empty" not in forwarded:
            forwarded.append("--allow-empty")
        return {name: forwarded[:] for name in machines}
    if not devices or "all" in devices:
        raise pokemon_fleet.FleetError("Use --devices all by itself")
    # One lookup per device: each reads the registry and the bus survey, so
    # asking again for every machine multiplied that work by the host count.
    owners = {device: _machine_for_device(device, machines) for device in dict.fromkeys(devices)}
    routed: dict[str, list[str]] = {}
    for name in machines:
        selected = [device for device in devices if owners[device] == name]
        if selected:
            routed[name] = _replace_multi_option(forwarded, "--devices", selected)
    return routed

def connect_timeout(name: str, config: dict) -> int:
    timeout = config.get("connect_timeout", SSH_CONNECT_TIMEOUT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise pokemon_fleet.FleetError(f"Machine {name} connect_timeout must be a positive whole number of seconds")
    return timeout

def remote_shell_command(name: str, config: dict, worker: Sequence[str]) -> list[str]:
    """The remote invocation that runs `python <worker>` inside a machine's checkout.

    Prefers an active PoGO Fleet peer app bridge when available, falling back to
    SSH otherwise. Shared by the fan-out, bus probe, and cross-host device RPC.
    """
    peer = _peer_bridge_for(name, config)
    if peer is not None:
        command = [
            sys.executable,
            "-u",
            "-m",
            "sources.bridge_client",
            "--url",
            peer["url"],
            "--machine",
            name,
            "--timeout",
            str(min(15, connect_timeout(name, config))),
        ]
        token_file = peer.get("token_file") or os.environ.get("POGO_BRIDGE_CONFIG", "")
        if token_file:
            command.extend(["--token-file", token_file])
        command.append("--")
        command.extend(str(part) for part in worker)
        return command
    if _transport_mode() == "app":
        raise pokemon_fleet.FleetError(
            f"PoGO Fleet app is not running on {name} (launch PoGO Fleet on that computer to include it)"
        )
    ssh_host = config.get("ssh_host")
    project_dir = config.get("project_dir")
    if not isinstance(ssh_host, str) or not ssh_host or ssh_host.startswith("-"):
        raise pokemon_fleet.FleetError(f"Machine {name} needs ssh_host (an SSH config alias is recommended)")
    if not isinstance(project_dir, str) or not project_dir:
        raise pokemon_fleet.FleetError(f"Machine {name} needs project_dir pointing to its installed checkout")
    python = config.get("python", ".venv/bin/python")
    config_dir = config.get("config_dir", "~/.config/pokemon-go-automation")
    env = ["env", f"POGO_CONFIG_DIR={config_dir}", f"POGO_MACHINE={name}"]
    if "state_dir" in config:
        state_dir = config["state_dir"]
        if not isinstance(state_dir, str) or not state_dir.strip():
            raise pokemon_fleet.FleetError(f"Machine {name} state_dir must be a nonempty path")
        env.append(f"POGO_STATE_DIR={state_dir}")
    # A leading ~/ is intentionally expanded by the remote shell; all other text is quoted.
    remote_dir = ('"$HOME"/' + shlex.quote(project_dir[2:])) if project_dir.startswith("~/") else shlex.quote(project_dir)
    remote = shlex.join([*env, str(python), *worker])
    prefixes = config.get("path_prefix", [])
    if not isinstance(prefixes, list) or not all(isinstance(value, str) for value in prefixes):
        raise pokemon_fleet.FleetError("machine.path_prefix must be a list of directories")
    remote_prefix = ""
    if prefixes:
        encoded = [('"$HOME"/' + shlex.quote(value[2:])) if value.startswith("~/") else shlex.quote(value) for value in prefixes]
        remote_prefix = "export PATH=" + ":".join(encoded) + ':"$PATH"; '
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout(name, config)}",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            ssh_host, remote_prefix + f"cd {remote_dir} && exec {remote}"]

def _commands_for_machines(script_name: str, arguments: Sequence[str]) -> dict[str, list[str]]:
    arguments = apply_registry_override(arguments)
    machines = machine_configs()
    local = _local_machine(machines)
    # These routines already select all attached registered phones by default.
    # Use that spelling so older workers do not receive the internal --allow-empty flag.
    if script_name in {"starter.py", "buddy.py"} and _multi_option_values(arguments, "--devices") == ["all"]:
        arguments = _replace_multi_option(arguments, "--devices", [])
        arguments.remove("--devices")
    routed = route_machine_arguments(arguments)
    commands: dict[str, list[str]] = {}
    for name, forwarded in routed.items():
        # `scripts/fleet.py` runs as `scripts.fleet`, from the checkout root.
        module = ".".join(Path(script_name).with_suffix("").parts)
        worker = ["-u", "-m", module, "--local", *forwarded]
        commands[name] = ([sys.executable, *worker] if name == local
                          else remote_shell_command(name, machines[name], worker))
    return commands

def label_line(machine: str, line: str) -> str:
    """One worker's line of output, said so the reader knows whose it is.

    Two computers print into one terminal, and the remote one starts slowest:
    it wakes, boots and probes its own bus while the local worker is already
    reporting phones, so its lines land minutes later among battle output with
    nothing to say where they came from.  A line that already names its machine
    -- the readout each worker prints for itself -- is left as it is.
    """
    text = line.rstrip("\n")
    return text if text.startswith(f"[{machine}] ") else f"[{machine}] {text}"


# What ssh (or the wake ProxyCommand) prints when it never reached the host.
_UNREACHABLE_MARKERS = (
    "connection timed out", "timed out during banner exchange", "port 65535",
    "no route to host", "host is down", "connection refused", "could not resolve hostname",
    "network is unreachable", "operation timed out", "wake-m4", "kex_exchange_identification",
    "connection closed by unknown",
)


def ssh_never_connected(code: int | None, lines: Sequence[str]) -> bool:
    """True when an ssh worker failed because its computer is off or unreachable.

    ssh exits 255 for its own failures.  If every line it printed is ssh's
    connection complaint, the worker never started: the computer is switched
    off or off the network, and there is nothing on it to wait for or protect.
    """
    if code != 255:
        return False
    text = [line.strip().lower() for line in lines if line.strip()]
    return all(any(marker in line for marker in _UNREACHABLE_MARKERS) for line in text)


# Computers found switched off during this run.  A computer that is off runs no
# trades and holds no reservation or receipt that can change, so every
# cross-host check skips it instead of blocking the computers that are on
# (user, 13 Dec).  Recorded once; later checks do not wait on it again.
OFFLINE_HOSTS: set[str] = set()


def mark_offline(host: str) -> None:
    if host not in OFFLINE_HOSTS:
        OFFLINE_HOSTS.add(host)
        print(f"[trade] {host} is off or unreachable; trading without it", flush=True)


def _relay(machine: str, process: subprocess.Popen, out=None, seen: list[str] | None = None) -> None:
    """Echo a worker's output under its machine name until the worker ends."""
    stream = process.stdout
    if stream is None:
        return
    destination = sys.stdout if out is None else out
    for line in stream:
        if seen is not None:
            seen.append(line)
        destination.write(label_line(machine, line) + "\n")
        destination.flush()


def run_all_machines(script_name: str, arguments: Sequence[str]) -> int:
    commands = _commands_for_machines(script_name, arguments)
    apply_local_environment()
    processes: dict[str, subprocess.Popen] = {}
    relays: list[threading.Thread] = []
    output: dict[str, list[str]] = {}
    # A remote worker is handed its machine name in the ssh command; the local
    # one used to be the only worker that did not know which computer it was,
    # so its output and the remote's were two unlabelled halves of one readout.
    local = _local_machine()
    try:
        for machine, command in commands.items():
            print(f"[{machine}] {Path(script_name).stem}", flush=True)
            environment = (
                {**os.environ, "POGO_MACHINE": machine} if machine == local else None
            )
            processes[machine] = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                env=environment,
                # Merged, so a worker's errors are labelled with everything
                # else rather than arriving anonymously on the terminal.
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            relay = threading.Thread(
                target=_relay,
                args=(machine, processes[machine], None, output.setdefault(machine, [])),
                name=f"relay-{machine}",
                daemon=True,
            )
            relay.start()
            relays.append(relay)
        statuses = {machine: process.wait() for machine, process in processes.items()}
        for relay in relays:
            relay.join(timeout=5)
    except BaseException:
        for process in processes.values():
            if process.poll() is None:
                if os.name == "nt":
                    process.terminate()
                else:
                    process.send_signal(signal.SIGINT)
        for process in processes.values():
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
        raise
    failed = {machine: code for machine, code in statuses.items() if code}
    # A computer that is switched off has no phones to run; the others carry on.
    for machine in list(failed):
        if machine != local and ssh_never_connected(failed[machine], output.get(machine, [])):
            print(f"[{machine}] computer is off or unreachable; skipped", flush=True)
            del failed[machine]
    if failed:
        raise pokemon_fleet.FleetError("Host command failed: " + ", ".join(f"{name}={code}" for name, code in failed.items()))
    return 0

def capture_all_machines(script_name: str, arguments: Sequence[str], *, only_local: bool = False,
                         timeout: float = 120.0) -> tuple[dict[str, int], list[str]]:
    """Run a worker on every computer and return its labelled lines instead of echoing them."""
    commands = _commands_for_machines(script_name, arguments)
    apply_local_environment()
    local = _local_machine()
    if only_local:
        commands = {machine: command for machine, command in commands.items() if machine == local}
    processes = {
        machine: subprocess.Popen(
            command, cwd=PROJECT_ROOT,
            env={**os.environ, "POGO_MACHINE": machine} if machine == local else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        for machine, command in commands.items()
    }
    statuses: dict[str, int] = {}
    lines: list[str] = []
    deadline = time.monotonic() + timeout
    for machine, process in processes.items():
        try:
            output, _ = process.communicate(timeout=max(1.0, deadline - time.monotonic()))
            statuses[machine] = process.returncode
        except subprocess.TimeoutExpired:
            process.kill()
            output, _ = process.communicate()
            statuses[machine] = -9
        lines.extend(label_line(machine, line) for line in (output or "").splitlines())
    return statuses, lines


def coordinator_only(arguments: Sequence[str]) -> bool:
    """True for commands that answer for the whole fleet without delegating."""
    return next((value for value in arguments if not value.startswith("-")), "") in COORDINATOR_COMMANDS

def local_requested(arguments: Sequence[str]) -> bool:
    return "--local" in arguments or os.environ.get("POKEMON_FLEET_CHILD") == "1"

def clean_scope_flags(arguments: Sequence[str]) -> list[str]:
    return [value for value in arguments if value not in {"--local", ALL_MACHINES_FLAG}]

def run_operation(operation: str, script_name: str, arguments: Sequence[str] | None = None) -> int:
    original = apply_registry_override(list(sys.argv[1:] if arguments is None else arguments))
    local = local_requested(original)
    forwarded = operation_arguments(operation, clean_scope_flags(original))
    if not local and not any(value in {"--help", "-h"} for value in forwarded):
        return run_all_machines(script_name, forwarded)
    if not any(value in {"--help", "-h"} for value in forwarded):
        apply_local_environment()
    config = config_paths.default_config("pokemon-fleet.yaml")
    # --config selects the fleet registry and is accepted after any public command.
    for index, value in enumerate(forwarded[:]):
        if value == "--config" and index + 1 < len(forwarded):
            config = Path(config_paths.expand_user_path(forwarded[index + 1]))
            del forwarded[index:index + 2]
            break
        if value.startswith("--config="):
            config = Path(config_paths.expand_user_path(value.split("=", 1)[1]))
            del forwarded[index]
            break
    sys.argv = ["fleet.py", "--config", str(config), operation, *forwarded]
    if "--plan" not in forwarded and operation != "status" and "--help" not in forwarded:
        fleet_watchdog.install()
    return pokemon_fleet.main()

def is_worker_invocation(arguments: Sequence[str] | None = None) -> bool:
    """True when the fleet controller launched this process as a worker.

    The controller marks its children with POKEMON_FLEET_CHILD=1, and passes
    `--fleet-child` to the iOS workers. Either marker stops a worker from
    fanning out to the fleet again.
    """
    argv = sys.argv if arguments is None else arguments
    return os.environ.get("POKEMON_FLEET_CHILD") == "1" or "--fleet-child" in argv


def _run_guarded(action: Callable[[], int | None]) -> int | None:
    try:
        return action()
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def direct_module_operation(operation: str, script_name: str) -> int | None:
    """Platform modules are fleet entrypoints unless the controller marked a worker."""
    if is_worker_invocation():
        return None
    return _run_guarded(lambda: run_operation(operation, script_name))


def run_worker_module(main: Callable[[], int | None], operation: str, script_name: str) -> int | None:
    """`python -m sources.<worker>`: run the worker itself when the fleet launched
    it, otherwise route the command through the fleet like the public script."""
    if is_worker_invocation():
        return _run_guarded(main)
    return _run_guarded(lambda: run_operation(operation, script_name))
