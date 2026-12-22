# Q-2511 episode fixtures — watcher transitions, incident persistence, restart/concurrency acceptance

Exact source read of live `1f6b241` watcher machinery (`hx/team_stalls.py`) plus the accepted Q-2506 candidate contract. No product code.

## 1. What already exists on live — read-verified

`team_stalls.check` (L192+) implements generation-bound durable transition state RIGHT NOW, though for stall-not-idle detection:
- **Durable state**: `.hx/team-stalls.json`, `{version, workers: {name: entry}}`, atomic tmp+`os.replace` writes (L134-139), corrupt/missing file degrades to empty state (L122-131 — fail-empty, so worst case is re-alert not silence).
- **Generation binding per entry**: `session_id`/`created_ms`/`turn` stored per worker (L243-254); ANY mismatch vs current member = `restarted` → entry rewritten with fresh `since` — generation transitions are already detected and anchored exactly the way idle episodes need.
- **Transition anchoring**: `since` set when screen digest changes or generation restarts — the watcher already produces transition timestamps bound to evidence, the exact `idle_since` shape the adapter contract requires (but for screen-stall, not idle).
- **Once-only dedupe**: `alerted`/`alerted_at` per entry — durable across restarts because state persists.
- **Append-only audit**: `stalls.log` JSONL (L142-145).

## 2. What does NOT exist on live (requires Q-2503/Q-2506 integration)

| Missing | Required from integration |
| --- | --- |
| idle-transition detection (watcher watches screen-stall of WORKING members; idle builders are explicitly skipped — `status != "working"` short-circuits L228-233) | new observer pass in the combined watcher reading host idle status + outbox/queue evidence |
| incident-grade episode persistence: durable identity binding address+created_ms+session+turn, terminal outcomes, escalation | Q-2506 incident store (`reconcile_incidents` machinery) |
| canonical role/team qualification of keys | Q-2503 coordinator role resolution |
| 15m chief escalation, recipient verification, once-only delivery proof | Q-2506 machinery |
| episode occurrence keys as first-class durable values | integration design (this matrix) |

## 3. Narrow integration boundary — precisely

One seam: a new per-poll observer inside the combined watcher's existing loop (same host read, same clock) that (a) detects idle-start transitions for builder seats using the SAME generation-binding entry pattern as stall entries, (b) writes `idle_since` anchored entries into durable state using the SAME atomic-write pattern, (c) feeds observations into the pure adapter/tracker, (d) hands `notify_director` episodes to the incident store keyed `team:role:anchor`. Everything upstream (evidence producers) and downstream (incident delivery/escalation) already exists or is integration-provided. Boundary excludes: board rendering, pace coupling, any new scheduler.

## 4. Restart/concurrency acceptance matrix

| # | Scenario | Input sequence | Required acceptance |
| --- | --- | --- | --- |
| E1 | clean restart mid-episode | idle entry `since` T0 durable; watcher restarts at T0+6m; same generation evidence | `idle_since` intact — never re-anchored; minutes continue accumulating; no duplicate notice |
| E2 | restart after generation replacement | entry has session s-1; member now s-2 | episode closed as foreign-generation; NEW episode anchored at first s-2 idle observation; old episode can never re-fire |
| E3 | concurrent watchers | two pollers write same state file same instant | atomic replace serializes; loser's read-modify-write either no-ops or merges — NEVER two `since` values for one generation; recommend existing LeaseLock pattern if overlapping pollers are expected (policy decision) |
| E4 | synthetic receipt ordering: refusal then same-id delivery then new-id refusal | receipts as in M22/M23 shapes | accessibility evidence follows NEWEST per-id resolution regardless of arrival order in the input list — input order never affects outcome |
| E5 | stale heartbeat: watcher died T0+2m, resumes T0+40m | episode continued unobserved | honest re-validation: if still idle same generation, episode continues from original `since` (evidence-consistent) BUT the gap is recorded; if any generation field changed, close+new episode per E2 |
| E6 | unknown-then-recovery flicker | idle unknown at T0, working at T0+3m, idle again T0+5m same generation | working transition closes the episode; T0+5m is a NEW episode with new anchor — flicker never inherits duration |
| E7 | incident dedupe across restart | incident opened for key K, delivered; full restart; identical evidence replayed | same key K re-derived; incident store hit; zero duplicate delivery |
| E8 | incident dedupe across classification transition | same episode unknown→routing | same key (cause-independent); single incident; defect records per cause separately |
| E9 | escalation continuity | notice delivered but unresolved 15m | chief escalation fires once at inclusive boundary through Q-2506 machinery — watcher death does not lose it because reconcile is incident-store-driven |
| E10 | state file corrupt mid-episode | truncated JSON | fail-empty per L122-131: episode re-anchors at next observation — worst case ONE duplicate notice, never silence; acceptable documented behavior unless incident-store keying makes even that impossible (integration choice: prefer incident store as the dedupe authority, state file as optimization only) |

## 5. Evidence availability classification

- **Already available on live**: generation-bound transition anchoring pattern, atomic durable state, once-only alert dedupe, append audit, member generation fields.
- **Requires integration**: idle-pass observer, incident-grade persistence/escalation, canonical team-qualified keys, recipient verification.
- **Requires nothing new**: the pure adapter/tracker — already consumes exactly this shape.

## 6. Remaining blockers

1. Combined Q-2503/Q-2506 base landing — hard blocker for everything in column 2.
2. The coverage-allowlist correction (M10/M11) — small but belongs to the integration commit.
3. Policy decision: single-watcher assumption vs LeaseLock for overlapping pollers (E3).
4. Policy decision E10: whether the incident store is the sole dedupe authority (recommended) or the stall-style state file participates in identity.

No other blockers identified; everything else is executable-after-gate per the prior report's ordering.
