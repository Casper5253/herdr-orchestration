# Q-2715 — adversarial paired placement verifier evidence

Base: exact `9827cb64405d371f2b55e73634a82102a07f98f2` (Q-2707 verifier guards), brief `9b72cf2facd12fd1ccabf6895f7f2bb1d56a38e6`. Scratch probes only in `.artifacts/Q-2715/scratch/`; verifier and all existing tests preserved untouched — re-verified green (**30 passed**: 18 Q-2692 + 12 Q-2707). Probing targeted only violations of the verifier's stated proof contract (complete/consistent paired evidence showing the required outcome), not its documented unprovables.

## Measured reproductions — 6 of 8 probes, exact outcomes

| # | hostile evidence | observed | contract says |
|---|------------------|----------|---------------|
| 1 | incident keep row `exit: 1` — the silent-success signature inverted | **exit 0 PASS** | 2 — row exit codes are never examined anywhere; the incident's core behavioral evidence (keep exiting 0 while doing nothing) is unverified |
| 2 | row order scrambled — `terminal.keep t42` before the `pane.focus t30` it answers | **exit 0 PASS** | 2 — all log checks are `any()` over unordered rows; sequence, the only thing making the replay an incident narrative, is unverified |
| 3 | `task` mismatch across the pair (`Q-2683` vs `Q-9999`) | **exit 0 PASS** | 2 — cross-run consistency compares launcher path and pre-hash only; proofs from different tasks pair freely |
| 4 | control facts record `exit_evidence_valid: false` (infrastructure-failure) | **exit 3 OBSERVED-FAILURE** | 2 — invalid/absent evidence means *nothing proven*, the contract's own definition of exit 2; routing it to 3 mislabels missing evidence as a witnessed placement failure |
| 5 | control log mutates an unrelated terminal (`terminal.kill t99` row) | **exit 0 PASS** | 2 — behavioral-shape verification is presence-only; extra mutations outside the scenario contract are unexamined, so a run that damaged foreign terminals still reads as clean |
| 6 | duplicate conflicting keep rows (one `exit: 0`, one `exit: 1`) | **exit 0 PASS** | 2 — multiplicity and contradiction inside the log are unexamined |

## Pins — correctly rejected today (2 passing probes)

7. swapped scenario files (incident dir holds the control proof) → exit 2, caught by scenario identity. 8. every `herdr-app ls` row stripped from both logs → exit 2, caught by the polling-plausibility check.

## Analysis for the correction owner

All five exit-0 reproductions share one shape: the verifier validates *presence* of required rows but nothing about *order, multiplicity, exit codes, or exclusivity* — the command log is treated as a set of required strings rather than a sequenced execution record. The minimal correction family: validate row exit codes (at least for the anchored focus/keep rows), enforce relative order of the incident sequence, compare `task` across the pair, and either bound the log to scenario-scoped verbs or flag foreign mutations. Probe 4 is a one-line routing fix (infrastructure-failure classifications move from `failures` to `errors`) but check the Q-2692 honest-negative intent before flipping — the distinction is whether "the run itself records infrastructure failure" was ever meant as observed-failure evidence; the stated contract (2 = nothing proven) says it was not.

## Exact results / reproduction count

- scratch probes: **6 failed (reproductions), 2 passed (pins)** — one attempt, no iteration needed
- preserved suites: Q-2692 + Q-2707 **30 passed** unmodified
- locked Python 3.11.18 venv; all evidence synthetic; no Windows replay, product edits, launcher, browser or live host
