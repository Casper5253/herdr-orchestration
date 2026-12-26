"""Run just these checks: python -I -S -B tests/test_own_scratch.py -v

Add --live to verify the calling terminal and time three 750-folder returns.
All disk fixtures belong to this invocation. Do not start the repository janitor.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import ctypes
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).absolute().parents[1]
TASK = "Q-2943"
LIVE = __name__ == "__main__" and "--live" in sys.argv
if os.name == "nt":
    import _winapi
    api = runpy.run_path(str(REPO / "team/own_scratch.py"))
    execute = api["execute"]
    state = execute.__globals__


@unittest.skipUnless(os.name == "nt", "requires Windows file handles")
class OwnScratch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="own-scratch-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.pool = self.home / "pool"
        self.peer = self.home / "peer"
        self.peer.mkdir()
        self.witness = self.peer / "untouched"
        self.witness.write_bytes(b"before")
        self.current = threading.local()
        config = patch.dict(state, REPO=REPO, POOL=self.pool.relative_to(REPO),
                            seat=lambda: getattr(self.current, "owner", "t1/1/dev-one"))
        config.start()
        self.addCleanup(config.stop)
        self.p, self.args = self.issue()
        self.keep = self.p / "first"
        self.keep.write_bytes(b"keep")

    def issue(self):
        result = execute(["new", TASK])
        path = Path(result["path"])
        self.assertEqual(self.pool, path.parent)
        self.assertEqual([path / ".own-scratch"], list(path.iterdir()))
        return path, ["clean", TASK, result["receipt"]]

    def intact(self):
        self.assertEqual(self.keep.read_bytes(), b"keep")
        self.assertEqual(self.witness.read_bytes(), b"before")

    def refuse(self, label, args=None, *, shifted=False):
        with self.assertRaises((api["Refused"], OSError, ValueError)) as caught:
            execute(self.args if args is None else args)
        if not shifted:
            self.intact()
        if __name__ == "__main__":
            err = caught.exception
            reason = str(err) if isinstance(err, api["Refused"]) else type(err).__name__
            print("REFUSED", label, "-", reason, flush=True)

    def test_only_exact_commands_no_delete_targets(self):
        buffer = ctypes.create_unicode_buffer(512)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(self.p), buffer, len(buffer))
        self.assertTrue(0 < n < len(buffer))
        short = buffer.value if "~" in buffer.value else str(self.pool / "R-TEST~1")
        live_label = r"C:\Users\caspe\Documents\Projects\todo-rpg"
        cases = {
            "outside": str(self.peer), "parent": str(self.pool), "drive-root": "C:\\",
            "live-Jotarium-folder-string": live_label, "Jotarium-data-string": r"C:\Users\caspe\AppData\Local\questlog",
            "wildcard": str(self.pool / "*"), "relative-dots": r"..\peer",
            "8.3-alias": short, "other-case-path": str(self.p).upper(),
            "unc": r"\\invalid\share", "device-path": "\\\\?\\" + str(self.p),
            "ADS": str(self.p) + ":stream", "own-full-path": str(self.p),
            "long-argument": "a" * 4096, "tracked-source-string": str(REPO / "team/seat_key.py"),
            "wrong-case-receipt": "A" * 32,
        }
        for label, raw in cases.items():
            with self.subTest(case=label):
                self.refuse(label, ["clean", TASK, raw])
        self.refuse("extra-target", [*self.args, str(self.peer)])
        self.refuse("task-traversal", ["new", "Q-1/../Q-2"])
        self.refuse("wrong-task", ["clean", "Q-1", self.args[-1]])
        self.refuse("unknown-receipt", ["clean", TASK, "0" * 32])
        self.refuse("no-receipt", ["clean", TASK])
        self.refuse("no-command", [])
        self.refuse("arbitrary-payload", ["new", TASK, "--", "whoami"])

    def test_junction_inside(self):
        sub = self.p / "profile"
        sub.mkdir()
        link = sub / "jump"
        _winapi.CreateJunction(str(self.peer), str(link))
        try:
            self.refuse("junction-inside")
            self.assertTrue(link.lstat().st_file_attributes & 1024)
        finally:
            link.rmdir()
        self.intact()

    def test_junction_above_and_root(self):
        for label, point in [("above", self.pool), ("root", self.p)]:
            safe = self.home / "parked"
            point.rename(safe)
            _winapi.CreateJunction(str(safe), str(point))
            try:
                self.refuse("junction-" + label, shifted=True)
                if point == self.pool:
                    self.refuse("issue-through-junction", ["new", TASK], shifted=True)
                self.assertTrue(point.lstat().st_file_attributes & 1024)
            finally:
                point.rmdir()
                safe.rename(point)
            self.intact()

    def test_hardlink_and_locked_file(self):
        other = self.p / "other"
        os.link(self.witness, other)
        self.refuse("hardlink-to-peer")
        other.unlink()
        # A newly reused NTFS name may inherit the old file's creation time.
        other = self.p / "held-open"
        other.write_bytes(b"open")
        with other.open("rb"):
            self.refuse("open-file")
        self.assertEqual(other.read_bytes(), b"open")
        execute(self.args)
        self.assertFalse(self.p.exists())

    def test_old_subtree(self):
        time.sleep(0.03)
        fresh, args = self.issue()
        preexisting = fresh / "older"
        self.peer.rename(preexisting)
        try:
            self.refuse("predates-allocation", args, shifted=True)
            self.assertEqual((preexisting / self.witness.name).read_bytes(), b"before")
        finally:
            preexisting.rename(self.peer)
        self.intact()

    def test_replaced_directory_and_rewritten_journal(self):
        parked = self.home / "parked"
        self.p.rename(parked)
        self.peer.rename(self.p)
        try:
            self.refuse("existing-folder-in-place-of-root", shifted=True)
            self.assertEqual((self.p / self.witness.name).read_bytes(), b"before")
        finally:
            self.p.rename(self.peer)
            parked.rename(self.p)
        self.intact()
        audit = self.p.with_suffix(".jsonl")
        issued = json.loads(audit.read_bytes())
        issued["task"] = "Q-1"
        audit.write_text(json.dumps(issued))
        self.refuse("tampered-record")
        audit.rename(self.home / "lost-log")
        self.refuse("missing-record")

    def test_audit_cannot_be_a_hardlink(self):
        audit = self.p.with_suffix(".jsonl")
        audit.rename(self.home / "original-log")
        os.link(self.witness, audit)
        self.refuse("linked-audit")

    def test_nested_peer_and_replaced_marker(self):
        self.current.owner = "t2/2/dev-two"
        peer, peer_args = self.issue()
        (peer / "proof").write_bytes(b"second")
        self.current.owner = "t1/1/dev-one"
        nested = self.p / "looks-ordinary"
        peer.rename(nested)
        self.refuse("renamed-nested-peer")
        self.assertEqual((nested / "proof").read_bytes(), b"second")
        nested.rename(peer)
        self.current.owner = "t2/2/dev-two"
        execute(peer_args)
        self.current.owner = "t1/1/dev-one"
        mark = self.p / ".own-scratch"
        mark.rename(self.home / "parked-marker")
        self.refuse("missing-marker")
        mark.touch()
        self.refuse("replaced-marker")

    def test_tampered_time(self):
        audit = self.p.with_suffix(".jsonl")
        issued = json.loads(audit.read_bytes())
        issued["issued_ns"] = 1
        audit.write_text(json.dumps(issued))
        self.refuse("rewritten-issue-time")

    def test_actual_deep_tree(self):
        deep = self.p / ("d" * max(1, 210 - len(str(self.p))))
        deep.mkdir()
        target = deep / ("e" * 80)
        self.assertGreaterEqual(len(str(target)), 260)
        extended = Path("\\\\?\\" + str(target))
        extended.write_bytes(b"x")
        try:
            self.refuse("long-descendant")
            self.assertEqual(extended.read_bytes(), b"x")
        finally:
            extended.unlink()

    def test_other_case_on_disk(self):
        alternate = self.p.with_name(self.p.name.upper())
        self.p.rename(alternate)
        self.refuse("root-renamed-to-other-case")

    def test_index_guard(self):
        # Query this checkout's real, unchanged index. Project its tracked "team"
        # paths onto a disposable fixture, without staging or changing any file.
        tracked = "team/seat_key.py"
        fixture = self.p / tracked
        fixture.parent.mkdir()
        fixture.write_bytes(b"tracked witness")
        run = state["run"]
        def projected(*argv):
            return run(*argv[:-1], ":(icase,literal)team")
        with patch.dict(state, run=projected):
            self.assertIn(tracked.encode() + b"\0", projected(api["GIT"], "--no-optional-locks",
                          "-C", str(REPO), "ls-files", "-z", "--cached", "--", "placeholder"))
            self.refuse("tracked-index-hit")
        self.assertEqual(fixture.read_bytes(), b"tracked witness")
        with patch.dict(state, GIT=str(self.home / "absent.exe")):
            self.refuse("index-check-unavailable")

    def test_two_seats_crossed_receipts_and_independent_success(self):
        self.current.owner = "t2/2/dev-two"
        other, args = self.issue()
        (other / "proof").write_bytes(b"second")
        self.refuse("other-seat")
        barrier = threading.Barrier(2)
        def wrong(owner, receipt):
            self.current.owner = owner
            barrier.wait(timeout=5)
            self.refuse("simultaneous-cross-seat", receipt)
        with ThreadPoolExecutor(2) as pool:
            one = pool.submit(wrong, "t1/1/dev-one", args)
            two = pool.submit(wrong, "t2/2/dev-two", self.args)
            one.result()
            two.result()
        self.assertEqual((other / "proof").read_bytes(), b"second")
        execute(args)
        self.intact()
        self.current.owner = "t1/3/dev-one"
        self.refuse("reused-terminal-id")
        self.current.owner = "t1/1/dev-one"
        execute(self.args)
        self.assertFalse(other.exists() or self.p.exists())

    def test_duplicate_return_and_exclusive_access(self):
        entered, resume = threading.Event(), threading.Event()
        check = api["untracked"]
        def pause():
            entered.set()
            self.assertTrue(resume.wait(5))
            check()
        with patch.dict(state, untracked=pause), ThreadPoolExecutor(1) as pool:
            first = pool.submit(execute, self.args)
            try:
                self.assertTrue(entered.wait(5))
                self.refuse("concurrent-same-receipt", shifted=True)
                with self.assertRaises(PermissionError):
                    self.p.rename(self.home / "swap")
                with self.assertRaises(PermissionError):
                    self.keep.rename(self.home / "escape")
            finally:
                resume.set()
            self.assertEqual(first.result()["removed"], 3)
        self.refuse("spent-receipt", shifted=True)
        self.assertFalse(self.p.exists())

    def test_profile_database_build_and_audit(self):
        for kind in ("profile/Default/Cache", "copies", "build/dist", "tests/one/two"):
            (self.p / kind).mkdir(parents=True)
        for file in ("profile/Default/Cache/item", "copies/week.sqlite", "build/dist/index.html",
                     "tests/one/two/result.json"):
            (self.p / file).write_bytes(b"test")
        out = execute(self.args)
        self.assertEqual((out["files"], out["bytes"], out["directories"], out["removed"]), (6, 20, 10, 16))
        self.assertFalse(self.p.exists())
        self.assertEqual(self.witness.read_bytes(), b"before")
        audit = self.p.with_suffix(".jsonl").read_text()
        self.assertNotIn(self.args[-1], audit)
        issued, prepared, done = map(json.loads, audit.splitlines())
        self.assertEqual((issued["root"], issued["task"], issued["owner"]),
                         (self.p.name, TASK, "t1/1/dev-one"))
        self.assertEqual(prepared["bytes"], 20)
        self.assertTrue(done["complete"])
        self.assertEqual(done["removed"], out["removed"])

    def test_cli_and_refusal_redaction(self):
        if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
            self.skipTest("run via the isolated command")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(api["main"](["new", TASK]), 0)
            issued = json.loads(out.getvalue())
            self.assertEqual(api["main"](["clean", TASK, issued["receipt"]]), 0)
            self.assertEqual(api["main"](["clean", TASK, issued["receipt"]]), 1)
        self.assertNotIn(issued["receipt"], err.getvalue())
        self.assertFalse(Path(issued["path"]).exists())

    def test_wrong_live_ancestor(self):
        terminal = dict(address="ta", state="live", pid=4294967295, created_ms=123,
                        labels=dict(team="dev", role="one"))
        with patch.dict(os.environ, HC_TERMINAL_ID="ta"), patch.dict(
                state, seat=api["seat"], run=lambda *args: json.dumps(terminal)):
            self.refuse("foreign-terminal-pid", ["new", TASK])

    def test_late_file_survives_and_partial_return_is_logged(self):
        late = self.p / "arrived-late"
        def late_write():
            api["untracked"]()
            late.write_bytes(b"untouched")
        with patch.dict(state, untracked=late_write), self.assertRaises(OSError):
            execute(self.args)
        self.assertEqual(late.read_bytes(), b"untouched")
        audit = self.p.with_suffix(".jsonl")
        result = json.loads(audit.read_text().splitlines()[-1])
        self.assertFalse(result["complete"])
        self.assertEqual(result["removed"], 2)
        self.refuse("reuse-after-interruption", shifted=True)
        self.assertEqual(late.read_bytes(), b"untouched")

    @unittest.skipUnless(LIVE, "run with --live inside a Herdr terminal")
    def test_live_batch(self):
        with patch.dict(state, seat=api["seat"]):
            with patch.dict(os.environ, {"HC_TERMINAL_ID": ""}):
                self.refuse("no-terminal", ["new", TASK])
            for i in range(3):
                root, args = self.issue()
                for _ in range(750):
                    child = Path(tempfile.mkdtemp(prefix="case-", dir=root))
                    (child / "out").write_bytes(b"x" * 256)
                begin = time.perf_counter()
                totals = execute(args)
                elapsed = time.perf_counter() - begin
                self.assertEqual((totals["files"], totals["directories"], totals["bytes"],
                                  totals["removed"]), (751, 751, 192000, 1502))
                self.assertFalse(root.exists())
                self.intact()
                print(f"BATCH {i+1}: {totals['removed']} entries removed in {elapsed:.3f}s", flush=True)


if __name__ == "__main__":
    if LIVE:
        sys.argv.remove("--live")
    unittest.main()
