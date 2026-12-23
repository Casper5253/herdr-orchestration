# Q-2683 — Windows launcher placement-replay harness (corrected, portable, isolated)

Runs the **real, unmodified** `team/Start-HerdrAppTeam.ps1` on a Windows machine
against a synthetic fake host. This is the corrected successor of the Q-2673
harness: verdict semantics fixed, scratch relocated inside the repo, child
environment fail-closed across every override. PowerShell is unavailable on the
authoring VM, so **Windows execution is pending**; classification logic itself
is proven executable here (`tests/test_q2683_classification.py`).

## Exact local invocation

From a machine with Windows PowerShell 5.1+ (or pwsh 7) and Python 3 on PATH
(the classifier is canonical Python — any hx machine has it), in a clone of
the repo at the candidate commit:

```powershell
cd <repo>\.artifacts\Q-2683\harness
powershell -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PlacementReplay.ps1 -Scenario incident
powershell -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PlacementReplay.ps1 -Scenario control
```

Expected wall time: incident ≈ 20–40s (the dead 15s pane wait is real wall
clock — the defect IS the wait); control ≈ 5–15s. `-Keep` retains the scratch
dir for inspection; `-RepoRoot` overrides the repo location.

## Verdict semantics (corrected in Q-2683; native exit evidence fail-closed in Q-2689)

Native exit evidence is part of every verdict: the runner clears
`$LASTEXITCODE` before launch, captures whatever evidence exists, and never
fabricates a code. An exception, a native nonzero exit, or missing/invalid
evidence is launcher failure evidence — missing/invalid evidence alone forces
`infrastructure-failure` because the outcome is unknowable, in BOTH scenarios,
no matter how green the pins. The incident scenario expects nonzero death
evidence (the 15s-wait throw); the control scenario must carry valid zero-exit
evidence — a control that prints `devin2 t42 placed` but exits nonzero is NOT
clean.

Assertions state **correct behavior**. A FAILED defect assertion demonstrates
the defect; a PASSED defect assertion means the correct behavior is present
(defect absent — possibly fixed). Verdicts come from the canonical portable
classifier `classify_proof.py` — the single implementation, exercised directly
by the Python truth-table tests:

| classification | meaning | exit |
|---|---|---|
| `expected-incident-reproduction` | incident reached; every defect assertion failed as designed; all safety pins pass | 0 |
| `clean-control` | control scenario healthy end-to-end | 0 |
| `unexpected-result` | pins failing (launcher harmful), no/partial defects (fixed? drifted?), control broken | 2 |
| `infrastructure-failure` | preflight failed, fake-host gap, or launcher never reached the point under test | 3 |

## Isolation design (fail-closed)

The launcher's only external command surface is the three resolved host tools
(`hc`, `herdr-app`, `hx`); resolution prefers PATH, and the hx fallback lives
under USERPROFILE. The harness:

1. writes `.cmd` shims for all three into a scratch-local shim dir and prepends
   it to PATH;
2. points `USERPROFILE`, `HOME`, `LOCALAPPDATA` (covers the install-dir
   fallback), `HX_POLICY_PATH`, `HX_DEVIN_CLOUD_WORKERS`, `HC_TERMINAL_ID` at
   harness-local fixtures — every override the launcher or its resolvers
   consult;
3. **preflight refuses to run** unless all three tools resolve inside the shim
   dir AND each of those env paths verifies harness-local;
4. `Fake-Host.ps1` exits 3 on any unknown verb — a harness gap is
   `infrastructure-failure`, never a silent pass;
5. launcher integrity is proven by sha256 pre/post hashes recorded in the
   proof (`launcher_unmodified` is computed, never hardcoded).

## Scenarios

**incident** — fully launched v1 team, restarted devin2 worker (`t42`) live
with correct identity/cwd but no pane anywhere; `terminal.keep` for `t42`
exits 0 silently (the Q-2609 silent-misplacement hypothesis).

**control** — identical seed, honest keep: proves the harness can express a
healthy run; a harness defect shows here first.

## Assertions

Incident defect assertions (correct behavior; expected to FAIL on current
main): A1 focus-readback before keep, A2 keep verified/remediated, A3
terminal.park remediation attempted. Safety pins (must PASS): A4 incident
death shape (15s dead wait for t42), P1 unrelated panes untouched, P2
already-correct placement skipped, P3 identity/role/pod preserved, P4 no
partial placement. Control pins: B1 completes, B2 pane in Pod 2, B3 no park.

## Required evidence for accepting either verdict

Before trusting a proof on the Windows builder, require ALL of:
1. `proof-incident.json` classified `expected-incident-reproduction` AND
   `proof-control.json` classified `clean-control` — the control is the only
   harness-fidelity gate, never accept the incident alone;
2. complete `command_log` in both proofs showing the expected herdr-app verb
   sequence (focus→keep for t42, nothing foreign);
3. `launcher_sha256_pre == launcher_sha256_post` (computed, never hardcoded);
4. valid exit evidence: nonzero for incident, zero for control;
5. a pinned fact sheet for real `terminal.keep`/`terminal.park`/focus semantics
   recorded on the same machine (Q-2609 step 1) — the fake's focus-anchored
   model is a hypothesis until then.

## Proof format

`proof-<scenario>.json`: launcher path + pre/post sha256 + computed unmodified
flag, timing, exit, classification + reasons, raw facts, defect assertions and
safety pins with evidence, the complete command log, the isolation record.

## Cleanup

Automatic: scratch lives in `<repo>\.artifacts\Q-2683\scratch-*` — inside the
repo, never TEMP. Removal validates the resolved absolute path (must be a
`scratch-*` child directly beneath the artifact root) before deleting; a
validation failure warns instead of deleting. With `-Keep` nothing is removed;
delete `scratch-*` folders manually at any time — they are inert files only.
`.artifacts` is gitignored; scratch never enters any branch.

## Known limits (stated, not hidden)

- PowerShell syntax of the runner/fake is checked only by static balance
  heuristics on the authoring VM; the first real Windows run may surface
  trivial syntax corrections that do not change the design. Fact collection
  (the PowerShell half) is untested end-to-end until then — the classification
  logic itself is fully tested.
- The classifier needs `python` on PATH in the runner shell; if missing, the
  proof is `infrastructure-failure` with the reason stated — never a guessed
  verdict.
- The fake models focus-anchored placement and the silent no-op; real app
  semantics (parking, tab-vs-split, async focus timing) remain to be pinned on
  real Windows per the Q-2609 plan.
- The 15s dead wait is real wall time by design; do not shorten it.
