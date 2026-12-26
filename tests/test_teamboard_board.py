from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hx import __main__ as cli
from hx import board as board_mod

BOARD = {
    "generated_at": "2026-12-15T02:00:00+00:00",
    "workers": [
        {
            "name": "dev-a",
            "status": "working",
            "project": "projA",
            "task": {"ref": "Q-1", "title": "Build the board page", "parent_chain": []},
            "progress": {"percent": 50, "source": "reported", "note": "halfway"},
            "last_signal": {"age_minutes": 2, "source": "progress"},
        }
    ],
    "headless_runs": [
        {
            "worker": "devin",
            "run": "ocrun-devin-hx-1",
            "state": "finished",
            "project": "projB",
            "task": {"ref": "Q-2", "title": "Review the rename"},
            "progress": {"percent": 100, "source": "inferred"},
            "last_signal": {"age_minutes": 10, "source": "outcome"},
        }
    ],
    "history": [],
}


class TuiRendering(unittest.TestCase):
    def test_working_rows_do_not_borrow_task_or_progress(self) -> None:
        row = {"name": "dev-codex", "status": "working", "title": "Q-900 old title",
               "last_task": {"ref": "Q-901", "title": "Previous"},
               "task_unknown_reason": "No matching message.",
               "progress": {"percent": 50, "source": "inferred"}}
        for key in ("agents", "workers"):
            plain = board_mod.render_tui({key: [row]}, width=120)
            self.assertIn("Task unknown. No matching message.", plain)
            self.assertNotIn("Q-90", plain)
            known = board_mod.render_tui({key: [{**row, "task": {"ref": "Q-902"}}]}, width=160)
            self.assertIn("Q-902", known)
            self.assertNotIn("No matching message", known)
            self.assertNotIn("50%", known)

    def test_render_tui_shows_strip_task_tree_and_stale_badge(self) -> None:
        frame = board_mod.render_tui(BOARD, width=120)
        plain = frame.replace("\x1b[0m", "")
        self.assertIn("TEAM BOARD", plain)
        self.assertIn("dev-a", plain)
        self.assertIn("Q-1", plain)
        self.assertIn("Build the board page", plain)
        self.assertIn("50%", plain)
        self.assertIn("projA", plain)
        self.assertIn("devin (headless)", plain)
        self.assertIn("Q-2", plain)
        self.assertIn("projB", plain)
        self.assertNotIn("STALE", plain)
        stale = board_mod.render_tui(
            BOARD, stale=True, last_good_at="2026-12-15T02:00:00+00:00", message="collector broke", width=120
        )
        plain_stale = stale.replace("\x1b[0m", "")
        self.assertIn("STALE", plain_stale)
        self.assertIn("last good", plain_stale)
        self.assertIn("collector broke", plain_stale)
        self.assertIn("dev-a", plain_stale)

    def test_run_tui_redraws_and_keeps_last_good_on_failure(self) -> None:
        responses = [BOARD, RuntimeError("collector down"), BOARD]
        sleeps: list[float] = []

        def fetch():
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        out = io.StringIO()
        code = board_mod.run_tui(
            fetch, interval=15.0, max_frames=3, out=out, sleep=sleeps.append, clear=False, width=120
        )
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [15.0, 15.0])
        text = out.getvalue()
        self.assertGreaterEqual(text.count("TEAM BOARD"), 3)
        self.assertIn("STALE", text)
        self.assertIn("collector down", text)
        self.assertIn("dev-a", text)

    def test_ensure_server_is_idempotent_and_starts_hidden_once(self) -> None:
        starts: list[list[str]] = []
        results = iter([False, True])
        url, started = board_mod.ensure_server(
            4190,
            start=starts.append,
            probe=lambda u: next(results),
            sleep=lambda s: None,
        )
        self.assertEqual(url, "http://127.0.0.1:4190/")
        self.assertTrue(started)
        self.assertEqual(len(starts), 1)
        argv = starts[0]
        self.assertEqual(argv[0], "python")
        self.assertIn("-I", argv)
        self.assertTrue(argv[3].endswith("serve.py"))
        self.assertEqual(argv[5], "4190")
        starts2: list[list[str]] = []
        url2, started2 = board_mod.ensure_server(
            4190, start=starts2.append, probe=lambda u: True, sleep=lambda s: None
        )
        self.assertEqual(url2, url)
        self.assertFalse(started2)
        self.assertEqual(starts2, [])

    def test_board_main_prints_url_and_tui_delegates(self) -> None:
        with mock.patch.object(board_mod, "ensure_server", return_value=("http://127.0.0.1:4190/", False)):
            captured = io.StringIO()
            with mock.patch("sys.stdout", captured):
                self.assertEqual(board_mod.main([]), 0)
            self.assertEqual(captured.getvalue().strip(), "http://127.0.0.1:4190/")
            with mock.patch.object(board_mod, "run_tui", return_value=0) as run_tui:
                self.assertEqual(board_mod.main(["--tui", "--once"]), 0)
                run_tui.assert_called_once()
                self.assertTrue(run_tui.call_args.kwargs["once"])

    def test_hx_cli_routes_board_flags(self) -> None:
        seen: list[list[str]] = []
        with mock.patch.object(board_mod, "main", side_effect=lambda argv: seen.append(argv) or 0):
            self.assertEqual(cli.main(["board"]), 0)
            self.assertEqual(cli.main(["board", "--tui", "--port", "4191"]), 0)
        self.assertEqual(seen[0], ["--port", "4190"])
        self.assertEqual(seen[1], ["--tui", "--port", "4191"])


if __name__ == "__main__":
    unittest.main()
