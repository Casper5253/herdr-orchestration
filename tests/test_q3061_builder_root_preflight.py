"""Q-3061 local builder root preflight regressions."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from hx import briefs, devin, host, say, say_intent, say_receipts, seat_memory
from screen_helpers import screen_text

CODEX_EMPTY = "› \n\n  gpt-6.2-sol medium · 91% context left\n"
DEVIN_EMPTY = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
OPENCODE_EMPTY = "┃  \nBuild · opencode"


def member(role: str, kind: str, terminal: str, cwd: Path) -> host.Member:
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind=kind, status="idle",
        cwd=str(cwd), address=terminal, session_id=f"session-{role}",
        session_reason="synthetic verified binding", focused=None, turn=4,
        created_ms=1, pid=1,
    )


class BuilderHc(host.HcHost):
    def __init__(self, members: dict[str, host.Member]):
        super().__init__(members["dev-sol1"]["address"])
        self.members = members
        self.sent = []
        self.keys = []
        self.taken = {}

    def own(self):
        return self.members["dev-sol1"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {row["name"]: row for row in self.members.values() if row["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        kind = self.members[name]["kind"]
        empty = {"codex": CODEX_EMPTY, "devin": DEVIN_EMPTY, "opencode": OPENCODE_EMPTY}.get(kind, "idle\n")
        return screen_text(self.taken.get(name, "") + empty)

    def read_address(self, address, lines=200):
        row = next(member for member in self.members.values() if member["address"] == address)
        return self.read(row["name"], lines)

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        self.taken[name] = f'› <hc from="{self.own()["address"]}">{text}</hc>\n\n'
        return host.SendResult(started=True, status=self.members[name]["status"], turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def press(self, member, *keys):
        self.keys.append((member["name"], *keys))
        self.members[member["name"]]["turn"] += 1
        return True


@pytest.fixture
def builder_host(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.01)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda name, body: False)
    monkeypatch.setattr(seat_memory, "record", lambda *args: {"free_gb": 4.0})
    monkeypatch.setattr(devin, "devin_usable", lambda policy: {"usable": True, "reason": None})
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: "synthetic command rules")
    rows = {
        "lead": ("claude", "t301"), "sol-orch": ("codex", "t302"),
        "sol1": ("codex", "t303"), "sol2": ("codex", "t304"),
        "cloud1": ("devin", "t305"), "cloud2": ("devin", "t306"),
        "devin1": ("devin", "t307"), "opencode1": ("opencode", "t308"),
    }
    members = {
        f"dev-{role}": member(role, kind, terminal, tmp_path)
        for role, (kind, terminal) in rows.items()
    }
    hc = BuilderHc(members)
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def write_brief(root: Path, ref: str, *, write_root: object = None) -> Path:
    brief = root / ".hx" / "briefs" / f"{ref}.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        f"Jotarium: {ref}\n"
        "Outside check: synthetic local-builder preflight cases pass.\n"
        "Invariants: existing write-scope checks and report routes stay intact.\n"
        "Blast radius: hx/briefs.py, hx/say_routing.py and focused tests only.\n"
        f"Project: {root}\n"
        f"Work in {write_root if write_root is not None else root}.\n"
        "Report: hx say sol1\n",
        encoding="utf-8",
    )
    return brief


def assign(brief: Path, target: str = "devin1") -> int:
    return say.say(target, f"New brief: read {brief} and do exactly that.")


def outbox_files(tmp_path: Path) -> list[Path]:
    root = tmp_path / ".hx" / "outbox"
    return list(root.rglob("*.json")) if root.is_dir() else []


def assert_refused_before_write_or_dispatch(hc: BuilderHc, tmp_path: Path, brief: Path) -> str:
    with pytest.raises(briefs.BriefError) as exc:
        assign(brief)
    assert hc.sent == []
    assert outbox_files(tmp_path) == []
    return str(exc.value)


def make_intended_root(tmp_path: Path) -> Path:
    root = tmp_path / "worktrees" / "herdr-orchestration" / "Q-3061"
    root.mkdir(parents=True)
    return root


def test_fresh_matching_builder_root_passes_through_the_normal_caller(builder_host, tmp_path):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-devin1"]["cwd"] = str(root)

    assert assign(brief) == 0

    assert [name for name, _ in builder_host.sent] == ["dev-devin1"]
    assert outbox_files(tmp_path)


@pytest.mark.parametrize("bound_name", [
    "Q-2961",
    "Q-3062",
    "Q-306",
    "Q-3061-extra",
], ids=["retained-prior-root", "sibling", "prefix-short", "prefix-long"])
def test_stale_sibling_and_prefix_builder_roots_are_refused_before_effects(
        builder_host, tmp_path, bound_name):
    root = make_intended_root(tmp_path)
    bound = tmp_path / "worktrees" / "herdr-orchestration" / bound_name
    bound.mkdir(parents=True)
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-devin1"]["cwd"] = str(bound)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "does not match local builder devin1 bound root" in message


def test_parent_builder_root_is_refused_even_when_write_scope_includes_the_task(builder_host, tmp_path):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-devin1"]["cwd"] = str(root.parent)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "does not match local builder devin1 bound root" in message


def test_opencode_builder_parent_root_is_refused_before_effects(builder_host, tmp_path):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-opencode1"]["cwd"] = str(root.parent)

    with pytest.raises(briefs.BriefError) as exc:
        assign(brief, "opencode1")

    assert "does not match local builder opencode1 bound root" in str(exc.value)
    assert builder_host.sent == []
    assert outbox_files(tmp_path) == []


def test_nested_write_roots_reduce_to_their_single_task_root(builder_host, tmp_path):
    root = make_intended_root(tmp_path)
    nested = root / ".artifacts" / "Q-3061"
    brief = write_brief(root, "Q-3061", write_root=f"{root} Use {nested}")
    builder_host.members["dev-devin1"]["cwd"] = str(root)

    assert assign(brief) == 0

    assert [name for name, _ in builder_host.sent] == ["dev-devin1"]


@pytest.mark.parametrize("cwd", [None, "", "   ", Path.cwd().anchor + "bad" + chr(0) + "root"], ids=["missing-cwd", "empty-cwd", "blank-cwd", "malformed-cwd"])
def test_missing_or_invalid_builder_cwd_fails_closed_before_effects(builder_host, tmp_path, cwd):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-devin1"]["cwd"] = cwd

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    if cwd is None or not str(cwd).strip():
        assert "bound root is missing" in message
    else:
        assert "bound root is invalid" in message


@pytest.mark.parametrize("cwd", [
    pytest.param(".", id="dot-cwd"),
    pytest.param("worktrees/herdr-orchestration/Q-3061", id="relative-cwd"),
    pytest.param(None, id="drive-less-rooted", marks=pytest.mark.skipif(os.name != "nt", reason="Windows drive semantics")),
])
def test_relative_builder_cwd_is_refused_before_effects(builder_host, tmp_path, monkeypatch, cwd):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    if cwd is None:
        cwd = str(root).removeprefix(root.drive)
    builder_host.members["dev-devin1"]["cwd"] = cwd
    monkeypatch.chdir(root)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "bound root is relative" in message


def test_missing_intended_root_fails_closed_before_effects(builder_host, tmp_path):
    brief_home = tmp_path / "brief-home"
    missing = tmp_path / "worktrees" / "herdr-orchestration" / "Q-3061-missing"
    brief = write_brief(brief_home, "Q-3061", write_root=missing)
    bound = tmp_path / "bound"
    bound.mkdir()
    builder_host.members["dev-devin1"]["cwd"] = str(bound)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "intended root" in message
    assert "missing or not a directory" in message


def test_file_intended_root_is_invalid_and_fails_closed(builder_host, tmp_path):
    brief_home = tmp_path / "brief-home"
    file_root = tmp_path / "not-a-directory"
    file_root.write_text("synthetic file", encoding="utf-8")
    brief = write_brief(brief_home, "Q-3061", write_root=file_root)
    builder_host.members["dev-devin1"]["cwd"] = str(file_root)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "intended root" in message
    assert "missing or not a directory" in message


def test_malformed_intended_root_fails_closed_before_effects(builder_host, tmp_path):
    brief_home = tmp_path / "brief-home"
    malformed = "C:\\bad" + chr(0) + "root"
    brief = write_brief(brief_home, "Q-3061", write_root=malformed)
    bound = tmp_path / "bound"
    bound.mkdir()
    builder_host.members["dev-devin1"]["cwd"] = str(bound)

    message = assert_refused_before_write_or_dispatch(builder_host, tmp_path, brief)

    assert "invalid" in message


def windows_spelling_alias(path: Path) -> str:
    text = str(path).replace("\\", "/")
    if len(text) > 2 and text[1] == ":":
        text = text[0].swapcase() + text[1:]
    return text


@pytest.mark.skipif(os.name != "nt", reason="Windows path spellings are only aliases on Windows")
@pytest.mark.parametrize("side", ["brief", "bound"])
def test_windows_spelling_aliases_of_the_same_root_pass(builder_host, tmp_path, side):
    root = make_intended_root(tmp_path)
    alias = windows_spelling_alias(root)
    brief = write_brief(root, "Q-3061", write_root=alias if side == "brief" else root)
    builder_host.members["dev-devin1"]["cwd"] = str(root) if side == "brief" else alias

    assert assign(brief) == 0

    assert [name for name, _ in builder_host.sent] == ["dev-devin1"]


def test_link_alias_of_the_same_root_passes(builder_host, tmp_path):
    root = make_intended_root(tmp_path)
    link = tmp_path / "root-link"
    try:
        os.symlink(root, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("cannot create a directory symlink")
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(root)],
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            pytest.skip("cannot create a symlink or junction")
    brief = write_brief(root, "Q-3061")
    builder_host.members["dev-devin1"]["cwd"] = str(link)

    assert assign(brief) == 0

    assert [name for name, _ in builder_host.sent] == ["dev-devin1"]


def test_reusable_preflight_accepts_a_user_profile_alias_of_the_same_root(tmp_path):
    root = make_intended_root(tmp_path)
    home = Path.home().resolve()
    if not root.resolve().is_relative_to(home):
        pytest.skip("synthetic root is outside the user profile")
    alias = "~" + str(root.resolve()).removeprefix(str(home))
    brief = write_brief(root, "Q-3061", write_root=alias)
    receiver = {"role": "devin1", "cwd": str(root)}

    assert briefs.local_builder_root_error(brief, brief.read_text(encoding="utf-8"), receiver) is None


def test_reusable_preflight_rejects_an_ambiguous_multi_root_brief(tmp_path):
    root = make_intended_root(tmp_path)
    other = tmp_path / "other-root"
    other.mkdir()
    brief = write_brief(root, "Q-3061", write_root=f"{root} Use {other}")
    receiver = {"role": "devin1", "cwd": str(root)}

    message = briefs.local_builder_root_error(brief, brief.read_text(encoding="utf-8"), receiver)

    assert message is not None
    assert "exactly one intended root" in message


def test_general_write_scope_still_leaves_an_unknown_nonbuilder_cwd_unjudged(tmp_path):
    root = make_intended_root(tmp_path)
    brief = write_brief(root, "Q-3061")
    text = brief.read_text(encoding="utf-8")
    receiver = {"kind": "devin", "role": "devin", "cwd": ""}

    assert briefs.write_scope_error(brief, text, receiver) is None


def test_write_scope_devin_bypass_can_write_outside_cwd(tmp_path):
    root = make_intended_root(tmp_path)
    pane_cwd = tmp_path / "pane-cwd"
    pane_cwd.mkdir()
    brief = write_brief(root, "Q-3061")
    receiver = {
        "kind": "devin", "role": "devin1", "cwd": str(pane_cwd),
        "permission_mode": "bypass",
    }

    assert briefs.write_scope_error(brief, brief.read_text(encoding="utf-8"), receiver) is None


def test_write_scope_devin_unknown_permission_mode_keeps_the_cwd_refusal(tmp_path):
    root = make_intended_root(tmp_path)
    pane_cwd = tmp_path / "pane-cwd"
    pane_cwd.mkdir()
    brief = write_brief(root, "Q-3061")
    receiver = {"kind": "devin", "role": "devin1", "cwd": str(pane_cwd)}

    message = briefs.write_scope_error(brief, brief.read_text(encoding="utf-8"), receiver)

    assert message is not None
    assert "can write only inside their cwd" in message
