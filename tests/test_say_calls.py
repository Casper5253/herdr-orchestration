"""Exercise the CLI through the hc process boundary, including the original session receipt."""
import json
from pathlib import Path

import pytest

from hx import host, seat_memory
from hx.__main__ import main
from test_host_hc import _outbox, _terminal, fake  # noqa: F401
from test_q2018_busy_codex import BODY, SID, TEXT


@pytest.fixture
def seats(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("HX_POLICY_PATH", str(Path(__file__).parents[1] / "policy.json"))
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(seat_memory, "_snapshot", lambda: {})
    monkeypatch.setattr(seat_memory.usage, "free_memory_gb", lambda: 8)
    fake.terminals["t1"]["labels"]["role"] = "lead"
    fake.terminals["t7"].update(name="dev-sol-orch", labels={"team": "dev", "role": "sol-orch"}, turn=1)
    for i in range(13):
        fake.add(_terminal(f"t3{i}", team="dev", role=f"worker-{i}", app="codex", state="idle", pid=100 + i))
    binding = tmp_path / "state" / "hc-bindings" / "t7.json"
    binding.parent.mkdir(parents=True)
    binding.write_text(json.dumps(dict(v=2, terminal="t7", provider="codex", provider_pid=11,
                                       terminal_created_ms=fake.terminals["t7"]["created_ms"], session_id=SID)))
    log = tmp_path / "sessions" / f"rollout-2026-12-19T12-00-00-{SID}.jsonl"
    log.parent.mkdir()
    log.write_text(json.dumps(dict(type="session_meta", payload=dict(id=SID))) + "\n")

    def run(argv, **kwargs):
        reply = fake.run(argv, **kwargs)
        if argv[1] == "send" and not fake.advance:
            draft = f'› <hc from="t1 dev-lead">{argv[3]}</hc>\n\n  gpt-5.2-codex high · 91% context left'
            fake.read_payload = {"how": "screen", "complete": True, "text": draft}
        elif argv[1] in {"send", "keys"}:
            wire = f'<hc from="t1 dev-lead">{fake.sent[-1][1]}</hc>'
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message", message=wire))) + "\n")
        return reply

    monkeypatch.setattr(host.subprocess, "run", run)
    return fake


@pytest.mark.parametrize("status,staged", [("idle", False), ("working", False), ("idle", True)])
def test_plain_say_call_budget(seats, tmp_path, status, staged):
    seats.terminals["t7"]["status"]["state"] = status
    seats.advance = not staged
    assert main(["say", "sol-orch", BODY]) == 0
    assert seats.sent == [("t7", TEXT)]
    assert seats.keys == ([["hc", "keys", "t7", "enter"]] if staged else [])
    path, = _outbox(tmp_path, "dev__lead")
    row = json.loads(path.read_text(encoding="utf-8"))
    assert row["delivered"] and row["receipt"] == ("submitted" if status == "idle" else "steered")
    assert row["session_id"] == SID and row["text"] == TEXT
    assert len(seats.runs) <= 12
    assert all(call[2] in {"t1", "t7"} for call in seats.runs if call[1] == "get")


@pytest.mark.parametrize("fault", [
    "sender", "duplicate", "unrelated-duplicate", "late-duplicate", "finished", "session", "draft",
])
def test_reduced_say_still_refuses(seats, tmp_path, monkeypatch, fault):
    if fault == "sender":
        monkeypatch.setattr(host, "_process_parents", lambda: {})
    elif fault in {"duplicate", "unrelated-duplicate"}:
        seats.terminals["t30"]["labels"]["role"] = "sol-orch" if fault == "duplicate" else "worker-1"
    elif fault == "draft":
        seats.read_payload = {"how": "screen", "complete": True,
                              "text": "› my unfinished thought\n\n  gpt-5.2-codex high · 91% context left"}
    else:
        original = host.subprocess.run

        def change(argv, **kwargs):
            result = original(argv, **kwargs)
            if argv[1] == "read":
                if fault == "late-duplicate":
                    seats.terminals["t30"]["labels"]["role"] = "sol-orch"
                elif fault == "finished":
                    seats.terminals["t7"]["state"] = "finished"
                else:
                    path = tmp_path / "state" / "hc-bindings" / "t7.json"
                    path.write_text(path.read_text().replace(SID, "new-session"))
            return result

        monkeypatch.setattr(host.subprocess, "run", change)
    assert main(["say", "sol-orch", BODY]) == 1
    assert not seats.sent and not seats.keys


@pytest.mark.parametrize("fault", ["wrong-id", "missing-labels", "repeated-address", "error"])
def test_broken_listing_cannot_authorize_transport(seats, monkeypatch, fault):
    original = host.subprocess.run

    def corrupt(argv, **kwargs):
        result = original(argv, **kwargs)
        if argv[1] == "connect":
            reply = json.loads(result.stdout)
            rows = reply["result"]["terminals"]
            if fault == "wrong-id":
                reply["id"] = 2
            elif fault == "missing-labels":
                rows[-1].pop("labels")
            elif fault == "repeated-address":
                rows[-1]["address"] = rows[0]["address"]
            else:
                reply["error"] = {"code": -32603}
            result.stdout = json.dumps(reply)
        return result

    monkeypatch.setattr(host.subprocess, "run", corrupt)
    assert main(["say", "sol-orch", BODY]) == 1
    assert not seats.sent and not seats.keys
