"""After the free SWE-2.1 promotion ends, hx routes away from Devin."""

from __future__ import annotations

import datetime as dt

import pytest

from hx import devin, doctor, pace, route as route_pkg, usage
from hx.route import route
from test_route_devin import _make_usage, _task

FUTURE = dt.datetime(2026, 12, 11, 0, 0, tzinfo=dt.timezone.utc)
KINDS = ("routine", "investigate", "feature", "debug", "refactor", "test")


@pytest.fixture
def policy() -> dict:
    return usage.load_policy()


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
