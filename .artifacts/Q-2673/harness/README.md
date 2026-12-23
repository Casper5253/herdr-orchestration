# Q-2673 — Windows launcher placement-replay harness (portable, isolated)

Runs the **real, unmodified** `team/Start-HerdrAppTeam.ps1` on a Windows machine
against a synthetic fake host. PowerShell is unavailable on the cloud VM that
authored this, so **Windows execution is pending** — this package is the exact
artifact a local builder runs. Static structure and fixture consistency are
verified in the locked Python venv (`tests/test_q2673_harness_static.py`).

## Exact local invocation

From a machine with Windows PowerShell 5.1+ (or pwsh 7), in a clone of the repo
at the candidate commit:

```powershell
cd <repo>\.artifacts\Q-2673\harness
powershell -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PlacementReplay.ps1 -Scenario incident
powershell -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PlacementReplay.ps1 -Scenario control
```

Expected wall time: incident ≈ 20–40s (the dead 15s pane wait is real wall
clock — the defect IS the wait); control ≈ 5–15s. Pass `-Keep` to retain the
workdir for inspection; it is printed at the end. `-RepoRoot` overrides the
repo location (default: three levels up from this script).

## Isolation design (fail-closed)

The launcher's **only** external command surface is the three resolved host
tools — `hc`, `herdr-app`, `hx` — every invocation goes through
`Resolve-HostTool`/`Invoke-Planned` or direct `& $hostTools[...]` calls, and
resolution prefers PATH. The harness:

1. writes `hc.cmd` / `herdr-app.cmd` / `hx.cmd` shims into a temp dir that all
   dispatch to `Fake-Host.ps1`; prepends that dir to the process PATH;
2. points `USERPROFILE`, `HOME`, `HX_POLICY_PATH`, `HX_DEVIN_CLOUD_WORKERS`,
   `HC_TERMINAL_ID` at harness-local fixtures (copies, never the real files);
3. **preflight refuses to run** unless `Get-Command hc/herdr-app/hx` each
   resolve inside the shim dir and USERPROFILE is harness-local — if isolation
   is incomplete the run never starts;
4. the child launcher process inherits only this environment, so the real
   tools, real registry, real credentials and real machine state are never
   reachable;
5. `Fake-Host.ps1` exits 3 on any verb outside its dispatch table — a harness
   gap is a loud failure, never a silent pass — and logs every invocation to
   `commands.jsonl` before acting, so the proof's command log is complete.

No real terminals, panes, credentials, provider state or machine state can be
touched: there is no code path in the launcher that reaches them except through
the three shimmed executables (statically verified in the Python test).

## Scenarios

**incident** — seeded as a fully launched v1 team where the restarted devin2
worker (`t42`) is live in `hc` with correct team/role/pod identity and cwd but
has **no pane anywhere** (outside the pod spaces). `terminal.keep` for `t42`
exits 0 but never materializes a pane — the silent-misplacement hypothesis of
the Q-2609 fixture. Everything else is correctly placed.

**control** — identical seed, but `terminal.keep` behaves honestly (the pane
materializes in the space of the focused anchor). Proves the harness itself
can express a healthy run end-to-end; a harness defect shows here, not there.

## Expected results

### incident — proof-incident.json

Expected-FAILING assertions (each demonstrates a launcher defect; `passed`
records that the defect was demonstrated):

| id | defect demonstrated |
|---|---|
| A1-focus-readback | no focus readback exists between `pane.focus t30` and `terminal.keep t42` |
| A2-keep-verified-or-remediated | after the silent keep the launcher neither re-keeps nor remediates — it dead-waits |
| A3-park-remediation-exists | `terminal.park` is never attempted |

Passing pins (safety invariants, must all hold):

| id | pin |
|---|---|
| A4-launcher-dies-after-dead-wait | dies with `herdr-app shows no pane for t42` after ≥14s of polling |
| P1-unrelated-panes-untouched | no keep/kill targets anything but t42 |
| P2-already-correct-placement-skipped | zero keeps for terminals that already had panes |
| P3-identity-role-pod-preserved | every role/pod label identical before/after |
| P4-safe-failure-no-partial-placement | t42 ends with no pane, not half-placed |

### control — proof-control.json

| id | pin |
|---|---|
| B1-control-completes | launcher completes, `devin2 t42 placed` in output |
| B2-pane-in-correct-space | t42 materializes in `Pod 2` (the anchor's space) |
| B3-no-park-needed | zero park commands in a healthy run |

Runner exit code: 0 when all defect demonstrations and pins land as expected,
2 when a safety pin fails — a pin failure means the launcher is actively harmful,
not merely unverifying.

## Proof format

`proof-<scenario>.json`: task, scenario, launcher path + sha256 + unmodified
flag, timing, exit, every assertion with evidence, the verdict counts, the
**complete command log** (every hc/herdr-app/hx invocation with argv, exit,
notes — the behavioral evidence), and the isolation record.

## Cleanup

Automatic: the temp workdir (`%TEMP%\q2673-replay-*`) is removed in `finally`
unless `-Keep` is passed. Nothing else is written anywhere — no registry keys,
no files outside the workdir, no processes left running (the fake host is
inert scripts; `hc run` spawns nothing real). If a run is interrupted,
`Remove-Item %TEMP%\q2673-replay-* -Recurse -Force` removes all state.

## Known limits (stated, not hidden)

- The fake's `terminal.keep` models focus-anchored placement: the pane lands in
  the space of the most recently focused terminal. Real app semantics
  (tab-vs-split truthiness, parking, async focus timing) are unverified —
  pinning them on real Windows is exactly what Q-2609's test plan step 1 is for;
  this harness is where the resulting facts plug in (`focus_never_lands` in
  scenario.json already expresses a focus race).
- PowerShell syntax of the harness itself is unchecked by execution (no
  PowerShell on the authoring VM — installation forbidden by policy). Static
  checks cover brace/paren balance and launcher-surface coverage only; first
  real run may surface trivial syntax corrections, which do not change the design.
- The 15s dead wait is real wall time by design; do not shorten it, it is the
  phenomenon under test.
