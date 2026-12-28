"""Q-3267: restart one idle local builder seat without touching its siblings."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from hx import usage

OPENCODE_READY = (Path(__file__).parent / "fixtures" / "q1858-opencode-idle.txt").read_text(encoding="utf-8")
DEVIN_READY = ("✓ Started new session\n❭ Ask Devin to build features, fix bugs, or work on your code\n"
               "──────────────\nSWE-2.1 XHigh")
EXIT_NOTE = '<hc>t15t dev-opencode1 exited (exit 1). Read: hc read t15t</hc>'


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "seat_restart", Path(__file__).parents[1] / "tools" / "seat_restart.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def member(address, role, provider, cwd, *, status="done", parent=None, pod="1"):
    labels = {"team": "dev", "role": role}
    if pod:
        labels["pod"] = pod
    return {
        "address": address, "name": f"dev-{role}", "state": "live", "agent": provider,
        "cwd": str(cwd), "parent": parent, "labels": labels,
        "status": {"app": provider, "state": status}, "cols": 100, "rows": 30,
    }


class Harness:
    def __init__(self, tmp_path, role="opencode1", provider="opencode", *,
                 parent_role="sol1", parent_address="t8", worker_address="t15t", pod="1",
                 labels_in_listing=False):
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.role = role
        self.provider = provider
        self.parent_address = parent_address
        self.worker_address = worker_address
        self.lead = member("t1", "lead", "claude-code", self.project, pod=None)
        self.parent_seat = member(parent_address, parent_role, "codex", self.project, pod=pod)
        self.worker = member(worker_address, role, provider, self.project, parent=parent_address, pod=pod)
        self.worker["labels"].update({
            "herdr.seen": "15", "herdr.space": "sp934c3e92733c92e930dffc5327fb6af2",
            "herdr.tab": "tb9069d50e398a76cade21213718a40ea1", "where": f"Pod {pod} / 1",
        })
        self.rows = {row["address"]: dict(row) for row in (self.lead, self.parent_seat, self.worker)}
        self.commands = []
        self.keys = []
        self.run_argv = None
        self.parent_draft = ""
        self.worker_draft = ""
        self.parent_note = f'<hc>{worker_address} dev-{role} exited (exit 1). Read: hc read {worker_address}</hc>'
        self.kill_fail = self.run_fail = False
        self.read_complete = True
        self.read_fail = False
        self.labels_in_listing = labels_in_listing
        self.get_counts = {}
        self.second_get_changes = {}
        self.fail_second_get = set()
        self.fail_get_after_first_read = set()
        self.after_first_worker_read_change = None
        self.after_devin_init_change = None
        self.final_read_complete = True
        self.worker_reads = 0
        self.expect_no_mutation = False
        self.app = {
            "spaces": [{
                "id": "sp-pod1", "name": "Pod 1", "folder": str(self.project),
                "tabs": [{"id": "tb1", "name": "1", "terminals": [
                    {"terminal": parent_address, "pane": "p" + parent_address, "sub_agents": []},
                    {"terminal": worker_address, "pane": "p" + worker_address, "sub_agents": []},
                ]}],
            }]
        }

    def __call__(self, argv, timeout=30, **kwargs):
        self.commands.append(tuple(argv))
        tool = argv[0]
        if tool == "herdr-app":
            if argv[1:] == ["ls"]:
                return self.done(argv, self.app)
            if argv[1:3] == ["do", "terminal.keep"]:
                terminal = argv[argv.index("--terminal") + 1]
                self.app["spaces"][0]["tabs"][0]["terminals"].append(
                    {"terminal": terminal, "pane": "p" + terminal, "sub_agents": []})
                return self.done(argv, {"pane": "p" + terminal, "terminal": terminal})
            if argv[1:3] == ["do", "pane.focus"]:
                return self.done(argv, {"ok": True})
        if tool == "hx" and argv[1:3] == ["devin-rules", "init"]:
            result = self.done(argv, {})
            self._apply_boundary_change(self.after_devin_init_change)
            return result
        if tool != "hc":
            raise AssertionError(f"unexpected command {argv}")
        action = argv[1]
        if action == "ls":
            listing = []
            for row in self.rows.values():
                item = {
                    "address": row["address"], "name": row["name"], "state": row["state"],
                    "status": row["status"]["state"], "parent": row.get("parent"),
                }
                if self.labels_in_listing:
                    item["labels"] = dict(row["labels"])
                listing.append(item)
            return self.done(argv, {"terminals": listing, "hidden_finished": 0})
        if action == "get":
            address = argv[2]
            self.get_counts[address] = self.get_counts.get(address, 0) + 1
            if self.worker_reads and address in self.fail_get_after_first_read:
                return subprocess.CompletedProcess(argv, 1, "", "get failed")
            detail = json.loads(json.dumps(self.rows[address]))
            if self.get_counts[address] == 2:
                if address in self.fail_second_get:
                    return subprocess.CompletedProcess(argv, 1, "", "get failed")
                change = self.second_get_changes.get(address)
                if change == "remove-parent":
                    detail.pop("parent", None)
                elif change == "parent-role-other":
                    detail["labels"]["role"] = "other"
                elif change == "wrong-address":
                    detail["address"] = "t999"
                elif change == "bump-seen":
                    detail["labels"]["herdr.seen"] = str(int(detail["labels"]["herdr.seen"]) + 1)
            return self.done(argv, detail)
        if action == "kill":
            if self.expect_no_mutation:
                raise AssertionError(f"unexpected mutation {argv}")
            if self.kill_fail:
                return subprocess.CompletedProcess(argv, 1, "", "kill failed")
            self.rows[argv[2]]["state"] = "finished"
            self.parent_draft = self.parent_note
            return self.done(argv, {})
        if action == "run":
            if self.expect_no_mutation:
                raise AssertionError(f"unexpected mutation {argv}")
            if self.run_fail:
                return subprocess.CompletedProcess(argv, 1, "", "run failed")
            self.run_argv = list(argv)
            address = "t20"
            self.rows[address] = member(address, self.role, self.provider, self.project, parent=self.parent_address)
            passed = {}
            for index, part in enumerate(argv[:-1]):
                if part == "--label" and "=" in argv[index + 1]:
                    key, value = argv[index + 1].split("=", 1)
                    passed[key] = value
            self.rows[address]["labels"].update(passed)
            if "herdr.seen" in passed:
                self.rows[address]["labels"]["herdr.seen"] = str(int(passed["herdr.seen"]) + 1)
            return self.done(argv, {"address": address})
        if action == "read":
            if argv[2] == self.parent_address:
                text = (f"• Done.\n\n› {self.parent_draft}\n\n"
                        "  GPT-6.2 Sol medium · ~\\project · Read the team report\n")
                return self.done(argv, {"text": text, "complete": True, "how": "screen"})
            assert argv[2] in {self.worker_address, "t20"}
            if self.read_fail and argv[2] == self.worker_address:
                return subprocess.CompletedProcess(argv, 1, "", "read failed")
            if argv[2] == self.worker_address:
                self.worker_reads += 1
            ready = DEVIN_READY if self.provider == "devin" else OPENCODE_READY
            if self.worker_draft and argv[2] == self.worker_address:
                if self.provider == "opencode":
                    ready = ready.replace("  ┃", "  ┃  " + self.worker_draft, 1)
                else:
                    ready = ready.replace(
                        "Ask Devin to build features, fix bugs, or work on your code", self.worker_draft, 1)
            if argv[2] == self.worker_address and self.worker_reads > 1:
                complete = self.final_read_complete
            else:
                complete = self.read_complete
            result = self.done(argv, {"text": ready, "complete": complete, "how": "screen"})
            if argv[2] == self.worker_address and self.worker_reads == 1:
                self._apply_boundary_change(self.after_first_worker_read_change)
            return result
        if action == "keys":
            if self.expect_no_mutation:
                raise AssertionError(f"unexpected mutation {argv}")
            self.keys.append(tuple(argv))
            if argv[2] == self.parent_address and "enter" in argv[3:]:
                self.parent_draft = ""
            return self.done(argv, {})
        raise AssertionError(f"unexpected hc action {argv}")

    def _apply_boundary_change(self, change):
        if not change:
            return
        worker = self.rows[self.worker_address]
        if change == "working":
            worker["status"]["state"] = "working"
        elif change == "draft":
            self.worker_draft = "human draft after proof"
        elif change == "worker-role-other":
            worker["labels"]["role"] = "other"
        elif change == "parent-role-other":
            self.rows[self.parent_address]["labels"]["role"] = "other"
        elif change == "worker-parent-missing":
            worker.pop("parent", None)
        elif change == "worker-address-t999":
            worker["address"] = "t999"
        elif change == "worker-provider-devin":
            worker["status"]["app"] = "devin"
        else:
            raise AssertionError(f"unknown boundary change {change}")

    @staticmethod
    def done(argv, data):
        return subprocess.CompletedProcess(argv, 0, json.dumps(data), "")


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    return Harness(tmp_path)


def test_restart_idle_builder_preserves_labels_parent_cwd_tab_and_releases_exit_note(harness):
    seat_restart = load_tool()

    result = seat_restart.restart(
        "opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert result["address"] == "t20"
    mutations = [command[:2] for command in harness.commands
                 if command[0] == "hc" and command[1] in {"kill", "run"}]
    assert mutations == [("hc", "kill"), ("hc", "run")]
    run = harness.run_argv
    assert run[run.index("--parent") + 1] == "t8"
    assert run[run.index("--name") + 1] == "dev-opencode1"
    assert run[run.index("--cwd") + 1] == str(harness.project)
    for label in ("team=dev", "role=opencode1", "pod=1"):
        assert label in run
    program = run[run.index("--") + 1:]
    assert program[:4] == ["powershell", "-NoLogo", "-NoExit", "-Command"]
    assert "hx opencode-db opencode1" in program[-1]
    assert "opencode-go/deepseek-v4.1-flash" in program[-1]
    keeps = [command for command in harness.commands if command[:3] == ("herdr-app", "do", "terminal.keep")]
    assert keeps and keeps[0][keeps[0].index("--terminal") + 1] == "t20"
    assert keeps[0][-1] == "tab"
    key_commands = [command for command in harness.commands if command[:2] == ("hc", "keys")]
    assert len(key_commands) == 1
    assert key_commands[0][1:3] == ("keys", "t8")


def test_restart_refuses_unsafe_or_unknown_seats_before_any_mutation(harness, tmp_path):
    seat_restart = load_tool()
    policy = usage.load_policy()

    harness.worker["status"]["state"] = "working"
    with pytest.raises(ValueError, match="working"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=policy)
    harness.worker["status"]["state"] = "done"
    with pytest.raises(ValueError, match="cloud"):
        seat_restart.restart("cloud1", harness.project, runner=harness, policy=policy)
    with pytest.raises(ValueError, match="Codex lead"):
        seat_restart.restart("sol1", harness.project, runner=harness, policy=policy)
    with pytest.raises(ValueError, match="does not exist"):
        seat_restart.restart("opencode1", tmp_path / "missing", runner=harness, policy=policy)

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


def test_restart_dry_run_prints_the_same_launch_without_mutating(harness, capsys):
    seat_restart = load_tool()

    result = seat_restart.restart(
        "opencode1", harness.project, dry_run=True, runner=harness, policy=usage.load_policy())

    assert result["dry_run"] is True
    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]
    assert not [command for command in harness.commands if command[:3] == ("herdr-app", "do", "terminal.keep")]
    out = capsys.readouterr().out
    assert "hc kill t15t" in out and "hc run" in out and "terminal.keep" in out


def test_failure_after_close_says_what_is_missing_and_how_to_start(harness):
    seat_restart = load_tool()
    harness.run_fail = True

    with pytest.raises(RuntimeError) as error:
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    message = str(error.value)
    assert "new seat did not start" in message
    assert "hc run" in message
    assert "dev-opencode1" in message
    assert str(harness.project) in message



def test_builder_argv_uses_policy_and_launcher_devin_state(tmp_path, monkeypatch):
    seat_restart = load_tool()
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    policy = usage.load_policy()
    spec = policy["team_v1"]["devin1"]

    argv = seat_restart.builder_argv("devin1", spec, policy, "dev", home=tmp_path)

    assert argv == [
        "devin", "--model", policy["devin"]["models"]["medium"],
        "--config", str(tmp_path / "state" / "dev-devin1" / "config.json"),
        "--permission-mode", "dangerous",
        "--export", str(tmp_path / "state" / "dev-devin1" / "transcript.json"),
    ]


def test_provider_mismatch_is_refused_before_mutation(harness):
    seat_restart = load_tool()
    harness.worker["status"]["app"] = "devin"

    with pytest.raises(ValueError, match="not opencode"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]



@pytest.mark.parametrize("address, name", [("t99x", "dev-opencode1"), ("t15t", "dev-opencode2")])
def test_foreign_exit_note_is_not_used_as_proof_of_the_restarted_seat(harness, monkeypatch, address, name):
    seat_restart = load_tool()
    monkeypatch.setattr(seat_restart, "NOTE_TIMEOUT_SECONDS", 0.2)
    harness.parent_note = f"<hc>{address} {name} exited (exit 1). Read: hc read {address}</hc>"

    with pytest.raises(RuntimeError, match="exit note was not released"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[:2] == ("hc", "keys")]



def test_exit_note_replaced_after_first_read_is_not_submitted(harness, monkeypatch):
    seat_restart = load_tool()
    original_done = harness.done

    def replace_after_read(argv, data):
        response = original_done(argv, data)
        if argv[:3] == ["hc", "read", harness.parent_address]:
            harness.parent_draft = harness.parent_draft.replace(harness.worker_address, "t999")
        return response

    monkeypatch.setattr(harness, "done", replace_after_read)
    with pytest.raises(RuntimeError, match="exit note was not released"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not harness.keys


def test_devin_restart_initializes_rules_before_close_and_uses_the_devin_launch(tmp_path, monkeypatch):
    seat_restart = load_tool()
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    harness = Harness(tmp_path, "devin1", "devin")

    result = seat_restart.restart("devin1", harness.project, runner=harness, policy=usage.load_policy())

    assert result["address"] == "t20"
    actions = [command[:2] for command in harness.commands if command[0] in {"hx", "hc"}]
    init_at = actions.index(("hx", "devin-rules"))
    kill_at = actions.index(("hc", "kill"))
    assert init_at < kill_at
    program = harness.run_argv[harness.run_argv.index("--") + 1:]
    assert program[0] == "devin"
    assert "--model" in program and "--permission-mode" in program and "--export" in program



def test_human_draft_in_the_old_seat_is_never_wiped(harness):
    seat_restart = load_tool()
    harness.worker_draft = "do not lose this"

    with pytest.raises(ValueError, match="not visibly empty"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]



def test_actual_unlabelled_listing_pair_restarts_opencode2_with_detail_labels(tmp_path, monkeypatch):
    seat_restart = load_tool()
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    harness = Harness(tmp_path, "opencode2", "opencode", parent_role="sol2",
                      parent_address="t137", worker_address="t15v", pod="2")
    harness.worker["cwd"] = r"C:\Users\caspe\Documents\Projects\herdr-orchestration"

    result = seat_restart.restart(
        "opencode2", harness.project, runner=harness, policy=usage.load_policy())

    assert result["address"] == "t20"
    assert ("hc", "get", "t15v", "--json") in harness.commands
    assert ("hc", "get", "t137", "--json") in harness.commands
    run = harness.run_argv
    assert "role=opencode2" in run and "pod=2" in run
    assert "herdr.tab=tb9069d50e398a76cade21213718a40ea1" in run
    assert harness.rows["t20"]["labels"]["herdr.seen"] == "16"


def test_working_unlabelled_listing_pair_is_refused_before_mutation(tmp_path, monkeypatch):
    seat_restart = load_tool()
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    harness = Harness(tmp_path, "opencode2", "opencode", parent_role="sol2",
                      parent_address="t137", worker_address="t15v", pod="2")
    harness.worker["status"]["state"] = "working"

    with pytest.raises(ValueError, match="working"):
        seat_restart.restart("opencode2", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


@pytest.mark.parametrize("complete", [False, None])
def test_incomplete_or_flagless_empty_read_is_unknown_and_never_authorizes_restart(harness, complete):
    seat_restart = load_tool()
    harness.labels_in_listing = True
    harness.read_complete = complete

    with pytest.raises(ValueError, match="not visibly empty"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


def test_failed_empty_read_never_authorizes_restart(harness):
    seat_restart = load_tool()
    harness.labels_in_listing = True
    harness.read_fail = True

    with pytest.raises(ValueError, match="cannot be proven empty"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


@pytest.mark.parametrize(
    ("address", "change", "refusal"),
    [
        ("t15t", "remove-parent", r"final hc get for opencode1 seat changed identity fields: parent"),
        ("t8", "parent-role-other", r"final hc get for parent sol1 changed identity fields: labels"),
        ("t15t", "wrong-address", r"final hc get for opencode1 seat returned t999, not t15t"),
    ],
)
def test_final_get_identity_mismatch_is_refused_before_mutation(harness, address, change, refusal):
    seat_restart = load_tool()
    harness.expect_no_mutation = True
    harness.second_get_changes[address] = change

    with pytest.raises(ValueError, match=refusal):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


@pytest.mark.parametrize(
    ("address", "what"),
    [("t15t", "opencode1 seat"), ("t8", "parent sol1")],
)
def test_final_get_detail_failure_is_refused_before_mutation(harness, address, what):
    seat_restart = load_tool()
    harness.expect_no_mutation = True
    harness.fail_second_get.add(address)

    with pytest.raises(ValueError, match=f"final hc get for {what} failed"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


def test_final_get_volatile_seen_change_does_not_block_positive_replacement(harness):
    seat_restart = load_tool()
    harness.second_get_changes["t15t"] = "bump-seen"

    result = seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert result["address"] == "t20"


def _no_close_key_or_launch(harness):
    return not [command for command in harness.commands if command[0] == "hc" and command[1] in {"kill", "run", "keys"}]


def _boundary_harness(tmp_path, monkeypatch, role, provider, change, *, after_init=False):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    harness = Harness(tmp_path, role, provider)
    harness.expect_no_mutation = True
    if after_init:
        harness.after_devin_init_change = change
    else:
        harness.after_first_worker_read_change = change
    return harness


@pytest.mark.parametrize(("role", "provider"), [("opencode1", "opencode"), ("devin1", "devin")])
@pytest.mark.parametrize("change", ["working", "draft"])
def test_post_proof_change_before_close_is_refused(tmp_path, monkeypatch, role, provider, change):
    seat_restart = load_tool()
    harness = _boundary_harness(tmp_path, monkeypatch, role, provider, change)

    with pytest.raises(ValueError) as error:
        seat_restart.restart(role, harness.project, runner=harness, policy=usage.load_policy())

    expected = "working" if change == "working" else "not visibly empty"
    assert expected in str(error.value)
    assert _no_close_key_or_launch(harness)


@pytest.mark.parametrize("change", ["working", "draft"])
def test_devin_change_after_rules_init_before_close_is_refused(tmp_path, monkeypatch, change):
    seat_restart = load_tool()
    harness = _boundary_harness(tmp_path, monkeypatch, "devin1", "devin", change, after_init=True)

    with pytest.raises(ValueError) as error:
        seat_restart.restart("devin1", harness.project, runner=harness, policy=usage.load_policy())

    expected = "working" if change == "working" else "not visibly empty"
    assert expected in str(error.value)
    assert any(command[:3] == ("hx", "devin-rules", "init") for command in harness.commands)
    assert _no_close_key_or_launch(harness)


@pytest.mark.parametrize("change", [
    "worker-role-other", "parent-role-other", "worker-parent-missing",
    "worker-address-t999", "worker-provider-devin",
])
def test_identity_or_provider_change_before_close_is_refused(tmp_path, monkeypatch, change):
    seat_restart = load_tool()
    harness = _boundary_harness(tmp_path, monkeypatch, "opencode1", "opencode", change)

    with pytest.raises(ValueError, match="changed identity fields|returned t999|not opencode"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert _no_close_key_or_launch(harness)


@pytest.mark.parametrize("complete", [False, None])
def test_incomplete_or_missing_final_screen_never_authorizes_close(harness, complete):
    seat_restart = load_tool()
    harness.expect_no_mutation = True
    harness.final_read_complete = complete

    with pytest.raises(ValueError, match="not visibly empty"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert _no_close_key_or_launch(harness)


@pytest.mark.parametrize(("address", "what"), [("t15t", "opencode1 seat"), ("t8", "parent sol1")])
def test_unreadable_preclose_detail_is_refused_before_mutation(harness, address, what):
    seat_restart = load_tool()
    harness.expect_no_mutation = True
    harness.fail_get_after_first_read.add(address)

    with pytest.raises(ValueError, match=f"final hc get for {what} failed"):
        seat_restart.restart("opencode1", harness.project, runner=harness, policy=usage.load_policy())

    assert _no_close_key_or_launch(harness)
