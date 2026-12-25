from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hx import jotarium, ledger, usage
from hx.__main__ import main

FIXTURE = Path(__file__).parent / "fixtures" / "jotarium-2026-11-14.json"
SEND_BACK_FIXTURES = [
    Path(__file__).parent / "fixtures" / "jotarium-2026-11-18-q396-sendback.json",
    Path(__file__).parent / "fixtures" / "jotarium-2026-11-18-q630-sendback.json",
]
SEND_BACK_IDS = ["q396-rejected-decide", "q630-sent-back-check"]
FIXTURE_NOW = dt.datetime(2026, 11, 18, 12, 0, tzinfo=dt.timezone.utc)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _send_back_fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _with_item(data: dict, item: dict[str, Any]) -> list[dict[str, Any]]:
    return [item] + [row for row in data["items"] if row["ref"] != item["ref"]]


def _task_for(ref: str) -> dict[str, Any]:
    return {
        "id": f"work-{ref.lower()}",
        "title": f"{ref} work",
        "owner": "dev-claude",
        "status": "in_progress",
        "jotarium": ref,
    }


def _card_item(
    resolved: list[dict[str, Any]] | None = None,
    open_card: dict[str, Any] | None = None,
    assignee: str | None = None,
) -> dict[str, Any]:
    return {
        "ref": "Q-700",
        "sharedNum": 700,
        "kind": "task",
        "title": "Card work",
        "status": "in_progress",
        "assignee": assignee,
        "acceptance": {"status": "none"},
        "blockers": {"open": open_card, "resolved": resolved or []},
        "followUp": None,
        "children": {"open": 0, "done": 0},
        "createdAt": "2026-11-17T09:00:00.000Z",
        "updatedAt": "2026-11-18T04:00:00.000Z",
    }


def _resolved_card(
    at: str = "2026-11-18T04:00:00.000Z",
    revision: int = 4,
    action: str = "choose",
    comment: str | None = "Also handle the empty save.",
) -> dict[str, Any]:
    card: dict[str, Any] = {
        "request": {"kind": "decide"},
        "revision": revision,
        "openedAt": "2026-11-18T03:00:00.000Z",
        "openedBy": "agent:dev-claude",
        "resolvedAt": at,
        "localDay": "2026-11-18",
        "action": action,
    }
    if comment is not None:
        card["comment"] = comment
    if action == "choose":
        card["choice"] = "b"
    return card


def _follow_up(
    ref: str = "Q-701",
    of: str = "Q-700",
    revision: int = 4,
    created_at: str = "2026-11-18T04:00:00.000Z",
    source: str = "blocker",
) -> dict[str, Any]:
    return {
        "ref": ref,
        "sharedNum": int(ref.split("-")[1]),
        "kind": "task",
        "title": "Follow-up from the creator's comment",
        "status": "todo",
        "assignee": None,
        "acceptance": {"status": "none"},
        "blockers": {"open": None, "resolved": []},
        "followUp": {"of": of, "source": source, "revision": revision, "reviewOnDone": "none"},
        "children": {"open": 0, "done": 0},
        "createdAt": created_at,
        "updatedAt": created_at,
    }


