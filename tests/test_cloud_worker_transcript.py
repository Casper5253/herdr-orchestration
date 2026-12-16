from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hx import cloud_worker, ocrun


RESULT_LINE = "CLOUD-RESULT branch=cloud/Q-1945 commit=abc1234 tests=1 passed usage=unknown"


class CloudWorkerTranscriptTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.registry = self.root / "home" / "devin-cloud-workers.json"
        self.registry.parent.mkdir(parents=True)
        self.registry.write_text(json.dumps({"slots": [self.slot()]}), encoding="utf-8")
        self.env = patch.dict(os.environ, {"HX_DEVIN_CLOUD_WORKERS": str(self.registry)})
        self.env.start()
        self.addCleanup(self.env.stop)
        binary = self.root / "devin.exe"
        binary.write_text("placeholder", encoding="utf-8")
        self.policy = {
            "ocrun": {"require_idle_pane_check": False},
            "devin": {
                "enabled": True,
                "bin": str(binary),
                "cloud": {"enabled": True},
            },
        }
        self.prompt = self.root / "brief.md"
        self.prompt.write_text("Implement transcript logging.\n", encoding="utf-8")

    @staticmethod
    def slot():
        return {
            "slot": "alpha",
            "session_id": "sess-alpha",
            "billing_mode": "Free",
            "status": "available",
            "current_task": None,
            "last_activity": "2026-12-17T00:00:00+00:00",
            "repo": "herdr-orchestration",
        }

    def rewrite_registry(self):
        self.registry.write_text(json.dumps({"slots": [self.slot()]}), encoding="utf-8")

    def test_success_writes_full_stdout_and_stderr_and_returns_log_path(self):
        stdout = RESULT_LINE + "\nunique stdout transcript\n"
        stderr = "unique stderr warning\n"
        with patch.object(ocrun, "execute", return_value=(0, stdout, stderr, False, True)):
            result = cloud_worker.send(
                "alpha", self.prompt, "Q-1945", policy=self.policy, cwd=self.root
            )

        self.assertTrue(result["ok"])
        self.assertIn("log", result)
        log = Path(result["log"])
        self.assertEqual(log.parent, self.registry.parent / "cloud-runs")
        self.assertRegex(log.name, r"^alpha-Q-1945-\d{8}T\d{6}(?:\d+)?Z\.log$")
        text = log.read_text(encoding="utf-8")
        self.assertIn("unique stdout transcript\n", text)
        self.assertIn("unique stderr warning\n", text)
        self.assertNotIn(str(Path.home() / ".herdr-team"), str(log))

    def test_missing_result_failure_still_writes_full_transcript(self):
        self.rewrite_registry()
        stdout = "worker pushed the branch\nbut never printed CLOUD-RESULT\n"
        stderr = "cli diagnostic footer\n"
        with patch.object(ocrun, "execute", return_value=(0, stdout, stderr, False, True)):
            result = cloud_worker.send(
                "alpha", self.prompt, "Q-1945", policy=self.policy, cwd=self.root
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["failure"]["kind"], "no-result")
        self.assertIn("log", result)
        text = Path(result["log"]).read_text(encoding="utf-8")
        self.assertIn("worker pushed the branch\nbut never printed CLOUD-RESULT\n", text)
        self.assertIn("cli diagnostic footer\n", text)

    def test_same_time_attempt_logs_do_not_overwrite(self):
        fixed = dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)
        with patch.object(cloud_worker, "_utcnow", return_value=fixed):
            first = cloud_worker.write_attempt_log(
                self.registry, "alpha", "Q-1945", "first out", "first err",
                exit_code=0, timed_out=False, terminated=True,
            )
            second = cloud_worker.write_attempt_log(
                self.registry, "alpha", "Q-1945", "second out", "second err",
                exit_code=1, timed_out=False, terminated=True,
            )
        self.assertNotEqual(first, second)
        self.assertIn("first out", first.read_text(encoding="utf-8"))
        self.assertIn("second out", second.read_text(encoding="utf-8"))

    def test_command_output_does_not_echo_transcript_or_repeat_session_id(self):
        self.rewrite_registry()
        stdout = ""
        stderr = "session not found or expired\nsecret transcript marker"
        with patch.object(ocrun, "execute", return_value=(1, stdout, stderr, False, True)):
            with patch("hx.usage.load_policy", return_value=self.policy):
                output = io.StringIO()
                with redirect_stdout(output):
                    rc = cloud_worker.send_command("alpha", str(self.prompt), "Q-1945")

        self.assertEqual(rc, 1)
        printed = output.getvalue()
        self.assertNotIn("secret transcript marker", printed)
        self.assertEqual(printed.count("sess-alpha"), 2)
        payload = json.loads(printed)
        self.assertIn("log", payload)
        self.assertIn("sess-alpha", payload["replacement_request"])


if __name__ == "__main__":
    unittest.main()
