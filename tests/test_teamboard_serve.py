from __future__ import annotations

import json
import os
import sys
import threading
import time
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

    def test_board_json_reuses_startup_snapshot_and_page_shows_its_age(self) -> None:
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
            self.assertEqual(calls, 1)
            port = server.server_address[1]
            status, body, headers = self._request(port, "/board.json")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), board)
            self.assertIn("application/json", headers.get("Content-Type", ""))
            status2, body2, _ = self._request(port, "/board.json")
            self.assertEqual(status2, 200)
            self.assertEqual(json.loads(body2), board)
            self.assertEqual(calls, 1)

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
            self.assertIn("setTimeout(refresh, delay)", html)
            self.assertIn("fetch('/board.json'", html)
            self.assertIn("Date.parse(board.generated_at)", html)
            self.assertIn("document.hidden", html)
            self.assertIn("Q-1", html)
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

    def test_cold_and_expired_reads_do_not_wait_for_or_duplicate_a_refresh(self) -> None:
        started = threading.Event()
        release = threading.Event()
        calls = []
        first = {"workers": [{"task": None, "task_unknown_reason": "No matching message."}],
                 "generated_at": "2026-12-15T02:00:00+00:00"}
        second = {**first, "generated_at": "2026-12-15T02:00:15+00:00"}

        def collect():
            calls.append(1)
            if len(calls) == 1:
                return first
            started.set()
            release.wait(5)
            return second

        with mock.patch.object(serve_mod, "monotonic", return_value=0) as clock:
            server = ThreadingHTTPServer(("127.0.0.1", 0), serve_mod.make_handler(collect))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_port
                self.assertEqual(json.loads(self._request(port, "/board.json")[1]), first)
                clock.return_value = 600
                self._request(port, "/health")
                self.assertEqual(len(calls), 1)
                for _ in range(3):
                    status, payload, _ = self._request(port, "/board.json")
                    self.assertEqual(status, 200)
                    board = json.loads(payload)
                    self.assertTrue(board["stale"])
                    self.assertTrue(board["refreshing"])
                    self.assertEqual(board["workers"], first["workers"])
                    self.assertEqual(board["last_good_at"], first["generated_at"])
                self.assertTrue(started.wait(1))
                self.assertEqual(len(calls), 2)
                self.assertIn("No matching message.", self._request(port, "/")[1])
                release.set()
                self.assertEqual(self._settled(port), second)
                self.assertEqual(len(calls), 2)
            finally:
                release.set()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def _settled(self, port: int) -> dict:
        for _ in range(100):
            board = json.loads(self._request(port, "/board.json")[1])
            if not board.get("refreshing"):
                return board
            time.sleep(0.01)
        self.fail("refresh did not settle")

    @mock.patch.object(serve_mod, "monotonic", return_value=0)
    def test_collector_failure_serves_last_good_data_with_stale_flag(self, clock) -> None:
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
            clock.return_value = serve_mod.REFRESH_SECONDS
            stale = self._settled(port)
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["last_good_at"], board["generated_at"])
            self.assertEqual(stale["workers"], board["workers"])
            self.assertIn("collector broke", stale["stale_reason"])
            self.assertEqual(calls, 2)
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