def test_q412_was_unattended_on_14_november() -> None:
    data = _fixture()
    flagged, covered = jotarium.find_unattended(data["items"], data["tasks"], data["live"], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-412"]
    assert {row["ref"] for row in covered} == {"Q-435", "Q-437", "Q-438", "Q-439"}


def test_an_open_task_with_a_jotarium_field_covers_its_item() -> None:
    data = _fixture()
    tasks = data["tasks"] + [{"id": "outfit", "title": "Outfit work", "owner": "dev-opencode",
                              "status": "open", "jotarium": "Q-412"}]
    flagged, covered = jotarium.find_unattended(data["items"], tasks, data["live"])
    assert [row["ref"] for row in flagged] == []
    assert any(row["ref"] == "Q-412" and "outfit" in row["by"] for row in covered)


def test_a_finished_item_is_not_flagged() -> None:
    data = _fixture()
    data["items"] = [row for row in data["items"] if row["ref"] == "Q-440"]
    flagged, _ = jotarium.find_unattended(data["items"], [], [])
    assert flagged == []


def test_an_agent_assignee_that_is_not_live_is_not_a_holder() -> None:
    item = {"ref": "Q-1", "status": "in_progress", "assignee": "agent:dev-gone",
            "blockers": {"open": None, "resolved": []}}
    flagged, _ = jotarium.find_unattended([item], [], [])
    assert [row["ref"] for row in flagged] == ["Q-1"]


@pytest.mark.parametrize("path", SEND_BACK_FIXTURES, ids=SEND_BACK_IDS)
def test_a_creator_send_back_is_flagged_even_when_an_hx_task_covers_the_item(path: Path) -> None:
    data = _send_back_fixture(path)
    item = data["items"][0]
    flagged, _ = jotarium.find_unattended(data["items"], data["tasks"], data["live"], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == [item["ref"]]
    assert flagged[0]["action"] == jotarium.SEND_BACK_ACTION
    assert flagged[0]["sendBackAt"] == item["acceptance"]["decidedAt"]


@pytest.mark.parametrize("path", SEND_BACK_FIXTURES, ids=SEND_BACK_IDS)
def test_a_child_created_after_the_send_back_answers_it(path: Path) -> None:
    data = _send_back_fixture(path)
    item = {**data["items"][0],
            "childItems": [{"ref": "Q-687", "status": "todo",
                            "createdAt": "2026-11-18T09:00:00.000Z"}]}
    flagged, covered = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"], now=FIXTURE_NOW)
    assert flagged == []
    assert any(row["ref"] == item["ref"] and "child Q-687" in row["by"] for row in covered)


def test_a_child_created_before_the_send_back_does_not_answer_it() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[0])
    item = {**data["items"][0],
            "childItems": [{"ref": "Q-650", "status": "todo",
                            "createdAt": "2026-11-17T10:00:00.000Z"}]}
    flagged, _ = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-396"]


def test_a_follow_up_item_created_after_the_send_back_answers_it() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    follow = _follow_up(ref="Q-688", of="Q-630", revision=2,
                        created_at="2026-11-18T09:05:00.000Z", source="review")
    items = data["items"] + [follow]
    flagged, covered = jotarium.find_unattended(items, data["tasks"], data["live"], now=FIXTURE_NOW)
    assert flagged == []
    assert any(row["ref"] == "Q-630" and "follow-up item Q-688" in row["by"] for row in covered)


def test_a_follow_up_for_an_older_revision_does_not_answer_the_send_back() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    follow = _follow_up(ref="Q-688", of="Q-630", revision=1,
                        created_at="2026-11-18T09:05:00.000Z", source="review")
    items = data["items"] + [follow]
    flagged, _ = jotarium.find_unattended(items, data["tasks"], data["live"], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-630"]


def test_a_resolved_card_with_a_creator_comment_is_a_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert [row["ref"] for row in flagged] == ["Q-700"]
    assert flagged[0]["action"] == jotarium.SEND_BACK_ACTION
    assert flagged[0]["sendBackAt"] == "2026-11-18T04:00:00.000Z"


def test_the_follow_up_the_server_creates_with_the_answer_answers_it() -> None:
    item = _card_item(resolved=[_resolved_card()])
    flagged, covered = jotarium.find_unattended(
        [item, _follow_up(created_at="2026-11-18T04:00:00.000Z")],
        [_task_for("Q-700")],
        [],
        now=FIXTURE_NOW,
    )
    assert flagged == []
    assert any(row["ref"] == "Q-700" and "follow-up item Q-701" in row["by"] for row in covered)


def test_a_follow_up_for_another_revision_does_not_answer_it() -> None:
    item = _card_item(resolved=[_resolved_card(revision=4)])
    flagged, _ = jotarium.find_unattended(
        [item, _follow_up(revision=3)],
        [_task_for("Q-700")],
        [],
        now=FIXTURE_NOW,
    )
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_a_resolved_card_without_a_comment_is_not_a_send_back() -> None:
    item = _card_item(resolved=[_resolved_card(comment=None)])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert flagged == []


def test_a_later_plain_resolution_clears_an_earlier_commented_one() -> None:
    item = _card_item(resolved=[
        _resolved_card(),
        _resolved_card(at="2026-11-18T05:00:00.000Z", revision=5, action="accept", comment=None),
    ])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert flagged == []


def test_a_later_plain_card_does_not_clear_a_live_rejection() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[0])
    item = {**data["items"][0], "blockers": {"open": None, "resolved": [
        _resolved_card(at="2026-11-18T03:00:00.000Z", revision=4, action="accept", comment=None),
    ]}}
    flagged, _ = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-396"]
    assert flagged[0]["action"] == jotarium.SEND_BACK_ACTION


def test_an_agent_withdrawal_does_not_clear_a_creator_comment() -> None:
    withdrawal = _resolved_card(at="2026-11-18T05:00:00.000Z", revision=5, action="notNeeded", comment=None)
    withdrawal["reason"] = "not needed"
    withdrawal["withdrawnBy"] = "agent:dev-claude"
    item = _card_item(resolved=[_resolved_card(), withdrawal])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_a_card_opened_after_the_send_back_answers_it() -> None:
    item = _card_item(resolved=[_resolved_card()],
                      open_card={"openedAt": "2026-11-18T05:00:00.000Z"})
    flagged, covered = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert flagged == []
    assert any(row["ref"] == "Q-700" and "Needs-you card" in row["by"] for row in covered)


def test_an_old_card_does_not_answer_a_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()],
                      open_card={"openedAt": "2026-11-18T03:00:00.000Z"})
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_a_live_worker_alone_does_not_answer_a_creator_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()], assignee="agent:dev-claude")
    flagged, covered = jotarium.find_unattended([item], [], [{"name": "dev-claude"}])
    assert [row["ref"] for row in flagged] == ["Q-700"]
    assert not any(row["ref"] == "Q-700" and row["by"] == "live worker dev-claude" for row in covered)


