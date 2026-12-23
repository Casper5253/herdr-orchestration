# Q-2589 — Executable failing replay: 23 Dec launcher placement failure

Target: `origin/main` exact `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7` (branch based
on it). Hypothesis source: Q-2609 fixture/report (`04ec92ea5914464906d3c71e6b8915fdcc1d6857`,
read via git show — not merged). Tests: `tests/test_q2589_placement_replay.py` — the
only file added; no product correction. Scope honored: no live app/panes, no machine
edits, no browser, no full suite.

## Explicit limitation — PowerShell unavailable

`pwsh`/`powershell` do not exist on this Linux cloud VM and the brief forbids
installing beyond the locked Python environment. `team/Start-HerdrAppTeam.ps1`
therefore cannot execute here. Per the brief's fallback, this replay provides:
(1) executable STRUCTURAL evidence — the launcher source text on b019ed1c is parsed
and the defect patterns asserted line-referenced; (2) a line-referenced Python
TRANSCRIPTION of the placement protocol driven against a scripted fake `herdr-app`
— labeled synthetic throughout, no claim about real Windows behavior.

## Recheck against current main — incident structure confirmed present on b019ed1c

- Builder placement block (lines 1008–1022): `pane.focus` fire-and-forget after
  `Wait-AppPane $builderAnchor`; never read back.
- `Place-AppTerminal` (380–389): first `terminal.keep` exit-0 breaks; only the
  literal error `no running terminal` retries; success never verified.
- `Wait-AppPane` (391–398): 15s poll at 250ms, then throws
  `herdr-app shows no pane for <t>; refusing to focus it.` — zero remediation.
- `terminal.park` count in the entire launcher: **0** — the manual recovery's first
  step is an operation the launcher never performs; reruns loop the failure.
- Safe guard present: builders already holding a pane are skipped
  (`already has a pane` / `-in $panes` / `continue`).

## Exact cases — before-state run: `4 failed, 4 passed`, exit status 1

### Replays (FAIL — demonstrating the defects)

| case | test | demonstration |
|------|------|---------------|
| focus never read back | `test_replay_focus_is_read_back_before_keep` | asserts a focus verification exists between `pane.focus` and `terminal.keep` in the builder block — none does; keep anchors to whatever is focused when processed (focus-race hypothesis B2 of Q-2609, structural half confirmed) |
| keep exit-0 unverified | `test_replay_keep_success_is_verified` | asserts placement verification inside Place-AppTerminal — none exists; silent success breaks the loop on the first try |
| no remediation | `test_replay_wait_loop_has_remediation` | asserts `terminal.park` appears in the launcher — it appears nowhere |
| incident behavioral transcription | `test_replay_incident_keep_succeeds_pane_never_appears` | scripted host: keep exits 0, pane never materializes (hypothesis B1 parked/mis-anchored terminal — SYNTHETIC). Protocol dies `refusing to focus` after the dead wait; recorded command log proves: exactly one keep, zero focus readbacks, zero park, zero retry |

### Pins (PASS — safe paths)

| test | what it pins |
|------|--------------|
| `test_pin_incident_structure_present` | line-referenced presence of the incident structure on b019ed1c (guards the replay against going stale after correction) |
| `test_pin_already_correct_placement_is_skipped` | already-correctly-placed builders are skipped — correction must preserve this |
| `test_pin_unrelated_panes_preserved_and_identity` | behavioral: failure path touches only builder+anchor terminals; unrelated pods' panes survive intact; role/pod identity respected |
| `test_pin_keep_failure_retries_within_deadline` | the one working retry path — nonzero keep exit retries until success (3 attempts to placed) |

## Distinguishability statement

Synthetic vs real: the transcription demonstrates what the protocol DOES given a
host behaving like the incident — it cannot distinguish whether the real terminal
was parked vs the focus raced (Q-2609 hypotheses B1/B2); that distinction requires
the Windows probe steps listed in the Q-2609 report. What IS proven here against
real code text: whichever of B1/B2 holds, the launcher cannot recover — it never
verifies focus, never verifies placement, and has no remediation path at all.

## Reproduction

```
.artifacts/cloud-env/Q-2589/bin/python -m pytest tests/test_q2589_placement_replay.py -q
# 4 failed, 4 passed — exit status 1 (full output: full-run.txt)
```
