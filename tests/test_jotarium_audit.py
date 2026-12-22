from __future__ import annotations

import json
import re
import subprocess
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
    flagged, covered = jotarium.find_unattended(data["items"], data["tasks"], data["live"])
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
    flagged, _ = jotarium.find_unattended(data["items"], data["tasks"], data["live"])
    assert [row["ref"] for row in flagged] == [item["ref"]]
    assert flagged[0]["action"] == jotarium.SEND_BACK_ACTION
    assert flagged[0]["sendBackAt"] == item["acceptance"]["decidedAt"]


@pytest.mark.parametrize("path", SEND_BACK_FIXTURES, ids=SEND_BACK_IDS)
def test_a_child_created_after_the_send_back_answers_it(path: Path) -> None:
    data = _send_back_fixture(path)
    item = {**data["items"][0],
            "childItems": [{"ref": "Q-687", "status": "todo",
                            "createdAt": "2026-11-18T09:00:00.000Z"}]}
    flagged, covered = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"])
    assert flagged == []
    assert any(row["ref"] == item["ref"] and "child Q-687" in row["by"] for row in covered)


def test_a_child_created_before_the_send_back_does_not_answer_it() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[0])
    item = {**data["items"][0],
            "childItems": [{"ref": "Q-650", "status": "todo",
                            "createdAt": "2026-11-17T10:00:00.000Z"}]}
    flagged, _ = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"])
    assert [row["ref"] for row in flagged] == ["Q-396"]


def test_a_follow_up_item_created_after_the_send_back_answers_it() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    follow = _follow_up(ref="Q-688", of="Q-630", revision=2,
                        created_at="2026-11-18T09:05:00.000Z", source="review")
    items = data["items"] + [follow]
    flagged, covered = jotarium.find_unattended(items, data["tasks"], data["live"])
    assert flagged == []
    assert any(row["ref"] == "Q-630" and "follow-up item Q-688" in row["by"] for row in covered)


def test_a_follow_up_for_an_older_revision_does_not_answer_the_send_back() -> None:
    data = _send_back_fixture(SEND_BACK_FIXTURES[1])
    follow = _follow_up(ref="Q-688", of="Q-630", revision=1,
                        created_at="2026-11-18T09:05:00.000Z", source="review")
    items = data["items"] + [follow]
    flagged, _ = jotarium.find_unattended(items, data["tasks"], data["live"])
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
    )
    assert flagged == []
    assert any(row["ref"] == "Q-700" and "follow-up item Q-701" in row["by"] for row in covered)


def test_a_follow_up_for_another_revision_does_not_answer_it() -> None:
    item = _card_item(resolved=[_resolved_card(revision=4)])
    flagged, _ = jotarium.find_unattended(
        [item, _follow_up(revision=3)],
        [_task_for("Q-700")],
        [],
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
    flagged, _ = jotarium.find_unattended(_with_item(data, item), data["tasks"], data["live"])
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


def test_a_live_worker_answers_a_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()], assignee="agent:dev-claude")
    flagged, covered = jotarium.find_unattended([item], [], [{"name": "dev-claude"}])
    assert flagged == []
    assert covered == [{"ref": "Q-700", "by": "live worker dev-claude"}]


def test_timestamps_with_offsets_compare_as_instants() -> None:
    item = _card_item(resolved=[_resolved_card(at="2026-11-18T10:31:00+08:00")])
    follow = _follow_up(created_at="2026-11-18T02:35:00.000Z")
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [])
    assert flagged == []


def test_the_same_instant_with_different_precision_answers_the_send_back() -> None:
    item = _card_item(resolved=[_resolved_card(at="2026-11-18T02:31:00Z")])
    follow = _follow_up(created_at="2026-11-18T02:31:00.000Z")
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [])
    assert flagged == []


def test_a_cancelled_follow_up_does_not_answer_the_send_back() -> None:
    item = _card_item(resolved=[_resolved_card()])
    follow = {**_follow_up(), "status": "cancelled"}
    flagged, _ = jotarium.find_unattended([item, follow], [_task_for("Q-700")], [])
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
    flagged, _ = jotarium.find_unattended(items, [], [], landed)
    assert [row["ref"] for row in flagged] == ["Q-1"]


