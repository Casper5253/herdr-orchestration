
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hx import ocrun


SESSION = "ses_fixture00000000000000000000"


def _evt(kind: str, part: dict) -> str:
    return json.dumps({"type": kind, "timestamp": 1792114456705, "sessionID": SESSION, "part": {**part, "sessionID": SESSION, "type": kind.replace("_", "-") if kind.startswith("step") else kind}})


SUCCESS_STREAM = "\n".join(
    [
        _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
        _evt(
            "tool_use",
            {
                "tool": "bash",
                "callID": "toolu_1",
                "state": {"status": "completed", "input": {"command": "ls"}, "output": "a.py\n", "metadata": {"exit": 0}},
            },
        ),
        _evt("text", {"text": "Done: fixed stats.py", "messageID": "msg_1"}),
        _evt(
            "step_finish",
            {
                "reason": "tool-calls",
                "messageID": "msg_1",
                "tokens": {"total": 15784, "input": 6, "output": 117, "reasoning": 0, "cache": {"write": 15661, "read": 0}},
                "cost": 0.00318809,
            },
        ),
        _evt(
            "step_finish",
            {
                "reason": "stop",
                "messageID": "msg_1",
                "tokens": {"total": 200, "input": 6, "output": 200, "reasoning": 0, "cache": {"write": 0, "read": 15661}},
                "cost": 0.000589628,
            },
        ),
    ]
)

QUOTA_ERROR_STREAM = "\n".join(
    [
        _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
        _evt(
            "error",
            {
                "error": {
                    "name": "APIError",
                    "data": {
                        "message": "Upstream request failed: This Go model requires Global regions. Select Global in your workspace's Privacy settings to use it.",
                        "statusCode": 400,
                    },
                }
            },
        ),
    ]
)

CAPABILITY_ERROR_STREAM = "\n".join(
    [
        _evt(
            "error",
            {"error": {"name": "APIError", "data": {"message": "provider returned an unexpected response"}}},
        ),
    ]
)

PERMISSION_STREAM = "\n".join(
    [
        _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
        _evt(
            "tool_use",
            {
                "tool": "bash",
                "callID": "toolu_2",
                "state": {
                    "status": "error",
                    "input": {"command": "type C:\\other\\repo\\file.py"},
                    "error": "Permission denied: external_directory access is not enabled for this session (auto-rejected)",
                },
            },
        ),
        _evt(
            "step_finish",
            {
                "reason": "stop",
                "messageID": "msg_1",
                "tokens": {"total": 9000, "input": 6, "output": 43, "reasoning": 0, "cache": {"write": 0, "read": 8994}},
                "cost": 0.0004,
            },
        ),
    ]
)

LENGTH_ZERO_OUTPUT_STREAM = "\n".join(
    [
        _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
        _evt("tool_use", {"tool": "read", "callID": "toolu_3", "state": {"status": "completed", "input": {"filePath": "a.py"}, "output": "text"}}),
        _evt(
            "step_finish",
            {
                "reason": "length",
                "messageID": "msg_1",
                "tokens": {"total": 32000, "input": 0, "output": 0, "reasoning": 32000, "cache": {"write": 0, "read": 0}},
                "cost": 0.05,
            },
        ),
    ]
)

MALFORMED_STREAM = "\n".join([">{not json}dont parse me", json.dumps({"type": "error", "sessionID": SESSION})])


def _fake_execute(stream: str, exit_code: int = 0, timed_out: bool = False, terminated: bool = True):
    def fake(cmd, cwd, timeout, env=None):
        return exit_code, stream, "", timed_out, terminated

    return fake


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


@pytest.fixture
def routing_log(tmp_path: Path) -> Path:
    return tmp_path / ".hx" / "routing.jsonl"


