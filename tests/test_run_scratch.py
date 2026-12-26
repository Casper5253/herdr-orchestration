"""Regression checks for the lifetime and scope of pytest scratch directories."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tools.run_scratch import RunScratch, _Owned


def test_killing_producer_releases_only_its_directory(tmp_path):
    parent = tmp_path / "pool"
    other = parent / "run-1"
    other.mkdir(parents=True)
    (other / "keep").write_text("peer")
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "evidence"
    target.write_text("kept")
    session = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from pathlib import Path; from tools.run_scratch import RunScratch; "
         "run=RunScratch(Path(sys.argv[1])); print(run.root,flush=True); time.sleep(60)",
         str(parent)],
        cwd=Path(__file__).absolute().parents[1], stdout=subprocess.PIPE, text=True,
    )
    try:
        line = session.stdout.readline().strip()
        assert line
        run = Path(line)
        assert run.parent == parent
        (run / "temporary").write_bytes(b"fixture")
        link = run / "node_modules"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                           capture_output=True, check=True)
        else:
            link.symlink_to(outside, target_is_directory=True)
    finally:
        session.kill()
        session.wait(timeout=10)
        session.stdout.close()
    until = time.monotonic() + 15
    while run.exists() and time.monotonic() < until:
        time.sleep(0.05)
    assert list(parent.iterdir()) == [other]
    assert (other / "keep").read_text() == "peer"
    assert target.read_text() == "kept"


def test_replaced_marker_prevents_even_partial_removal(tmp_path):
    run = _Owned(tmp_path)
    keep = run.root / "important"
    keep.write_text("unowned")
    run.marker.write_bytes(b"changed")
    with pytest.raises(ValueError, match="ownership"):
        run.close()
    assert keep.read_text() == "unowned"


def test_concurrent_runs_never_consume_each_others_files(tmp_path):
    a = RunScratch(tmp_path)
    try:
        b = RunScratch(tmp_path)
        try:
            assert a.root != b.root
            (a.root / "scratch").write_text("a")
        finally:
            b.close()
        assert (a.root / "scratch").read_text() == "a"
        assert not b.root.exists()
    finally:
        a.close()
    assert not list(tmp_path.iterdir())
