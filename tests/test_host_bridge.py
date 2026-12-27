from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from sources import device_owners, fleet_entrypoint, host_bridge, pokemon_fleet


class HostBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.token = "test-fleet-token-0123456789abcdef"
        self.cfg_path = self.root / "fleet-bridge.json"
        self.jobs_dir = self.root / "jobs"
        env = mock.patch.dict(os.environ, {
            "POGO_CONFIG_DIR": str(self.root),
            "POGO_STATE_DIR": str(self.root / "state"),
            "POGO_FLEET_CONFIG": str(self.root / "pokemon-fleet.yaml"),
            "POGO_FLEET_TRANSPORT": "",
            "POGO_FLEET_PEERS_FILE": "",
            "POGO_MACHINE": "alpha",
        })
        env.start()
        self.addCleanup(env.stop)
        host_bridge.save_bridge_config({"token": self.token, "port": 0, "peers": []}, self.cfg_path)
        self.state = host_bridge.BridgeState(
            token=self.token,
            port=0,
            host_version="1.0.0-test",
            config_file=self.cfg_path,
            jobs_storage_dir=self.jobs_dir,
            scan_interval=60.0,
        )
        self.server = host_bridge.PoGOBridgeServer(("127.0.0.1", 0), self.state)
        self.port = int(self.server.server_address[1])
        self.state.port = self.port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.state.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tempdir.cleanup()

    def test_binding_does_not_wait_for_reverse_dns(self) -> None:
        with mock.patch("socket.getfqdn", side_effect=AssertionError("reverse DNS during startup")):
            with host_bridge.PoGOBridgeServer(("127.0.0.1", 0), self.state) as server:
                self.assertEqual(server.server_name, self.state.hostname)
                self.assertEqual(server.server_port, server.socket.getsockname()[1])
                self.assertGreater(server.server_port, 0)

    def _get_json(self, path: str, *, token: str | None = None) -> tuple[int, dict]:
        req = Request(self.base_url + path, method="GET")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _post_json(self, path: str, body: dict, *, token: str | None = None) -> tuple[int, dict]:
        raw = json.dumps(body).encode("utf-8")
        req = Request(self.base_url + path, data=raw, method="POST")
        req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_health_and_bearer_auth(self) -> None:
        code, health = self._get_json("/v1/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])
        self.assertEqual(health["service"], "pogo-fleet")
        self.assertEqual(health["token_hint"], host_bridge.token_hint(self.token))

        code_unauth, _ = self._get_json("/v1/status")
        self.assertEqual(code_unauth, 401)

        code_bad, _ = self._get_json("/v1/status", token="wrong-token")
        self.assertEqual(code_bad, 401)

        code_ok, status = self._get_json("/v1/status", token=self.token)
        self.assertEqual(code_ok, 200)
        self.assertEqual(status["version"], "1.0.0-test")
        self.assertEqual(status["port"], self.port)
        # Swift's ConfiguredMachineInfo requires has_ssh even without a fleet file.
        self.assertFalse(status["configured_machines"][0]["has_ssh"])

    def test_health_and_idle_polls_do_not_probe_tools_or_history(self) -> None:
        with mock.patch.object(host_bridge.throw_tuning, "available_backends") as tools:
            with mock.patch.object(self.state, "status_payload") as status:
                code, _ = self._get_json("/v1/health")
                self.assertEqual(code, 200)
                status.assert_not_called()
            for _ in range(3):
                self.assertIsInstance(self.state.status_payload()["ai_backends"], list)
            tools.assert_not_called()

    def test_pairing_settings_are_never_replaced_when_invalid(self) -> None:
        path = self.root / "other-config.json"
        fresh = host_bridge.load_or_create_bridge_config(path)
        self.assertGreaterEqual(len(fresh["token"]), 16)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for malformed in ("{", "[]", '{"token":"short"}', '{"token":" leading-whitespace"}'):
            with self.subTest(malformed=malformed):
                path.write_text(malformed)
                with self.assertRaises(ValueError):
                    host_bridge.load_or_create_bridge_config(path)
                self.assertEqual(path.read_text(), malformed)
        path.write_text(json.dumps({"token": self.token, "custom_setting": True}))
        repaired = host_bridge.load_or_create_bridge_config(path)
        self.assertEqual(repaired["token"], self.token)
        self.assertTrue(repaired["custom_setting"])
        self.assertEqual(repaired["port"], host_bridge.DEFAULT_PORT)

    def test_machine_setup_cache_reloads_after_registry_and_live_peer_changes(self) -> None:
        cfg = self.root / "pokemon-fleet.yaml"
        machines = {"alpha": {"local": True}}
        cfg.write_text(json.dumps({"version": 1, "machines": machines}))
        with mock.patch.object(fleet_entrypoint, "machine_configs", wraps=fleet_entrypoint.machine_configs) as read:
            self.assertEqual(len(self.state._scan_machines(cfg)), 1)
            calls = read.call_count
            self.assertEqual(len(self.state._scan_machines(cfg)), 1)
            self.assertEqual(read.call_count, calls)
            machines["beta"] = {"ssh_host": "beta.test"}
            cfg.write_text(json.dumps({"version": 1, "machines": machines}))
            self.assertEqual(len(self.state._scan_machines(cfg)), 2)
            self.assertGreater(read.call_count, calls)
            with (
                mock.patch.dict(os.environ, {"POGO_FLEET_TRANSPORT": "app"}),
                mock.patch.object(fleet_entrypoint, "active_peer_bridges", return_value={}) as peers,
            ):
                self.assertEqual(len(self.state._scan_machines(cfg)), 1)
                peers.return_value = {"beta": {"url": "http://beta.test"}}
                self.assertEqual(len(self.state._scan_machines(cfg)), 2)

    def test_refresh_parallel_probes_use_one_consistent_adb_listing(self) -> None:
        (self.root / "pokemon-fleet.yaml").write_text(json.dumps({
            "version": 1,
            "machines": {"alpha": {"local": True}},
            "devices": {"registered": {"platform": "android", "serial": "unit-1"}},
        }))
        # All three probes must have started before any can finish.
        gate = threading.Barrier(3, timeout=3)

        def adb(cmd, **kwargs):
            gate.wait()
            return subprocess.CompletedProcess(
                cmd, 0, stdout="List of devices attached\nunit-1 device model:Unit_One\n"
                               "unit-2 unauthorized\nunit-3 device model:Guest\n",
            )

        def ios():
            gate.wait()
            return set()

        def appium(url):
            gate.wait()
            return True

        with (
            mock.patch.object(pokemon_fleet, "default_adb_binary", return_value=sys.executable),
            mock.patch.object(pokemon_fleet, "adb_states_or_raise") as duplicate,
            mock.patch.object(pokemon_fleet, "ios_connected_udids_or_raise", side_effect=ios),
            mock.patch.object(pokemon_fleet, "appium_ready", side_effect=appium),
            mock.patch.object(host_bridge, "_probe_device_lock", return_value=(True, "pid 100 (starter)")),
            mock.patch.object(subprocess, "run", side_effect=adb) as adb_run,
        ):
            data = self.state.refresh_devices_now()
        self.assertFalse(data["probe_errors"])
        self.assertTrue(data["appium_ready"])
        duplicate.assert_not_called()
        adb_run.assert_called_once()
        self.assertEqual(adb_run.call_args.args[0], [sys.executable, "devices", "-l"])
        registered, unauthorized, guest = data["devices"]
        self.assertEqual(registered["model"], "Unit One")
        self.assertTrue(registered["connected"])
        self.assertFalse(registered["unregistered"])
        self.assertFalse(unauthorized["connected"])
        self.assertEqual(unauthorized["connection_state"], "unauthorized")
        self.assertTrue(guest["unregistered"])
        self.assertTrue(guest["busy"])
        self.assertIn("starter", guest["lock_holder"])

    def test_adb_fallback_distinguishes_empty_from_failed_probe(self) -> None:
        failed = device_owners.Snapshot(machine="alpha", errors=("android: timeout",))
        with (
            mock.patch.object(host_bridge, "_adb_detailed_models", side_effect=[{}, None]),
            mock.patch.object(device_owners, "local_snapshot", return_value=failed) as fallback,
        ):
            self.assertEqual(host_bridge._android_devices("alpha", "unit-adb", True), ({}, ()))
            fallback.assert_not_called()
            self.assertEqual(host_bridge._android_devices("alpha", "unit-adb", True), ({}, failed.errors))
            fallback.assert_called_once_with("alpha", platforms=("android",))

    def test_blocked_discovery_does_not_keep_an_idle_bridge_alive_on_exit(self) -> None:
        # The Swift service waits for the exiting process to release its port.
        # Use a separate interpreter to include Python's interpreter-exit hooks.
        script = """
import threading
from sources import host_bridge as bridge
entered = threading.Event()
def blocked_probe(*args, **kwargs):
    entered.set()
    threading.Event().wait()
bridge._android_devices = blocked_probe
bridge.pokemon_fleet.appium_ready = lambda url: False
bridge.device_owners.local_snapshot = lambda *args, **kwargs: bridge.device_owners.Snapshot("alpha")
state = bridge.BridgeState(token="unit-test-token-long", port=0)
state.start_scanner()
assert entered.wait(3)
state.stop()
"""
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_overlapping_refreshes_join_without_blocking_status(self) -> None:
        entered, release = threading.Event(), threading.Event()
        initial = self.state.status_payload()

        def probe():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test probe timed out")
            return {**self.state._snapshot, "updated_at": 123.0}

        with (
            mock.patch.object(self.state, "_scan_devices", side_effect=probe) as scan,
            ThreadPoolExecutor(max_workers=6) as pool,
        ):
            owner = pool.submit(self.state._refresh_snapshot)
            try:
                self.assertTrue(entered.wait(3))
                event = self.state._scan_in_progress
                self.assertIsNotNone(event)
                wait = event.wait
                joined = threading.Barrier(6, timeout=3)

                def join():
                    joined.wait()
                    return wait(5)

                with mock.patch.object(event, "wait", side_effect=join):
                    requests = [pool.submit(self.state.refresh_devices_now) for _ in range(5)]
                    joined.wait()
                    self.assertEqual(self.state.status_payload()["updated_at"], initial["updated_at"])
            finally:
                release.set()
            owner.result(timeout=3)
            for request in requests:
                self.assertEqual(request.result(timeout=3)["updated_at"], 123.0)
            scan.assert_called_once()
            self.state.refresh_devices_now()
            self.assertEqual(scan.call_count, 2)

    def test_scan_failure_drops_stale_ownership_and_next_scan_recovers(self) -> None:
        self.state._snapshot["devices"] = [{"connected": True}]
        recovered = {**self.state._snapshot, "updated_at": 100.0}
        with mock.patch.object(self.state, "_scan_devices", side_effect=[OSError("probe failed"), recovered]):
            failed = self.state.refresh_devices_now()
            self.assertEqual(failed["devices"], [])
            self.assertIn("probe failed", failed["probe_errors"][0])
            self.assertEqual(self.state.refresh_devices_now()["devices"], [{"connected": True}])

    def test_upgraded_exec_bidirectional_stdio_and_exit_code(self) -> None:
        # Echo stdin transformed to stdout, emit stderr separately, and exit with custom code 7.
        script = (
            "import sys; data = sys.stdin.read(); "
            "sys.stdout.write('OUT:' + data.upper()); sys.stdout.flush(); "
            "sys.stderr.write('ERR:ok\\n'); sys.stderr.flush(); "
            "raise SystemExit(7)"
        )
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "sources.bridge_client",
            "--url",
            self.base_url,
            "--token-file",
            str(self.cfg_path),
            "--machine",
            "peer-host",
            "--",
            "-c",
            script,
        ]
        res = subprocess.run(cmd, input="hello fleet\n", capture_output=True, text=True, timeout=15)
        self.assertEqual(res.returncode, 7)
        self.assertEqual(res.stdout, "OUT:HELLO FLEET\n")
        self.assertEqual(res.stderr, "ERR:ok\n")

    def test_upgraded_exec_rejects_bad_token(self) -> None:
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "sources.bridge_client",
            "--url",
            self.base_url,
            "--token",
            "invalid-secret-token",
            "--",
            "-c",
            "print('never')",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 1)
        self.assertIn("401", res.stderr)

    def test_job_lifecycle_start_log_and_stop(self) -> None:
        code, body = self._post_json(
            "/v1/jobs",
            {
                "script": "starter.py",
                "args": ["--help"],
                "title": "Starter Help Smoke",
                "scope": "local",
                "target_devices": [],
            },
            token=self.token,
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        job_id = body["job"]["id"]

        deadline = time.monotonic() + 10.0
        log_text = ""
        final_status = "running"
        offset = 0
        while time.monotonic() < deadline:
            lcode, log_resp = self._get_json(f"/v1/jobs/{job_id}/log?offset={offset}", token=self.token)
            self.assertEqual(lcode, 200)
            log_text += log_resp.get("text", "")
            offset = int(log_resp.get("next_offset", offset))
            final_status = log_resp["job"]["status"]
            if final_status != "running":
                break
            time.sleep(0.1)

        self.assertEqual(final_status, "succeeded")
        self.assertIn("usage: starter.py", log_text)
        self.assertIn("finished (succeeded, exit 0)", log_text)
        self.assertEqual(log_resp["job"]["log_size"], offset)
        self.assertEqual(len(log_text.encode("utf-8")), offset)

    def test_explicit_shutdown_reaps_a_stubborn_fixture_and_saves_final_output(self) -> None:
        # Start only a synthetic sleeper in a fresh process group. It ignores
        # the initial interrupt so the bridge must stay alive for escalation.
        popen = subprocess.Popen
        code = (
            "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); "
            "print('fixture-ready', flush=True); time.sleep(20)"
        )

        def start_fixture(cmd, **kwargs):
            self.assertTrue(kwargs["start_new_session"])
            worker = popen([sys.executable, "-u", "-c", code], **kwargs)

            def cleanup():
                if worker.poll() is None:
                    worker.kill()
                worker.wait(timeout=3)

            self.addCleanup(cleanup)
            return worker

        with mock.patch.object(subprocess, "Popen", side_effect=start_fixture):
            job = self.state.start_job(script="starter.py", args=["--help"], scope="local")
        deadline = time.monotonic() + 4.0
        while "fixture-ready" not in job.read_log()[0] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn("fixture-ready", job.read_log()[0])
        with mock.patch.object(host_bridge, "JOB_STOP_GRACE_SECONDS", 0.1):
            self.state.stop_job(job.id)
            self.state.stop()
        self.assertIsNotNone(job.process.poll())
        self.assertTrue(job._finished.is_set())
        self.assertIsNone(job._log_writer)
        self.assertEqual(job.status, "stopped")
        self.assertEqual(json.loads(job.meta_path.read_text())["status"], "stopped")
        output = job.log_path.read_text()
        self.assertEqual(output.count("sending SIGINT"), 1)
        self.assertIn("sending SIGTERM", output)
        self.assertIn("finished (stopped", output)

    def test_bad_workflow_requests_do_not_launch_or_change_peers(self) -> None:
        with mock.patch.object(subprocess, "Popen") as start:
            for overrides in (
                {"scope": "typo"},
                {"args": None},
                {"target_devices": "all"},
                {"scope": "local", "args": ["--allmachines"]},
                {"script": "research.py", "args": ["--claim-all", "--plan"]},
            ):
                with self.subTest(overrides=overrides):
                    request = {"script": "starter.py", "peers": {"remote": {"url": "http://remote"}}, **overrides}
                    code, response = self._post_json("/v1/jobs", request, token=self.token)
                    self.assertEqual(code, 400)
                    self.assertFalse(response["ok"])
            start.assert_not_called()
            self.assertEqual(self.state.status_payload()["known_peers"], [])

    def test_local_launch_flags_match_script_parsers_and_failed_start_cleans_up(self) -> None:
        with mock.patch.object(subprocess, "Popen", side_effect=OSError("fixture launch failure")) as start:
            for script in sorted(host_bridge.LOCAL_WITHOUT_FLAG | {"starter.py", "storage_favorites.py"}):
                with self.subTest(script=script):
                    with self.assertRaisesRegex(OSError, "fixture launch failure"):
                        self.state.start_job(script=script, args=["--help"], scope="local")
                    args = start.call_args.args[0]
                    self.assertEqual("--local" in args, script not in host_bridge.LOCAL_WITHOUT_FLAG)
                    self.assertEqual(start.call_args.kwargs["env"]["POGO_FLEET_TRANSPORT"], "local")
        self.assertFalse(self.state.has_active_work())
        self.assertEqual(list(self.jobs_dir.iterdir()), [])

    def test_idle_restart_rejects_jobs_peer_workers_and_in_flight_starts(self) -> None:
        callback = threading.Event()
        self.server.shutdown_cb = callback.set

        def guarded_shutdown() -> int:
            return self._post_json("/v1/shutdown", {"if_idle": True}, token=self.token)[0]

        with self.state.starting_work():
            self.assertEqual(guarded_shutdown(), 409)
        wid = self.state.register_peer_worker("beta", ["-m", "fixture"], None)
        self.assertEqual(guarded_shutdown(), 409)
        self.state.unregister_peer_worker(wid)
        job = self._fixture_job("working")
        self.state._jobs[job.id] = job
        self.assertEqual(guarded_shutdown(), 409)
        self.assertFalse(callback.is_set())
        job.status = "succeeded"
        self.assertEqual(guarded_shutdown(), 200)
        self.assertTrue(callback.wait(3))
        with mock.patch.object(subprocess, "Popen") as start:
            code, _ = self._post_json("/v1/jobs", {"script": "starter.py", "args": ["--help"]}, token=self.token)
            self.assertEqual(code, 409)
            start.assert_not_called()
        code, _ = self._post_json("/v1/attach", {"parent_pid": os.getpid()}, token=self.token)
        self.assertEqual(code, 409)

    def test_parented_quit_preserves_peer_only_work_until_relaunch_or_idle(self) -> None:
        callback = threading.Event()
        self.server.shutdown_cb = callback.set
        self.state.attach_parent(os.getpid())
        wid = self.state.register_peer_worker("beta", ["-m", "fixture"], None)
        code, response = self._post_json("/v1/shutdown", {}, token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(response["detached"])
        self.assertFalse(response["shutting_down"])
        self.assertFalse(callback.is_set())
        self.assertFalse(self.state.should_auto_shutdown(now=1.0))
        self.state.unregister_peer_worker(wid)
        self.assertFalse(self.state.should_auto_shutdown(now=10.0))
        self.assertTrue(self.state.should_auto_shutdown(now=16.0))
        self.state.attach_parent(os.getpid())
        self.assertFalse(self.state.should_auto_shutdown(now=20.0))
        self.state.register_peer_worker("beta", ["-m", "fixture"], None)
        self.assertTrue(self.state.begin_shutdown(if_idle=False, from_ui=False))

    def test_shutdown_and_force_stop_fields_require_real_booleans(self) -> None:
        with mock.patch.object(self.state, "stop_job") as stop:
            code, _ = self._post_json("/v1/jobs/example/stop", {"force": "false"}, token=self.token)
            self.assertEqual(code, 400)
            stop.assert_not_called()
        code, _ = self._post_json("/v1/shutdown", {"if_idle": "false"}, token=self.token)
        self.assertEqual(code, 400)
        self.assertFalse(self.state._shutting_down)
        for pid in (-1, 0, 1, 2**40):
            with self.subTest(pid=pid):
                code, _ = self._post_json("/v1/attach", {"parent_pid": pid}, token=self.token)
                self.assertEqual(code, 400)

    def test_corrupt_persisted_job_does_not_poison_status_json(self) -> None:
        self.jobs_dir.mkdir()
        (self.jobs_dir / "bad.json").write_text('{"id":"bad","started_at":"nan"}')
        (self.jobs_dir / "another.json").write_text('{"id":"ignored","status":"running"}')
        self.state._load_persisted_jobs()
        self.assertEqual(self.state.status_payload()["jobs"], [])
        self.assertFalse((self.jobs_dir / "ignored.log").exists())

    def test_peer_updates_are_atomic_and_skip_unchanged_files(self) -> None:
        path = host_bridge.active_peers_path()
        peers = {"beta": {"url": "http://beta/", "hostname": "beta.test"}}
        with mock.patch.object(host_bridge, "_write_private_json", wraps=host_bridge._write_private_json) as write:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(self.state.update_peers, [peers] * 12))
            self.assertTrue(all(result["peers"] == ["beta"] for result in results))
            write.assert_called_once()
            path.unlink()
            self.state.update_peers(peers)
            self.assertEqual(write.call_count, 2)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())["peers"]["beta"]["url"], "http://beta")
        with mock.patch.object(host_bridge, "_write_private_json", side_effect=OSError("disk full")):
            self.assertEqual(self._post_json("/v1/peers", {"peers": {}}, token=self.token)[0], 500)
            self.assertEqual(self._post_json("/v1/settings", {"ai_backend": "claude"}, token=self.token)[0], 500)
        status = self.state.status_payload()
        self.assertEqual(status["known_peers"], ["beta"])
        self.assertEqual(status["ai_backend"], "auto")

    def _fixture_job(self, name: str, status: str = "running") -> host_bridge.ManagedJob:
        return host_bridge.ManagedJob(
            id=name, title="Fixture", script="starter.py", args=["--help"], scope="local",
            target_devices=[], machine="alpha", started_at=1000.0, status=status,
            log_path=self.jobs_dir / f"{name}.log", meta_path=self.jobs_dir / f"{name}.json",
        )

    def test_log_offsets_preserve_utf8_across_writes_and_trimmed_prefixes(self) -> None:
        job = self._fixture_job("utf8")
        raw = "A🌱é".encode()
        job.append_output(raw[:3])
        self.assertEqual(job.read_log(), ("A", 1))
        self.assertEqual(job.read_log(1), ("", 1))
        job.append_output(raw[3:])
        self.assertEqual(job.read_log(1), ("🌱é", len(raw)))
        self.assertEqual(job.read_log(1000), ("", len(raw)))
        with mock.patch.object(host_bridge, "MAX_LOG_BYTES", 5):
            job.append_output(b"!")
            self.assertEqual(job.read_log(), ("é!", len(raw) + 1))
            job.append_output(b"\xf0")
            self.assertEqual(job.read_log(len(raw) + 1), ("", len(raw) + 1))
            job.status = "failed"
            self.assertEqual(job.read_log(len(raw) + 1), ("�", len(raw) + 2))
        self.assertEqual(job.log_path.stat().st_mode & 0o777, 0o600)

    def test_live_worker_stream_reuses_one_descriptor_and_flushes_each_write(self) -> None:
        job = self._fixture_job("stream")
        job.process = mock.Mock()
        try:
            with mock.patch.object(os, "open", wraps=os.open) as opening:
                job.append_output(b"line one\n")
                self.assertEqual(job.log_path.read_bytes(), b"line one\n")
                job.append_output(b"line two\n")
                self.assertEqual(job.log_path.read_bytes(), b"line one\nline two\n")
                self.assertEqual(opening.call_count, 1)
        finally:
            with job._lock:
                job._close_log_locked()

    def test_saved_job_tail_keeps_absolute_offsets_and_avoids_full_file_read(self) -> None:
        job = self._fixture_job("persisted", "succeeded")
        self.jobs_dir.mkdir()
        with job.log_path.open("wb") as handle:
            handle.seek(8 * 1024 * 1024)
            handle.write("abc🌱tail".encode())
        size = job.log_path.stat().st_size
        job._log_loaded = False
        self.assertEqual(job.to_dict()["log_size"], size)
        with mock.patch.object(Path, "stat", side_effect=AssertionError("repeated stat")):
            self.assertEqual(job.to_dict()["log_size"], size)
        with (
            mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")),
            mock.patch.object(host_bridge, "MAX_LOG_BYTES", 6),
        ):
            self.assertEqual(job.read_log(), ("tail", size))
            self.assertEqual(job.read_log(size - 2), ("il", size))
            self.assertEqual(job.to_dict()["log_size"], size)

    def test_session_log_names_round_trip_and_only_return_regular_log_tails(self) -> None:
        logs = host_bridge.config_paths.state_dir() / "logs"
        logs.mkdir(parents=True)
        name = "café #1; 50%.log"
        (logs / name).write_text("abc🌱tail", encoding="utf-8")
        (logs / "outside.log").symlink_to(self.cfg_path)
        (logs / "folder.log").mkdir()
        self.assertEqual([item["name"] for item in self.state.list_session_logs()], [name])
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
            code, content = self._get_json("/v1/session-logs/" + quote(name), token=self.token)
            self.assertEqual(code, 200)
            self.assertEqual(content["name"], name)
            self.assertEqual(content["text"], "abc🌱tail")
            self.assertEqual(self.state.read_session_log(name, max_bytes=6), "... (truncated to latest output)\ntail")
        for bad in ("..%2Fsecret.log", "bad%00.log", "path%5Csecret.log"):
            self.assertEqual(self._get_json("/v1/session-logs/" + bad, token=self.token)[0], 400)
        self.assertEqual(self._get_json("/v1/session-logs/outside.log", token=self.token)[0], 404)

    def test_busy_oldest_job_does_not_pin_finished_history(self) -> None:
        for name, status in (("a", "running"), ("b", "succeeded"), ("c", "running"), ("d", "succeeded")):
            job = self._fixture_job(name, status)
            job.append_output(b"job output")
            job.save_meta()
            self.state._jobs[name] = job
            self.state._job_order.append(name)
        with self.state._lock, mock.patch.object(host_bridge, "MAX_RECENT_JOBS", 3):
            self.state._prune_finished_jobs_locked()
        self.assertEqual(self.state._job_order, ["a", "c", "d"])
        self.assertFalse((self.jobs_dir / "b.log").exists())
        self.assertFalse((self.jobs_dir / "b.json").exists())
        self.assertTrue((self.jobs_dir / "a.log").exists())

    def test_job_rejects_unlisted_script(self) -> None:
        code, body = self._post_json(
            "/v1/jobs",
            {"script": "../etc/passwd", "args": [], "scope": "local"},
            token=self.token,
        )
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])

    def test_fleet_entrypoint_app_transport_routing_and_offline_skip(self) -> None:
        fleet_yaml = self.root / "pokemon-fleet.yaml"
        fleet_yaml.write_text(
            "version: 1\n"
            "devices: {}\n"
            "machines:\n"
            "  alpha:\n"
            "    local: true\n"
            "  beta:\n"
            "    ssh_host: beta-ssh\n"
            "    project_dir: ~/pokemon-go-automation\n"
            "  gamma:\n"
            "    ssh_host: gamma-ssh\n"
            "    project_dir: ~/pokemon-go-automation\n",
            encoding="utf-8",
        )
        peers_file = self.root / "active-peers.json"
        peers_file.write_text(
            json.dumps(
                {
                    "token_file": str(self.cfg_path),
                    "peers": {
                        "beta": {"url": self.base_url, "hostname": "beta-host"},
                    },
                }
            ),
            encoding="utf-8",
        )
        env = {
            "POGO_FLEET_CONFIG": str(fleet_yaml),
            "POGO_MACHINE": "alpha",
            "POGO_FLEET_TRANSPORT": "app",
            "POGO_FLEET_PEERS_FILE": str(peers_file),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            machines = fleet_entrypoint.machine_configs()
            self.assertEqual(sorted(machines.keys()), ["alpha", "beta"])
            cmd = fleet_entrypoint.remote_shell_command("beta", machines["beta"], ["-m", "sources.device_owners", "--json"])
            self.assertIn("sources.bridge_client", cmd)
            self.assertIn(self.base_url, cmd)
            # Offline peer not in active-peers.json fails clearly in app transport mode.
            with self.assertRaises(Exception) as ctx:
                fleet_entrypoint.remote_shell_command("gamma", {"ssh_host": "gamma-ssh"}, ["-m", "sources.device_owners"])
            self.assertIn("not running", str(ctx.exception))


    def test_persisted_jobs_reload_and_mark_interrupted(self) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        (self.jobs_dir / "abc123.json").write_text(
            json.dumps(
                {
                    "id": "abc123",
                    "title": "Add Friends",
                    "script": "add_friends.py",
                    "args": ["--count", "10"],
                    "scope": "app_fleet",
                    "target_devices": ["oneplus"],
                    "machine": "local",
                    "status": "running",
                    "started_at": 1700000000.0,
                }
            ),
            encoding="utf-8",
        )
        (self.jobs_dir / "abc123.log").write_text("sent 1/10\n", encoding="utf-8")

        reloaded = host_bridge.BridgeState(
            token=self.token,
            port=0,
            config_file=self.cfg_path,
            jobs_storage_dir=self.jobs_dir,
            scan_interval=60.0,
        )
        job = reloaded.get_job("abc123")
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job.status, "interrupted")
        text, _ = job.read_log(0)
        self.assertIn("sent 1/10", text)
        self.assertIn("interrupted", text)

    def test_settings_ai_backend_roundtrip(self) -> None:
        code, resp = self._post_json("/v1/settings", {"ai_backend": "claude"}, token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(resp["ai_backend"], "claude")
        _, status = self._get_json("/v1/status", token=self.token)
        self.assertEqual(status["ai_backend"], "claude")
        self.assertIsInstance(status["ai_backends"], list)
        code_bad, _ = self._post_json("/v1/settings", {"ai_backend": "unknown-model"}, token=self.token)
        self.assertEqual(code_bad, 400)

    def test_detach_and_reattach_lifecycle_preserves_running_jobs(self) -> None:
        # Attach a non-existent PID while an active job exists -> transitions to detached, does NOT shutdown.
        fake_job = host_bridge.ManagedJob(
            id="livejob1",
            title="Active Run",
            script="add_friends.py",
            args=[],
            scope="local",
            target_devices=["oneplus"],
            machine="local",
            started_at=time.time(),
            status="running",
        )
        self.state._jobs[fake_job.id] = fake_job
        self.state._job_order.append(fake_job.id)

        code, attach_resp = self._post_json("/v1/attach", {"parent_pid": 999999}, token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(attach_resp["parent_pid"], 999999)
        self.assertFalse(self.state.should_auto_shutdown(now=100.0, idle_grace=5.0))
        self.assertTrue(self.state._detached)

        # Explicit detach while running keeps bridge alive.
        code, detach_resp = self._post_json("/v1/detach", {}, token=self.token)
        self.assertEqual(code, 200)
        self.assertTrue(detach_resp["detached"])
        self.assertTrue(detach_resp["active_work"])
        self.assertFalse(self.state.should_auto_shutdown(now=102.0, idle_grace=5.0))

        # Reattaching a live PID cancels detached shutdown timer.
        code, reattach = self._post_json("/v1/attach", {"parent_pid": os.getpid()}, token=self.token)
        self.assertEqual(code, 200)
        self.assertFalse(reattach["detached"])
        fake_job.status = "succeeded"
        self.assertFalse(self.state.should_auto_shutdown(now=110.0, idle_grace=5.0))

        # Once detached and idle, shuts down cleanly after idle_grace elapses.
        code, detach_idle = self._post_json("/v1/detach", {}, token=self.token)
        self.assertEqual(code, 200)
        self.assertFalse(detach_idle["active_work"])
        self.assertFalse(self.state.should_auto_shutdown(now=200.0, idle_grace=5.0))
        self.assertFalse(self.state.should_auto_shutdown(now=204.0, idle_grace=5.0))
        self.assertTrue(self.state.should_auto_shutdown(now=205.1, idle_grace=5.0))


if __name__ == "__main__":
    unittest.main()