def test_landed_flags_only_todo_in_progress_and_blocked_items() -> None:
    landed = [{"sha": "abc1234", "subject": "Q-1/Q-2/Q-3/Q-4/Q-5: work",
               "refs": {"Q-1", "Q-2", "Q-3", "Q-4", "Q-5"}}]
    done = {**_item("Q-5", "done"), "duration": "short", "complexity": "simple",
            "impact": "normal", "questType": "work"}
    items = [_item("Q-1", "todo"), _item("Q-2", "in_progress"), _item("Q-3", "blocked"),
             _item("Q-4", "backlog"), done]
    flagged, _ = jotarium.find_unattended(items, [], [], landed)
    assert [row["ref"] for row in flagged] == ["Q-1", "Q-2", "Q-3"]
    assert flagged[0]["commit"] == {"sha": "abc1234", "date": None,
                                    "subject": "Q-1/Q-2/Q-3/Q-4/Q-5: work"}
    # A commit subject alone is activity, not completion proof: review class.
    assert flagged[0]["action"] == jotarium.REVIEW_ACTION
    assert flagged[0]["class"] == "review"


def test_a_landed_commit_flags_its_open_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _fixture_repo(tmp_path, "Q-642/Q-656/Q-654: fixes")
    done656 = {**_item("Q-656", "done"), "duration": "short", "complexity": "simple",
               "impact": "normal", "questType": "work"}
    rows = [_item("Q-642"), _item("Q-64"), _item("Q-654", "blocked"), done656]
    _patch_team(monkeypatch, [], [])
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    result = jotarium.audit(_ItemClient(rows))
    assert [row["ref"] for row in result["flagged"]] == ["Q-642", "Q-654"]
    for row in result["flagged"]:
        assert row["action"] == jotarium.REVIEW_ACTION
        assert row["commit"]["subject"] == "Q-642/Q-656/Q-654: fixes"
        assert re.fullmatch(r"[0-9a-f]{7,}", row["commit"]["sha"])


def test_the_landed_check_is_skipped_outside_a_git_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_team(monkeypatch, [], [])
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
    result = jotarium.audit(FakeClient())
    assert result["ok"] is True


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


# Q-2517: proof-backed close vs ambiguous review, stale-follow-up 30m wall,
# effort-default flags.

import datetime as dt

NOW = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)


def _send_back_item(age_minutes: float, ref: str = "Q-700") -> dict[str, Any]:
    at = (NOW - dt.timedelta(minutes=age_minutes)).isoformat().replace("+00:00", "Z")
    item = _card_item(resolved=[_resolved_card(at=at)])
    item["ref"] = ref
    item["sharedNum"] = int(ref.split("-")[1])
    return item


def test_a_creator_comment_untouched_for_over_30m_is_a_stale_followup() -> None:
    item = _send_back_item(100)  # creator direction sat unread 1h40
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-700"]
    assert flagged[0]["class"] == "stale_followup"
    assert flagged[0]["action"] == jotarium.SEND_BACK_ACTION
    assert flagged[0]["sendBackAt"]


def test_a_creator_comment_under_30m_is_not_flagged_yet() -> None:
    item = _send_back_item(20)
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert flagged == []


def test_the_30m_boundary_is_inclusive() -> None:
    flagged, _ = jotarium.find_unattended([_send_back_item(30)], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-700"]
    flagged, _ = jotarium.find_unattended([_send_back_item(29)], [], [], now=NOW)
    assert flagged == []


def test_a_covered_send_back_is_not_flagged_even_when_old() -> None:
    item = _send_back_item(100)
    item = {**item, "childItems": [{"ref": "Q-702", "status": "todo",
                                    "createdAt": (NOW - dt.timedelta(minutes=90)).isoformat().replace("+00:00", "Z")}]}
    flagged, covered = jotarium.find_unattended([item], [], [], now=NOW)
    assert flagged == []
    assert any("child Q-702" in row["by"] for row in covered)


FULL_SHA = "abc1234" + "0" * 33
OTHER_SHA = "def5678" + "0" * 33


def test_a_landed_item_with_durable_task_commit_proof_is_proof_backed() -> None:
    landed = [{"sha": FULL_SHA, "subject": "Q-1: merge work", "refs": {"Q-1"}}]
    tasks = [{"id": "work-q-1", "title": "Q-1 work", "status": "done", "jotarium": "Q-1"}]
    proven = {"Q-1": {"shas": {FULL_SHA}}}
    flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed, proven=proven,
                                          reverted=set())
    assert [row["ref"] for row in flagged] == ["Q-1"]
    assert flagged[0]["class"] == "proof_close"
    assert flagged[0]["action"] == jotarium.LANDED_ACTION


