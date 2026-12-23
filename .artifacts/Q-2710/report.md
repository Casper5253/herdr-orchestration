# Q-2710 — focused synthetic reset admission probes

Base: exact `bc65b0aeedc90f031de90890deba66b7c84322b8` (origin/sol2/q2684-seat-free), brief commit `bb816f44f1d76a692449ada4bb09b77334b90d86`. Scratch probes only in `.artifacts/Q-2710/scratch/test_q2710_admission_probes.py`; no product edits; original `tests/test_seat_free.py` preserved and re-verified (**10 passed**, unchanged).

## Measured result: 7 of 8 probes reproduce incorrect acceptance — all exit 0, `free: True`, `reason: None`

Each probe ran the real `seat_free.inspect("opencode")` against the mandated hostile fixture (fake-host pattern from `tests/test_seat_free.py`). "Accepted" means the command would print `free …` and exit 0 — a close would proceed.

| # | probe | observed | classification |
|---|-------|----------|----------------|
| 1 | incomplete composer capture (`complete=False`, `how="screen"`, visible region empty) | exit 0, free | **direct brief violation** — the proof-of-empty never established; `_read_composer` called without `require_complete` (seat_free.py:154) |
| 2 | PID zero | exit 0, free, prints `pid=0` | **direct brief violation** — "PID proof" absent; `isinstance(pid,int)` accepts 0/negatives (seat_free.py:140-143) |
| 3 | `created_ms` missing | exit 0, free | **direct brief violation** — no window-generation validation anywhere in inspect(); same-address replacement undetectable |
| 4 | session missing (`session_id=None`) | exit 0, free, prints `session=none` | **direct brief violation** — brief requires address/PID/session proof; absence reported but not refused |
| 5 | devin pane alias (`session_id="devin-pane:t12"`, empty composer parsing correctly via `❭` line) | exit 0, free, prints the alias as session | **direct brief violation** — alias is invariant across a same-address reset (Q-2709 audit); presenting it as session proof is misproof. NOTE: the first fixture revision accidentally passed because the synthetic devin screen didn't parse — a fixture artifact, corrected; the reproduction is real |
| 6 | outbound unresolved `uncertain` (seat is SENDER, target another member) | exit 0, free | **direct brief violation** — `_record_blocks_seat` (seat_free.py:55) matches `target` only; outbound staged/uncertain work is never examined |
| 7 | queue discovery silent skip (every member cwd missing/unreadable; pending brief exists in the undiscovered project) | exit 0, free | **direct brief violation** — `say_queue.roots()` skips silently (Q-2709 audit coverage gap 1); `_waiting_reason` finds nothing and no error surfaces — undiscovery is indistinguishable from empty |

## Positive pin (passing, correct today)

8. queue machinery itself raising → refused `cannot read queue`, exit 3 — the explicit-exception path is fail-closed; the defect is only in the *silent* paths.

## Violations vs hardening

All seven reproductions are direct violations of the brief's proof contract ("exit 0 only for safe close, address/PID/session proof"), not optional hardening — each admits a close with a stated proof element absent, forged-by-alias, or unexamined. Additional hardening NOT probed as violations (worth noting for Astra Q-2704): the single-read TOCTOU — roster, composer, leases, queue are read once with no byte-identical revalidation before exit 0 (the `clear_verified_reset_hold` pattern); and no runtime budget enforcement (3 s) exists in the command.

## Exact results / reproduction count

- scratch probes: **7 failed (reproductions), 1 passed** — one attempt, no iteration needed (brief's three-attempt stop never approached)
- preserved suite: `tests/test_seat_free.py` **10 passed** unmodified
- locked venv per brief; no live reset, host, browser or launcher; all fixtures synthetic
