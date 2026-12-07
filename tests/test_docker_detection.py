#!/usr/bin/env python3
"""Regression tests for rejecting Podman-compatible Docker CLIs."""
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "1cproj" / "1c-manager" / "app.py"
SPEC = importlib.util.spec_from_file_location("one_c_manager_app", APP_PATH)
APP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(APP)


class DockerDetectionTests(unittest.TestCase):
    @patch("one_c_manager_app.subprocess.run")
    def test_rejects_podman_server_identity(self, run):
        def fake_run(command, **kwargs):
            if command[-1] == "info":
                return subprocess.CompletedProcess(
                    command, 0, stdout="Server: Podman Engine", stderr=""
                )
            if "version" in command:
                return subprocess.CompletedProcess(
                    command, 0,
                    stdout=json.dumps([{"Name": "Podman Engine"}]),
                    stderr=""
                )
            self.fail("Compose must not be queried for a Podman server")

        run.side_effect = fake_run
        self.assertIsNone(APP.detect_docker())
        self.assertEqual(run.call_count, 4)


if __name__ == "__main__":
    unittest.main()