def test_timestamps_with_offsets_compare_as_instants() -> None:
    item = _card_item(resolved=[_resolved_card(at="2026-11-18T10:31:00+08:00")])
    follow = _follow_up(created_at="2026-11-18T02:35:00.000Z")
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [], now=FIXTURE_NOW)
    assert flagged == []


def test_the_same_instant_with_different_precision_answers_the_send_back() -> None:
    item = _card_item(resolved=[_resolved_card(at="2026-11-18T02:31:00Z")])
    follow = _follow_up(created_at="2026-11-18T02:31:00.000Z")
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [], now=FIXTURE_NOW)
    assert flagged == []


def test_a_cancelled_follow_up_does_not_answer_the_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()])
    follow = {**_follow_up(), "status": "cancelled"}
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [], now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_a_cancelled_child_does_not_answer_the_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()])
    item["childItems"] = [{"ref": "Q-702", "status": "cancelled",
                           "createdAt": "2026-11-18T05:00:00.000Z"}]
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [])
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_a_done_item_with_an_unanswered_card_comment_is_audited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = {
        "ref": "Q-710", "sharedNum": 710, "kind": "task", "title": "Finished with an open ask",
        "status": "done", "assignee": None,
        "acceptance": {"status": "accepted", "decidedBy": "human",
                       "decidedAt": "2026-11-18T03:00:00.000Z", "localDay": "2026-11-18",
                       "revision": 2},
        "blockers": {"open": None, "resolved": [
            _resolved_card(at="2026-11-18T04:00:00.000Z", revision=3),
        ]},
        "followUp": None, "children": {"open": 0, "done": 0},
        "createdAt": "2026-11-17T09:00:00.000Z", "updatedAt": "2026-11-18T04:00:00.000Z",
    }

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                return {"item": done}
            if payload.get("parent"):
                return {"items": [], "nextCursor": None}
            return {"items": [done], "nextCursor": None}

    _patch_team(monkeypatch, [], [])
    result = jotarium.audit(FakeClient())
    assert result["ok"] is False
    assert [row["ref"] for row in result["flagged"]] == ["Q-710"]
    assert result["flagged"][0]["action"] == jotarium.SEND_BACK_ACTION


def test_a_detail_item_without_a_ref_fails_closed() -> None:
    with pytest.raises(jotarium.JotariumError):
        jotarium.find_unattended([{"status": "in_progress", "assignee": None}], [], [])


def test_the_audit_fails_closed_when_a_detail_has_no_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name == "listItems":
                return {"items": [{"ref": "Q-720", "status": "in_progress",
                                   "children": {"open": 0, "done": 0}}],
                        "nextCursor": None}
            return {"item": {"status": "in_progress", "assignee": None}}

    _patch_team(monkeypatch, [], [])
    with pytest.raises(jotarium.JotariumError):
        jotarium.audit(FakeClient())


def test_a_cancelled_newest_child_does_not_hide_an_older_live_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    item = data["items"][0]
    live_child = {"ref": "Q-901", "sharedNum": 901, "kind": "task", "title": "Notes v2",
                  "status": "todo", "assignee": None, "acceptance": {"status": "none"},
                  "blockers": {"open": None, "resolved": []}, "followUp": None,
                  "children": {"open": 0, "done": 0},
                  "createdAt": "2026-11-18T09:00:00.000Z",
                  "updatedAt": "2026-11-18T09:00:00.000Z"}
    cancelled = {**live_child, "ref": "Q-902", "sharedNum": 902, "status": "cancelled",
                 "createdAt": "2026-11-18T10:00:00.000Z",
                 "updatedAt": "2026-11-18T10:00:00.000Z"}
    rows = [item, live_child, cancelled]
    by_ref = {row["ref"]: row for row in rows}

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                return {"item": by_ref[payload["ref"]]}
            if payload.get("parent"):
                return {"items": [live_child, cancelled], "nextCursor": None}
            return {"items": rows, "nextCursor": None}

    _patch_team(monkeypatch, data["live"], data["tasks"])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    result = jotarium.audit(FakeClient())
    assert result["ok"] is True


def _item(ref: str, status: str = "todo") -> dict[str, Any]:
    return {
        "ref": ref, "sharedNum": int(ref.split("-")[1]),
        "kind": {"P": "project", "F": "feature"}.get(ref[0], "task"),
        "title": f"{ref} work", "status": status, "assignee": None,
        "acceptance": {"status": "none"},
        "blockers": {"open": None, "resolved": []},
        "followUp": None, "children": {"open": 0, "done": 0},
        "createdAt": "2026-11-17T09:00:00.000Z", "updatedAt": "2026-11-17T09:00:00.000Z",
    }


class _ItemClient:
    url = "http://127.0.0.1:4180"

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.by_ref = {row["ref"]: row for row in rows}

    def query(self, name: str, payload: dict) -> dict:
        if name != "listItems":
            return {"item": self.by_ref[payload["ref"]]}
        if payload.get("parent"):
            return {"items": [], "nextCursor": None}
        return {"items": self.rows, "nextCursor": None}


