"""Local transport fixtures. The fake peer never launches a workflow."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlunsplit

from sources import bridge_client as client, fleet_entrypoint


TOKEN = "synthetic-fixture-token"
UPGRADE = (
    b"HTTP/1.1 101 Switching Protocols\r\n"
    b"Connection: keep-alive, Upgrade\r\n"
    b"Upgrade: pogo-exec\r\n\r\n"
)


def read_request(conn: socket.socket) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            raise EOFError("client disconnected before headers")
        data.extend(chunk)
    return bytes(data)


class BridgeClientTests(unittest.TestCase):
    def run_client(self, handler, *, scheme="http", host="127.0.0.1", timeout=2.0, env=None):
        """Serve one loopback connection and propagate handler failures to unittest."""
        failures = []
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]

            def serve():
                try:
                    conn, _ = listener.accept()
                    with conn:
                        conn.settimeout(5)
                        handler(conn)
                except Exception as exc:
                    failures.append(exc)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [
                        sys.executable, "-m", "sources.bridge_client",
                        "--url", f"{scheme}://{host}:{port}", "--token", TOKEN,
                        "--timeout", str(timeout), "--machine", "fixture",
                        "--", "-m", "fixture.unused",
                    ],
                    input=b"hello",
                    capture_output=True,
                    timeout=8,
                    env={**os.environ, "POGO_MACHINE": "fixture-origin", **(env or {})},
                )
            finally:
                thread.join(timeout=6)
            self.assertFalse(thread.is_alive())
            if failures:
                raise failures[0]
            self.assertNotIn(TOKEN.encode(), result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)
            return result

    def serve_echo(self, conn, delay=0.0):
        request = read_request(conn)
        self.assertIn(b"POST /v1/exec HTTP/1.1\r\n", request)
        self.assertIn(f"Authorization: Bearer {TOKEN}\r\n".encode(), request)
        # The first frame can arrive in the same packet as the upgrade.
        conn.sendall(UPGRADE + client.FRAME_HEADER.pack(client.FRAME_STDOUT, 3) + b"ok:")
        kind, payload = client.recv_frame(conn)
        self.assertEqual(kind, client.FRAME_START)
        self.assertEqual(json.loads(payload), {
            "worker": ["-m", "fixture.unused"], "machine": "fixture", "origin": "fixture-origin",
        })
        self.assertEqual(client.recv_frame(conn), (client.FRAME_STDIN, b"hello"))
        self.assertEqual(client.recv_frame(conn), (client.FRAME_STDIN_EOF, b""))
        if delay:
            time.sleep(delay)
        client.send_frame(conn, client.FRAME_STDOUT, b"hello")
        client.send_frame(conn, client.FRAME_STDERR, b"diagnostic")
        client.send_frame(conn, client.FRAME_EXIT, b'{"returncode":7}')

    def test_timeout_ends_after_upgrade_and_preserves_buffered_frames(self):
        result = self.run_client(lambda conn: self.serve_echo(conn, delay=0.4), timeout=0.2)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout, b"ok:hello")
        self.assertEqual(result.stderr, b"diagnostic")

    def test_setup_deadline_applies_to_trickled_upgrade(self):
        def trickle(conn):
            read_request(conn)
            try:
                for byte in UPGRADE[:15]:
                    conn.sendall(bytes([byte]))
                    time.sleep(0.04)
            except (BrokenPipeError, ConnectionResetError):
                pass

        result = self.run_client(trickle, timeout=0.2)
        self.assertEqual(result.returncode, 255)
        self.assertIn(b"connection timed out", result.stderr)
        self.assertTrue(fleet_entrypoint.ssh_never_connected(255, result.stderr.decode().splitlines()))

    def test_tls_handshake_sends_no_plaintext_token_and_has_deadline(self):
        def stalled(conn):
            hello = conn.recv(16384)
            self.assertTrue(hello.startswith(b"\x16\x03"), "expected TLS handshake")
            self.assertNotIn(TOKEN.encode(), hello)
            self.assertNotIn(b"Authorization:", hello)
            self.assertEqual(conn.recv(4096), b"")

        result = self.run_client(stalled, scheme="https", timeout=0.5)
        self.assertEqual(result.returncode, 255)
        self.assertIn(b"connection timed out", result.stderr)

    def test_no_worker_is_sent_for_wrong_upgrade_protocol(self):
        def wrong_protocol(conn):
            read_request(conn)
            conn.sendall(UPGRADE.replace(b"pogo-exec", b"other"))
            self.assertEqual(conn.recv(4096), b"")

        result = self.run_client(wrong_protocol)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"protocol error", result.stderr)

    def test_closed_socket_before_upgrade_is_offline(self):
        result = self.run_client(read_request)
        self.assertEqual(result.returncode, 255)
        self.assertTrue(fleet_entrypoint.ssh_never_connected(255, result.stderr.decode().splitlines()))

    def test_lost_stream_after_dispatch_cannot_be_skipped_as_offline(self):
        def drop(conn):
            read_request(conn)
            conn.sendall(UPGRADE)
            self.assertEqual(client.recv_frame(conn)[0], client.FRAME_START)

        result = self.run_client(drop)
        self.assertEqual(result.returncode, 255)
        self.assertIn(b"after dispatch", result.stderr)
        self.assertFalse(fleet_entrypoint.ssh_never_connected(255, result.stderr.decode().splitlines()))

    def test_invalid_connection_parameters_are_rejected_before_connecting(self):
        userinfo_url = urlunsplit(("http", f"user:{TOKEN}@test", "", "", ""))
        with mock.patch.object(socket, "create_connection") as connect, contextlib.redirect_stderr(io.StringIO()) as err:
            for url in (
                "ftp://test", userinfo_url, "https://test/v1", "http://test:0",
                "http://test:bad", "https://test?a=private", "http://test#secret", "http://[broken",
                "http://test\r\nInjected: value",
            ):
                with self.subTest(url=url):
                    self.assertEqual(client.run_remote(url, TOKEN, ["-m", "fixture"]), 1)
            for timeout in (0, -1, float("nan"), float("inf")):
                self.assertEqual(client.run_remote("http://test", TOKEN, [], connect_timeout=timeout), 1)
            self.assertEqual(client.run_remote("http://test", "private\r\nInjected: true", []), 1)
            connect.assert_not_called()
            self.assertNotIn("private", err.getvalue())
            self.assertNotIn(TOKEN, err.getvalue())

    def test_tls_certificate_error_never_retries_plaintext(self):
        with (
            mock.patch.object(socket, "create_connection") as connect,
            mock.patch.object(ssl, "create_default_context") as tls,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            tls.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError("untrusted fixture")
            self.assertEqual(client.run_remote("https://peer.test", TOKEN, []), 1)
            connect.assert_called_once()
            self.assertEqual(connect.call_args.args[0], ("peer.test", 443))
            tls.assert_called_once_with()
            tls.return_value.wrap_socket.assert_called_once_with(connect.return_value, server_hostname="peer.test")
            connect.return_value.sendall.assert_not_called()
            connect.return_value.close.assert_called_once()
            self.assertIn("TLS", err.getvalue())
            self.assertNotIn(TOKEN, err.getvalue())

    @unittest.skipUnless(shutil.which("openssl"), "openssl needed for an ephemeral loopback certificate")
    def test_real_https_upgrade_verifies_trust_and_hostname(self):
        # Nothing is installed in the system keychain. The temporary CA is
        # trusted only inside the one client process that receives its path.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "fixture.cnf").write_text(
                "[req]\nprompt=no\ndistinguished_name=dn\n[dn]\nCN=localhost\n"
                "[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
                "subjectKeyIdentifier=hash\n"
                "[leaf]\nbasicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
                "subjectAltName=DNS:localhost\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
            )

            def openssl(*args):
                subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=root, timeout=15)

            openssl("req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=Fixture CA", "-config", "fixture.cnf", "-extensions", "ca",
                    "-keyout", "ca.key", "-out", "ca.pem")
            openssl("req", "-new", "-nodes", "-newkey", "rsa:2048", "-config", "fixture.cnf",
                    "-keyout", "server.key", "-out", "server.csr")
            openssl("x509", "-req", "-days", "1", "-in", "server.csr", "-CA", "ca.pem",
                    "-CAkey", "ca.key", "-CAcreateserial", "-extfile", "fixture.cnf",
                    "-extensions", "leaf", "-out", "server.pem")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(root / "server.pem", root / "server.key")

            def trusted(conn):
                with context.wrap_socket(conn, server_side=True) as encrypted:
                    self.serve_echo(encrypted)

            def rejected(conn):
                with self.assertRaises(ssl.SSLError):
                    with context.wrap_socket(conn, server_side=True):
                        self.fail("client trusted an invalid local certificate")

            trust = {"SSL_CERT_FILE": str(root / "ca.pem")}
            result = self.run_client(trusted, scheme="https", host="localhost", env=trust)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(result.stdout, b"ok:hello")
            self.assertEqual(result.stderr, b"diagnostic")
            for host, env in (("127.0.0.1", trust), ("localhost", {})):
                with self.subTest(host=host):
                    result = self.run_client(rejected, scheme="https", host=host, env=env)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(b"TLS", result.stderr)


if __name__ == "__main__":
    unittest.main()
