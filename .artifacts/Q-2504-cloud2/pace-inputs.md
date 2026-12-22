# Q-2504 Job 1 — authoritative pace inputs map and durable daily baseline design

Read-only static analysis of exact live `1f6b2412d338d114be7c084ae2f9bd0f29b9760f`. No invented provider fields — every input named below is read in live source today.

## 1. Where pace inputs actually come from

### Codex weekly/daily windows — `hx/usage.py`
- `codex_usage` (L505): scans `~/.codex/sessions` rollout JSONLs newest-first (`_codex_rollouts_newest_first` L421, today-local-date bounded), reads only the TAIL (`_CODEX_TAIL_BYTES`) of each candidate for the newest `token_count` event (`_codex_token_count_sample` L473). One sample per scan, point-in-time, **nothing persisted**.
- `rate_limits` shape: `primary`/`secondary` windows each with `used_percent` (0–100 int/float), `window_minutes`, `resets_at` (epoch int). `codex_weekly_window` (L460) identifies the weekly STRUCTURALLY: exactly one of primary/secondary must exist AND its `window_minutes == 10080`; both-or-neither yields None (unidentifiable → unknown). The 5h window is the other key when present.
- `sample_age_seconds` (L584): computed from the rollout event timestamp but **never consumed** — staleness is invisible downstream. Tag is `measured` only when all percents validate 0–100 (L603-607).
- `available` (L607): soft-limit boolean vs `policy.thresholds.pool_soft_limit` (0.85) — a separate binary signal, not pace.

### Claude — `claude_usage` (L617), `resolve_claude_status_path` (L84)
- Status files `claude-status[-<session>].json` in a state dir; windows keyed in `pace.CLAUDE_WINDOWS`; percent key is **`used_percentage`** (not `used_percent`); reset can be `resets_at`, `reset_at`, or `resets_in_seconds` (pace.py L184-194 converts the last into a synthetic timestamp — a projection, not a provider timestamp).

### OpenCode — `opencode_usage`/`_local_opencode_usage` (L260/281)
- Shared pool from `opencode.db` + dashboard rows; `pool.windows` keyed by name with `utilisation` as a FRACTION 0–1 (not percent — unit mismatch vs Codex/Claude, pace.py `_share` vs `_percent` handles both). The *estimated* path emits **no `resets_at` at all** for rolling windows — `_window` then cannot compute elapsed, pace stays None → `unknown`.

### Devin — `_devin` (pace.py L276)
- No quota pool at all: promo-active → `free`; otherwise static `on_pace` ("outside the quota pools"). Cloud pool (`pools["cloud"]` L455) is a synthetic `free` when v1 seats are provisioned.

## 2. Pace computation — `hx/pace.py`
- `_window` (L97): elapsed = `1 − (reset − now)/length_seconds` — pure UTC elapsed-seconds-in-window. No Berlin midnight, no DST handling, `zoneinfo` never imported in `hx/`.
- `knobs` (L80): `pace.under`/`over`/`reset_soon` from policy (defaults 0.10/0.10/0.50); statuses `underused`/`ahead`/`on_pace`/`unknown` (+`free`).
- `hold_windows` (L238) + `_pool` (L246): `ahead` on non-hold windows is the refusal signal; Codex single-window case adds `7d` to holds (L452-454).
- `deep_verdict` (L321): weekly-only eligibility using exact `Decimal` math — 15-points-under OR (<48h to reset AND >20% remaining). Already a *weekly* consumer with correct reset-window validation (`0 < seconds ≤ SEVEN_DAYS`).
- `build` (L436) output: point-in-time report. **No persistence, no time series, no reset detection anywhere.** Every scan re-reads provider state fresh; a reboot loses nothing because nothing is kept — but a baseline feature has nothing to build on.
- Consumers: `say._over_pace` (say.py L103-118, brief-hold refusal), `balance.PACE_ORDER` (L17, idle-worker ordering + `_pace_detail` L145), `hx pace` CLI. **teamboard collect does NOT consume pace** — board surfacing is greenfield.

## 3. Gaps the daily baseline must fill