def _git(repo: Path, *args: str) -> None:
    completed = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def _fixture_repo(tmp_path: Path, *messages: str) -> Path:
    repo = tmp_path / "project"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    for message in messages:
        _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
             "commit", "--allow-empty", "-m", message)
    return repo


def test_commit_subject_refs_match_whole_refs_only() -> None:
    assert jotarium.refs_in("Q-642/Q-656/Q-654: fixes") == {"Q-642", "Q-656", "Q-654"}
    assert jotarium.refs_in("Q-642: fixes") == {"Q-642"}
    assert jotarium.refs_in("Q-64 and Q-6") == {"Q-64", "Q-6"}


def test_commit_subject_refs_must_be_written_exactly() -> None:
    assert jotarium.refs_in("Outfit studio: ... f3 download at 1000 px") == set()
    assert jotarium.refs_in("Merge rc-snags: ... Codex P1 fix") == set()
    assert jotarium.refs_in("q-642 and Q642 and Q 642") == set()
    assert jotarium.refs_in("... (Q-165 review fix)") == {"Q-165"}


def test_landed_flags_only_task_and_subtask_items() -> None:
    landed = [{"sha": "abc1234", "subject": "P-1/F-1/Q-1: work",
               "refs": {"P-1", "F-1", "Q-1"}}]
    items = [_item("P-1"), _item("F-1"), _item("Q-1")]
    flagged, _ = jotarium.find_unattended(items, [], [], landed, now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-1"]


def test_landed_flags_only_todo_in_progress_and_blocked_items() -> None:
    landed = [{"sha": "abc1234", "subject": "Q-1/Q-2/Q-3/Q-4/Q-5: work",
               "refs": {"Q-1", "Q-2", "Q-3", "Q-4", "Q-5"}}]
    items = [_item("Q-1", "todo"), _item("Q-2", "in_progress"), _item("Q-3", "blocked"),
             _item("Q-4", "backlog"), _item("Q-5", "done")]
    flagged, _ = jotarium.find_unattended(items, [], [], landed, now=FIXTURE_NOW)
    assert [row["ref"] for row in flagged] == ["Q-1", "Q-2", "Q-3"]
    assert flagged[0]["commit"] == {"sha": "abc1234", "subject": "Q-1/Q-2/Q-3/Q-4/Q-5: work"}
    assert flagged[0]["action"] == jotarium.LANDED_ACTION


def test_a_landed_commit_flags_its_open_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _fixture_repo(tmp_path, "Q-642/Q-656/Q-654: fixes")
    rows = [_item("Q-642"), _item("Q-64"), _item("Q-654", "blocked"), _item("Q-656", "done")]
    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    result = jotarium.audit(_ItemClient(rows))
    assert [row["ref"] for row in result["flagged"]] == ["Q-642", "Q-654"]
    for row in result["flagged"]:
        assert row["action"] == jotarium.LANDED_ACTION
        assert row["commit"]["subject"] == "Q-642/Q-656/Q-654: fixes"
        assert re.fullmatch(r"[0-9a-f]{7,}", row["commit"]["sha"])


def test_the_landed_check_is_skipped_outside_a_git_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    result = jotarium.audit(_ItemClient([_item("Q-642")]))
    assert result["ok"] is True
    assert result["flagged"] == []


def test_the_two_real_false_positive_subjects_flag_only_the_task_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _fixture_repo(
        tmp_path,
        "Outfit studio: paint the new sprites and ship an f3 download at 1000 px",
        "Merge rc-snags: fix the download page and the Codex P1 fix",
        "Publish the release page (Q-165 review fix)",
    )
    rows = [_item("F-3"), _item("P-1"), _item("Q-165")]
    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    result = jotarium.audit(_ItemClient(rows))
    assert [row["ref"] for row in result["flagged"]] == ["Q-165"]
    assert result["flagged"][0]["commit"]["subject"] == "Publish the release page (Q-165 review fix)"


class _Response:
    def __init__(self, body: dict) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_query_posts_an_agent_read_with_the_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _Response({"ok": True, "data": {"items": []}})

    monkeypatch.setattr(jotarium.urllib.request, "urlopen", fake_urlopen)
    client = jotarium.JotariumClient("http://127.0.0.1:4180", "secret-token")
    assert client.query("listItems", {"status": ["in_progress"]}) == {"items": []}
    request = captured["request"]
    assert request.full_url == "http://127.0.0.1:4180/api/queries/listItems"
    assert dict(request.header_items())["Authorization"] == "Bearer secret-token"
    assert captured["timeout"] == jotarium.TIMEOUT_SECONDS


def test_a_refused_query_never_echoes_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        jotarium.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _Response({"ok": False, "error": {"code": "forbidden"}}),
    )
    client = jotarium.JotariumClient("http://127.0.0.1:4180", "top-secret-token")
    with pytest.raises(jotarium.JotariumError) as caught:
        client.query("listItems", {})
    assert "top-secret-token" not in str(caught.value)
    assert "forbidden" not in str(caught.value)
    assert "listItems" in str(caught.value)


