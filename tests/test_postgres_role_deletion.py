import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

APP_PATH = Path(__file__).resolve().parents[1] / "1cproj" / "1c-manager" / "app.py"
SPEC = importlib.util.spec_from_file_location("one_c_manager_app", APP_PATH)
APP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(APP)


class PostgreSQLRoleDeletionTests(unittest.TestCase):
    def setUp(self):
        APP.cfg = {"docker": ["docker"]}

    def test_drops_regular_role_without_cascade(self):
        with patch.object(APP, "run_job", return_value={"id": "test-job"}) as run:
            result = APP.do_action({
                "action": "postgres_drop_role",
                "username": "report_user",
            })

        self.assertEqual(result, {"id": "test-job"})
        command = run.call_args.args[1]
        self.assertEqual(command[-2:], ["-c", 'DROP ROLE "report_user"'])
        self.assertIn("ON_ERROR_STOP=1", command)
        self.assertNotIn("CASCADE", " ".join(command))

    def test_refuses_to_drop_postgres_role(self):
        with self.assertRaisesRegex(ValueError, "системные роли"):
            APP.do_action({
                "action": "postgres_drop_role",
                "username": "postgres",
            })

    def test_refuses_to_drop_builtin_pg_role(self):
        with self.assertRaisesRegex(ValueError, "системные роли"):
            APP.do_action({
                "action": "postgres_drop_role",
                "username": "pg_monitor",
            })


if __name__ == "__main__":
    unittest.main()
