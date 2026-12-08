import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_PATH = Path(__file__).resolve().parents[1] / "1cproj" / "1c-manager" / "app.py"
SPEC = importlib.util.spec_from_file_location("one_c_manager_app", APP_PATH)
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class WebImportRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server_dir = Path(self.temp.name)
        app.cfg = {"server_dir": str(self.server_dir), "docker": ["docker"]}
        self.archive = self.server_dir / "backups" / "fresh_base" / "dt" / "fresh.dt"
        self.archive.parent.mkdir(parents=True)
        self.archive.write_bytes(b"test archive")

    def test_legacy_dt_creation_action_uses_safe_import_path(self):
        body = {
            "action": "start_server_with_dt",
            "ib": "fresh_base",
            "filename": "fresh.dt",
        }
        with patch.object(app, "script_job", return_value={"job": "test"}) as run:
            result = app.do_action(body)

        self.assertEqual(result, {"job": "test"})
        args = run.call_args.args
        self.assertEqual(args[1:3], ("server", "import.sh"))
        self.assertEqual(args[4:6], ("dt", "", ""))
        self.assertEqual(args[-2:], ("new", "fresh_base"))
        self.assertEqual(args[-3], str(self.archive))

    def test_import_file_creation_passes_new_base_flag(self):
        body = {
            "action": "import_file",
            "ib": "fresh_base",
            "filename": "fresh.dt",
            "new_base": True,
        }
        with patch.object(app, "script_job", return_value={"job": "test"}) as run:
            result = app.do_action(body)

        self.assertEqual(result, {"job": "test"})
        args = run.call_args.args
        self.assertEqual(args[1:3], ("server", "import.sh"))
        self.assertEqual(args[-2:], ("new", "fresh_base"))


if __name__ == "__main__":
    unittest.main()
