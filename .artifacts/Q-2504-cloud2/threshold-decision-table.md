# Q-2504 final Job 2 — implementation-ready decision table: weekly/daily thresholds on durable incidents

Semantics fixed up front. **Measured** = sample tag `measured`; **estimated** = tag `estimated` (usable but softer); anything untrusted = no evaluation at all. **Lower bound** = `last − baseline` within one window identity, time-ordered. **Hard hold** = enforcement refusal; **notice** = Q-2506 durable incident to the director. Unknown never blocks and never fabricates.

## 1. Occurrence keys (one stable key per threshold crossing)

| Signal | Occurrence key | Reset epoch |
| --- | --- | --- |
| weekly 80% | `<team>:pace:<pool>:weekly80:<window_identity>` | new `resets_at` identity |
| weekly 90% | `<team>:pace:<pool>:weekly90:<window_identity>` | new identity |
| daily 80% (Codex) | `<team>:pace:codex:daily80:<berlin_date>#<window_identity>` | new Berlin day OR new identity (whichever first — the `#` compound key covers both) |
| daily 100% (Codex) | `<team>:pace:codex:daily100:<berlin_date>#<window_identity>` | same |

Keys are pure functions of durable evidence (identity, date) → restart-stable, and Q-2506 incident identity binds address+created_ms+session+turn at delivery time exactly as finish incidents do. Recipient verification: director address resolved at send through canonical role mapping (Q-2503), never cached across role migration; delivery confirmation = incident terminal state `delivered`/`accepted`; `uncertain` is terminal — never blind-retried, escalates at 15m inclusive.

## 2. Decision table

| # | Inputs | Decision | Persisted state |
| --- | --- | --- | --- |
| 1 | measured sample, weekly lower-or-exact crosses 80% first time this identity | open weekly80 incident, notice | incident opened_at set; row `last_crossed: {w80: at}` |
| 2 | same crossing observed again next poll | nothing — key already open | unchanged |
| 3 | estimated-tagged sample crossing 80/90% | notice WITH `estimated` quality flag in incident body metadata; never hard hold | row records `quality: estimated` |
| 4 | untrusted tag | NO evaluation, NO incident, no state write | unchanged |
| 5 | unknown baseline (no boundary-proven sample) | daily consumption unknown → lower bound evaluated instead; incident body states `lower_bound` semantics explicitly; NEVER presented as exact | row `boundary_proven: false` |
| 6 | identity change mid-day (verified reset) | close old rows (`reset_verified`); open new keyed rows; old incidents stay resolved-by-epoch (keys can never re-fire because identity fragment changed) | two rows for the date |
| 7 | skipped samples jumping BOTH 80 and 90 in one step | open BOTH incidents in one pass, ordered 80 then 90; independent keys, independent escalation clocks | both rows in one atomic write |
| 8 | crossing detected but incident open crashes before delivery confirm | next poll: key already persisted as open → resume incident delivery through Q-2506 reconcile; NO duplicate notice (incident store dedupe) | unchanged besides reconcile |
| 9 | concurrent writers (two pollers same pool) | LeaseLock per pool serializes read-modify-write; loser recomputes on fresh state — double-open impossible because key existence checked inside lock | single open row |
| 10 | lead replaced mid-escalation | recipient re-resolved at next reconcile through canonical mapping; incident identity unchanged; delivery to NEW director address — never the stale one | recipient_unverified→pending transitions per Q-2506 semantics |
| 11 | outbox write succeeds, audit append crashes | incident exists without audit line — audit is best-effort EXCEPT for overrides (Job: audit-before-send there); threshold notices need no audit line at all (they are not authority events) | incident is source of truth |
| 12 | audit written, incident open crashes | cannot happen — ordering is incident-first for notices; if ordering violated, reconcile treats orphan audit as noise | n/a |
| 13 | measured lower bound reaches 100% daily | **hard hold**: new Codex admissions refused with positive refusal naming the day window — consumption PROVEN exhausted | row `hard_hold: true` with evidence pointer |
| 14 | lower bound below 100 but unseen consumption possible (unproven boundary) | NO hard hold — unseen consumption means true value is unknown-but-higher, yet absence of arm evidence means absence of proof; notice only, escalation handles urgency | unchanged |
| 15 | reset epoch arrives, pool under thresholds again | incidents of the old epoch stay as history; no auto-resolution rewrite — resolution is epoch expiry by key construction | new rows only |

**Rule anchoring rows 13/14**: hard hold requires MEASURED quality AND boundary-proven-or-lower-bound-reaching-100 (lower bound at 100 means true consumption ≥100 regardless of boundary proof — that IS arm evidence). Estimated or unproven anything → notice-only. No new enforcement absent arm evidence.

## 3. Fail-closed handling with explicit unknown

- Lock acquisition failure → evaluation skipped this poll entirely (never evaluated lock-free).
- Store corrupt/unreadable → treat as no rows; do NOT re-fire incidents for keys that might exist — instead surface one integrity incident keyed `<team>:pace:store-integrity` (once-only by key) and render all pace unknown.
- Migration/role failure in recipient resolution → incident pends `recipient-unverified` per Q-2506, never drops.
- Any missing input field → that input is unknown; unknown inputs never substitute zero, never substitute the last good value silently. Rendering distinguishes `unknown-no-evidence` from `unknown-stale` (has last good + age).

## 4. Exact test fixtures and expected persisted state

| Fixture | Setup | Expected persisted state |
| --- | --- | --- |
| F1 measured-cross-80 | baseline row boundary-proven, samples 30→79→81 measured, fixed clock | after 81: one incident open key `…weekly80:R1`, row last_crossed set; second poll no change |
| F2 estimated-only | same with tag estimated | incident carries quality flag; NO hard hold at any percent |
| F3 untrusted | tag garbage | zero state writes across 10 polls |
| F4 unproven-boundary | first sample 09:00 value 15 | daily consumption unknown-lower-bound; incident body says lower_bound; no exact claims |
| F5 mid-day-reset | R1 rows then R2 sample same Berlin date | two rows `<date>#R1` closed + `<date>#R2` open; old keys can never re-fire |
| F6 double-jump | 30→95 in one sample step | both incidents open, ordering preserved, independent escalation clocks |
| F7 crash-before-confirm | incident row open, delivery never confirmed, restart | reconcile resumes same incident; exactly one delivered notice |
| F8 concurrent writers | two pollers same moment | one opens, loser no-op; exactly one incident row |
| F9 replaced-lead | director relabeled mid-incident | pending→delivery to new canonical address; no duplicate |
| F10 hard-hold | measured lower bound hits 100 with boundary proof OR ≥100 regardless | refusal evidence on record; `hard_hold: true` persisted; release only on epoch change |
| F11 unseen-consumption | unproven boundary, lower bound 95 | no hard hold ever; notice escalates instead |
| F12 store-corrupt | row file truncated mid-write | integrity incident once; all pace unknown; no re-fire storm |

No code in this round — fixtures are implementation-ready input/output oracles for the post-gate gate.
