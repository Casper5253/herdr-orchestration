# Q-2511 producer contract Job 2 — acceptance matrix for post-gate integration

Static contract preparation only. Base assumption: Q-2503+Q-2506 accepted combined base; held pure draft `0bb1545` read-only reference. No extrapolated time anywhere — every minute in every expectation derives from source-backed interval intersection.

## 1. Acceptance matrix

| # | Behavior under test | Evidence input | Required acceptance result |
| --- | --- | --- | --- |
| A1 | interval intersection correctness | source-backed intervals clipped to the Berlin/UTC day window by `busy_minutes.aggregate` | minutes == exact union of clipped intersections, never raw sums; overlapping same-identity rows dedupe, distinct overlapping seats add |
| A2 | identity checks | intervals with mismatched/unproven session vs roster | excluded with issue rows; coverage reflects incomplete/unknown exactly as producer emitted |
| A3 | old data (pre-binding or legacy shared db rows) | rows lacking identity proof | never silently attributed; unknown or unclassified per existing aggregate semantics — no extrapolation |
| A4 | coverage `partial` ceiling | clean single-generation evidence | minutes publish as lower-bound-grade with the generation caveat visible downstream; NOTHING renders as complete-grade |
| A5 | devin-cloud seat | any | coverage unknown permanently; minutes None everywhere; board renders unknown not zero |
| A6 | foreign/misbound inputs | team/session/seat mismatches per Job-1 fixtures P1-P6 | dropped, unknown — never best-effort |
| A7 | staleness | split/coverage annotations older than adapter freshness | honest unknown, no phantom routing/no-work conclusions |

## 2. Durable notification episode identity — where it belongs

Episode identity belongs in exactly one place: the **watcher-produced transition evidence** (`idle_since`/`episode` anchored on host+outbox state transitions, generation-bound) feeding occurrence keys `team:role:anchor`, with durable dedupe/escalation in the **Q-2506 incident store** keyed on that occurrence key. Neither the tracker memory nor busy_minutes data may carry episode identity: intervals are presence evidence, not episode evidence; a working-then-idle transition observed in intervals is post-hoc by hours and can never anchor a 10-minute wall. Restart continuity is the incident store's job (opened_at stable, re-derivation from identical watcher evidence yields the identical key).

## 3. Cause discrimination — exact evidence required per cause

| Cause | Positive evidence required (all of) | Never sufficient |
| --- | --- | --- |
| accessibility/refusal | fresh `failed` outbox receipt bound to member+session, outcome reason `refused:`-prefixed, newest transition of its message id, within freshness | uncertain receipts; stale failures; failures superseded by same-message delivery; any inference from pane silence |
| accessibility/stuck | still-pending receipt (newest transition pending) older than freshness, same binding | fresh pending; cancelled/expired records |
| routing | fresh delivered-or-working reachability proof AND fresh team-bound queue facts showing eligible-unassigned | queue state older than freshness; foreign-team counts; working status alone |
| no-work | reachability proof AND fresh queue facts showing zero eligible | absence of queue evidence (that's unknown); idle pane appearance |
| unknown | everything else — missing, stale, unbound, uncertain, assigned-but-idle, devin-cloud | — |

## 4. Proof-of-sample evidence required at integration

Integration must demonstrate, with recorded fixtures: (1) one real-shape transcript per provider kind fed through the actual readers producing exact expected intervals; (2) the same evidence replayed after simulated restart yielding identical minutes and identical occurrence keys; (3) a same-role replacement mid-day producing the generation-gap caveat and never merged minutes; (4) end-to-end watcher→adapter→tracker→incident-key stability across a classification transition unknown→routing with exactly one durable incident.

## 5. Remaining blockers vs executable-after-gate

**Blockers (cannot start before combined base)**:
- watcher transition producer (`idle_since`/episode) — depends on Q-2506 incident machinery shape
- incident-kind registration for idle notices
- the coverage-allowlist correction (`partial` ceiling) — belongs to the integration commit, not the capped pure draft

**Executable immediately after gate, in dependency order**:
1. coverage contract correction + producer annotations (team/as_of/scanned_at) — half day
2. receipt/queue narrow readers beside say_outbox/ledger — half day
3. watcher transition producer + occurrence wiring — one day
4. acceptance matrix A1-A7 fixture runs in locked env — half day
5. board surfacing — last, read-only consumption

**Explicitly not blocking and not part of integration**: devin-cloud interval evidence (structurally impossible locally — permanent unknown is the correct terminal state), in-flight turn minutes (architecturally post-hoc), complete-grade coverage (requires generation-history machinery that does not exist — do not fake).