| Need | Exists? | Evidence |
| --- | --- | --- |
| Persisted samples/time series | NO | no write path in usage.py/pace.py |
| Reset detection | NO | `resets_at` compared to nothing historical |
| Staleness surfacing | PARTIAL | `sample_age_seconds` computed, never consumed |
| Berlin calendar-day logic | NO | all math UTC elapsed-in-window |
| Dormant/default handling | NO | absent samples just produce `unknown` status per-scan |

## 4. Durable daily baseline design (Berlin calendar days)

**Store**: one JSON file per pool per Berlin date, e.g. `.hx/pace-baseline/<pool>/<YYYY-MM-DD>.json`, atomic-write like other hx state. Shape:
```
{date, pool, berlin_midnight_utc, baseline_used_percent, window_identity,
 allowance_share, first_sample_at, last_sample_at, sample_count, provenance_tag}
```
- `window_identity` = the weekly window's `resets_at` value — it is the only durable reset identity providers give. **Reset signal** = identity change OR (`used_percent` drops below the last recorded value within the same identity by more than sampling noise). Identity change is positive proof; a bare drop is corroborating, never sufficient alone (usage can be non-monotonic across dashboards).
- `baseline_used_percent` = the FIRST trusted sample on/after Berlin midnight for the current window identity. Daily allowance = weekly/7 mapped into the Berlin day: expected consumption by end of day D is `baseline + allowance_share` where `allowance_share = 100/7` percent-points. On DST-transition days (23h/25h Berlin days) the allowance is still weekly/7 — the day is a calendar contract, not an hours contract; document rather than prorate.
- **Dormant default**: no trusted sample for a day → that day's row absent → downstream consumers render unknown, NEVER zero consumption. "Missing evidence is unknown, never zero" applies identically here.
- **Stale-midnight data vs unknown projection**: if the newest sample predates Berlin midnight (no post-midnight sample yet), consumption-today is unknown-but-zero-bounded — distinguishable from "projection unknown because window identity unverified". The two states must never collapse: stale-midnight = known baseline missing new data; unknown-projection = no trustworthy baseline at all.
- **Reset same day**: when identity changes mid-day, close the old row (`final_used_percent` = last sample of old identity) and open a fresh row with a new baseline from the first post-reset sample; the day can legitimately have two rows keyed `<date>#<identity-fragment>`.
- **Reboot**: pure recovery — rows are durable; the first scan after reboot either continues the open row (same identity/date) or opens the correct new one. Concurrent samples: atomic per-file append-free writes, last-writer-wins on identical content — samples are idempotent because they are monotonic observations of the same identity.
- **Provider weekly rollover**: identity change detection handles it; the 5h window is irrelevant to the weekly baseline but the same machinery can key it by its own `resets_at` if daily Codex thresholds want the intraday window too.

**Thresholds**: weekly 80%/90% per pool and daily Codex 80%/100% are NEW policy knobs (`pace.weekly_warn`/`weekly_critical`/`daily_warn`/`daily_critical` or similar) — distinct from existing `under`/`over` pace-of-window knobs. Dedupe of notices must reuse Q-2506 durable incident machinery (occurrence key `<pool>:<date-or-week-identity>:<threshold-crossed>`), never tracker memory.

**Synthetic scenarios** (all frozen-clock fakeable): dormant pool unarmed; verified reset mid-week; Berlin-midnight before/after sample; DST spring-forward/fall-back days; reset on the same Berlin day as baseline; reboot with intact store; two concurrent samples same identity; weekly rollover mid-poll; exact 80/90/100% boundary inclusivity; sample exactly at Berlin midnight; untrusted tag never writes a baseline; stale-midnight vs unknown-projection rendering.

## 5. Exact source paths for implementation (post-gate)

- Sample extraction seam: `usage.codex_usage`/`claude_usage`/`opencode_usage` outputs already carry everything needed EXCEPT a stable per-scan timestamp (add scan `now` — trivially available).
- Baseline writer/reader: new small module (e.g. `hx/pace_baseline.py`) — no edits to usage/pace needed for the store itself.
- Consumers: `pace.build` (enrich report with daily rows), `balance._pace_detail`, teamboard collect (greenfield), `say._over_pace` unchanged for window-pace; weekly/daily threshold notices via Q-2506 incidents.