def test_a_done_task_alone_is_never_proof_without_the_commit_link() -> None:
    # The correction-1 HOLD example: an old done task Q-1 and a new red-test
    # commit naming Q-1 with an unrelated sha must not read as proof.
    landed = [{"sha": OTHER_SHA, "subject": "Q-1: red test for the parser", "refs": {"Q-1"}}]
    tasks = [{"id": "work-q-1", "title": "Q-1 work", "status": "done", "jotarium": "Q-1"}]
    flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed)
    assert flagged[0]["class"] == "review"
    proven = {"Q-1": {"shas": {FULL_SHA}}}
    flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed, proven=proven)
    assert flagged[0]["class"] == "review"


def test_an_identical_subject_with_a_different_hash_is_never_proof() -> None:
    # Correction-2 regression: the old checkpoint records abcdef0 with exactly
    # this subject; the new landed commit is a different hash (a red test
    # reusing the old subject). Subject text must never stand in for identity.
    landed = [{"sha": "f00d420" + "0" * 33, "subject": "Q-1: merge work", "refs": {"Q-1"}}]
    proven = {"Q-1": {"shas": {"abcdef0" + "0" * 33}}}
    flagged, _ = jotarium.find_unattended([_item("Q-1")], [], [], landed, proven=proven)
    assert flagged[0]["class"] == "review"
    assert flagged[0]["action"] == jotarium.REVIEW_ACTION


def test_proof_does_not_cross_refs() -> None:
    landed = [{"sha": FULL_SHA, "subject": "Q-1: merge work", "refs": {"Q-1"}}]
    proven = {"Q-2": {"shas": {FULL_SHA}}}
    flagged, _ = jotarium.find_unattended([_item("Q-1")], [], [], landed, proven=proven)
    assert flagged[0]["class"] == "review"


def test_a_landed_subject_match_without_proof_is_ambiguous_review() -> None:
    landed = [{"sha": "abc1234", "subject": "Q-1: red test for the parser", "refs": {"Q-1"}}]
    flagged, _ = jotarium.find_unattended([_item("Q-1")], [], [], landed)
    assert [row["ref"] for row in flagged] == ["Q-1"]
    assert flagged[0]["class"] == "review"
    assert flagged[0]["action"] == jotarium.REVIEW_ACTION
    assert flagged[0]["action"] != jotarium.LANDED_ACTION


def test_a_revert_commit_is_activity_not_completion_proof() -> None:
    landed = [{"sha": "abc1234", "subject": "Revert Q-1: broken migration", "refs": {"Q-1"}}]
    tasks = [{"id": "work-q-1", "title": "Q-1 work", "status": "done", "jotarium": "Q-1"}]
    flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed)
    assert flagged[0]["class"] == "review"


def test_an_open_or_failed_ledger_task_is_not_completion_proof() -> None:
    landed = [{"sha": "abc1234", "subject": "Q-1: work", "refs": {"Q-1"}}]
    for status in ("open", "in_progress", "failed"):
        tasks = [{"id": "work-q-1", "title": "Q-1 work", "status": status, "jotarium": "Q-1"}]
        flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed)
        assert flagged[0]["class"] == "review", status


def test_a_done_task_for_a_different_ref_is_not_proof() -> None:
    landed = [{"sha": "abc1234", "subject": "Q-1: work", "refs": {"Q-1"}}]
    tasks = [{"id": "work-q-2", "title": "Q-2 work", "status": "done", "jotarium": "Q-2"}]
    flagged, _ = jotarium.find_unattended([_item("Q-1")], tasks, [], landed)
    assert flagged[0]["class"] == "review"


def _done_item(ref: str = "Q-800", **overrides: Any) -> dict[str, Any]:
    item = _item(ref, "done")
    item.update(overrides)
    return item