def test_an_http_error_does_not_echo_the_server_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request, timeout):
        raise jotarium.urllib.error.HTTPError(request.full_url, 418, "teapot", {}, None)

    monkeypatch.setattr(jotarium.urllib.request, "urlopen", fake_urlopen)
    client = jotarium.JotariumClient("http://127.0.0.1:4180", "secret-token")
    with pytest.raises(jotarium.JotariumError) as caught:
        client.query("listItems", {})
    assert "418" not in str(caught.value)
    assert "listItems" in str(caught.value)


def test_an_unreachable_jotarium_does_not_echo_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request, timeout):
        raise jotarium.urllib.error.URLError("connection refused")

    monkeypatch.setattr(jotarium.urllib.request, "urlopen", fake_urlopen)
    client = jotarium.JotariumClient("http://127.0.0.1:4180", "secret-token")
    with pytest.raises(jotarium.JotariumError) as caught:
        client.query("listItems", {})
    assert "127.0.0.1" not in str(caught.value)
    assert "listItems" in str(caught.value)


def _patch_team(monkeypatch: pytest.MonkeyPatch, live: list[dict], tasks: list[dict]) -> None:
    class FakeLedger:
        def list_tasks(self) -> list[dict]:
            return tasks

    monkeypatch.setattr(usage, "load_policy", lambda: {"team_prefix": "dev-", "lead_role": "lead"})
    monkeypatch.setattr(usage, "team_prefix", lambda _policy: "dev-")
    monkeypatch.setattr(usage, "team_agents", lambda _prefix: {row["name"]: row for row in live})
    monkeypatch.setattr(ledger, "default_ledger", lambda: FakeLedger())


def test_the_audit_uses_the_fixture_and_marks_the_unattended_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _fixture()
    by_ref = {row["ref"]: row for row in data["items"]}

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name == "listItems":
                return {"items": [row for row in data["items"] if row["status"] == "in_progress"],
                        "nextCursor": None}
            return {"item": by_ref[payload["ref"]]}

    _patch_team(monkeypatch, data["live"], data["tasks"])
    monkeypatch.setenv("QUESTLOG_TOKEN_CLAUDE", "never-print-me")
    result = jotarium.audit(FakeClient())
    assert result["ok"] is False
    assert [row["ref"] for row in result["flagged"]] == ["Q-412"]
    assert result["token_env"] == "QUESTLOG_TOKEN_CLAUDE"
    assert "never-print-me" not in json.dumps(result)


def test_the_audit_clears_a_send_back_once_a_child_landed_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    item = data["items"][0]
    child = {
        "ref": "Q-690", "sharedNum": 690, "kind": "task", "title": "Notes v2",
        "status": "todo", "assignee": "agent:dev-opencode",
        "acceptance": {"status": "none"}, "blockers": {"open": None, "resolved": []},
        "followUp": None, "children": {"open": 0, "done": 0},
        "createdAt": "2026-11-18T08:00:00.000Z", "updatedAt": "2026-11-18T08:00:00.000Z",
    }
    rows = [item, child]
    by_ref = {row["ref"]: row for row in rows}

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                return {"item": by_ref[payload["ref"]]}
            if payload.get("parent"):
                return {"items": [child], "nextCursor": None}
            return {"items": rows, "nextCursor": None}

    _patch_team(monkeypatch, data["live"], data["tasks"])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    result = jotarium.audit(FakeClient())
    assert result["ok"] is True
    assert result["flagged"] == []


def test_the_audit_finds_a_new_child_past_the_first_page_of_a_large_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    item = data["items"][0]
    newest = {
        "ref": "Q-900", "sharedNum": 900, "kind": "task", "title": "Notes v2",
        "status": "todo", "assignee": None, "acceptance": {"status": "none"},
        "blockers": {"open": None, "resolved": []}, "followUp": None,
        "children": {"open": 0, "done": 0},
        "createdAt": "2026-11-18T09:00:00.000Z", "updatedAt": "2026-11-18T09:00:00.000Z",
    }
    older = [{"ref": f"Q-{810 + index}", "status": "done"} for index in range(50)]
    rows = [item, newest]
    by_ref = {row["ref"]: row for row in rows}

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                return {"item": by_ref[payload["ref"]]}
            if payload.get("parent"):
                if payload.get("cursor") is None:
                    return {"items": older, "nextCursor": "50"}
                return {"items": [newest], "nextCursor": None}
            return {"items": rows, "nextCursor": None}

    _patch_team(monkeypatch, data["live"], data["tasks"])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: FIXTURE_NOW)
    result = jotarium.audit(FakeClient())
    assert result["ok"] is True


