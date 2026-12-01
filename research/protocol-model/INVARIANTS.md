# Properties declared before the implementation probes

**Inferred specifications.** Each candidate below has an observable failure. Unless qualified, a crash is process exit after an individual file publication. The model does not assume a power failure.

| ID | Plain language | State predicate |
|---|---|---|
| K1 | At most one process is inside a lock-protected section. | count(inside) ≤ 1 |
| T1 | Two open, unreleased tasks cannot both own a canonical file in one checkout. | For distinct claimants, file sets in their shared worktree are disjoint. |
| T2 | A done task has a valid completion checkpoint. | done implies a published checkpoint for that task and revision. Missing bytes alone refute the implication. |
| T3 | Retrying one failed attempt after losing the reply charges only once. | attempts after retry = attempts after first commit |
| S1 | Closing a task in another project preserves the seat held by an active task. | release(B,id) preserves reservation(A,id) if A ≠ B |
| B1 | An accepted work brief has a durable disposition. | accepted implies a record in pending, uncertain, delivered, or explicit terminal state |
| B2 | Automatic retry of a single stable message record never submits it twice. | external submissions per record ≤ 1 |
| C1 | Guarded compaction and ordinary payload delivery exclude one another at admission. | no overlapping admitted operations for a seat while its reservations are effective |
| C2 | Compaction admits an idle terminal. | latest pre-send host sample = idle; instantaneous physical idle is a stronger candidate |
| C3 | A task triggers at most one compaction. | sent ≤ 1; separately check sent ≤ configured per-task limit |
| C4 | Confirming one physical lead recovery consumes its guard budget once. | guard charges ≤ distinct proven recoveries |
| D1 | Counted Devin sessions stay within the account limit. | live panes + active one-off runs ≤ 2 |
| H1 | Replaying unchanged harvest evidence preserves one line per step. | stable step IDs unique after merge |
| V1 | Accepted check evidence matches the requested tree and command and has a successful exit. | accepted implies tree = requested ∧ command matches ∧ exit = 0 |
| R1 | Readers see a complete runtime pointer pair. | observed pair is old or fully published new pair, whose install exists |
| L1 | Recovery remains possible from any reachable state. | AG EF disposition, under the named operator/environment actions |
| L2 | Activation of a fixed target eventually finishes after the last interruption. | From every reachable state, AF target with available artifacts, successful checks and fair retry |