def test_a_done_task_left_at_default_effort_is_flagged() -> None:
    flagged, _ = jotarium.find_unattended([_done_item()], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-800"]
    assert flagged[0]["class"] == "effort_default"
    assert flagged[0]["action"] == jotarium.EFFORT_ACTION
    assert set(flagged[0]["missing"]) == {"duration", "complexity", "impact"}


def test_a_done_task_with_honest_effort_is_not_flagged() -> None:
    item = _done_item(duration="dayPlus", complexity="complex", impact="major", questType="work")
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert flagged == []


def test_explicit_schema_defaults_count_as_left_at_default() -> None:
    # The server auto-fills short/normal/normal at creation when nothing is
    # estimated, so explicit default values are no evidence of estimation.
    item = _done_item(duration="short", complexity="normal", impact="normal", questType="work")
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert [row["ref"] for row in flagged] == ["Q-800"]
    assert flagged[0]["class"] == "effort_default"


def test_one_non_default_field_is_evidence_of_estimation() -> None:
    # A single non-default value proves someone estimated the item; normal is
    # the honest value for typical work, so the item is not flagged.
    for overrides in ({"duration": "dayPlus"}, {"complexity": "complex"}, {"impact": "minor"}):
        item = _done_item(questType="work", **overrides)
        flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
        assert flagged == [], overrides


def test_done_projects_and_features_are_not_effort_flagged() -> None:
    rows = [_done_item("P-800"), _done_item("F-800")]
    flagged, _ = jotarium.find_unattended(rows, [], [], now=NOW)
    assert flagged == []


def test_an_open_item_at_default_effort_is_not_effort_flagged() -> None:
    item = _item("Q-802", "in_progress")
    item["children"] = {"open": 1, "done": 0}
    flagged, _ = jotarium.find_unattended([item], [], [], now=NOW)
    assert all(row.get("class") != "effort_default" for row in flagged)


def test_the_audit_groups_flags_by_class(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        _done_item("Q-800"),  # effort default
        _item("Q-642"),       # landed, proof-backed
    ]
    tasks = [{"id": "work-q-642", "title": "Q-642 work", "status": "done", "jotarium": "Q-642"}]

    class _Client(_ItemClient):
        pass

    _patch_team(monkeypatch, [], tasks)
    monkeypatch.setattr(jotarium, "landed_commits", lambda cwd=None: [
        {"sha": "abc1234", "date": "2026-12-21T10:00:00+00:00",
         "subject": "Q-642: merge work", "refs": {"Q-642"}}])
    monkeypatch.setattr(jotarium, "task_proofs", lambda *_args, **_kwargs: {
        "Q-642": {"shas": {"abc1234"}}})
    monkeypatch.setattr(jotarium, "reverted_shas", lambda *_args, **_kwargs: set())
    result = jotarium.audit(_Client(rows))
    assert result["groups"]["proof_close"] == ["Q-642"]
    assert result["groups"]["effort_default"] == ["Q-800"]


def _checkpoint_text(committed: list[str], task_id: str = "work-q-1", rev: int = 3) -> str:
    return "\n".join([
        f"# Checkpoint: {task_id}",
        "",
        f"ledger_rev: {rev}",
        "",
        "### git status --porcelain",
        "",
        "### committed (base..HEAD)",
        *committed,
        "",
        "### git diff --stat",
        "",
    ])


def _resolve_from(commits: dict[str, str]):
    """A fake resolver: short token -> full sha when hex and known, else None."""
    def resolve(token: str) -> str | None:
        return commits.get(token)
    return resolve


def _done_task(rev: int = 3, ref: str = "Q-1") -> dict[str, Any]:
    return {"id": "work-q-1", "status": "done", "jotarium": ref, "rev": rev}


def test_task_proofs_resolve_checkpoint_hashes_to_exact_commits(tmp_path: Path) -> None:
    full = "abc1234" + "0" * 33
    (tmp_path / "work-q-1.md").write_text(
        _checkpoint_text(["abc1234 Q-1: merge work"]), encoding="utf-8")
    resolve = _resolve_from({"abc1234": full})
    proven = jotarium.task_proofs([_done_task()], tmp_path, resolve=resolve)
    assert proven["Q-1"]["shas"] == {full}
    assert "subjects" not in proven["Q-1"]


def test_task_proofs_ignore_malformed_short_and_unresolvable_tokens(tmp_path: Path) -> None:
    (tmp_path / "work-q-1.md").write_text(
        _checkpoint_text(["zzzzzz not hex at all", "ab too short", "deadbeef unresolved"]),
        encoding="utf-8")
    # deadbeef is valid hex but the resolver cannot unambiguously resolve it.
    resolve = _resolve_from({})
    proven = jotarium.task_proofs([_done_task()], tmp_path, resolve=resolve)
    assert proven == {}


def test_a_stale_checkpoint_revision_is_not_proof(tmp_path: Path) -> None:
    full = "abc1234" + "0" * 33
    (tmp_path / "work-q-1.md").write_text(
        _checkpoint_text(["abc1234 Q-1: merge work"], rev=3), encoding="utf-8")
    resolve = _resolve_from({"abc1234": full})
    # The task moved on to rev 4 after the close: the checkpoint is stale.
    assert jotarium.task_proofs([_done_task(rev=4)], tmp_path, resolve=resolve) == {}
    assert "shas" in jotarium.task_proofs([_done_task(rev=3)], tmp_path, resolve=resolve)["Q-1"]


def test_a_checkpoint_for_another_task_identity_is_not_proof(tmp_path: Path) -> None:
    full = "abc1234" + "0" * 33
    (tmp_path / "work-q-1.md").write_text(
        _checkpoint_text(["abc1234 Q-1: merge work"], task_id="work-other"), encoding="utf-8")
    resolve = _resolve_from({"abc1234": full})
    assert jotarium.task_proofs([_done_task()], tmp_path, resolve=resolve) == {}


def test_task_proofs_ignore_title_only_refs(tmp_path: Path) -> None:
    full = "abc1234" + "0" * 33
    (tmp_path / "work-x.md").write_text(_checkpoint_text(["abc1234 work"], task_id="work-x"), encoding="utf-8")
    tasks = [{"id": "work-x", "status": "done", "title": "Q-1 work, no jotarium field", "rev": 3}]
    resolve = _resolve_from({"abc1234": full})
    assert jotarium.task_proofs(tasks, tmp_path, resolve=resolve) == {}


def test_task_proofs_refuse_an_unscoped_task_id(tmp_path: Path) -> None:
    tasks = [{"id": "../escape", "status": "done", "jotarium": "Q-1", "rev": 3}]
    resolve = _resolve_from({"abc1234": "abc1234" + "0" * 33})
    assert jotarium.task_proofs(tasks, tmp_path, resolve=resolve) == {}


def test_task_proofs_without_a_checkpoint_file_is_empty(tmp_path: Path) -> None:
    resolve = _resolve_from({"abc1234": "abc1234" + "0" * 33})
    assert jotarium.task_proofs([_done_task()], tmp_path, resolve=resolve) == {}
    assert jotarium.task_proofs([_done_task()], None, resolve=resolve) == {}


def test_task_proofs_skip_open_tasks(tmp_path: Path) -> None:
    (tmp_path / "work-q-1.md").write_text(
        _checkpoint_text(["abc1234 Q-1: merge work"]), encoding="utf-8")
    resolve = _resolve_from({"abc1234": "abc1234" + "0" * 33})
    open_task = [{"id": "work-q-1", "status": "in_progress", "jotarium": "Q-1", "rev": 3}]
    assert jotarium.task_proofs(open_task, tmp_path, resolve=resolve) == {}


def test_end_to_end_proof_through_a_real_repo_and_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _fixture_repo(tmp_path, "Q-642: merge work")
    completed = subprocess.run(["git", "log", "-1", "--format=%H"], cwd=repo,
                               capture_output=True, text=True, check=True)
    full_sha = completed.stdout.strip()
    short_sha = full_sha[:7]
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    (checkpoints / "work-q-642.md").write_text(
        "# Checkpoint: work-q-642\n\nledger_rev: 3\n\n### committed (base..HEAD)\n"
        f"{short_sha} Q-642: merge work\n\n### git diff --stat\n",
        encoding="utf-8")
    rows = [_item("Q-642")]
    tasks = [{"id": "work-q-642", "status": "done", "jotarium": "Q-642", "rev": 3}]
    _patch_team(monkeypatch, [], tasks)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)

    class FakeLedger:
        repo_root = tmp_path
        def list_tasks(self) -> list[dict]:
            return tasks
    monkeypatch.setattr(ledger, "default_ledger", lambda: FakeLedger())
    # Point the checkpoints dir resolution at our fixture: audit derives it
    # from repo_root, so place it where audit looks.
    hx_dir = tmp_path / ".hx"
    (hx_dir / "checkpoints").mkdir(parents=True, exist_ok=True)
    (hx_dir / "checkpoints" / "work-q-642.md").write_text(
        "# Checkpoint: work-q-642\n\nledger_rev: 3\n\n### committed (base..HEAD)\n"
        f"{short_sha} Q-642: merge work\n\n### git diff --stat\n",
        encoding="utf-8")

    monkeypatch.setattr(jotarium, "reverted_shas", lambda *_args, **_kwargs: set())
    result = jotarium.audit(_ItemClient(rows))
    proof_rows = [row for row in result["flagged"] if row.get("class") == "proof_close"]
    assert [row["ref"] for row in proof_rows] == ["Q-642"]
    assert proof_rows[0]["commit"]["sha"] == full_sha
    assert len(proof_rows[0]["commit"]["sha"]) == 40


