# Q-2504 follow-up Job 1 — adversarial refinement of the pace baseline design

Adversarial review of `pace-inputs.md` against exact live source. Every failure below is a real defect in the first design; each gets a corrected rule.

## 1. First-sample-after-midnight already contains usage

The defect: baseline = first post-midnight sample treats that sample as zero-consumption reference, but the sample already includes everything consumed since midnight — the delta `sample − baseline` for the first sample is **0 by construction**, silently understating the day. Worse, if the first sample arrives at 09:00, the 00:00–09:00 consumption is invisible inside it and the delta never counts it.

Corrected semantics — three strictly distinct quantities, never collapsed:
- `baseline_used_percent`: the value of the first trusted post-midnight sample. It is an **upper bound reference**, not a zero point.
- `observed_lower_bound`: `last_sample − baseline` — what the day's samples PROVE was consumed during the observation window. This is a lower bound on consumption since the first sample, and says nothing about midnight-to-first-sample.
- `exact day consumption`: obtainable ONLY when a sample exists within a proven proximity of midnight (see arming below) OR when the window identity reset coincides with the day. Otherwise day consumption is honestly reported as `unknown, at least <lower_bound>`.

Rule: never represent a delta as complete day consumption unless baseline evidence proves the baseline was taken at the day boundary. Consumers render lower-bound+unknown, never a bare number.

## 2. Timestamp validation

- **Future timestamps refused**: a sample whose rollout event timestamp is beyond `now + skew_tolerance` (suggest 5 min, policy knob) is clock-corrupt evidence — excluded AND surfaced as an integrity issue, never clamped silently.
- **Stale samples refused as baselines**: a sample older than the freshness window cannot OPEN a day row (it may belong to a pre-midnight generation); it may only extend an already-open row if its identity matches.
- `sample_age_seconds` already computed in `codex_usage` (L584) is the input — the baseline writer is the first actual consumer of it.

## 3. No monotonicity assumption

Provider samples are not guaranteed monotone in arrival order: dashboards can lag, rollout tails can be written by concurrent sessions, and a scan can pick a different rollout file than the previous scan. Rules:
- Within one window identity, the row keeps `max_used_percent` and `min_used_percent` observations plus per-sample `(at, value)` appends — regression of `used_percent` is recorded, never silently corrected.
- A regression beyond noise tolerance is evidence of either a reset-without-identity-change (suspect) or multi-source sampling — either way the row is flagged `inconsistent` and downstream consumption reads unknown.
- The lower bound uses the FIRST and LAST samples BY VALUE-AT-TIME ordering (event timestamp), not arrival order.

## 4. No last-writer-wins loss — exact existing patterns

Rows are append-bearing (per-sample entries), so blind `os.replace` replacement loses concurrent appends. Use the codebase's own proven patterns:
- Atomic write: tmp-file + `os.replace` exactly as `say_outbox.py` L70-76 (pid+uuid tmp names — the strongest variant in the tree, immune to same-name tmp collision).
- Read-modify-write sequences under the existing `LeaseLock`/`DualLock` machinery (`ledger.py` L364/378) — one lock file per pool (`pace-baseline-<pool>.lock`), never a new locking invention.
- Crash between tmp write and replace leaves a stray tmp — harmless, ignored on read (same posture as team_stalls L136-139).

## 5. Verified reset arming signal and durable epoch/restart policy

Arming: a reset is ARMED when the current window identity's `resets_at` lies in the future and within `window_minutes` of now (the same validation `deep_verdict` L355-358 already performs). Only an armed window can produce a verified reset. Detection: the FIRST sample after arming whose identity (`resets_at`) differs from the armed one is a **verified reset** — the new identity is proof, not inference. A `used_percent` drop alone NEVER verifies (non-monotone dashboards exist); it only raises `suspect` status.

Epoch/restart policy: rows are authoritative across restarts; on restart the writer re-reads the open row, revalidates identity against the fresh sample, and either continues the row or closes it per reset rules. No in-memory state is ever load-bearing — matching the Q-2506 restart-continuity contract. The epoch boundary is Berlin midnight computed with `zoneinfo` (std-lib, already used elsewhere in the tree for busy_minutes windows — no new dependency).

## 6. Concrete synthetic oracle cases (input → required output)

| # | Input sequence | Required output |
| --- | --- | --- |
| 1 | Two concurrent samples, same identity, values 41.0@10:00:00 and 42.0@09:59:55 arrive in same scan batch | Row records both; lower bound ordered by event time: first 42.0? NO — ordered by timestamp: 42.0@09:59:55 precedes 41.0@10:00:00 → regression recorded, row flagged inconsistent, consumption unknown |
| 2 | Delayed older sample: row open with samples up to 30.0@14:00, late sample 28.0@11:00 arrives | Inserted by event-time ordering; lower bound recomputed as last−first of time-ordered series; no loss of the 14:00 sample; arrival order irrelevant |
| 3 | Clock skew: sample timestamped 6 minutes in the future | Sample excluded; integrity issue surfaced; row unchanged; NOT clamped to now |
| 4 | Reset to new window: armed identity R1=reset@wed+7d, samples 80% Monday; first sample with R2 ≠ R1 | Old row closed (`final`=80, identity R1, `reset_verified: true`); new row opened keyed `<date>#R2`; baseline = first R2 sample with upper-bound semantics |
| 5 | Reset suspected but unarmed: identity unchanged, drop 80→20 | No reset verification; row flagged `suspect`; consumption unknown |
| 6 | First sample of day at 09:00 value 15% | baseline=15; consumption-today = `unknown, at least 0` until a second sample; NEVER reported as 0 consumed |
| 7 | Midnight-exact sample (within proximity tolerance, e.g. ≤15min) value 3% | baseline treated as day-boundary-proven; deltas ARE complete day consumption; row marked `boundary_proven: true` |
| 8 | Stale sample (6h old) arrives for unopened day | No row opened; day stays dormant-unknown |
| 9 | DST spring-forward Berlin day | allowance unchanged (weekly/7, calendar contract); 23h day noted in row metadata, no proration |
| 10 | untrusted-tagged scan | Never writes anything; existing row untouched |

No invented provider facts: every input field used above (`used_percent`, `resets_at`, `window_minutes`, event timestamps, tags) is read in live `usage.py`/`pace.py` today.
