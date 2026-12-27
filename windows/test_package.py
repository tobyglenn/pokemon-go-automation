"""Run against an isolated packaged host with a synthetic ADB executable."""
import json
import os
from pathlib import Path
import socketserver
import threading
import subprocess
import sys
import time
from urllib.request import Request, urlopen

class DeviceList(socketserver.StreamRequestHandler):
    # Starter checks the ADB server as well as the CLI. Accept discovery only.
    def handle(self):
        self.connection.settimeout(5)
        size = int(self.rfile.read(4), 16)
        if self.rfile.read(size) == b"host:devices":
            body = b"EXAMPLEOne\tdevice\nEXAMPLETwo\tdevice\n"
            self.wfile.write(b"OKAY%04x" % len(body) + body)


# Isolated build runners only. Never stop or replace an existing ADB service.
server = socketserver.ThreadingTCPServer(("127.0.0.1", 5037), DeviceList)
threading.Thread(target=server.serve_forever, daemon=True).start()
root = Path(sys.argv[1]).resolve()
env = dict(os.environ, LOCALAPPDATA=str(root.parent / "Test Profile"))
child = subprocess.Popen([str(root / "runtime/python.exe"), "-B", "host.py"], cwd=root, env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
try:
    startup = json.loads(child.stdout.readline())
    def api(path, payload=None):
        req = Request("http://127.0.0.1:%s/v1/" % startup["port"] + path,
                      headers={"Authorization": "Bearer " + startup["token"], "Content-Type": "application/json"},
                      data=None if payload is None else json.dumps(payload).encode())
        with urlopen(req, timeout=20) as resp:
            return json.load(resp)
    for attempt in range(30):
        snapshot = api("status")
        if snapshot["devices"]:
            break
        time.sleep(.5)
    names = [p["name"] for p in snapshot["devices"]]
    assert len(names) == 2 and all(n.startswith("Example_") for n in names), snapshot["probe_errors"]
    for selected, steps in [(names[:1], ["--only", "goplus"]), (names, ["--skip", "special"])]:
        args = ["--no-late-join", "--devices", *selected, *steps, "--no-sleep", "--plan"]
        job = api("jobs", dict(script="starter.py", scope="local", args=args, target_devices=selected))["job"]
        for _ in range(90):
            report = api("jobs/" + job["id"] + "/log?offset=0")
            if report["job"]["status"] != "running":
                break
            time.sleep(.5)
        print(report["text"], flush=True)
        assert report["job"]["returncode"] == 0, report["job"]["status"]
        assert all(n in report["text"] for n in selected)
finally:
    server.shutdown()
    server.server_close()
    child.stdin.close()
    assert child.wait(timeout=20) == 0
