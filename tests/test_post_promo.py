
from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path

import pytest

from hx import devin, doctor, pace, route as route_pkg, usage
from hx.route import route
from test_route_devin import _make_usage, _task

FUTURE = dt.datetime(2026, 12, 11, 0, 0, tzinfo=dt.timezone.utc)
KINDS = ("routine", "investigate", "feature", "debug", "refactor", "test")


@pytest.fixture
def policy() -> dict:
    return usage.load_policy(Path(__file__).parent / "fixtures" / "post-promo-policy.json")


@pytest.mark.parametrize("kind", KINDS)
def test_after_promo_implementation_routes_to_opencode(
    policy: dict, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(route_pkg, "_now", lambda: FUTURE)

    result = route(_task(kind=kind), _make_usage(), policy)

    assert result["worker"] == "opencode"
    assert result["model"] == "deepseek-v4.1-flash"
    assert result["method"] != "ocrun-devin"
    assert "devin" not in result["worker"]


def test_devin_ocrun_admission_is_refused_after_promo(
    policy: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(devin, "_utcnow", lambda: FUTURE)

    failure = devin.preflight(policy, "swe-2-1-xhigh", models_lister=lambda _: ({}, None))

    assert failure is not None
    assert failure["kind"] == "policy"
    assert "promotion ended" in failure["reason"]


def test_review_after_promo_uses_codex_then_its_fallback(
    policy: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route_pkg, "_now", lambda: FUTURE)

    codex = route(_task(kind="review"), _make_usage(), policy)
    assert codex["worker"] == "codex"

    exhausted = _make_usage()
    exhausted["codex"]["rate_limits"]["primary"]["used_percent"] = 100.0
    exhausted["codex"]["rate_limits"]["secondary"]["used_percent"] = 100.0
    fallback = route(_task(kind="review"), exhausted, policy)
    assert fallback["worker"] == "claude"
    assert codex["worker"] != "devin" and fallback["worker"] != "devin"


class FakeHost:
    def own(self) -> dict:
        return {
            "name": "dev-lead",
            "role": "lead",
            "kind": "claude",
            "status": "idle",
            "session_id": "s",
        }

    def team(self, prefix: str) -> dict:
        return {
            "dev-lead": self.own(),
            "dev-codex": {
                "name": "dev-codex",
                "role": "codex",
                "kind": "codex",
                "status": "idle",
                "session_id": "s",
            },
            "dev-opencode": {
                "name": "dev-opencode",
                "role": "opencode",
                "kind": "opencode",
                "status": "idle",
                "session_id": "s",
            },
        }


def test_pace_usage_and_ready_after_promo_do_not_require_devin(
    policy: dict,
) -> None:
    block = devin.usage(policy, now=FUTURE, agents=[])
    assert block["status"] == "disabled"
    assert "promotion ended" in block["reason"]

    report = pace.build({"devin": block}, policy, FUTURE)
    assert "no free promotion" in report["pools"]["devin"]["reason"]

    verdict = doctor.ready(policy, {}, FakeHost(), now=FUTURE)
    assert not any("devin" in item for item in verdict["missing"]), verdict


BEFORE = dt.datetime(2026, 12, 10, 9, 59, 59, tzinfo=dt.timezone.utc)


def _refused_policy(policy: dict, case: str) -> dict:
    changed = copy.deepcopy(policy)
    if case == "disabled":
        changed["devin"]["enabled"] = False
    elif case == "missing":
        del changed["devin"]["promo"]["ends_at"]
    elif case == "invalid":
        changed["devin"]["promo"]["ends_at"] = "invalid"
    elif case == "timezone_missing":
        changed["devin"]["promo"]["ends_at"] = "2099-11-30T10:00:00"
    elif case != "expired":
        raise AssertionError(case)
    return changed


@pytest.mark.parametrize("balance", ["shipped", "custom-order"])
@pytest.mark.parametrize(
    "case,moment",
    [
        ("disabled", BEFORE),
        ("missing", BEFORE),
        ("invalid", BEFORE),
        ("timezone_missing", BEFORE),
        ("expired", FUTURE),
    ],
)
def test_stale_available_snapshot_never_routes_to_a_refused_devin(
    policy: dict,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    moment: dt.datetime,
    balance: str,
) -> None:
    changed = _refused_policy(policy, case)
    if balance == "custom-order":
        changed.pop("routing_balance", None)
        changed["routing_order"] = ["devin", "opencode"]
    monkeypatch.setattr(route_pkg, "_now", lambda: moment)

    result = route(_task(kind="feature"), _make_usage(), changed)

    assert result["worker"] == "opencode"
    assert result["method"] != "ocrun-devin"


def test_pace_does_not_call_an_explicitly_disabled_devin_free(policy: dict) -> None:
    changed = _refused_policy(policy, "disabled")
    block = devin.usage(changed, now=BEFORE, agents=[])

    report = pace.build({"devin": block}, changed, BEFORE)

    assert report["pools"]["devin"]["status"] == "on_pace"
    assert "no free promotion" in report["pools"]["devin"]["reason"]


def test_ready_does_not_require_an_explicitly_disabled_devin(policy: dict) -> None:
    changed = _refused_policy(policy, "disabled")

    verdict = doctor.ready(changed, {}, FakeHost(), now=BEFORE)

    assert not any("devin" in item for item in verdict["missing"]), verdict
