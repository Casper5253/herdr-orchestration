# Q-1306 progress
Goal: prove or break the hx coordination protocol across crashes, concurrent callers and retries. Investigation playbook. Principles: Prove It Works, Model the Domain, Make Operations Idempotent.

## Retained evidence at resume
Measured independent models from the previous window: dead-owner mutex 5/24/112 states at 1/2/3 waiters; file admission 5/13/29 at 1/2/3 claimants; confirmation of one physical lead compaction 9 states; fixed-target runtime recovery 7 states. Model counterexamples exist for mutex exclusion, file ownership and duplicate guard charging. Controls removing these flaws eliminated each trace.
Indexed historical replay: 266 routing rows across three projects, 134 decisions, 41 linked outcome rows covering 36 distinct decisions, 5 unbound outcomes, 86 rows outside the projection, zero forbidden linked transitions. Six of 40 completed Herdr rows had null checkpoint references. Another 82 portfolio completion rows carried references. Current local replay pending.
Other candidates: generic done without a checkpoint, a repeated failed request counting one attempt twice, and foreign project closure releasing the same-named local task's machine seat.
Next: persist reconstructions, read current sources and skills, run Python checks and isolated red tests, publish first report, then complete replay, mutation controls and coverage. No implementation failure is confirmed by the retained in-memory evidence alone.
## First verified milestone
The recovered Python models, invariant declarations, six synthetic repros, statecharts, and fix specs are on disk. At 13:33 UTC all six real hx repros failed at their intended assertions. Checker baseline and nine mutations ran to completion. REPORT.md contains the first six confirmed findings. Next: direct local history replay, cross-subsystem crash boundaries and progress, source inventory, and final acceptance.

## Q-1313 continuation plan (2026-12-02T18:18:12.1509527+08:00)

Fresh session from the study on disk. The Dec 1 session's last matching assistant planning entry (line 1708, topic-only extraction) still called out ledger replay, recovery, charts, real checks and crash boundaries. The first report already records six historical assertions. Open questions are whether current hx still has each behavior, which recorded transitions its models actually allow, and which recovery properties survive retries across publications.

1. Inventory authorized ledger files, project their recorded events into a model, validate the replay with controls, and save the replay evidence and conformance verdict.
2. Declare additional safety and recovery properties before checking them. Map actions and durable boundaries to source, run bounded checks and mutation controls, and document evidence per property.
3. Put shortest witnesses and their bounds beside the lifecycle diagrams. Reconcile the six historical findings with current source and isolated checks. Finish the report with the evidence, limits, and outside-check commands.

Each unit ends with a saved artifact and an entry here. Only this study directory receives writes. Throughput checkpoint: n/a, read-only investigation.

**Milestone 1, 10:21 UTC.** Saved replay.py, scratch/replay-current.json and CONFORMANCE.md. The cross-project model explains 12 of 13 local orphans. One keyed outcome remains unbound. Fourteen historical done rows lack a reference. Replay controls passed. Next is the source inventory and declared additional properties.

**Milestone 2.** Declared P1, P2, H2, I1, I2 and R2 in INVARIANTS.md before implementing their checks. Source inspection also found that set_status and lead confirmation have changed since the six original failures. Preserve both vintages.
Milestone 3. Saved STATE-MAP.md with the actors, publications and source functions for all named subsystems. The completion and step-append writers really share a checkpoint lock. The live pane sample precedes slot-table locking. Next is model execution.
Milestone 4. The expanded checker passed its expected-verdict assertions and saved scratch/checker-current.jsonl. P1 and R2 have model witnesses. H2 survives eight states with the shared checkpoint lock, and removing it loses an acknowledged step. I2 converges in 25 two-project states with the ledger frozen during repair. Next is isolated verification against current hx.
Milestone 5, 10:27 UTC. Eleven isolated tests ran against current hx. Five failed at their stated assertions (K1, T1, S1, P1, R2). Six passed, including the prior T2, T3 and C4 failures. Saved scratch/pytest-current.txt. Next: fix specifications and shortest charts, then close the report and verify links and counts.

**Milestone 6.** Root cause, proposed repair and acceptance criteria for P1 and R2 are in fixes/07-first-checkpoint-publication.md and fixes/08-rollback-retry.md. Source review identified an over-pace refusal as a terminal failure in current say.py. Correct its model and chart before publishing the trace table.

**Milestone 7.** STATECHARTS.md now distinguishes current and historical shortest paths, the C3 policy example and unreachable recovery goals. Corrected the terminal over-pace outcome, the order of the fixed roster sample and the recovered lead confirmation diagram. The checker emits shortest paths to states without recovery. Next is the complete verdict table and outside-check validation.
Milestone 8. A twelfth isolated test confirmed that current Controller.decide admits count one and refuses count two under the default compaction policy. The full research test run finished with five intended assertion failures and seven passes (scratch/pytest-final.txt). The final checker log contains 62 results. Next: final report and consistency check.
Milestone 9. REPORT.md is on disk with current and historical findings, all property verdicts, bounds, replay denominators, evidence limits and outside-check commands. Final verification will reconcile the links, charts, expected pytest IDs and checker controls with the saved artifacts.

**Final acceptance, 2026-12-02 10:34:09Z.** Complete for the protocol-model study. Reran the checker and compared every one of its 62 result objects against the saved log. Verified all 54 local document links, three Mermaid statechart sources, eight fix specifications, all 12 pytest verdicts and the frozen replay denominators. Five assertions still fail as documented and seven pass. One joined routing outcome remains unbound. REPORT.md contains the commands and the limits of the proof. A lead rerun is the separate outside check.
