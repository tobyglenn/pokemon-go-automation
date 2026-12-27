"""Local Android host for the packaged Windows dashboard."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PoGO Fleet"
CONFIG = DATA / "profiles"
FLEET = CONFIG / "windows-devices.json"
STEPS = {"goplus", "buddy", "battle", "mega", "gym", "bag", "research", "gifts", "gbl", "buddy-again"}


def configure():
    CONFIG.mkdir(parents=True, exist_ok=True)
    os.environ.update(POGO_FLEET_CONFIG=str(FLEET), POGO_MACHINE="pc",
                      POGO_CONFIG_DIR=str(CONFIG), POGO_STATE_DIR=str(DATA / "state"),
                      POGO_AI_BACKEND="off", POGO_FLEET_TRANSPORT="local",
                      PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    paths = [ROOT / "platform-tools", DATA.parent / "Android" / "Sdk" / "platform-tools"]
    os.environ["PATH"] = os.pathsep.join([*(str(p) for p in paths if (p / "adb.exe").is_file()),
                                         os.environ.get("PATH", "")])
    resolve_adb()


def resolve_adb():
    from sources.platform_tools import find_adb
    adb = find_adb()
    if adb:
        # Workers launched after in-app installation inherit the managed path.
        paths = os.environ.get("PATH", "").split(os.pathsep)
        if str(adb.parent) not in paths:
            os.environ["PATH"] = os.pathsep.join([str(adb.parent), *paths])
    return adb


def devices(output):
    found = {}
    errors = []
    for row in output.splitlines():
        fields = row.split()
        if len(fields) < 2 or fields[0] in ("List", "*"):
            continue
        serial, state = fields[:2]
        if state == "unauthorized":
            errors.append("Unlock the phone and allow USB debugging.")
        elif state == "offline":
            errors.append("An Android phone is offline. Reconnect the cable.")
        if (state != "device" or not re.fullmatch(r"[A-Za-z0-9_.-]+", serial)
                or serial.startswith("emulator-") or "._adb-tls-" in serial):
            continue
        model = next((x[6:] for x in fields[2:] if x.startswith("model:")), "Android")
        name = re.sub("[^A-Za-z0-9_]", "_", model)[:36] + "-" + hashlib.sha256(serial.encode()).hexdigest()[:10]
        found[name] = dict(platform="android", enabled=True, serial=serial, machine="pc",
                           operations={key: {} for key in ("gifts", "berries", "gbl", "battle", "raidscan")})
    return found, errors


def save_profiles(found):
    # Keep unplugged profiles so a scan cannot invalidate another running worker.
    data = json.loads(FLEET.read_text("utf-8")) if FLEET.exists() else {
        "version": 1, "machines": {"pc": {"local": True}}, "devices": {}}
    if all(data["devices"].get(k) == v for k, v in found.items()):
        return
    for name, spec in found.items():
        if name in data["devices"] and data["devices"][name]["serial"] != spec["serial"]:
            raise ValueError("Ambiguous phone identity")
        data["devices"][name] = spec
    from sources.host_bridge import _write_private_json
    _write_private_json(FLEET, data)


def main():
    configure()
    from sources import host_bridge as hb, pokemon_fleet
    from sources import file_lock
    guard = (DATA / "host.lock").open("a+b")
    try:
        file_lock.flock(guard, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("PoGO Fleet is already running.")
    launch_lock = threading.Lock()

    class LocalHost(hb.BridgeState):
        def _scan_devices(self):
            snap = self._initial_snapshot()
            snap["updated_at"] = time.time()
            adb = resolve_adb()
            snap["adb_missing"] = adb is None
            if not adb:
                snap["probe_errors"] = ["Open USB setup to install Google Android Platform Tools."]
                return snap
            result = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True,
                                    timeout=10, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            found, errors = devices(result.stdout)
            save_profiles(found)
            snap.update(adb_ready=True, adb_path=str(adb), probe_errors=errors)
            if not found:
                return snap
            profiles = pokemon_fleet.load_fleet(FLEET)
            with self._lock:
                active = {name for j in self._jobs.values() if j.status == "running" for name in j.target_devices}
            for name in sorted(found):
                busy = name in active or hb._probe_device_lock(profiles.devices[name])[0]
                snap["devices"].append(dict(name=name, platform="android", enabled=True, connected=True,
                                            busy=busy, mismatched=False, unregistered=False))
            return snap

        def start_job(self, *, script, args, scope, target_devices, **kwargs):
            targets = list(target_devices)
            prefix = ["--no-late-join", "--devices", *targets]
            tail = list(args[len(prefix):])
            if tail[-1:] == ["--plan"]:
                tail.pop()
            if (script != "starter.py" or scope != "local" or not targets or len(set(targets)) != len(targets)
                    or list(args[:len(prefix)]) != prefix or len(tail) != 3 or tail[2] != "--no-sleep"
                    or not (tail[:2] == ["--skip", "special"] or (tail[0] == "--only" and tail[1] in STEPS))):
                raise ValueError("Invalid local workflow")
            with launch_lock:
                self.refresh_devices_now()
                ready = {d["name"] for d in self.status_payload()["devices"] if not d["busy"]}
                if not set(targets) <= ready:
                    raise RuntimeError("Phone availability changed. Refresh and review the plan.")
                return super().start_job(script=script, args=args, scope=scope, target_devices=targets,
                                         title=kwargs.get("title", ""))

        def stop_job(self, job_id, *, force=False):
            if os.name != "nt":
                return super().stop_job(job_id, force=force)
            job = self.get_job(job_id)
            if job is None:
                raise KeyError(job_id)
            with job._lock:
                proc = job.process
                if proc and proc.poll() is None:
                    job.stop_requested = True
                    subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                                    "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=8)
                    if proc.poll() is None:
                        proc.kill()
            return job

    token = secrets.token_urlsafe(32)
    state = LocalHost(token=token, port=0, host_version="1.0.2")
    state.ai_backend = "off"
    with hb.PoGOBridgeServer(("127.0.0.1", 0), state) as server:
        state.port = server.server_port
        state.start_scanner()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(json.dumps(dict(port=state.port, token=token)), flush=True)
        try:
            sys.stdin.buffer.read()
        finally:
            server.shutdown()
            state.stop()
            guard.close()


if __name__ == "__main__":
    main()
