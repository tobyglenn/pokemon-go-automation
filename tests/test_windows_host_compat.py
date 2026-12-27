"""Cross-platform checks for the Windows host's local Android workers."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sources import android_common, file_lock, pokemon_fleet
from sources.process_liveness import check_pid


class LocalHostTests(unittest.TestCase):
    def test_same_adb_for_workers_and_discovery(self):
        with patch.object(sys, "platform", "win32"), \
                patch.object(pokemon_fleet.shutil, "which", return_value="tools/adb.exe"), \
                patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "List of devices attached\r\nexample\tdevice\r\n", "")
            self.assertEqual(android_common.adb_binary(), "tools/adb.exe")
            self.assertEqual(pokemon_fleet.adb_states(), {"example": "device"})
            self.assertEqual(run.call_args.args[0], ["tools/adb.exe", "devices"])
            self.assertEqual(pokemon_fleet.ios_connected_udids_or_raise(), set())
            run.assert_called_once()

    def test_android_studio_sdk_without_path_entry(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {"LOCALAPPDATA": folder, "ANDROID_HOME": "", "ANDROID_SDK_ROOT": ""}), \
                patch.object(pokemon_fleet.shutil, "which", return_value=None):
            adb = Path(folder) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
            adb.parent.mkdir(parents=True)
            adb.touch()
            self.assertEqual(pokemon_fleet._windows_adb_binary(), str(adb))

    def test_liveness_probe_never_interrupts_child(self):
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read(); print('ok')"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            check_pid(child.pid)
            self.assertEqual(child.communicate(timeout=10)[0].strip(), b"ok")
            with self.assertRaises(ProcessLookupError):
                check_pid(child.pid)

    def test_independent_readers_and_exclusive_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.lock"
            with path.open("a+") as first, path.open("a+") as second:
                file_lock.flock(first, file_lock.LOCK_EX)
                first.write("owner")
                first.flush()
                self.assertEqual(path.read_text(), "owner")
                with self.assertRaises(BlockingIOError):
                    file_lock.flock(second.fileno(), file_lock.LOCK_NB | file_lock.LOCK_EX)
                file_lock.flock(first, file_lock.LOCK_UN)
                file_lock.flock(first, file_lock.LOCK_SH)
                file_lock.flock(second, file_lock.LOCK_SH | file_lock.LOCK_NB)
            with path.open("a+") as writer:
                file_lock.flock(writer, file_lock.LOCK_EX | file_lock.LOCK_NB)
