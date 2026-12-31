from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hx import quiet


LIMIT = 2048


def py(script: str) -> list[str]:
    return [sys.executable, "-c", script]


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run_quiet(args: list[str]) -> int:
    return int(quiet.main(args))


def output_files(root: Path) -> list[Path]:
    return sorted(path for path in (root / ".hx" / "output").glob("quiet-*.log") if quiet._TOOL_LOG.match(path.name))


def test_registered_command_preserves_success_exit_and_short_output(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from hx.__main__ import main as hx_main

    rc = hx_main(["quiet", "--", *py("print('hello synthetic world')")])
    assert rc == 0
    shown = capsys.readouterr().out.replace("\r\n", "\n")
    assert shown == "hello synthetic world\n"
    assert "exit: 0" not in shown
    assert len(shown.encode()) <= LIMIT


def test_command_runs_without_shell_in_the_calling_working_folder(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = root / "folder with spaces"
    folder.mkdir()
    script = "import os,sys; print(os.getcwd()); print(sys.argv[1])"
    rc = quiet.main(["--", sys.executable, "-c", script, "argument with spaces"], cwd=folder)
    assert rc == 0
    shown = capsys.readouterr().out
    assert str(folder) in shown
    assert "argument with spaces" in shown


def test_nonzero_error_includes_two_surrounding_lines_and_exit(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "print('before2'); print('before1'); print('ERROR synthetic middle'); print('after1'); print('after2'); raise SystemExit(7)"
    rc = run_quiet(["--", *py(script)])
    assert rc == 7
    shown = capsys.readouterr().out
    for text in ["before2", "before1", "ERROR synthetic middle", "after1", "after2", "exit: 7"]:
        assert text in shown
    assert len(shown.encode()) <= LIMIT


def test_buried_error_is_not_missed_and_omission_is_counted(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lines = [f"noise-{number}" for number in range(400)]
    for number in range(30):
        lines[20 + number * 10] = f"ERROR synthetic-{number} " + ("x" * 160)
    script = f"print('\\n'.join({lines!r})); raise SystemExit(4)"
    rc = run_quiet(["--", *py(script)])
    assert rc == 4
    shown = capsys.readouterr().out
    assert "ERROR synthetic-0" in shown
    assert "error lines omitted" in shown
    assert "full output:" in shown
    assert len(shown.encode()) <= LIMIT


def test_known_runner_result_is_prioritized_on_success(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "print('start padding\\n' * 100); print('RESULT: synthetic answer 42'); print('end padding\\n' * 100)"
    assert run_quiet(["--", *py(script)]) == 0
    shown = capsys.readouterr().out
    assert "RESULT: synthetic answer 42" in shown
    assert len(shown.encode()) <= LIMIT


def test_lines_option_controls_error_context(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "print('pad\\n' * 180); print('context3'); print('context2'); print('context1'); print('ERROR here'); print('after1'); print('after2'); print('after3'); print('tail\\n' * 180); raise SystemExit(2)"
    assert run_quiet(["--lines", "3", "--", *py(script)]) == 2
    shown = capsys.readouterr().out
    body = shown.split("\n\n", 1)[1]
    for text in ["context3", "context2", "context1", "ERROR here", "after1", "after2", "after3"]:
        assert text in body


def test_secret_like_values_are_masked_in_view_and_stored_output(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    token = "synthetic-token-1234567890abcdef"
    script = f"print('API_TOKEN={token}'); print('Bearer {token}')"
    assert run_quiet(["--", *py(script)]) == 0
    shown = capsys.readouterr().out
    stored = output_files(root)[0].read_text(errors="replace")
    assert token not in shown
    assert token not in stored
    assert shown.count("<masked>") >= 2
    assert stored.count("<masked>") >= 2


def test_retention_removes_only_tool_files_after_seven_days(root: Path) -> None:
    assert run_quiet(["--", *py("print('old output')")]) == 0
    old = output_files(root)[0]
    old_time = time.time() - (8 * 24 * 60 * 60)
    os.utime(old, (old_time, old_time))
    foreign = old.with_name("quiet-foreign-copy.log")
    foreign.write_text("foreign file must remain")
    foreign_time = old_time
    os.utime(foreign, (foreign_time, foreign_time))

    assert run_quiet(["--", *py("print('new output')")]) == 0
    assert not old.exists()
    assert foreign.exists()
    assert len(output_files(root)) == 1


def test_retention_enforces_configured_total_size_without_touching_foreign_files(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quiet, "MAX_OUTPUT_BYTES", 120)
    assert run_quiet(["--", *py("print('a' * 90)")]) == 0
    first = output_files(root)[0]
    older = time.time() - 10
    os.utime(first, (older, older))
    foreign = first.with_name("quiet-foreign-large.log")
    foreign.write_text("z" * 200)
    assert run_quiet(["--", *py("print('b' * 90)")]) == 0
    assert not first.exists()
    assert foreign.exists()
    assert len(output_files(root)) == 1


@pytest.mark.parametrize("flags", [[], ["--full"]])
def test_oversize_log_keeps_masked_diagnostic_after_retention(root, capsys, monkeypatch, flags):
    monkeypatch.setattr(quiet, "MAX_OUTPUT_BYTES", 120)
    script = ("print('x' * 5000); print('API_TOKEN=synthetic-secret-12345'); "
              "print('ERROR final-diagnostic'); raise SystemExit(3)")
    assert run_quiet([*flags, "--", *py(script)]) == 3
    shown = capsys.readouterr().out
    assert "retention" in shown
    assert "exit: 3" in shown
    assert "ERROR final-diagnostic" in shown
    assert "synthetic-secret-12345" not in shown
    assert len(shown.encode()) <= LIMIT
    assert not output_files(root)


def test_binary_and_broken_text_do_not_crash_or_exceed_cap(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "import sys; sys.stdout.buffer.write(bytes(range(256)) * 30); raise SystemExit(3)"
    assert run_quiet(["--", *py(script)]) == 3
    shown = capsys.readouterr().out
    assert "exit: 3" in shown
    assert len(shown.encode()) <= LIMIT
    assert output_files(root)[0].read_bytes()


def test_single_five_mb_line_keeps_error_context_within_cap(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "print('a' * 2500000 + ' ERROR five-megabyte-middle ' + 'b' * 2500000); raise SystemExit(6)"
    assert run_quiet(["--", *py(script)]) == 6
    shown = capsys.readouterr().out
    assert "ERROR five-megabyte-middle" in shown
    assert len(shown.encode()) <= LIMIT
    assert output_files(root)[0].stat().st_size >= 5_000_000


def test_no_output_passes_through_as_empty_and_empty_file_is_kept(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_quiet(["--", *py("pass")]) == 0
    assert capsys.readouterr().out == ""
    assert output_files(root)[0].read_bytes() == b""


def test_killed_command_preserves_its_return_code(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    kill = getattr(signal, "SIGKILL", signal.SIGTERM)
    script = f"import os,signal; os.kill(os.getpid(), {kill})"
    rc = run_quiet(["--", *py(script)])
    if os.name == "posix":
        assert rc == -kill
        assert f"exit: {-kill}" in capsys.readouterr().out
    else:
        assert rc != 0
        assert "exit:" in capsys.readouterr().out


def test_command_asking_for_input_receives_eof(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "import sys; print('eof' if sys.stdin.read() == '' else 'input')"
    assert run_quiet(["--", *py(script)]) == 0
    assert "eof" in capsys.readouterr().out


def test_long_run_prints_a_sign_of_life(root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quiet, "HEARTBEAT_SECONDS", 0.03)
    assert run_quiet(["--", *py("import time; time.sleep(0.12); print('done')")]) == 0
    shown = capsys.readouterr().out
    assert "still running" in shown
    assert "done" in shown


def test_full_prints_complete_masked_output(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = "\n".join(f"line-{number}" for number in range(240))
    script = f"print({payload!r})"
    assert run_quiet(["--full", "--", *py(script)]) == 0
    shown = capsys.readouterr().out
    assert "line-0" in shown and "line-239" in shown
    assert len(shown.encode()) > LIMIT


def test_each_run_gets_a_unique_log_without_overwriting(root: Path) -> None:
    assert run_quiet(["--", *py("print('first')")]) == 0
    assert run_quiet(["--", *py("print('second')")]) == 0
    files = output_files(root)
    assert len(files) == 2
    assert files[0].read_bytes() != files[1].read_bytes()


def test_show_grep_uses_context_and_stays_capped(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = "\n".join(f"noise-{number}" for number in range(240)) + "\nneedle-line\n" + "\n".join(f"tail-{number}" for number in range(240))
    assert run_quiet(["--full", "--", *py(f"print({payload!r})")]) == 0
    capsys.readouterr()
    log = output_files(root)[0]
    assert run_quiet(["--show", str(log), "--grep", "needle", "--around", "1"]) == 0
    shown = capsys.readouterr().out
    assert "needle-line" in shown
    assert len(shown.encode()) <= LIMIT


def test_show_full_reads_the_complete_file(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = "\n".join(f"full-{number}" for number in range(240))
    assert run_quiet(["--full", "--", *py(f"print({payload!r})")]) == 0
    capsys.readouterr()
    log = output_files(root)[0]
    assert run_quiet(["--show", str(log), "--full"]) == 0
    shown = capsys.readouterr().out
    assert "full-0" in shown and "full-239" in shown
    assert len(shown.encode()) > LIMIT


def test_failure_without_a_diagnostic_says_so_and_keeps_tail(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "print('plain noise\\n' * 300); raise SystemExit(7)"
    assert run_quiet(["--", *py(script)]) == 7
    shown = capsys.readouterr().out
    assert "no actionable diagnostic found" in shown
    assert "plain noise" in shown


def test_multibyte_clipping_stays_valid_and_preserves_stored_bytes(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "import sys; sys.stdout.buffer.write(('é' * 1600).encode()); raise SystemExit(1)"
    assert run_quiet(["--", *py(script)]) == 1
    shown = capsys.readouterr().out
    assert len(shown.encode()) <= LIMIT
    assert "�" not in shown
    assert output_files(root)[0].read_bytes().startswith("é".encode())


def test_stderr_is_merged_in_order_and_status_is_preserved(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = "import sys; print('stdout-before'); print('ERROR stderr-middle', file=sys.stderr); print('stdout-after'); raise SystemExit(3)"
    assert run_quiet(["--", *py(script)]) == 3
    shown = capsys.readouterr().out
    assert "ERROR stderr-middle" in shown
    assert "exit: 3" in shown


def test_missing_show_file_and_spawn_failure_are_visible(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_quiet(["--show", str(root / "missing.log")]) == 2
    assert "missing.log" in capsys.readouterr().err
    assert run_quiet(["--", str(root / "definitely-not-a-command-q3483")]) == 127
    assert "failed to start" in capsys.readouterr().err


def _byte_command(data: bytes, status: int = 0) -> list[str]:
    return py(f"import sys; sys.stdout.buffer.write({data!r}); sys.stdout.flush(); raise SystemExit({status})")


@pytest.mark.parametrize("size", [0, 3, 2048])
def test_small_success_output_passes_through_exactly_without_header(root: Path, capsys: pytest.CaptureFixture[str], size: int) -> None:
    payload = (b"x" * (size - 1) + b"\n") if size else b""
    assert run_quiet(["--", *_byte_command(payload)]) == 0
    assert capsys.readouterr().out.encode() == payload


@pytest.mark.parametrize("size", [0, 3, 2048])
def test_small_failure_output_has_only_an_exit_suffix(root: Path, capsys: pytest.CaptureFixture[str], size: int) -> None:
    payload = (b"x" * (size - 1) + b"\n") if size else b""
    assert run_quiet(["--", *_byte_command(payload, 7)]) == 7
    assert capsys.readouterr().out.encode() == payload + b"exit: 7\n"


@pytest.mark.parametrize("kind", ["assignment", "assignment-space", "bearer"])
def test_masking_writer_masks_a_marker_split_at_every_position(tmp_path: Path, kind: str) -> None:
    secret = b"synthetic-secret-value-123456789"
    marker = (b"TOKEN=" + secret if kind == "assignment" else
             b"TOKEN= " + secret if kind == "assignment-space" else b"Bearer " + secret)
    payload = b"before " + marker + b" after\n"
    for position in range(len(payload) + 1):
        path = tmp_path / f"{kind}-{position}.log"
        writer = quiet.MaskingWriter(path)
        writer.write(payload[:position])
        writer.write(payload[position:])
        writer.close()
        stored = path.read_bytes()
        assert secret not in stored, (kind, position, stored)
        assert b"<masked>" in stored, (kind, position, stored)
        assert stored.startswith(b"before "), (kind, position, stored)
        assert stored.endswith(b" after\n"), (kind, position, stored)
        capture = quiet.Capture(["synthetic"], 0, 0.0, len(payload), len(stored), path)
        assert quiet.render_capture(capture).encode() == stored, (kind, position, stored)
        assert quiet.render_capture(capture, full=True).encode() == stored, (kind, position, stored)


def test_masking_writer_long_line_uses_overlap_without_losing_split_marker(tmp_path: Path) -> None:
    secret = b"synthetic-long-line-secret-123456789"
    marker = b"TOKEN=" + secret + b" "
    # With 997-byte writes the first hard 64 KiB piece would otherwise cut
    # this marker seven bytes into it; the overlap must move that cut.
    position = 66360
    filler = 100000 - position - len(marker)
    payload = (b"a" * position) + marker + (b"b" * filler) + b" tail\n"
    path = tmp_path / "long.log"
    writer = quiet.MaskingWriter(path)
    for offset in range(0, len(payload), 997):
        writer.write(payload[offset:offset + 997])
    writer.close()
    stored = path.read_bytes()
    assert secret not in stored
    assert b"<masked>" in stored
    assert stored.endswith(b" tail\n")


def test_masked_small_output_is_exact_in_short_full_and_stored_file(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    secret = b"synthetic-exact-secret-123456789"
    expected = b"before TOKEN=<masked> and Bearer <masked> after\n"
    script = (
        "import sys; "
        f"sys.stdout.buffer.write(b'before TOKEN={secret.decode()} and Bearer {secret.decode()} after\\n'); "
        "sys.stdout.flush()"
    )
    assert run_quiet(["--", sys.executable, "-c", script]) == 0
    assert capsys.readouterr().out.encode() == expected
    stored = output_files(root)[-1].read_bytes()
    assert stored == expected
    assert run_quiet(["--full", "--", sys.executable, "-c", script]) == 0
    assert capsys.readouterr().out.encode() == expected
    assert output_files(root)[-1].read_bytes() == expected
    assert secret not in stored


_REPO_ROOT = Path(__file__).parents[1]


def _encoding_child_script(tmp_path: Path) -> Path:
    script = tmp_path / "encoding-child.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.buffer.write('arrow ← emoji 😀 box ─\\n'.encode('utf-8'))\n"
        "sys.stdout.buffer.write(b'\\xffbroken\\n')\n"
        "sys.stdout.flush()\n"
        "raise SystemExit(3)\n",
        encoding="utf-8",
    )
    return script


def _real_quiet(args: list[str], tmp_path: Path, encoding: str | None) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["HX_PROJECT_ROOT"] = str(tmp_path)
    if encoding is None:
        env.pop("PYTHONIOENCODING", None)
    else:
        env["PYTHONIOENCODING"] = encoding
    return subprocess.run(
        [sys.executable, str(_REPO_ROOT / "hx"), "quiet", *args],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


@pytest.mark.parametrize("encoding", ["cp1252", None])
def test_real_pipe_output_is_utf8_and_preserves_child_exit(tmp_path: Path, encoding: str | None) -> None:
    child = _encoding_child_script(tmp_path)
    result = _real_quiet(["--", sys.executable, str(child)], tmp_path, encoding)
    expected = "arrow ← emoji 😀 box ─\n�broken\nexit: 3\n".encode("utf-8")
    assert result.returncode == 3
    assert result.stdout == expected
    assert b"charmap" not in result.stdout
    assert b"Traceback" not in result.stderr


@pytest.mark.parametrize("encoding", ["cp1252", None])
def test_real_show_pipe_output_is_utf8(tmp_path: Path, encoding: str | None) -> None:
    child = _encoding_child_script(tmp_path)
    first = _real_quiet(["--", sys.executable, str(child)], tmp_path, encoding)
    assert first.returncode == 3
    log = next((tmp_path / ".hx" / "output").glob("quiet-*.log"))
    shown = _real_quiet(["--show", str(log)], tmp_path, encoding)
    assert shown.returncode == 0
    assert "arrow ← emoji 😀 box ─".encode("utf-8") in shown.stdout
    assert "�broken".encode("utf-8") in shown.stdout
    assert b"charmap" not in shown.stdout
    assert b"Traceback" not in shown.stderr


def test_forced_display_failure_prints_ascii_path_and_exit_fallback(
        root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Cp1252OnlyBuffer:
        def __init__(self) -> None:
            self.data = bytearray()

        def write(self, data: bytes) -> int:
            text = data.decode("utf-8")
            text.encode("cp1252")
            self.data.extend(data)
            return len(data)

        def flush(self) -> None:
            return None

    class Stdout:
        encoding = "cp1252"

        def __init__(self) -> None:
            self.buffer = Cp1252OnlyBuffer()

        def write(self, text: str) -> int:
            raise OSError("display closed")

        def flush(self) -> None:
            return None

    stdout = Stdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    assert run_quiet(["--", *_byte_command("arrow ←\n".encode(), 3)]) == 3
    fallback = bytes(stdout.buffer.data)
    assert b"full output:" in fallback
    assert b"exit: 3" in fallback
    assert b"arrow" not in fallback
    assert fallback.decode("ascii")


@pytest.mark.parametrize("verdict", [
    "KeyError: 'events_log'",
    "E       AssertionError: assert False is True",
    "json.decoder.JSONDecodeError: Expecting value",
    "ImportError: attempted relative import with no known parent package",
])
def test_the_line_that_says_what_went_wrong_survives_a_crowd_of_mentions(root: Path, capsys, verdict: str) -> None:
    # Found on real output of 30 Dec 2026: "Traceback" stayed, the KeyError below it vanished without a note.
    mentions = [f"src/file{n}.py:{n}: log error and failed state for case {n}" for n in range(300)]
    payload = "\n".join([*mentions, "Traceback (most recent call last):", '  File "x.py", line 1', verdict, *["tail"] * 40])
    script = f"import sys; sys.stdout.buffer.write({payload.encode()!r}); raise SystemExit(1)"
    assert run_quiet(["--", *py(script)]) == 1
    shown = capsys.readouterr().out
    assert verdict in shown
    assert "error lines omitted" in shown
    assert len(shown.encode()) <= LIMIT


def test_broken_bytes_stay_inside_the_limit(root: Path, capsys) -> None:
    script = "import sys; sys.stdout.buffer.write(b'\\xe9' * 1600); raise SystemExit(1)"
    assert run_quiet(["--", *py(script)]) == 1
    assert len(capsys.readouterr().out.encode()) <= LIMIT


def test_key_error_keeps_its_name_and_real_secrets_stay_masked() -> None:
    assert quiet.mask_bytes(b"KeyError: 'events_log'") == b"KeyError: 'events_log'"
    token = b"ghp_" + b"a1B2" * 6
    for line in (b"KeyError: '" + token + b"'", b"API_KEY=abcd1234", b"my.KeyErrorToken: abcd1234", b"key: 'abcd1234'"):
        masked = quiet.mask_bytes(line)
        assert b"<masked>" in masked and b"abcd1234" not in masked and token not in masked, line
