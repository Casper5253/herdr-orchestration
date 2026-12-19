import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_invoke_planned_fake_command_harness_on_windows_powershell(tmp_path):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if os.name != "nt" or not powershell:
        pytest.skip("Windows PowerShell unavailable; run tests/fixtures/q2001-invoke-planned-harness.ps1 on Windows")
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(repo / "tests" / "fixtures" / "q2001-invoke-planned-harness.ps1"),
        str(repo), str(tmp_path),
    ], capture_output=True, text=True, timeout=30)
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "INVOKE-PLANNED-HARNESS PASS" in result.stdout
    assert "fake-provisioned-session-001" not in combined
