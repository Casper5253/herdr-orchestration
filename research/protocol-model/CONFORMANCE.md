# Recorded protocol conformance, 2 December 2026

**Measured.** The scan started at 10:20:33 UTC. It read 24 routing journals in append order and 13 task snapshots, using only the two fixed filenames under direct project directories. The scanner emits counts, ordinals and parsed timestamps. It excludes sensitive lines and skips a whole snapshot if removing a line could change its meaning. No input was excluded in this run. Live journals can grow during a scan. [Per-file evidence and exceptions](scratch/replay-current.json)

| Projection | Observations | Result |
|---|---:|---|
| Project-local decision lifecycle | 421 journal rows | 206 decisions, 80 linked outcomes on 65 distinct decisions, 13 keyed outcomes with no preceding local decision, 76 unkeyed outcomes and 46 other rows |
| Decision lifecycle across projects | 299 keyed events | 206 decisions and 92 accepted outcomes. One outcome lacked an observed decision. Zero duplicate decision transitions |
| Committed task snapshot | 438 tasks, 349 done | 14 done rows lacked a checkpoint reference. Zero exact shared path strings between distinct open, unreleased tasks within a ledger |

**Measured model correction.** Twelve of the 13 unexplained local outcomes have an earlier matching decision in the todo-rpg ledger. Three Herdr outcomes even share the same remote decision. Grouping by project created false missing-predecessor alarms. The joined replay orders timezone-aware recorded times and applies the same state machine per decision identifier across projects. Repeated outcomes are legal. Local append order remains available as an independent view. The clocks are assumed comparable for this projection. [Transition function](routing.py) · [Replay and positive/negative controls](replay.py)

**Unresolved evidence.** Herdr journal line 109 at 2026-11-23 07:26:40.362644 UTC has a decision identifier and no matching decision in the scanned journals. The closed-history model rejects that event. It cannot distinguish a missing log entry, a decision outside this corpus or an unrecorded caller-supplied identifier. The outcome writer accepts an optional identifier and performs a best-effort append. The record supports a gap in the evidence. It does not establish a failed run. [Per-event evidence](scratch/replay-current.json) · [Outcome writer](../../hx/ocrun.py)

**Measured historical counterexamples to T2.** Six Herdr rows were last updated on November 25 at 11:04:54–56 UTC. Eight todo-rpg rows were last updated on November 5 at 08:56:40–44 UTC. Each snapshot records done with no reference. These are update times, not a reconstructed closure sequence. A present reference was counted without opening its target. A snapshot cannot show whether earlier reservations overlapped, a session was busy at dispatch or a brief reached a terminal. [All 14 timestamps and ordinals](scratch/replay-current.json)

Rerun from the repo root with `python -B research/protocol-model/replay.py`. The embedded controls cover repeated outcomes, an orphan, a duplicate decision, a cross-project join, a malformed row, redaction, a missing reference and a shared path.
