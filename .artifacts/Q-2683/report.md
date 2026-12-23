# Q-2683 — placement replay verdict correction and scratch isolation

Base: exact `d03998851dabc7789e2294b43de044bef8054426` (cloud/q2673-placement-harness).
Brief commit `d74f21dd16e895f7bda31c119db4eb9cf9dd9ffa`.

## Corrections delivered (harness only — `.artifacts/Q-2683/harness/` + focused tests)

1. **Verdict inversion fixed.** Assertions now state correct behavior; a FAILED
   defect assertion demonstrates the defect, a passed one means correct behavior
   present (possibly fixed). Verdicts are computed only by the canonical portable
   classifier `classify_proof.py` — pure stdlib Python, invoked by the runner over
   its stdin/stdout contract — never inline PowerShell math. Four outcomes with
   distinct exit codes: `expected-incident-reproduction` (0), `clean-control` (0),
   `unexpected-result` (2 — pins failing/harmful, no or partial defects,
   control broken), `infrastructure-failure` (3 — preflight failed, fake-host
   gap exit 3, or the launcher never reached the incident point at all).
2. **Executable truth-table tests** (`tests/test_q2683_classification.py`,
   18 passed in the locked venv) import and exercise the exact classifier
   module — the same file the runner shells out to, so there is no second
   implementation to drift. Coverage: each verdict's defining case, gate
   precedence (infrastructure beats everything), pins-failing is never
   "expected", zero-defects is never silently "reproduction", an exhaustive
   small truth table proving mutual exclusivity and that reproduction occurs
   for exactly one input class, plus the CLI contract. Stated limitation:
   PowerShell unavailable on this VM — fact COLLECTION (the runner's
   PowerShell half) is untested end-to-end; Windows execution remains pending.
3. **Scratch isolation.** Workdirs now live in `<repo>\.artifacts\Q-2683\scratch-*`
   — never TEMP. Recursive removal first validates the resolved absolute path
   (must be a `scratch-*` child directly beneath the artifact root) and warns
   instead of deleting on mismatch.
4. **Fail-closed child environment.** LOCALAPPDATA added (covers the install-dir
   fallback for hc/herdr-app); USERPROFILE/HOME cover the hx special resolver's
   `.local\bin` fallback; HX_POLICY_PATH/HX_DEVIN_CLOUD_WORKERS/HC_TERMINAL_ID
   harness-local as before. Preflight now verifies every one of these paths,
   not just the three tool resolutions.
5. **Launcher integrity proven.** sha256 recorded pre/post run;
   `launcher_unmodified` is the computed equality — never hardcoded.
6. README updated: exact command now `cd <repo>\.artifacts\Q-2683\harness` +
   `-Scenario incident|control`, verdict table, corrected cleanup section.

## Unresolved Windows blockers

- End-to-end execution still pending a Windows builder: PowerShell cannot run
  here and installation is policy-denied. The runner/fake PowerShell syntax is
  covered only by static balance checks; first real run may need trivial syntax
  fixes that do not change the design.
- Real herdr-app semantics (parking, tab-vs-split truthiness, async focus)
  remain unpinned — the harness's `never_materialize`/`focus_never_lands`
  scenario hooks are exactly where those facts plug in.

## Scope

`.artifacts/Q-2683/` + `tests/test_q2683_classification.py` only. No product
changes, no real host, no Windows execution claimed on Linux, no installs
beyond the locked venv, no full suite.