def test_run_success(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    result = ocrun.run("fix stats.py", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is True
    assert result["failure"] is None
    assert result["session_id"] == SESSION
    assert result["cost"] == pytest.approx(0.003777718, abs=1e-6)
    assert round(result["cost"], 6) == 0.003778
    assert result["tool_calls"] == 1
    assert result["tool_errors"] == 0
    assert result["tokens"]["input"] == 12
    assert result["tokens"]["output"] == 317
    assert result["tokens"]["cache_write"] == 15661
    assert result["tokens"]["cache_read"] == 15661


def test_run_quota_error(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(QUOTA_ERROR_STREAM, 0))
    result = ocrun.run("do the thing", "deepseek-v4.1-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "quota"
    assert "global regions" in result["failure"]["reason"].lower()


def test_run_rate_limit_error_is_quota(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = json.dumps({"type": "error", "sessionID": SESSION, "error": {"message": "HTTP 429 Too Many Requests"}})
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("do", "minimax-m3", cwd=repo, routing_log=routing_log)

    assert result["failure"] is not None
    assert result["failure"]["kind"] == "quota"


def test_run_non_quota_error_is_capability(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(CAPABILITY_ERROR_STREAM, 0))
    result = ocrun.run("do the thing", "glm-5.3-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "capability"


def test_run_permission_rejected_is_tool_failure(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(PERMISSION_STREAM, 0))
    result = ocrun.run("read other repo", "mimo-v2.6-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "tool"
    assert result["tool_errors"] == 1
    assert result["tool_calls"] == 1


def test_run_finish_length_zero_output_is_capability(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(LENGTH_ZERO_OUTPUT_STREAM, 0))
    result = ocrun.run("multi file correction", "minimax-m3", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "capability"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_run_timeout(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, -1, timed_out=True, terminated=True))
    result = ocrun.run("big task", "qwen3.7-plus", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "timeout"


def test_run_nonzero_exit_without_silent_failure(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute("", 3))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"] is not None
    assert result["failure"]["kind"] == "exit"


def test_run_tolerates_malformed_lines(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(MALFORMED_STREAM, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "capability"


def test_run_appends_routing_outcome(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    ocrun.run(
        "fix stats.py",
        "qwen3.8-flash",
        title="stats",
        cwd=repo,
        routing_log=routing_log,
        task_id="task_1",
        decision_id="dec_1",
    )

    assert routing_log.exists()
    lines = [line for line in routing_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["kind"] == "outcome"
    assert entry["task_id"] == "task_1"
    assert entry["decision_id"] == "dec_1"
    assert entry["title"] == "stats"
    assert entry["model"] == "qwen3.8-flash"
    assert entry["ok"] is True
    assert entry["session_id"] == SESSION
    assert "ts" in entry


def test_run_quietly_keeps_going_when_routing_log_unwritable(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    blocked = tmp_path / "not-a-dir" / "routing.jsonl"
    (tmp_path / "not-a-dir").write_text("a file blocks the parent dir", encoding="utf-8")
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=blocked)

    assert result["ok"] is True


def test_build_command_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "declared_variants", lambda model: ["high", "max"])
    cmd = ocrun.build_command("p", "qq", None, tmp_path, None)
    assert cmd[:4] == ["opencode", "run", "-m", "opencode-go/qq"]
    assert cmd[-1] == "p"
    assert "--dir" in cmd

    cmd2 = ocrun.build_command("p", "opencode-go/qq", "high", tmp_path, "Title")
    assert "opencode-go/qq" in cmd2
    assert "--variant" in cmd2
    assert "high" in cmd2
    assert "--title" in cmd2


def test_build_command_drops_variant_model_declares_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "declared_variants", lambda model: [])
    cmd = ocrun.build_command("p", "qq", "high", tmp_path, None)
    assert "--variant" not in cmd


def test_build_command_drops_variant_not_in_declared_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "declared_variants", lambda model: ["low", "medium", "xhigh"])
    cmd = ocrun.build_command("p", "qq", "high", tmp_path, None)
    assert "--variant" not in cmd
    kept = ocrun.build_command("p", "qq", "xhigh", tmp_path, None)
    assert kept[kept.index("--variant") + 1] == "xhigh"


def test_declared_variants_reads_policy_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "hx.usage.load_policy",
        lambda: {"opencode_variants": {"glm-5.3-flash": ["high", "low", "max"]}},
    )
    assert ocrun.declared_variants("glm-5.3-flash") == ["high", "low", "max"]
    assert ocrun.declared_variants("deprecated-model") == []


def test_main_prints_json_and_exit_code(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    code = ocrun.main(
        [
            "fix it",
            "--model", "qwen3.8-flash",
            "--cwd", str(repo),
            "--task-id", "task_main",
            "--decision-id", "dec_main",
        ]
    )
    out1 = capsys.readouterr().out
    assert code == 0
    assert json.loads(out1)["ok"] is True

    expected_log = repo / ".hx" / "routing.jsonl"
    assert expected_log.exists()
    entry = json.loads(expected_log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["kind"] == "outcome"
    assert entry["task_id"] == "task_main"
    assert entry["decision_id"] == "dec_main"

    monkeypatch.setattr(ocrun, "execute", _fake_execute(QUOTA_ERROR_STREAM, 0))
    code = ocrun.main(["fix it", "--model", "deepseek-v4.1-flash", "--cwd", str(repo)])
    out2 = capsys.readouterr().out
    assert code == 1
    assert json.loads(out2)["failure"]["kind"] == "quota"


def test_result_file_success_writes_utf8_json_after_the_run(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    result_path = tmp_path / "run-result.json"

    def fake(cmd, cwd, timeout, env=None):
        assert not result_path.exists(), "result file existed during the run"
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake)
    code = ocrun.main([
        "fix it", "--model", "qwen3.8-flash", "--cwd", str(repo),
        "--result-file", str(result_path),
    ])
    out = capsys.readouterr().out
    assert code == 0
    raw = result_path.read_bytes()
    file_result = json.loads(raw.decode("utf-8"))
    assert file_result == json.loads(out)
    assert file_result["ok"] is True
    assert Path(file_result["run_dir"]).is_dir()
    assert Path(file_result["final_message_file"]).is_file()
    assert list(tmp_path.glob(f".{result_path.name}.*.tmp")) == []


def test_result_file_writes_a_failure_classification(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    result_path = tmp_path / "quota.json"
    monkeypatch.setattr(ocrun, "execute", _fake_execute(QUOTA_ERROR_STREAM, 0))
    code = ocrun.main([
        "fix it", "--model", "deepseek-v4.1-flash", "--cwd", str(repo),
        "--result-file", str(result_path),
    ])
    capsys.readouterr()
    assert code == 1
    file_result = json.loads(result_path.read_text(encoding="utf-8"))
    assert file_result["ok"] is False
    assert file_result["failure"]["kind"] == "quota"
    assert Path(file_result["run_dir"]).is_dir()
    assert Path(file_result["final_message_file"]).is_file()
    assert list(tmp_path.glob(f".{result_path.name}.*.tmp")) == []


def test_result_file_records_a_refusal_before_launch(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    capture = json.loads(
        (Path(__file__).parent / "fixtures/q421/devin-report-denied.json")
        .read_text(encoding="utf-8")
    )
    result_path = tmp_path / "refused.json"
    monkeypatch.setattr("hx.usage.load_policy", lambda: {})
    monkeypatch.setattr(
        ocrun, "execute", lambda *a, **k: pytest.fail("worker launched"))
    code = ocrun.main([
        "\n".join(capture["report_lines"]), "--model", "test-model",
        "--cwd", str(repo), "--headless", "--result-file", str(result_path),
    ])
    capsys.readouterr()
    assert code == 2
    file_result = json.loads(result_path.read_text(encoding="utf-8"))
    assert file_result["ok"] is False
    assert file_result["failure"]["kind"] == "admission"


def test_result_file_refuses_to_launch_when_stale(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    result_path = tmp_path / "stale.json"
    result_path.write_text("stale", encoding="utf-8")
    monkeypatch.setattr(
        ocrun, "execute", lambda *a, **k: pytest.fail("worker launched"))
    code = ocrun.main([
        "fix it", "--model", "qwen3.8-flash", "--cwd", str(repo),
        "--result-file", str(result_path),
    ])
    captured = capsys.readouterr()
    assert code == 1
    assert "already exists" in captured.err
    assert captured.out == ""
    assert result_path.read_text(encoding="utf-8") == "stale"
    assert list(tmp_path.glob(f".{result_path.name}.*.tmp")) == []


def test_default_routing_log_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HX_ROUTING_LOG", str(tmp_path / "routing.jsonl"))
    assert ocrun.default_routing_log() == tmp_path / "routing.jsonl"




def test_timeout_without_termination_confirmation(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, -1, timed_out=True, terminated=False))
    result = ocrun.run("big task", "qwen3.7-plus", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "termination-unconfirmed"
    assert result["retry_safe"] is False


def test_empty_output_exit_zero_is_incomplete(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute("", 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_garbage_output_exit_zero_is_incomplete(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(">{not json}\n\nmore garbage", 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_truncated_output_without_step_finish_is_incomplete(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _evt("step_start", {"id": "prt_1", "messageID": "msg_1"})
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_missing_session_id_is_incomplete(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = json.dumps({"type": "step_finish", "part": {"reason": "stop", "tokens": {"output": 1}}})
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_error_finish_reason_is_incomplete(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _evt("step_finish", {"reason": "error", "messageID": "msg_1", "tokens": {"output": 1}})
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_unresolved_tool_error_at_end_is_tool_failure(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = "\n".join(
        [
            _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
            _evt(
                "tool_use",
                {
                    "tool": "bash",
                    "callID": "toolu_err",
                    "state": {"status": "error", "error": "command failed"},
                },
            ),
        ]
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert "unresolved tool error" in result["failure"]["reason"].lower()


def test_resolved_tool_error_with_stop_is_ok(repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = "\n".join(
        [
            _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
            _evt(
                "tool_use",
                {
                    "tool": "bash",
                    "callID": "toolu_err",
                    "state": {"status": "error", "error": "command failed"},
                },
            ),
            _evt(
                "step_finish",
                {
                    "reason": "stop",
                    "messageID": "msg_1",
                    "tokens": {"total": 100, "input": 10, "output": 90, "reasoning": 0, "cache": {"write": 0, "read": 0}},
                    "cost": 0.001,
                },
            ),
        ]
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is True
    assert result["failure"] is None


def test_routing_log_uses_cwd_project_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Finding 9: ocrun logs to the project root of --cwd, not the caller's root."""
    repo = tmp_path / "effective_repo"
    repo.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo)

    assert result["ok"] is True
    expected_log = repo / ".hx" / "routing.jsonl"
    assert expected_log.exists()
    entry = json.loads(expected_log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["kind"] == "outcome"



def test_completed_read_mentioning_rejection_is_not_a_permission_failure(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful read whose output contains 'auto-rejected permission' must not fail the run."""
    read = _evt(
        "tool_use",
        {"tool": "read", "callID": "toolu_r", "state": {"status": "completed",
         "output": "- auto-rejected permission ask -> tool failure; external_directory"}},
    )
    lines = SUCCESS_STREAM.split("\n")
    stream = "\n".join([lines[0], read] + lines[1:])
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)
    assert result["ok"] is True, result["failure"]




def test_last_finish_tool_calls_is_incomplete_tool_failure(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = "\n".join(
        [
            _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
            _evt(
                "tool_use",
                {
                    "tool": "bash",
                    "callID": "toolu_1",
                    "state": {"status": "completed", "input": {"command": "ls"}, "output": "a.py\n"},
                },
            ),
            _evt(
                "step_finish",
                {
                    "reason": "tool-calls",
                    "messageID": "msg_1",
                    "tokens": {"total": 500, "input": 6, "output": 100, "reasoning": 0, "cache": {"write": 0, "read": 0}},
                    "cost": 0.001,
                },
            ),
        ]
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_last_finish_end_turn_is_success(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 7: 'end_turn' is a valid terminal finish reason."""
    stream = "\n".join(
        [
            _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
            _evt("text", {"text": "Done", "messageID": "msg_1"}),
            _evt(
                "step_finish",
                {
                    "reason": "end_turn",
                    "messageID": "msg_1",
                    "tokens": {"total": 200, "input": 6, "output": 50, "reasoning": 0, "cache": {"write": 0, "read": 0}},
                    "cost": 0.001,
                },
            ),
        ]
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is True
    assert result["failure"] is None


def test_last_finish_length_nonzero_output_is_incomplete_capability(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = "\n".join(
        [
            _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
            _evt("text", {"text": "partial output...", "messageID": "msg_1"}),
            _evt(
                "step_finish",
                {
                    "reason": "length",
                    "messageID": "msg_1",
                    "tokens": {"total": 32000, "input": 0, "output": 500, "reasoning": 31500, "cache": {"write": 0, "read": 0}},
                    "cost": 0.05,
                },
            ),
        ]
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 0))
    result = ocrun.run("x", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "capability"
    assert result["failure"]["reason"] == "incomplete event stream"


def test_timeout_confirmed_termination_has_no_retry_safe(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute("", -1, timed_out=True, terminated=True))
    result = ocrun.run("big task", "qwen3.7-plus", cwd=repo, routing_log=routing_log)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "tool"
    assert result["failure"]["reason"] == "timeout"
    assert "retry_safe" not in result


def test_ocrun_outcome_carries_decision_and_task_id(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    ocrun.run(
        "fix it",
        "qwen3.8-flash",
        cwd=repo,
        routing_log=routing_log,
        task_id="task_abc",
        decision_id="dec_xyz",
    )

    lines = routing_log.read_text(encoding="utf-8").strip().splitlines()
    entry = json.loads(lines[-1])
    assert entry["decision_id"] == "dec_xyz"
    assert entry["task_id"] == "task_abc"


def test_write_run_script_variant_only_when_declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "runs" / "vis-v"
    monkeypatch.setattr(ocrun, "declared_variants", lambda model: [])

    ocrun.write_run_script(run_dir, "p", "glm-5.3-flash", "medium", "vis-v", tmp_path)
    assert "--variant" not in (run_dir / "run.ps1").read_text(encoding="utf-8")

    monkeypatch.setattr(ocrun, "declared_variants", lambda model: ["medium"])
    ocrun.write_run_script(run_dir, "p", "glm-5.3-flash", "medium", "vis-v", tmp_path)
    script = (run_dir / "run.ps1").read_text(encoding="utf-8")
    assert "--variant 'medium'" in script


@pytest.mark.skipif(sys.platform == "win32", reason="Windows worker stdin is closed by the job bootstrap")
def test_execute_can_close_child_stdin(monkeypatch, tmp_path) -> None:
    seen = {}

    def popen(cmd, **kwargs):
        seen.update(kwargs)
        raise OSError("stop before launch")

    monkeypatch.setattr(ocrun.spawn, "Popen", popen)
    ocrun.execute(["worker"], tmp_path, 1.0, close_stdin=True)

    assert seen["stdin"] is subprocess.DEVNULL


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job and detached process")
@pytest.mark.parametrize("worker_times_out", [False, True])
def test_headless_worker_reaps_detached_descendants(worker_times_out) -> None:
    import _winapi

    worker = """
import subprocess
import sys
import time

base_python = getattr(sys, '_base_executable', None) or sys.executable
child = subprocess.Popen(
    [base_python, '-c', 'import time; time.sleep(20)'],
    creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
    stdout=sys.stdout,
    stderr=sys.stderr,
)
print(child.pid, flush=True)
print('worker stderr', file=sys.stderr, flush=True)
if sys.argv[1] == 'True':
    time.sleep(20)
"""
    code, out, err, timed_out, terminated = ocrun.execute(
        [sys.executable, "-c", worker, str(worker_times_out)], Path.cwd(), 5.0,
    )
    pid = int(out.strip())
    try:
        process = _winapi.OpenProcess(0x100001, False, pid)
    except OSError as exc:
        assert exc.winerror == 87
    else:
        try:
            status = _winapi.WaitForSingleObject(process, 2000)
            if status == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(process, 1)
            assert status == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(process)
    assert "worker stderr" in err
    assert timed_out is worker_times_out
    assert terminated
    if not worker_times_out:
        assert code == 0


LONG_RUN_PROMPT = (
    "Jotarium: Q-703\n"
    "Long run: this sweep may take hours.\n"
    "Progress: PROGRESS.md\n"
    "Invariants: none.\n"
    "Blast radius: nothing.\n"
)


def test_a_long_run_without_the_named_progress_file_records_a_warning(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    monkeypatch.setattr(ocrun, "PROGRESS_DEADLINE_S", 0.0)
    result = ocrun.run(LONG_RUN_PROMPT, "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert "progress_warning" in result
    assert "PROGRESS.md" in result["progress_warning"]
    entry = json.loads(routing_log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["progress_warning"] == result["progress_warning"]


def test_a_long_run_with_the_named_progress_file_records_no_warning(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "PROGRESS.md").write_text("step 1 done\n", encoding="utf-8")
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    monkeypatch.setattr(ocrun, "PROGRESS_DEADLINE_S", 0.0)
    result = ocrun.run(LONG_RUN_PROMPT, "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert "progress_warning" not in result


def test_a_short_run_is_not_checked_for_progress(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    result = ocrun.run(LONG_RUN_PROMPT, "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert "progress_warning" not in result


def test_a_prompt_without_the_long_run_marker_is_not_checked(
    repo: Path, routing_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocrun, "execute", _fake_execute(SUCCESS_STREAM, 0))
    monkeypatch.setattr(ocrun, "PROGRESS_DEADLINE_S", 0.0)
    result = ocrun.run("fix stats.py", "qwen3.8-flash", cwd=repo, routing_log=routing_log)

    assert "progress_warning" not in result


ACTIVE_WORKER = """
import json
import pathlib
import sys
import time

cwd = pathlib.Path(sys.argv[1])
for index in range(24):
    (cwd / "worker.txt").write_text(str(index), encoding="utf-8")
    time.sleep(0.10)
session = "ses_activity000000000000000000"
print(json.dumps({"type": "step_start", "sessionID": session, "part": {"id": "p1", "sessionID": session, "type": "step_start"}}), flush=True)
print(json.dumps({"type": "text", "sessionID": session, "part": {"text": "done", "sessionID": session, "type": "text"}}), flush=True)
print(json.dumps({"type": "step_finish", "sessionID": session, "part": {"reason": "stop", "sessionID": session, "type": "step-finish", "tokens": {"total": 10, "input": 1, "output": 9, "reasoning": 0, "cache": {"write": 0, "read": 0}}, "cost": 0.001}}), flush=True)
"""

FOREGROUND_LOOP = """
import pathlib
import sys
import time

cwd = pathlib.Path(sys.argv[1])
for index in range(100):
    (cwd / "worker.txt").write_text(str(index), encoding="utf-8")
    time.sleep(0.05)
"""


def test_activity_limits_defaults_and_timeout_override() -> None:
    assert ocrun.activity_limits({}, None) == (900.0, 14400.0)
    assert ocrun.activity_limits({"ocrun": {"idle_timeout_s": 12, "max_runtime_s": 30}}, None) == (12.0, 30.0)
    assert ocrun.activity_limits({"ocrun": {"idle_timeout_s": 12, "max_runtime_s": 30}}, 5.0) == (12.0, 5.0)
    policy = json.loads((Path(__file__).resolve().parent.parent / "policy.json").read_text(encoding="utf-8"))
    assert policy["ocrun"]["idle_timeout_s"] == 900
    assert policy["ocrun"]["max_runtime_s"] == 14400


def test_working_run_past_idle_limit_finishes_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.setattr(ocrun, "build_command", lambda *a, **k: [sys.executable, "-c", ACTIVE_WORKER, str(cwd)])
    monkeypatch.setattr(ocrun, "ACTIVITY_PATH_REFRESH_S", 0.05)
    policy = {"ocrun": {"require_idle_pane_check": False, "idle_timeout_s": 1.2, "max_runtime_s": 10.0}}
    started = time.monotonic()
    result = ocrun.run(
        "work steadily", "test-model", cwd=cwd, policy=policy, routing_log=tmp_path / "routing.jsonl"
    )
    elapsed = time.monotonic() - started
    assert result["ok"] is True, result["failure"]
    assert result["failure"] is None
    assert elapsed > 2.0, "run must outlive the idle limit while files keep changing"
    assert result["session_id"] == "ses_activity000000000000000000"


def test_silent_run_stops_with_idle_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.setattr(
        ocrun, "build_command", lambda *a, **k: [sys.executable, "-c", "import time; time.sleep(5)"]
    )
    policy = {"ocrun": {"require_idle_pane_check": False, "idle_timeout_s": 0.25, "max_runtime_s": 10.0}}
    started = time.monotonic()
    result = ocrun.run(
        "go silent", "test-model", cwd=cwd, policy=policy, routing_log=tmp_path / "routing.jsonl"
    )
    elapsed = time.monotonic() - started
    assert result["ok"] is False
    assert result["failure"] == {"kind": "tool", "reason": "idle-timeout"}
    assert elapsed < 2.0
    assert "retry_safe" not in result


@pytest.mark.parametrize("use_timeout_override", [False, True])
def test_max_runtime_ceiling_stops_an_active_run_with_its_own_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_timeout_override: bool
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.setattr(ocrun, "build_command", lambda *a, **k: [sys.executable, "-c", FOREGROUND_LOOP, str(cwd)])
    policy = {
        "ocrun": {
            "require_idle_pane_check": False,
            "idle_timeout_s": 5.0,
            "max_runtime_s": 0.35 if not use_timeout_override else 100.0,
        }
    }
    kwargs = {"timeout": 0.35} if use_timeout_override else {}
    started = time.monotonic()
    result = ocrun.run(
        "keep writing", "test-model", cwd=cwd, policy=policy,
        routing_log=tmp_path / "routing.jsonl", **kwargs,
    )
    elapsed = time.monotonic() - started
    assert result["ok"] is False
    assert result["failure"] == {"kind": "tool", "reason": "max-runtime"}
    assert elapsed < 2.0


def _git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)


def test_activity_tracker_rebases_git_paths_onto_a_subfolder_cwd(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sub = repo / "sub"
    sub.mkdir(parents=True)
    _git_repo(repo)
    worker = sub / "worker.txt"
    worker.write_text("one", encoding="utf-8")
    other = repo / "other.txt"
    other.write_text("outside", encoding="utf-8")
    tracker = ocrun._ActivityTracker(sub)
    assert tracker._git is True
    assert tracker.poll() is False
    other.write_text("outside changed", encoding="utf-8")
    assert tracker.poll() is False, "paths outside cwd are ignored"
    worker.write_text("two changed", encoding="utf-8")
    assert tracker.poll() is True


def test_activity_tracker_reads_non_ascii_git_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    target = repo / "café-文件.txt"
    target.write_text("one", encoding="utf-8")
    tracker = ocrun._ActivityTracker(repo)
    assert tracker._git is True
    assert tracker.poll() is False
    target.write_text("two much longer", encoding="utf-8")
    assert tracker.poll() is True


def test_activity_tracker_git_poll_has_no_optional_locks_and_excludes_hx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    (repo / ".hx").mkdir()
    seen: list[list[str]] = []
    original = ocrun.spawn.run

    def recorded(argv, **kwargs):
        seen.append(list(argv))
        return original(argv, **kwargs)

    monkeypatch.setattr(ocrun.spawn, "run", recorded)
    ocrun._ActivityTracker(repo)
    status_calls = [argv for argv in seen if "status" in argv]
    assert status_calls, "tracker never queried git status"
    argv = status_calls[-1]
    assert "--no-optional-locks" in argv
    assert "-z" in argv
    assert ":(exclude).hx" in argv
    assert any("**/.hx/**" in part for part in argv)


def test_activity_tracker_scans_changed_paths_on_a_slow_cadence(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    target = cwd / "worker.txt"
    target.write_text("one", encoding="utf-8")
    tracker = ocrun._ActivityTracker(cwd)
    calls: list[int] = []
    original = tracker._changed_paths

    def counted() -> set[str]:
        calls.append(1)
        return original()

    tracker._changed_paths = counted
    assert tracker.poll() is False
    assert tracker.poll() is False
    assert calls == [], "cheap polls must not scan changed paths"
    target.write_text("two changed", encoding="utf-8")
    assert tracker.poll() is True, "known changed paths are fingerprinted every poll"
    assert calls == []
    tracker._last_scan = time.monotonic() - (ocrun.ACTIVITY_PATH_REFRESH_S + 1)
    tracker.poll()
    assert len(calls) == 1


def test_fallback_scan_does_not_follow_junctions_or_symlinks(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("one", encoding="utf-8")
    link = cwd / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            completed = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True,
                text=True,
            )
            if completed.returncode != 0:
                pytest.skip("cannot create a symlink or junction")
        else:
            pytest.skip("cannot create a symlink")
    tracker = ocrun._ActivityTracker(cwd)
    assert not any("secret" in rel for rel in tracker._files)
    outside_file.write_text("two much longer", encoding="utf-8")
    assert tracker.poll() is False


def test_extra_watched_file_growth_counts_as_activity(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    transcript = tmp_path / "export.jsonl"
    transcript.write_text("line one\n", encoding="utf-8")
    tracker = ocrun._ActivityTracker(cwd, extra_files=(transcript,))
    assert tracker.poll() is False
    transcript.write_text("line one\nline two grew the transcript\n", encoding="utf-8")
    assert tracker.poll() is True


@pytest.mark.parametrize("worker", ["opencode", "codex"])
def test_visible_runs_keep_the_old_1800_second_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: str
) -> None:
    captured: dict[str, float] = {}
    monkeypatch.setattr(ocrun, "launch_visible", lambda script: True)

    def fake_wait(done: Path, timeout: float) -> bool:
        captured["timeout"] = timeout
        return False

    monkeypatch.setattr(ocrun, "wait_for_done", fake_wait)
    monkeypatch.setattr(ocrun, "find_codex_rollout", lambda *a, **k: (None, None))
    monkeypatch.setattr(ocrun, "find_session_by_title", lambda *a, **k: None)
    policy = {"ocrun": {"require_idle_pane_check": False, "max_runtime_s": 14400.0}}
    ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=tmp_path,
        timeout=None,
        mode="visible",
        worker=worker,
        policy=policy,
        routing_log=tmp_path / "routing.jsonl",
    )
    assert captured["timeout"] == 1800.0


def test_progress_file_changes_count_as_activity(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    cwd.mkdir()
    tracker = ocrun._ActivityTracker(cwd, "Jotarium: Q-9")
    assert tracker.poll() is False
    progress = cwd / ".artifacts" / "Q-9" / "PROGRESS.md"
    progress.parent.mkdir(parents=True)
    progress.write_text("Progress: 10% started\n", encoding="utf-8")
    assert tracker.poll() is True
    assert tracker.poll() is False
    progress.write_text("Progress: 20% a longer step note\n", encoding="utf-8")
    assert tracker.poll() is True
    declared = tmp_path / "declared-progress.md"
    declared.write_text("first", encoding="utf-8")
    declared_tracker = ocrun._ActivityTracker(
        cwd, f"Progress: {declared}\nLong run: yes\n"
    )
    assert declared_tracker.poll() is False
    declared.write_text("second write", encoding="utf-8")
    assert declared_tracker.poll() is True
