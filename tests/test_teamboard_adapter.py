from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))

import jotarium_adapter as ja

FIXTURE = ROOT / "tests" / "fixtures" / "teamboard" / "jotarium.json"


class FixtureAdapter(unittest.TestCase):
    def test_reads_title_parent_chain_and_open_blocker(self) -> None:
        adapter = ja.JotariumAdapter.fixture(FIXTURE)
        result = adapter.lookup("Q-1838")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["title"], "Rename the Gilded rarity slot everywhere")
        self.assertEqual(
            [part["ref"] for part in result["parent_chain"]], ["P-20", "Q-1817"]
        )
        self.assertEqual(result["parent_chain"][0]["kind"], "project")
        self.assertEqual(len(result["blockers_waiting_on_creator"]), 1)
        blocker = result["blockers_waiting_on_creator"][0]
        self.assertEqual(blocker["kind"], "decide")
        self.assertEqual(blocker["question"], "Which name should the Gilded slot get?")
        self.assertEqual(blocker["revision"], 1)
        self.assertEqual(blocker["opened_at"], "2026-12-15T01:25:26.285Z")

    def test_paginates_and_has_no_blocker_when_none_open(self) -> None:
        adapter = ja.JotariumAdapter.fixture(FIXTURE)
        result = adapter.lookup("Q-1843")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual([part["ref"] for part in result["parent_chain"]], ["P-12", "F-20"])
        self.assertEqual(result["blockers_waiting_on_creator"], [])
        result2 = adapter.lookup("Q-1836")
        assert result2 is not None
        self.assertEqual([part["ref"] for part in result2["parent_chain"]], ["P-12", "F-22"])

    def test_fixture_only_allows_read_queries(self) -> None:
        query = ja.FixtureQuery(FIXTURE)
        with self.assertRaises(ja.JotariumAdapterError) as caught:
            query("createItems", {})
        self.assertIn("non-read", str(caught.exception))

    def test_off_adapter_does_no_io(self) -> None:
        adapter = ja.JotariumAdapter.off()
        self.assertEqual(adapter.mode, "off")
        self.assertIsNone(adapter.lookup("Q-1838"))


class LiveAdapterGuards(unittest.TestCase):
    def test_http_query_refuses_non_read_query_before_network(self) -> None:
        query = ja.HttpQuery("http://127.0.0.1:4180", "not-a-real-token")
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ja.JotariumAdapterError) as caught:
                query("createItems", {})
            urlopen.assert_not_called()
        self.assertIn("non-read", str(caught.exception))

    def test_token_comes_from_environment_only(self) -> None:
        clean = {key: value for key, value in os.environ.items() if key not in ja.TOKEN_ENVS}
        with mock.patch.dict(os.environ, clean, clear=True):
            with self.assertRaises(ja.JotariumAdapterError):
                ja.token_from_env()
            os.environ["QUESTLOG_TOKEN_OPENCODE"] = "unit-test-token"
            self.assertEqual(ja.token_from_env(), "unit-test-token")

    def test_live_adapter_uses_token_argument_without_reading_files(self) -> None:
        with mock.patch("builtins.open", side_effect=AssertionError("must not read files")):
            adapter = ja.JotariumAdapter.live(url="http://127.0.0.1:4180", token="unit-test-token")
        self.assertEqual(adapter.mode, "live")
        self.assertTrue(adapter._query.url.startswith("http://127.0.0.1:4180"))

    def test_adapter_parses_paginated_query_responses(self) -> None:
        calls: list[tuple[str, dict]] = []

        def query(name: str, payload: dict) -> dict:
            calls.append((name, dict(payload)))
            if name == "listItems":
                if payload.get("cursor") is None:
                    return {
                        "items": [{"ref": "Q-1", "title": "One", "path": [{"ref": "P-1", "kind": "project", "title": "Proj"}]}],
                        "nextCursor": "next",
                    }
                return {
                    "items": [{"ref": "Q-2", "title": "Two", "path": []}],
                    "nextCursor": None,
                }
            if name == "getItem":
                ref = payload["ref"]
                return {
                    "item": {
                        "ref": ref,
                        "title": "Two from detail" if ref == "Q-2" else "One from detail",
                        "blockers": {"open": None},
                    }
                }
            raise AssertionError("unexpected query " + name)

        adapter = ja.JotariumAdapter(query, "live")
        first = adapter.lookup("Q-1")
        second = adapter.lookup("Q-2")
        assert first is not None and second is not None
        self.assertEqual(first["title"], "One from detail")
        self.assertEqual([part["ref"] for part in first["parent_chain"]], ["P-1"])
        self.assertEqual(second["title"], "Two from detail")
        self.assertEqual(second["blockers_waiting_on_creator"], [])
        self.assertEqual([name for name, _ in calls], ["listItems", "listItems", "getItem", "getItem"])


class CommentsAndCard(unittest.TestCase):
    def test_lookup_requests_comments_and_picks_latest_agent_closing_comment(self) -> None:
        calls: list[tuple[str, dict]] = []

        def query(name: str, payload: dict) -> dict:
            calls.append((name, dict(payload)))
            if name == "listItems":
                return {
                    "items": [{"ref": "Q-9", "title": "Summary title", "path": []}],
                    "nextCursor": None,
                }
            if name == "getItem":
                return {
                    "item": {
                        "ref": "Q-9",
                        "title": "Detail title",
                        "status": "done",
                        "updatedAt": "2026-12-15T02:00:00Z",
                        "completion": {"completedAt": "2026-12-15T01:59:00Z"},
                    },
                    "comments": [
                        {
                            "author": "agent:OpenCode",
                            "kind": "note",
                            "body": "First update",
                            "createdAt": "2026-12-15T01:00:00Z",
                        },
                        {
                            "author": "agent:Claude",
                            "kind": "note",
                            "body": "Closing comment",
                            "createdAt": "2026-12-15T01:30:00Z",
                        },
                        {
                            "author": "human",
                            "kind": "decision",
                            "body": "Creator answer",
                            "createdAt": "2026-12-15T01:45:00Z",
                        },
                    ],
                }
            raise AssertionError("unexpected query " + name)

        adapter = ja.JotariumAdapter(query, "live")
        card = adapter.card("Q-9")
        assert card is not None
        self.assertEqual(card["title"], "Summary title")
        self.assertEqual([name for name, _ in calls], ["listItems"])
        result = adapter.lookup("Q-9")
        assert result is not None
        self.assertEqual(result["title"], "Detail title")
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["completed_at"], "2026-12-15T01:59:00Z")
        self.assertEqual(len(result["comments"]), 3)
        self.assertEqual(result["closing_comment"]["body"], "Closing comment")
        self.assertEqual(result["closing_comment"]["author"], "agent:Claude")
        get_item = [payload for name, payload in calls if name == "getItem"]
        self.assertEqual(get_item, [{"ref": "Q-9", "include": ["comments"]}])


if __name__ == "__main__":
    unittest.main()
