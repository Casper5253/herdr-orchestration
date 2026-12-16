from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from hx import devin as devin_mod
from hx import ocrun

MODEL = "swe-2-1-xhigh"
BEFORE_PREVIEW_END = datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.timezone.utc)
AT_PREVIEW_END = datetime.datetime(2027, 1, 4, 0, 0, tzinfo=datetime.timezone.utc)
AFTER_PREVIEW_END = datetime.datetime(2027, 1, 5, 0, 0, tzinfo=datetime.timezone.utc)


@pytest.fixture(autouse=True)
def synthetic_herdr_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hx.usage.live_members", lambda: [])


def _policy(tmp_path: Path, **cloud_overrides) -> dict:
    bin_path = tmp_path / "devin.exe"
    if not bin_path.exists():
        bin_path.write_text("dummy", encoding="utf-8")
    config = tmp_path / "worker.config.json"
    if not config.exists():
        config.write_text("{}", encoding="utf-8")
    cloud = {
        "enabled": True,
        "max_concurrent": 4,
        "preview_ends_at": "2027-01-04T00:00:00+00:00",
        "allow_metered": False,
    }
    cloud.update(cloud_overrides)
    return {
        "devin": {
            "enabled": True,
            "bin": str(bin_path),
            "worker_config": str(config),
            "kinds": list(devin_mod.DEFAULT_KINDS),
            "models": dict(devin_mod.DEFAULT_MODELS),
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "permission_mode": "accept-edits",
            "max_concurrent": 2,
            "cloud": cloud,
            "promo": {"ends_at": "2027-12-31T00:00:00Z"},
        }
    }


def test_policy_json_has_devin_cloud_block_and_keeps_local_promo() -> None:
    policy = json.loads((Path(__file__).resolve().parent.parent / "policy.json").read_text(encoding="utf-8"))
    assert policy["devin"]["cloud"] == {
        "enabled": True,
        "max_concurrent": 4,
        "preview_ends_at": "2027-01-04T00:00:00+00:00",
        "allow_metered": False,
    }
    assert policy["devin"]["promo"]["ends_at"] == "2027-12-31T00:00:00Z"


def test_build_cloud_command_and_wrapped_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(devin_mod, "_utcnow", lambda: BEFORE_PREVIEW_END)
    policy = _policy(tmp_path)
    calls: list[dict] = []

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        out = (
            "Working...\n"
            "CLOUD-RESULT branch=cloud/T-42 commit=abc1234 acus=0 session=devin-sess-1\n"
            "12 passed in 0.40s\n"
        )
        return 0, out, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    routing_log = tmp_path / "routing.jsonl"

    result = ocrun.run(
        "Fix the parser bug.",
        MODEL,
        cwd=tmp_path,
        timeout=30.0,
        title="Parser Bug!",
        routing_log=routing_log,
        task_id="T-42",
        decision_id="dec-9",
        worker="devin",
        policy=policy,
        cloud=True,
        repo="herdr-orchestration",
    )

    assert result["ok"] is True, result["failure"]
    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    assert cmd[:5] == [policy["devin"]["bin"], "--cloud", "--model", MODEL, "-p"]
    wrapped = cmd[5]
    assert wrapped.startswith("Fix the parser bug.")
    assert "~/repos/herdr-orchestration" in wrapped
    assert "origin/main" in wrapped
    assert "cloud/T-42" in wrapped
    assert "never touch main" in wrapped.lower()
    assert "never open a pr" in wrapped.lower()
    assert "CLOUD-RESULT branch=<name> commit=<sha>" in wrapped
    assert "devin_session_insights" in wrapped