# ------------------------------------------------------- proof hardening fixtures (F1/F2)
# NOTE: written fixtures-first per brief; NOT yet executed in a compliant locked
# environment on this machine (canonical venv pre-exists; reuse/delete prohibited).


def test_f1_preexisting_live_worker_does_not_suppress_stale_followup():
    """A worker continuously live since BEFORE the send-back is not post-direction
    evidence; without independent proof of post-direction activity the item must
    flag at the 30m wall."""
    item = {
        "ref": "Q-1", "kind": "task", "status": "in_progress", "title": "x",
        "assignee": "agent:sol2",
        "acceptance": {"status": "rejected", "decidedAt": "2026-12-22T10:00:00Z", "revision": 3},
    }
    live = [{"name": "sol2", "role": "sol2"}]  # no timestamp evidence at all
    now = datetime(2026, 12, 22, 10, 45, tzinfo=timezone.utc)
    flagged, _covered = find_unattended([item], [], live, now=now)
    assert any(row["class"] == "stale_followup" for row in flagged), flagged


def test_f1_worker_with_post_direction_timestamp_covers():
    """Demonstrable post-direction evidence (session created after the send-back)
    still counts as coverage."""
    item = {
        "ref": "Q-1", "kind": "task", "status": "in_progress", "title": "x",
        "assignee": "agent:sol2",
        "acceptance": {"status": "rejected", "decidedAt": "2026-12-22T10:00:00Z", "revision": 3},
    }
    after_ms = int(datetime(2026, 12, 22, 10, 30, tzinfo=timezone.utc).timestamp() * 1000)
    live = [{"name": "sol2", "role": "sol2", "created_ms": after_ms}]
    now = datetime(2026, 12, 22, 10, 45, tzinfo=timezone.utc)
    flagged, covered = find_unattended([item], [], live, now=now)
    assert not any(row["class"] == "stale_followup" for row in flagged)
    assert any("live worker" in str(row.get("by")) for row in covered)