def test_a_live_child_after_a_plain_creator_comment_answers_it_on_the_fake_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit_at = dt.datetime(2026, 12, 22, 11, 0, tzinfo=dt.timezone.utc)
    parent = _stale_item("Q-920", "todo", updatedAt="2026-12-22T10:00:00.000Z")
    parent["sharedNum"] = 920
    parent["comments"] = [_comment("human", "2026-12-22T10:00:00.000Z")]
    child = _stale_item("Q-921", "todo", updatedAt="2026-12-22T10:05:00.000Z")
    child.update({"sharedNum": 921, "createdAt": "2026-12-22T10:05:00.000Z"})
    rows = [parent, child]
    by_ref = {row["ref"]: row for row in rows}

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                return {"item": by_ref[payload["ref"]]}
            if payload.get("parent") == "Q-920":
                return {"items": [child], "nextCursor": None}
            if payload.get("parent"):
                return {"items": [], "nextCursor": None}
            return {"items": rows, "nextCursor": None}

    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "landed_commits", lambda cwd=None: [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: audit_at)
    result = jotarium.audit(FakeClient())
    assert result["flagged"] == []
    assert {"ref": "Q-920", "by": "child Q-921 after the send-back"} in result["covered"]


def test_the_cli_exits_one_when_it_flags_work(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(jotarium, "audit", lambda: {
        "ok": False,
        "flagged": [{"ref": "Q-412", "title": "Outfit studio", "assignee": None}],
        "covered": [],
        "checked": 1,
        "token_env": "QUESTLOG_TOKEN_CLAUDE",
        "url": "http://127.0.0.1:4180",
    })
    assert main(["jotarium", "audit"]) == 1
    assert "Q-412" in capsys.readouterr().out


def test_the_cli_exits_zero_on_a_clean_audit(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr(jotarium, "audit", lambda: {
        "ok": True,
        "flagged": [],
        "covered": [],
        "checked": 0,
        "token_env": "QUESTLOG_TOKEN_CLAUDE",
        "url": "http://127.0.0.1:4180",
    })
    assert main(["jotarium", "audit"]) == 0
    assert '"ok": true' in capsys.readouterr().out


def test_a_parent_with_open_children_is_a_container_not_unattended() -> None:
    item = {"ref": "Q-500", "status": "in_progress", "assignee": None,
            "children": {"open": 2, "done": 1},
            "blockers": {"open": None, "resolved": []}}
    flagged, covered = jotarium.find_unattended([item], [], [])
    assert flagged == []
    assert covered == [{"ref": "Q-500", "by": "2 open children"}]


def test_a_parent_with_only_finished_children_is_still_flagged() -> None:
    item = {"ref": "Q-501", "status": "in_progress", "assignee": None,
            "children": {"open": 0, "done": 3},
            "blockers": {"open": None, "resolved": []}}
    flagged, _ = jotarium.find_unattended([item], [], [])
    assert [row["ref"] for row in flagged] == ["Q-501"]


def test_in_progress_items_keep_the_child_counts_from_the_list_summary() -> None:
    summary = {"ref": "Q-502", "status": "in_progress", "children": {"open": 4, "done": 2}}
    detail = {"ref": "Q-502", "status": "in_progress", "assignee": None,
              "blockers": {"open": None, "resolved": []}}

    def query(name: str, payload: dict) -> dict:
        if name == "listItems":
            return {"items": [summary], "nextCursor": None}
        return {"item": detail}

    items = jotarium.in_progress_items(query)
    assert items == [{**detail, "children": {"open": 4, "done": 2}}]


# Q-2827: creator-comment and stale-open audit coverage.

NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)


def _iso_before(**kwargs: float) -> str:
    return (NOW - dt.timedelta(**kwargs)).isoformat().replace("+00:00", "Z")


def _comment(author: str, at: str, body: str = "direction") -> dict[str, Any]:
    return {
        "id": f"comment-{author}-{at}",
        "itemId": "item-q900",
        "author": author,
        "kind": "note",
        "body": body,
        "createdAt": at,
    }


def _fresh_card_item(**overrides: Any) -> dict[str, Any]:
    item = _card_item()
    item["createdAt"] = _iso_before(days=20)
    item["updatedAt"] = NOW.isoformat().replace("+00:00", "Z")
    item.update(overrides)
    return item


def test_a_creator_comment_untouched_for_over_30_minutes_is_flagged() -> None:
    item = _fresh_card_item(comments=[_comment("human", _iso_before(minutes=100))])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-700"]
    assert flagged[0]["class"] == "stale_creator_comment"
    assert flagged[0]["action"] == jotarium.CREATOR_COMMENT_ACTION
    assert flagged[0]["untouchedMin"] >= 100


def test_a_creator_comment_under_30_minutes_is_not_flagged_yet() -> None:
    item = _fresh_card_item(comments=[_comment("human", _iso_before(minutes=29))])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [], now=NOW)
    assert flagged == []


