import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from network_studio import inventory


def completed(rows, code=0, stderr="private error output"):
    return SimpleNamespace(returncode=code, stdout=json.dumps(rows), stderr=stderr)


class InventoryTests(unittest.TestCase):
    def test_non_windows_never_runs_commands(self):
        def forbidden(*args, **kwargs):
            self.fail("unexpected command on unsupported platform")
        result = inventory.snapshot(system="Linux", runner=forbidden)
        self.assertEqual(result["platform"], "Linux")
        for key in ("processes", "services", "drivers", "adapters"):
            self.assertEqual(result[key], [])
        self.assertIn("windows-inventory:unsupported-platform", result["notes"])

    def test_fixed_commands_and_privacy_projection(self):
        outputs = iter([
            completed([{"ProcessName": "Example", "Id": 22, "Path": "private-path", "CommandLine": "private-command"}]),
            completed([{"Name": "Service", "State": "Running", "StartMode": "Auto", "PathName": "private-path"}]),
            completed([{"Name": "Driver", "State": "Stopped", "StartMode": "Manual", "PathName": "private-driver"}]),
            completed([{"Name": "Adapter", "Status": "Up", "LinkSpeed": "1 Gbps", "IPAddress": "private-ip"}]),
        ])
        calls = []
        def runner(args, **kwargs):
            calls.append((args, kwargs))
            return next(outputs)
        result = inventory.snapshot(system="Windows", runner=runner)
        self.assertEqual(result["processes"], [{"name": "Example", "pid": 22}])
        self.assertEqual(result["services"], [{"name": "Service", "state": "Running", "start_mode": "Auto"}])
        self.assertEqual(result["drivers"], [{"name": "Driver", "state": "Stopped", "start_mode": "Manual"}])
        self.assertEqual(result["adapters"], [{"name": "Adapter", "status": "Up", "link_speed": "1 Gbps"}])
        self.assertEqual(result["errors"], [])
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(len(calls), 4)
        scripts = [args[-1] for args, _ in calls]
        self.assertIn("Get-Process", scripts[0])
        self.assertIn("Win32_Service", scripts[1])
        self.assertIn("Win32_SystemDriver", scripts[2])
        self.assertIn("Get-NetAdapter", scripts[3])
        for args, kwargs in calls:
            self.assertTrue(args[0].lower().endswith("powershell.exe"))
            self.assertIn("-NoProfile", args)
            self.assertIn("-NonInteractive", args)
            self.assertEqual(kwargs["timeout"], inventory.TIMEOUT_SECONDS)
            self.assertFalse(kwargs.get("shell", False))
            for forbidden in ("-ComputerName", "Invoke-Command", "RunAs", "Set-Net", "CommandLine", "PathName", "IPAddress"):
                self.assertNotIn(forbidden, args[-1])

    def test_independent_timeout_denial_and_malformed_output(self):
        replies = iter([
            subprocess.TimeoutExpired(cmd="private", timeout=8),
            completed([], code=1, stderr="private-location"),
            SimpleNamespace(returncode=0, stdout="not-json"),
            completed([{"Name": "Adapter", "Status": "Down", "LinkSpeed": None}]),
        ])
        def runner(*_args, **_kwargs):
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return reply
        result = inventory.snapshot(system="Windows", runner=runner)
        self.assertEqual(result["errors"], [
            "processes:timeout", "services:access-or-command-failed", "drivers:invalid-output",
        ])
        self.assertEqual(result["adapters"], [{"name": "Adapter", "status": "Down", "link_speed": None}])
        self.assertIn("adapters:partial-fields", result["notes"])
        self.assertNotIn("private", json.dumps(result))

    def test_invalid_rows_and_singletons_do_not_invent_values(self):
        replies = iter([
            completed([{"ProcessName": "Valid", "Id": 0}, {"ProcessName": "Invalid", "Id": True},
                       {"ProcessName": "line\nbreak", "Id": 12}, {"ProcessName": "No PID"}]),
            completed({"Name": "Unknown", "State": None}),
            completed([]),
            completed([{"Name": "a", "Status": ["wrong"], "LinkSpeed": "x"*257}]),
        ])
        result = inventory.snapshot(system="Windows", runner=lambda *a, **k: next(replies))
        self.assertEqual(result["processes"], [{"name": "Valid", "pid": 0}])
        self.assertIn("processes:invalid-rows:3", result["notes"])
        self.assertEqual(result["services"], [{"name": "Unknown", "state": None, "start_mode": None}])
        self.assertIn("drivers:no-rows", result["notes"])
        self.assertEqual(result["adapters"][0]["status"], None)
        self.assertEqual(result["adapters"][0]["link_speed"], None)

    def test_bounds_and_missing_executable(self):
        replies = iter([completed([{"ProcessName": "P", "Id": i} for i in range(2001)]),
                        OSError("private"), completed([]), completed([])])
        def runner(*a, **k):
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return reply
        result = inventory.snapshot(system="Windows", runner=runner)
        self.assertEqual(len(result["processes"]), 2000)
        self.assertIn("processes:truncated", result["notes"])
        self.assertIn("services:unavailable", result["errors"])
        self.assertNotIn("private", json.dumps(result))

    def test_default_snapshot_uses_platform_and_runner_without_elevation(self):
        with patch.object(inventory.platform, "system", return_value="Windows"), \
             patch.object(inventory.subprocess, "run", return_value=completed([])) as run:
            result = inventory.snapshot()
        self.assertEqual(result["platform"], "Windows")
        self.assertEqual(run.call_count, 4)
        self.assertEqual(result["errors"], [])


if __name__ == "__main__":
    unittest.main()
