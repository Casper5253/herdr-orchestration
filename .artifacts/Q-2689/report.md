# Q-2689 — placement harness native exit-code correction

Base exact `f2b040a11c2a88f2679ae956a61c47fe9e08612b` (cloud/q2683-placement-harness-correction, preserved — this branch adds commits, never rewrites). Brief `d0d13ed156720670332a3a289d45998b9891b0d9` — correction is `7c8d62a28bc626fb3b9bf99753665e8db9a0ad36`. Narrow offline correction to the Q-2683 harness only; no product edits, no live actions, no Windows run.

## The defect (Q-2686 confirmed)

`launcher_error` was set only in `catch`; native nonzero PowerShell child exits do not throw, and the catch even fabricated `$exitCode = 1`. A control run exiting 1 while printing `devin2 t42 placed` could classify `clean-control` — a false positive on exactly the evidence the Windows builder will rely on.

## Corrections (harness only, `.artifacts/Q-2683/harness/`)

1. **No fabricated evidence**: catch assigns `$exitCode = $LASTEXITCODE` like the try; `$exitCode = 1` exists nowhere.
2. **Stale-evidence neutralized**: `$global:LASTEXITCODE = $null` immediately before launch — if the child never starts, evidence is absent rather than stale.
3. **Fail-closed composite**: facts now carry `launcher_error = exception OR invalid-evidence OR exit≠0`, plus explicit `exit_evidence_valid` and `exit_code`. Control completion (`B1`/`reached_incident`) requires success output AND no exception AND valid evidence AND zero exit.
4. **Classifier gate**: missing/invalid exit evidence (including the absent key from an older runner) is `infrastructure-failure` in BOTH scenarios regardless of pins — the outcome is unknowable. Incident reproduction unaffected by nonzero exit (death is the expectation); control can never be clean with any failure evidence.
5. **Other native exit paths swept**: the classifier invocation already falls back to infrastructure when python is missing/failing — no other coerced-success paths exist (regression-pinned).
6. README: verdict semantics section documents fail-closed evidence; new "required evidence" section — both scenario verdicts, complete command logs, equal pre/post hashes, valid exit evidence per scenario, real keep/park/focus facts pinned on the same machine.

## Focused portable regression evidence (locked venv, 32 passed)

`tests/test_q2689_native_exit.py` (13 tests): nonzero native exit with otherwise clean control pins is NOT clean (the exact Q-2686 false positive), nonzero with incident pins still reproduces, true zero control clean, exception per-scenario, unknown/missing/absent evidence always infrastructure-failure even with byte-perfect pins — plus exact runner anchors (no fabricated codes, LASTEXITCODE cleared before launch, composite in facts, control completion chain, no other fabricated paths, brace balance). `tests/test_q2683_classification.py` (19 tests, fact shape updated one line) — full existing classifier coverage still green. **Linux cannot exercise PowerShell** — stated; what is proven is the complete decision logic and the runner's fact-collection anchors. Windows execution remains pending on the builder.

## Scope

`.artifacts/Q-2683/harness/` (runner, classifier, README), `tests/test_q2683_classification.py` (fact-shape one-liner), `tests/test_q2689_native_exit.py`, `.artifacts/Q-2689/`. Nothing else.
