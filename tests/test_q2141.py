"""Q-2141 regression tests: shared seat-name parser splits at the first hyphen.

Observed defect: dev-astra-deep parsed with team dev-astra and role deep due
to rpartition('-') in host._split_name and context._reset_member_matches.
Seats compound team names never have hyphens in the team segment; the role
may, so the split must be at the first hyphen.
"""
import ast
from pathlib import Path

from hx import context, host, usage

REPO = Path(__file__).resolve().parent.parent


def _raw_member(name: str, address: str = "t1") -> dict:
    return host.member({
        "name": name, "agent": "opencode", "agent_status": "idle",
        "cwd": "", "pane_id": address,
    })


# ---------- host seat-name parsing ----------

def test_multi_segment_role_splits_at_first_hyphen():
    parsed = _raw_member("dev-astra-deep")
    assert parsed["team"] == "dev"
    assert parsed["role"] == "astra-deep"


def test_ordinary_compound_role_splits_at_first_hyphen():
    parsed = _raw_member("research-deep-reviewer")
    assert parsed["team"] == "research"
    assert parsed["role"] == "deep-reviewer"


def test_single_segment_role_unchanged():
    parsed = _raw_member("dev-sol1")
    assert (parsed["team"], parsed["role"]) == ("dev", "sol1")


def test_no_separator_falls_back_to_invalid_team():
    parsed = _raw_member("solitaire")
    assert parsed["team"] == ""
    assert parsed["role"] == "solitaire"


def test_empty_team_falls_back_to_invalid():
    parsed = _raw_member("-deep")
    assert parsed["team"] == ""


def test_empty_role_falls_back_to_invalid():
    parsed = _raw_member("dev-")
    assert parsed["team"] == ""


# ---------- reset-member matching ----------

def _agent(name: str, team: str, role: str, address: str = "%1") -> dict:
    return {"name": name, "team": team, "role": role, "address": address}


def test_reset_member_matches_compound_role():
    agent = _agent("dev-astra-deep", "dev", "astra-deep")
    assert context._reset_member_matches(agent, "dev-astra-deep") is True


def test_reset_member_matches_single_role():
    agent = _agent("dev-sol1", "dev", "sol1")
    assert context._reset_member_matches(agent, "dev-sol1") is True


def test_reset_member_rejects_wrong_team():
    agent = _agent("dev-astra-deep", "ops", "astra-deep")
    assert context._reset_member_matches(agent, "dev-astra-deep") is False


def test_reset_member_rejects_wrong_role():
    agent = _agent("dev-astra-deep", "dev", "astra")
    assert context._reset_member_matches(agent, "dev-astra-deep") is False


def test_reset_member_rejects_wrong_name():
    agent = _agent("dev-astra-lead", "dev", "astra-lead")
    assert context._reset_member_matches(agent, "dev-astra-deep") is False


def test_reset_member_rejects_missing_address():
    agent = _agent("dev-astra-deep", "dev", "astra-deep", address="")
    assert context._reset_member_matches(agent, "dev-astra-deep") is False


def test_reset_member_rejects_name_without_separator():
    agent = _agent("solitaire", "", "solitaire")
    assert context._reset_member_matches(agent, "solitaire") is False


def test_reset_member_rejects_empty_role_segment():
    agent = _agent("dev-", "", "dev-")
    assert context._reset_member_matches(agent, "dev-") is False


def test_reset_member_rejects_empty_team_segment():
    agent = _agent("-deep", "", "-deep")
    assert context._reset_member_matches(agent, "-deep") is False


def test_reset_member_no_false_identity_match():
    # a pane whose exact name is queried but with rpartition-shaped identity
    # must not match when the canonical first-hyphen identity differs
    agent = _agent("dev-astra-deep", "dev-astra", "deep")
    assert context._reset_member_matches(agent, "dev-astra-deep") is False


# ---------- AST guard: no direct rpartition('-') seat splitting ----------

def _rpartition_dash_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_bytes().decode("utf-8-sig"), filename=str(path))
    lines = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "rpartition"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "-"
        ):
            lines.append(node.lineno)
    return lines


def test_no_direct_rpartition_dash_in_production_or_test_helpers():
    offenders = []
    for folder in (REPO / "hx", REPO / "tests"):
        for path in sorted(folder.glob("*.py")):
            if path.name == "test_q2141.py":
                continue
            for line in _rpartition_dash_calls(path):
                offenders.append(f"{path.relative_to(REPO)}:{line}")
    assert not offenders, (
        "direct rpartition('-') seat-name splitting must go through the "
        f"shared first-hyphen parser: {offenders}"
    )


def test_legacy_hyphenated_team_and_registered_compound_role_are_distinct():
    policy = {"team_prefix": "dev-", "seat_name_compound_roles": ["astra-deep"]}
    legacy = host.member({"name": "my-team-opencode"}, policy=policy)
    deep = host.member({"name": "dev-astra-deep"}, policy=policy)
    assert (legacy["team"], legacy["role"]) == ("my-team", "opencode")
    assert (deep["team"], deep["role"]) == ("dev", "astra-deep")


def test_reset_uses_exact_validated_labels_for_hyphenated_team():
    agent = _agent("my-team-opencode", "my-team", "opencode")
    assert context._reset_member_matches(agent, "my-team-opencode") is True
    assert not context._reset_member_matches({**agent, "role": "wrong"}, "my-team-opencode")


def test_verified_team_prefix_selects_whole_role_and_conflict_holds():
    assert host._split_name("research-deep-reviewer", known_team="research") == ("research", "deep-reviewer")
    assert host._split_name("foreign-deep-reviewer", known_team="research")[0] == ""
    assert host._split_name("dev-astra-deep", team="dev", role="astra-deep") == ("dev", "astra-deep")
    assert host._split_name("dev-astra-deep", team="dev", role="deep")[0] == ""


def test_deep_own_prefix_uses_verified_labels(monkeypatch):
    class FakeHost:
        def own(self):
            return _agent("dev-astra-deep", "dev", "astra-deep")

    monkeypatch.delenv("HX_HERDR_PREFIX", raising=False)
    monkeypatch.setattr(host, "detect", lambda: FakeHost())
    assert usage.team_prefix({"team_prefix": "hx-"}) == "dev-"


def test_ast_guard_detects_real_calls_not_strings_or_comments():
    sample = REPO / ".artifacts" / "q2141" / "guard-probe.py"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_text(
        'team, _, role = name.rpartition("-")\n'
        '# name.rpartition("-") in a comment is not a call\n'
        'text = "name.rpartition(\'-\') in a string is not a call"\n'
        'stat.rpartition(")")  # process stat parsing is unrelated\n',
        encoding="utf-8",
    )
    assert _rpartition_dash_calls(sample) == [1]
