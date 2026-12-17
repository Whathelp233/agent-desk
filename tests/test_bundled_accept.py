from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin/codex-accept"


class Acceptance(unittest.TestCase):
    def invoke(self, home, code, *args):
        p = subprocess.run([CLI, *args], cwd=home, env=dict(os.environ, HOME=str(home)),
                           capture_output=True, text=True, timeout=8)
        self.assertEqual(p.returncode, code, p.stdout+p.stderr)
        if code == 2:
            return p, None, None
        folder = Path(p.stdout.splitlines()[0])
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        report = json.loads((folder / "report.json").read_text())
        self.assertEqual(report["status"], {0:"pass",1:"fail",3:"partial"}[code])
        self.assertEqual(report["schema_version"], 1)
        self.assertIn("ticket", report)
        started = datetime.fromisoformat(report["started_at"])
        ended = datetime.fromisoformat(report["ended_at"])
        self.assertIsNotNone(started.utcoffset())
        self.assertIsNotNone(ended.utcoffset())
        self.assertGreaterEqual(report["wall_seconds"], 0)
        for item in report["checks"]:
            if item["log"]:
                self.assertTrue((folder / item["log"]).is_file())
        return p, folder, report

    def check_run(self, code, *args):
        with tempfile.TemporaryDirectory() as temp_home:
            _, _, report = self.invoke(Path(temp_home), code, *args)
            return None if report is None else [item["status"] for item in report["checks"]]

    def test_order(self):
        self.assertEqual(self.check_run(0, "--test", "test -f built", "--build", "touch built"),
                         ["pass", "pass"])

    def test_build_failure(self):
        self.assertEqual(self.check_run(1, "--build", "false", "--test", "true"), ["fail", "skipped"])

    def test_more_tests_after_failure(self):
        self.assertEqual(self.check_run(1, "--test", "false", "--test", "true", "--pending", "device"),
                         ["fail", "pass"])

    def test_pending(self):
        self.check_run(3, "--test", "true", "--pending", "device")

    def test_build_only(self):
        self.check_run(3, "--build", "true")

    def test_no_discovery(self):
        self.assertEqual(self.check_run(3, "--test", "python3 -m unittest discover"), ["empty"])

    def test_unittest_all_skipped(self):
        command = "python3 -c \"print('Ran 2 tests in 0.001s'); print('OK (skipped=2)')\""
        self.assertEqual(self.check_run(3, "--test", command), ["empty"])

    def test_all_skipped_report_reason(self):
        command = "python3 -c \"print('2 skipped in 0.01s')\""
        with tempfile.TemporaryDirectory() as temp_home:
            _, _, report = self.invoke(Path(temp_home), 3, "--test", command)
            self.assertEqual(report["pending"], ["all tests skipped in 1-test.log"])

    def test_pytest_all_skipped(self):
        command = "python3 -c \"print('2 skipped, 3 deselected in 0.01s')\""
        self.assertEqual(self.check_run(3, "--test", command), ["empty"])

    def test_pytest_wrapped_all_skipped_with_warnings(self):
        command = "python3 -c \"print('========= 2 skipped, 1 warning in 0.01s =========')\""
        self.assertEqual(self.check_run(3, "--test", command), ["empty"])

    def test_pytest_no_tests(self):
        command = "python3 -c \"print('no tests ran in 0.01s'); raise SystemExit(5)\""
        self.assertEqual(self.check_run(3, "--test", command), ["empty"])

    def test_pytest_wrapped_no_tests(self):
        command = "python3 -c \"print('========= no tests ran in 0.01s ========='); raise SystemExit(5)\""
        self.assertEqual(self.check_run(3, "--test", command), ["empty"])

    def test_failure_is_not_empty(self):
        command = "python3 -c \"print('Ran 0 tests in 0.001s'); print('FAILED (failures=1)'); raise SystemExit(1)\""
        self.assertEqual(self.check_run(1, "--test", command), ["fail"])

    def test_exit_five_with_failure_summary_is_not_empty(self):
        command = "python3 -c \"print('no tests ran in 0.01s'); print('FAILED (failures=1)'); raise SystemExit(5)\""
        self.assertEqual(self.check_run(1, "--test", command), ["fail"])

    def test_skipped_output_with_failure_exit_is_not_empty(self):
        command = "python3 -c \"print('2 skipped in 0.01s'); raise SystemExit(1)\""
        self.assertEqual(self.check_run(1, "--test", command), ["fail"])

    def test_mixed_pytest_summary_is_not_empty(self):
        command = "python3 -c \"print('1 failed, 2 skipped in 0.01s'); raise SystemExit(1)\""
        self.assertEqual(self.check_run(1, "--test", command), ["fail"])

    def test_mixed_pytest_summary_with_pass_is_not_empty(self):
        command = "python3 -c \"print('========= 1 passed, 2 skipped, 1 warning in 0.01s =========')\""
        self.assertEqual(self.check_run(0, "--test", command), ["pass"])

    def test_long_numeric_log_is_not_a_summary(self):
        command = "python3 -c \"print('1 item ' * 2000)\""
        self.assertEqual(self.check_run(0, "--test", command), ["pass"])

    def test_report_dir_and_ticket(self):
        with tempfile.TemporaryDirectory() as temp_home:
            home = Path(temp_home)
            parent = home / "reports"
            parent.mkdir()
            target = parent / "run-001"
            _, folder, report = self.invoke(
                home, 0, "--report-dir", str(target), "--ticket", "T-1234", "--test", "true"
            )
            self.assertEqual(folder, target)
            self.assertEqual(report["ticket"], "T-1234")
            self.assertEqual(report["checks"][0]["status"], "pass")

    def test_report_dir_must_be_new_and_parent_prepared(self):
        with tempfile.TemporaryDirectory() as temp_home:
            home = Path(temp_home)
            existing = home / "existing"
            existing.mkdir()
            marker = existing / "keep"
            marker.write_text("unchanged")
            p, _, _ = self.invoke(home, 2, "--report-dir", str(existing), "--test", "true")
            self.assertTrue(marker.is_file())
            self.assertIn("already exists", p.stderr)
            existing_file = home / "existing-file"
            existing_file.write_text("keep")
            p, _, _ = self.invoke(
                home, 2, "--report-dir", str(existing_file), "--test", "true"
            )
            self.assertEqual(existing_file.read_text(), "keep")
            self.assertIn("already exists", p.stderr)
            missing_parent_target = home / "missing" / "run"
            p, _, _ = self.invoke(
                home, 2, "--report-dir", str(missing_parent_target), "--test", "true"
            )
            self.assertIn("cannot create report directory", p.stderr)
            self.assertFalse(missing_parent_target.parent.exists())

    def test_empty_ticket(self):
        with tempfile.TemporaryDirectory() as temp_home:
            self.invoke(Path(temp_home), 2, "--ticket", "", "--test", "true")

    def test_missing(self):
        self.assertEqual(self.check_run(1, "--test", "./missing"), ["error"])

    def test_timeout(self):
        self.assertEqual(self.check_run(1, "--timeout", "1", "--test", "sleep 10"), ["timeout"])

    def test_invalid(self):
        self.check_run(2)
        self.check_run(2, "--test", " ")
        self.check_run(2, "--test", "true", "--timeout", "0")

    def test_no_shell(self):
        self.check_run(0, "--test", "echo x > unexpected", "--test", "test ! -e unexpected")