def test_the_creator_comment_30_minute_boundary_is_inclusive() -> None:
    item = _fresh_card_item(comments=[_comment("human", _iso_before(minutes=30))])
    flagged, _ = jotarium.find_unattended([item], [_task_for("Q-700")], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-700"]


def test_an_agent_comment_after_the_creator_comment_marks_it_seen() -> None:
    item = _fresh_card_item(comments=[
        _comment("human", _iso_before(minutes=100)),
        _comment("agent:Claude", _iso_before(minutes=90), "working on it"),
    ])
    flagged, covered = jotarium.find_unattended([item], [_task_for("Q-700")], [], now=NOW)
    assert flagged == []
    assert any(row["ref"] == "Q-700" and "agent comment" in row["by"] for row in covered)


def test_the_audit_requests_and_reads_creator_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = _fresh_card_item(status="todo")
    row["ref"] = "Q-900"
    row["sharedNum"] = 900
    human_comment = _comment("human", _iso_before(minutes=45))

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            if name != "listItems":
                item = dict(row)
                include = set(payload.get("include") or [])
                item["comments"] = [human_comment] if "comments" in include else []
                item["activity"] = [] if "activity" in include else []
                return {"item": item}
            if payload.get("parent"):
                return {"items": [], "nextCursor": None}
            return {"items": [row], "nextCursor": None}

    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "landed_commits", lambda cwd=None: [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: NOW)
    result = jotarium.audit(FakeClient())
    assert [row["ref"] for row in result["flagged"]] == ["Q-900"]
    assert result["flagged"][0]["class"] == "stale_creator_comment"


def _stale_item(ref: str = "Q-910", status: str = "todo", **overrides: Any) -> dict[str, Any]:
    item = _item(ref, status)
    item["createdAt"] = _iso_before(days=30)
    item["updatedAt"] = _iso_before(days=15)
    item["comments"] = []
    item["activity"] = []
    item.update(overrides)
    return item


def test_an_open_item_untouched_for_14_days_is_flagged() -> None:
    item = _stale_item()
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-910"]
    assert flagged[0]["class"] == "stale_open"
    assert flagged[0]["action"] == jotarium.STALE_OPEN_ACTION
    assert flagged[0]["untouchedDays"] >= 14
    assert flagged[0]["lastTouchedAt"] == item["updatedAt"]


def test_the_stale_open_14_day_boundary_is_inclusive() -> None:
    exact = _stale_item("Q-911", updatedAt=_iso_before(days=14))
    fresh = _stale_item("Q-912", updatedAt=_iso_before(days=13, hours=23))
    flagged, _ = jotarium.find_unattended([exact, fresh], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-911"]


def test_a_recent_comment_or_activity_counts_as_a_touch() -> None:
    commented = _stale_item("Q-913", comments=[_comment("agent:Claude", _iso_before(days=2))])
    active = _stale_item("Q-914", activity=[{"actor": "agent:Claude", "createdAt": _iso_before(days=1)}])
    flagged, _ = jotarium.find_unattended([commented, active], [], [], now=NOW)
    assert flagged == []


def test_a_parked_backlog_project_is_excluded_but_other_open_work_is_not() -> None:
    parked_project = _stale_item("P-910", "backlog")
    open_project = _stale_item("P-911", "todo")
    backlog_task = _stale_item("Q-915", "backlog")
    flagged, _ = jotarium.find_unattended([parked_project, open_project, backlog_task], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["P-911", "Q-915"]


def test_done_and_cancelled_items_are_not_stale_open() -> None:
    rows = [_stale_item("Q-916", "done"), _stale_item("Q-917", "cancelled")]
    flagged, _ = jotarium.find_unattended(rows, [], [], now=NOW)
    assert flagged == []


def test_currently_covered_in_progress_work_is_not_stale_open() -> None:
    item = _stale_item("Q-918", "in_progress")
    flagged, covered = jotarium.find_unattended([item], [_task_for("Q-918")], [], now=NOW)
    assert flagged == []
    assert any(row["ref"] == "Q-918" and row["by"].startswith("hx task") for row in covered)


def test_audit_fetches_only_needed_item_details_concurrently_on_a_3000_item_fake_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = []
    for index in range(3000):
        status = "todo" if index < 10 else "done"
        rows.append({
            "ref": f"Q-{1000 + index}", "sharedNum": 1000 + index, "kind": "task",
            "title": f"item {index}", "status": status, "assignee": None,
            "acceptance": {"status": "none"}, "blockers": {"open": None, "resolved": []},
            "children": {"open": 0, "done": 0},
            "completedAt": "2026-12-20T10:00:00.000Z" if status == "done" else None,
        })
    touched_closed = rows[-1]
    by_ref = {row["ref"]: row for row in rows}
    counts = {"listItems": 0, "getItem": 0, "recentActivity": 0}
    detail_refs: list[str] = []
    lock = threading.Lock()
    active = 0
    max_active = 0

    class FakeClient:
        url = "http://127.0.0.1:4180"

        def query(self, name: str, payload: dict) -> dict:
            nonlocal active, max_active
            with lock:
                counts[name if name in counts else "getItem"] += 1
                active += 1
                max_active = max(max_active, active)
            try:
                time.sleep(0.05)
                if name == "listItems":
                    offset = int(payload.get("cursor") or 0)
                    page = rows[offset:offset + 50]
                    return {"items": page, "nextCursor": str(offset + 50) if offset + 50 < len(rows) else None}
                if name == "recentActivity":
                    return {"entries": [{"activity": {
                        "id": "a1", "itemId": "closed-id", "actor": "human", "command": "addComment",
                        "summary": "creator touched it", "createdAt": NOW.isoformat().replace("+00:00", "Z"),
                    }, "item": {"ref": touched_closed["ref"], "title": touched_closed["title"]}}]}
                ref = payload["ref"]
                with lock:
                    detail_refs.append(ref)
                return {"item": dict(by_ref[ref])}
            finally:
                with lock:
                    active -= 1

    _patch_team(monkeypatch, [], [])
    monkeypatch.setattr(jotarium, "landed_commits", lambda cwd=None: [])
    monkeypatch.setattr(jotarium, "_utcnow", lambda: NOW)
    started = time.monotonic()
    result = jotarium.audit(FakeClient())
    elapsed = time.monotonic() - started

    assert result["checked"] == 11
    assert elapsed < 15
    assert counts == {"listItems": 60, "getItem": 11, "recentActivity": 1}
    assert sorted(detail_refs) == sorted([row["ref"] for row in rows[:10]] + [touched_closed["ref"]])
    assert len(detail_refs) == len(set(detail_refs))
    assert 1 < max_active <= jotarium.DETAIL_WORKERS


def test_audit_detail_scope_ignores_cancelled_and_requires_creator_remark_after_closure() -> None:
    rows = []
    for ref, status, completed in [
        ("Q-1885", "cancelled", None),
        ("Q-2000", "done", "2026-12-20T10:05:00.000Z"),
        ("Q-2001", "done", "2026-12-20T10:05:00.000Z"),
        ("Q-2002", "done", "2026-12-20T10:05:00.000Z"),
        ("Q-2003", "todo", None),
    ]:
        rows.append({
            "ref": ref, "sharedNum": int(ref.split("-")[1]), "kind": "task", "title": ref,
            "status": status, "assignee": None, "acceptance": {"status": "none"},
            "blockers": {"open": None, "resolved": []}, "children": {"open": 0, "done": 0},
            "completedAt": completed,
        })
    by_ref = {row["ref"]: row for row in rows}
    remarks = {
        "Q-1885": "2026-12-20T10:10:00.000Z",
        "Q-2000": "2026-12-20T10:04:00.000Z",
        "Q-2001": "2026-12-20T10:06:00.000Z",
        "Q-2002": "2026-12-20T10:05:00.000Z",
    }
    fetched: list[str] = []

    def query(name: str, payload: dict) -> dict:
        if name == "listItems":
            return {"items": rows, "nextCursor": None}
        if name == "recentActivity":
            return {"entries": [
                {"activity": {"id": f"a-{ref}", "itemId": ref, "actor": "human",
                              "command": "addComment", "summary": "remark", "createdAt": at},
                 "item": {"ref": ref, "title": ref}}
                for ref, at in remarks.items()
            ]}
        fetched.append(payload["ref"])
        return {"item": dict(by_ref[payload["ref"]])}

    items = jotarium.audited_items(query)
    assert [row["ref"] for row in items] == ["Q-2001", "Q-2003"]
    assert fetched == ["Q-2003", "Q-2001"] or sorted(fetched) == ["Q-2001", "Q-2003"]
    assert "Q-1885" not in fetched


def test_done_scope_counts_only_creator_comment_send_back_or_review_answer_not_plain_edit() -> None:
    rows = []
    commands = {
        "Q-2100": "editItem",
        "Q-2101": "addComment",
        "Q-2102": "resolveRequest",
        "Q-2103": "resolveBlocker",
    }
    for ref in commands:
        rows.append({
            "ref": ref, "sharedNum": int(ref.split("-")[1]), "kind": "task", "title": ref,
            "status": "done", "assignee": None, "acceptance": {"status": "none"},
            "blockers": {"open": None, "resolved": []}, "children": {"open": 0, "done": 0},
            "completedAt": "2026-12-20T10:05:00.000Z",
        })
    by_ref = {row["ref"]: row for row in rows}
    fetched: list[str] = []

    def query(name: str, payload: dict) -> dict:
        if name == "listItems":
            return {"items": rows, "nextCursor": None}
        if name == "recentActivity":
            return {"entries": [
                {"activity": {"id": f"a-{ref}", "itemId": ref, "actor": "human", "command": command,
                              "summary": "creator action", "createdAt": "2026-12-20T10:06:00.000Z"},
                 "item": {"ref": ref, "title": ref}}
                for ref, command in commands.items()
            ]}
        fetched.append(payload["ref"])
        return {"item": dict(by_ref[payload["ref"]])}

    items = jotarium.audited_items(query)
    assert [row["ref"] for row in items] == ["Q-2101", "Q-2102", "Q-2103"]
    assert sorted(fetched) == ["Q-2101", "Q-2102", "Q-2103"]
    assert "Q-2100" not in fetched