def test_main_cli_cloud_flags_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(devin_mod, "_utcnow", lambda: BEFORE_PREVIEW_END)
    policy = _policy(tmp_path)
    monkeypatch.setattr("hx.usage.load_policy", lambda: policy)
    monkeypatch.setattr(
        ocrun,
        "execute",
        lambda cmd, cwd, timeout, env=None: (
            0,
            "CLOUD-RESULT branch=cloud/my-title commit=deadbeef acus=0 session=ses-99\n3 passed in 0.1s\n",
            "",
            False,
            True,
        ),
    )

    code = ocrun.main(
        [
            "--worker",
            "devin",
            "--cloud",
            "--repo",
            "herdr-orchestration",
            "--model",
            MODEL,
            "--cwd",
            str(tmp_path),
            "--title",
            "my title",
            "Do the cloud task",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["route"] == "ocrun-devin-cloud"
    assert payload["branch"] == "cloud/my-title"
    assert payload["commit"] == "deadbeef"
    assert payload["acus"] == 0.0
    assert payload["session_id"] == "ses-99"

    with pytest.raises(SystemExit):
        ocrun.main(["--worker", "opencode", "--cloud", "--repo", "r", "--model", MODEL, "hi"])
    with pytest.raises(SystemExit):
        ocrun.main(["--worker", "devin", "--cloud", "--model", MODEL, "hi"])


def test_cloud_cap_is_independent_of_local_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(devin_mod, "_utcnow", lambda: BEFORE_PREVIEW_END)
    policy = _policy(tmp_path, max_concurrent=4)

    # Fill all 2 local slots (and simulate a live local Devin pane).
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    local_slot_0 = devin_mod.acquire_slot(2, 600, devin_mod.new_slot_info(tmp_path, "l0", MODEL), now=BEFORE_PREVIEW_END)
    local_slot_1 = devin_mod.acquire_slot(2, 600, devin_mod.new_slot_info(tmp_path, "l1", MODEL), now=BEFORE_PREVIEW_END)
    assert local_slot_0 is not None and local_slot_1 is not None
    assert devin_mod.acquire_slot(2, 600, devin_mod.new_slot_info(tmp_path, "l2", MODEL), now=BEFORE_PREVIEW_END) is None

    # Even with local cap full AND live local panes, 4 cloud slots succeed and the 5th is refused.
    monkeypatch.setattr(
        "hx.usage.live_members",
        lambda: [{"name": "hx-devin", "kind": "devin", "status": "working", "cwd": str(tmp_path)}],
    )
    cloud_slots = [
        devin_mod.acquire_cloud_slot(4, 600, devin_mod.new_slot_info(tmp_path, f"c{i}", MODEL), now=BEFORE_PREVIEW_END)
        for i in range(4)
    ]
    assert all(slot is not None for slot in cloud_slots)
    assert devin_mod.acquire_cloud_slot(4, 600, devin_mod.new_slot_info(tmp_path, "c4", MODEL), now=BEFORE_PREVIEW_END) is None

    # A 5th cloud run through run_devin_cloud is refused with busy (without invoking devin).
    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fail_if_called)
    busy_res = ocrun.run_devin_cloud(
        "brief",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="c-overflow",
        routing_log=tmp_path / "routing.jsonl",
        policy=policy,
        now=BEFORE_PREVIEW_END,
    )
    assert busy_res["ok"] is False
    assert busy_res["failure"]["kind"] == "busy"
    assert called is False

    # Releasing local slots while all 4 cloud slots remain held still allows acquiring a local slot.
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    devin_mod.release_slot(local_slot_0)
    devin_mod.release_slot(local_slot_1)
    assert devin_mod.acquire_slot(2, 600, devin_mod.new_slot_info(tmp_path, "l3", MODEL), now=BEFORE_PREVIEW_END) is not None


def test_parse_cloud_result_well_formed_missing_and_unknown() -> None:
    parsed = devin_mod.parse_cloud_result(
        "intro\n"
        "CLOUD-RESULT branch=cloud/feat-1 commit=1234abcd acus=0 session=devin-42\n"
        "5 passed in 0.22s\n"
        "0 warnings\n"
    )
    assert parsed == {
        "branch": "cloud/feat-1",
        "commit": "1234abcd",
        "acus": 0.0,
        "acus_raw": "0",
        "session_id": "devin-42",
        "test_summary": "5 passed in 0.22s\n0 warnings",
    }

    assert devin_mod.parse_cloud_result("no marker here\nall done") is None

    unknown = devin_mod.parse_cloud_result(
        "CLOUD-RESULT branch=cloud/feat-2 commit=9999aaaa acus=unknown session=unknown\n2 passed\n"
    )
    assert unknown is not None
    assert unknown["acus"] is None
    assert unknown["session_id"] is None
    assert unknown["test_summary"] == "2 passed"


def test_cloud_run_missing_result_and_unknown_acus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    policy = _policy(tmp_path)
    routing_log = tmp_path / "routing.jsonl"

    # Missing CLOUD-RESULT fails with kind=tool and logs route=ocrun-devin-cloud.
    monkeypatch.setattr(ocrun, "execute", lambda cmd, cwd, timeout, env=None: (0, "finished without marker", "", False, True))
    missing_res = ocrun.run_devin_cloud(
        "brief",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="missing",
        routing_log=routing_log,
        policy=policy,
        now=BEFORE_PREVIEW_END,
    )
    assert missing_res["ok"] is False
    assert missing_res["failure"]["kind"] == "tool"
    assert missing_res["route"] == "ocrun-devin-cloud"
    assert "warning" not in missing_res

    # acus=unknown succeeds without warning and does not block subsequent runs.
    monkeypatch.setattr(
        ocrun,
        "execute",
        lambda cmd, cwd, timeout, env=None: (
            0,
            "CLOUD-RESULT branch=cloud/u1 commit=aaaa1111 acus=unknown session=unknown\n4 passed\n",
            "",
            False,
            True,
        ),
    )
    unk_res = ocrun.run_devin_cloud(
        "brief",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="u1",
        routing_log=routing_log,
        policy=policy,
        now=BEFORE_PREVIEW_END,
    )
    assert unk_res["ok"] is True
    assert unk_res["acus"] is None
    assert unk_res["session_id"] is None
    assert "warning" not in unk_res
    assert devin_mod.read_cloud_metered() is None

    entries = [json.loads(line) for line in routing_log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 2
    assert all(e["route"] == "ocrun-devin-cloud" and e["worker"] == "devin" and e["provider"] == "devin" for e in entries)
    assert entries[1]["branch"] == "cloud/u1"
    assert entries[1]["commit"] == "aaaa1111"
    assert entries[1]["acus"] is None


def test_metered_acus_warns_and_blocks_next_run_until_allow_metered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    policy = _policy(tmp_path, allow_metered=False)
    routing_log = tmp_path / "routing.jsonl"

    monkeypatch.setattr(
        ocrun,
        "execute",
        lambda cmd, cwd, timeout, env=None: (
            0,
            "CLOUD-RESULT branch=cloud/m1 commit=beef0001 acus=0.35 session=devin-m1\n7 passed\n",
            "",
            False,
            True,
        ),
    )
    first = ocrun.run_devin_cloud(
        "brief",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="m1",
        routing_log=routing_log,
        policy=policy,
        now=BEFORE_PREVIEW_END,
    )
    assert first["ok"] is True
    assert first["acus"] == 0.35
    assert "warning" in first
    assert "0.35" in first["warning"]

    entry = json.loads(routing_log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["route"] == "ocrun-devin-cloud"
    assert entry["acus"] == 0.35
    assert "warning" in entry

    # Next cloud run is refused while allow_metered is False.
    called = False

    def should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", should_not_run)
    blocked = ocrun.run_devin_cloud(
        "brief 2",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="m2",
        routing_log=routing_log,
        policy=policy,
        now=BEFORE_PREVIEW_END,
    )
    assert blocked["ok"] is False
    assert blocked["failure"]["kind"] == "policy"
    assert "allow_metered" in blocked["failure"]["reason"]
    assert called is False

    # Setting policy devin.cloud.allow_metered=True unblocks new cloud runs.
    monkeypatch.setattr(
        ocrun,
        "execute",
        lambda cmd, cwd, timeout, env=None: (
            0,
            "CLOUD-RESULT branch=cloud/m3 commit=beef0003 acus=0.1 session=devin-m3\n7 passed\n",
            "",
            False,
            True,
        ),
    )
    unblocked = ocrun.run_devin_cloud(
        "brief 3",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="m3",
        routing_log=routing_log,
        policy=_policy(tmp_path, allow_metered=True),
        now=BEFORE_PREVIEW_END,
    )
    assert unblocked["ok"] is True
    assert "warning" in unblocked


@pytest.mark.parametrize("when", [AT_PREVIEW_END, AFTER_PREVIEW_END])
def test_cloud_refused_after_preview_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: datetime.datetime
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    policy = _policy(tmp_path)
    called = False

    def should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", should_not_run)
    res = ocrun.run_devin_cloud(
        "brief",
        MODEL,
        repo="herdr-orchestration",
        cwd=tmp_path,
        title="expired",
        routing_log=tmp_path / "routing.jsonl",
        policy=policy,
        now=when,
    )
    assert res["ok"] is False
    assert res["failure"]["kind"] == "policy"
    assert "preview ended" in res["failure"]["reason"].lower()
    assert called is False

    # Local SWE-2.1 promo remains active on that date.
    assert devin_mod.promo_status(policy, now=when)["active"] is True