def test_f1_worker_with_pre_direction_timestamp_does_not_cover():
    item = {
        "ref": "Q-1", "kind": "task", "status": "in_progress", "title": "x",
        "assignee": "agent:sol2",
        "acceptance": {"status": "rejected", "decidedAt": "2026-12-22T10:00:00Z", "revision": 3},
    }
    before_ms = int(datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)
    live = [{"name": "sol2", "role": "sol2", "created_ms": before_ms}]
    now = datetime(2026, 12, 22, 10, 45, tzinfo=timezone.utc)
    flagged, _covered = find_unattended([item], [], live, now=now)
    assert any(row["class"] == "stale_followup" for row in flagged), flagged


def test_f2_revert_metadata_invalidates_proof_close():
    """A later mainline commit whose body carries `This reverts commit <sha>`
    invalidates proof for that sha even when its subject never names the ref."""
    sha_work = "9f4e" + "0" * 36
    commit = {"sha": sha_work, "subject": "Q-1 pace gate", "date": "2026-12-22"}
    proven = {"Q-1": {"shas": {sha_work}}}
    reverted = {sha_work}
    assert _proof_for("Q-1", commit, proven, reverted=reverted) is False


def test_f2_unreverted_proof_still_closes():
    sha_work = "9f4e" + "0" * 36
    commit = {"sha": sha_work, "subject": "Q-1 pace gate", "date": "2026-12-22"}
    proven = {"Q-1": {"shas": {sha_work}}}
    assert _proof_for("Q-1", commit, proven, reverted=set()) is True


def test_f2_degraded_scan_never_claims_closure():
    """Unavailable/unreliable revert history is degraded: reverted=None means the
    scan could not run, so no closure is claimed — review, never proof_close."""
    sha_work = "9f4e" + "0" * 36
    commit = {"sha": sha_work, "subject": "Q-1 pace gate", "date": "2026-12-22"}
    proven = {"Q-1": {"shas": {sha_work}}}
    assert _proof_for("Q-1", commit, proven, reverted=None) is False


def test_f2_revert_of_other_commit_does_not_invalidate():
    sha_work = "9f4e" + "0" * 36
    sha_other = "aa11" + "0" * 36
    commit = {"sha": sha_work, "subject": "Q-1 pace gate", "date": "2026-12-22"}
    proven = {"Q-1": {"shas": {sha_work}}}
    assert _proof_for("Q-1", commit, proven, reverted={sha_other}) is True
