import json
from pathlib import Path
import subprocess
import sys

from tools.lead_inbox import snapshot


def test_inbox_only_surfaces_own_team_lead_receipts_and_requested_files(tmp_path):
    root = tmp_path.resolve()
    box = root / ".hx/outbox/dev__sol1"
    box.mkdir(parents=True)
    report = root / ".artifacts/Q-123/REPORT.md"
    report.parent.mkdir(parents=True)
    report.write_text("first")
    for n, (sender, target, state) in enumerate([
        ("dev-sol1", "dev-lead", "uncertain"),
        ("dev-sol1", "dev-astra", "pending"),
        ("dev-sol1", "dev-cloud1", "pending"),
        ("other-sol1", "dev-lead", "failed"),
        ("dev-sol1", "dev-lead", "delivered"),
    ]):
        key = f"{n:032x}"
        (box / (key + ".json")).write_text(json.dumps(dict(
            id=key, sender=sender, target=target, state=state, body="PRIVATE")))
    (box / ("a" * 32 + ".json")).write_text("{")
    before = snapshot(root, ["Q-123"], 0)
    assert len(before) == 3
    assert "pending" in before.values() and "uncertain" in before.values()
    report.write_text("other")
    assert snapshot(root, ["Q-123"], 0) != before
    assert not snapshot(root, ["Q-124"], 10**12)
    cmd = [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "tools/lead_inbox.py")]
    result = subprocess.run(cmd + ["Q-123"], cwd=root, capture_output=True, check=True)
    assert b"REPORT.md" in result.stdout and b"PRIVATE" not in result.stdout
    assert subprocess.run(cmd + ["../Q-123"], cwd=root, capture_output=True).returncode == 2
