from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))

import serve as serve_mod


class ServePlaceholder(unittest.TestCase):
    def _request(self, port: int, path: str) -> tuple[int, str, dict[str, str]]:
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8"), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8"), dict(exc.headers)

    def test_board_json_recollects_each_request_and_placeholder_refreshes(self) -> None:
        calls = 0
        board = {
            "generated_at": "2026-12-15T02:00:00+00:00",
            "workers": [
                {
                    "name": "dev-a",
                    "status": "working",
                    "project": "projA",
                    "task": {"ref": "Q-1", "title": "A task"},
                    "progress": {"percent": 50, "source": "reported"},
                    "last_signal": {"age_minutes": 2},
                }
            ],
            "headless_runs": [],
        }

        def collect_fn() -> dict:
            nonlocal calls
            calls += 1
            return board

        server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.make_handler(collect_fn))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            status, body, headers = self._request(port, "/board.json")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), board)
            self.assertIn("application/json", headers.get("Content-Type", ""))
            status2, body2, _ = self._request(port, "/board.json")
            self.assertEqual(status2, 200)
            self.assertEqual(json.loads(body2), board)
            self.assertEqual(calls, 2, "each board request must re-collect")

            status3, html, headers3 = self._request(port, "/")
            self.assertEqual(status3, 200)
            self.assertIn("text/html", headers3.get("Content-Type", ""))
            self.assertIn("Team board", html)
            self.assertIn("Agents", html)
            self.assertIn("History", html)
            self.assertIn("Working", html)
            self.assertIn("Idle", html)
            self.assertIn("Offline", html)
            self.assertIn("/agent/", html)
            self.assertIn("shortSentence", html)
            self.assertIn("(failed)", html)
            self.assertIn("title=\"' + esc(full)", html)
            self.assertIn("REFRESH_MS = 15000", html)
            self.assertIn("setInterval(refresh, REFRESH_MS)", html)
            self.assertIn("fetch('/board.json'", html)
            self.assertIn("stale", html)

            status_agent, agent_html, headers_agent = self._request(port, "/agent/dev-a")
            self.assertEqual(status_agent, 200)
            self.assertIn("text/html", headers_agent.get("Content-Type", ""))
            self.assertIn("Team board", agent_html)
            self.assertIn("Current task", agent_html)

            status4, _, _ = self._request(port, "/missing")
            self.assertEqual(status4, 404)
            health, body, _ = self._request(port, "/health")
            self.assertEqual(health, 200)
            self.assertEqual(json.loads(body), {"ok": True})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_collector_failure_serves_last_good_data_with_stale_flag(self) -> None:
        board = {
            "generated_at": "2026-12-15T02:00:00+00:00",
            "workers": [{"name": "dev-a", "project": "projA", "task": {"ref": "Q-1", "title": "A task"}}],
            "headless_runs": [],
            "history": [],
        }
        calls = 0

        def flaky() -> dict:
            nonlocal calls
            calls += 1
            if calls == 1:
                return board
            raise RuntimeError("collector broke")

        server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.make_handler(flaky))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            status, body, _ = self._request(port, "/board.json")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), board)
            status2, body2, _ = self._request(port, "/board.json")
            self.assertEqual(status2, 200)
            stale = json.loads(body2)
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["last_good_at"], board["generated_at"])
            self.assertEqual(stale["workers"], board["workers"])
            self.assertIn("collector broke", stale["stale_reason"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_collector_failure_without_last_good_returns_503_stale(self) -> None:
        def broken() -> dict:
            raise RuntimeError("no collector")

        server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.make_handler(broken))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            status, body, _ = self._request(port, "/board.json")
            self.assertEqual(status, 503)
            data = json.loads(body)
            self.assertTrue(data["stale"])
            self.assertIn("no collector", data["error"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_default_handler_calls_collector(self) -> None:
        board = {"generated_at": "now", "workers": [], "headless_runs": []}
        with mock.patch.object(serve_mod.collect, "collect", return_value=board) as patched:
            server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.make_handler())
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                status, body, _ = self._request(port, "/board.json")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), board)
                patched.assert_called_once()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()


class DefaultAdapterTest(unittest.TestCase):
    def test_board_reads_titles_live_when_a_token_is_set_and_runs_without_one(self) -> None:
        import serve
        names = [n for n in os.environ if n == "JOTARIUM_TOKEN" or n.startswith("QUESTLOG_TOKEN")]
        with mock.patch.dict(os.environ, {n: "" for n in names}, clear=False):
            for n in names:
                os.environ.pop(n, None)
            self.assertEqual(serve.default_adapter().mode, "off")
            os.environ["JOTARIUM_TOKEN"] = "test-token"
            self.assertEqual(serve.default_adapter().mode, "live")
