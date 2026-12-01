# Q-1306 progress
Goal: prove or break the hx coordination protocol across crashes, concurrent callers and retries. Investigation playbook. Principles: Prove It Works, Model the Domain, Make Operations Idempotent.

## Retained evidence at resume
Measured independent models from the previous window: dead-owner mutex 5/24/112 states at 1/2/3 waiters; file admission 5/13/29 at 1/2/3 claimants; confirmation of one physical lead compaction 9 states; fixed-target runtime recovery 7 states. Model counterexamples exist for mutex exclusion, file ownership and duplicate guard charging. Controls removing these flaws eliminated each trace.
Indexed historical replay: 266 routing rows across three projects, 134 decisions, 41 linked outcome rows covering 36 distinct decisions, 5 unbound outcomes, 86 rows outside the projection, zero forbidden linked transitions. Six of 40 completed Herdr rows had null checkpoint references. Another 82 portfolio completion rows carried references. Current local replay pending.
Other candidates: generic done without a checkpoint, a repeated failed request counting one attempt twice, and foreign project closure releasing the same-named local task's machine seat.
Next: persist reconstructions, read current sources and skills, run Python checks and isolated red tests, publish first report, then complete replay, mutation controls and coverage. No implementation failure is confirmed by the retained in-memory evidence alone.
## First verified milestone
The recovered Python models, invariant declarations, six synthetic repros, statecharts, and fix specs are on disk. At 13:33 UTC all six real hx repros failed at their intended assertions. Checker baseline and nine mutations ran to completion. REPORT.md contains the first six confirmed findings. Next: direct local history replay, cross-subsystem crash boundaries and progress, source inventory, and final acceptance.
