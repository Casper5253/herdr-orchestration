# Q-2508 — Inventory: weekly provider readings and pace/admission paths for one-seventh-per-day Codex pacing

Base: `2f548b9b3a3c36e2e44c51f0f6428d7950301e60` (direct child of `4fd7004`, no dependency on unmerged Q-2503).
Read-only source analysis. No product edits, no tests executed, no provider/usage calls made. All line numbers cite the exact base above.

Purpose: give Q-2504 (one-seventh-per-day Codex pacing after reset) the exact fields, units, entry points and unknowns so it can be implemented without guessing.

---

## 1. Actual weekly provider readings: fields, timestamps, units

### 1.1 Codex (the Q-2504 target pool)

Source: the newest `token_count` event in the newest Codex rollout JSONL under `~/.codex/sessions` (`HX_CODEX_SESSIONS_DIR` override), read tail-first, newest rollout first.

- `hx/usage.py:457` — `CODEX_WEEKLY_MINUTES = 7 * 24 * 60` (10080). The weekly window is identified **structurally**, not by name.
- `hx/usage.py:460-470` — `codex_weekly_window(limits)`: looks at `rate_limits.primary` and `rate_limits.secondary`; returns the one whose `window_minutes == 10080`. Returns `None` when **both or neither** is weekly — the primary/secondary roles can swap and the code refuses to guess.
- `hx/usage.py:505-614` — `codex_usage(policy, sessions_dir, now)`. Output shape:
  - `tag`: `"measured"` only when every considered window's `used_percent` is a number in `[0, 100]` (L601-605); otherwise `"unknown"`. No `"stale"`/`"partial"` tag is ever emitted here, although `pace.UNTRUSTED_TAGS` (`hx/pace.py:35`) anticipates them.
  - `sample_age_seconds`: `now - event.timestamp` of the token_count event (L574-576); `None` when the event carried no parseable timestamp. **Nothing acts on this age** — a week-old rollout still reads `measured`.
  - `rate_limits.primary` / `rate_limits.secondary`: passed through verbatim from the provider payload, each either a dict or `None` (L588-590). Fields the rest of the system reads:
    - `used_percent` — number, 0–100 percent (not a fraction).
    - `window_minutes` — minutes; 300 for the 5h window, 10080 for the week.
    - `resets_at` — the reset instant. In the test fixtures (`tests/test_pace.py:25,30,204`) it is an **integer epoch in seconds**; `pace._instant` (`hx/pace.py:42-56`) accepts epoch int/float, ISO-8601 string, or datetime, so the producer type is not pinned anywhere in the codebase — an unknown to verify against a live payload in Q-2504.
    - `tag` — optional per-window trust tag (`tests/test_pace.py:126-133`).
  - `rollout`: path of the rollout file the reading came from.
  - `context`: token counts, unrelated to pacing.
  - `available`: `max(used_percent) < pool_soft_limit * 100` over the weekly window if present else both windows (L598-605).

- Scan limits: `_CODEX_LOOKBACK_DAYS = 30`, `_CODEX_SCAN_LIMIT = 8192`, `_CODEX_TAIL_BYTES = 4 MiB` (`hx/usage.py:21-23`). Rollout directories are probed as both `%Y/%m/%d` and `%Y%m%d` under the sessions dir (L421-425), using `now.astimezone().date()` — the **only** local-timezone-dependent read in the usage path (L526).

### 1.2 Claude weekly window

Source: a JSON status file written by an external process, resolved by `resolve_claude_status_path` (`hx/usage.py:84-113`) — per-lead-session file preferred, newest `claude-status-*.json` otherwise.

- `hx/usage.py:617-684` — `claude_usage`. Fields:
  - `rate_limits.five_hour` / `rate_limits.seven_day`, each with `used_percentage` (note: different key from Codex's `used_percent`), 0–100.
  - Reset instant: `pace` accepts `resets_at`, `reset_at`, **or** `resets_in_seconds` (seconds-to-reset, converted to an instant relative to `now`) — `hx/pace.py:181-189`.
  - Staleness **is** enforced here, unlike Codex: file mtime older than `policy.thresholds.stale_seconds` (default 3600 s) flips the whole sample to `tag: "unknown"` (`hx/usage.py:655-666`).
  - Window lengths are **assumed constants** in pace, not read from the sample: `WINDOW_SECONDS["claude"] = {"5h": 18000, "7d": 604800}` (`hx/pace.py:27-31`). The fixtures (`tests/test_pace.py:36-39`) carry no reset fields at all, which is why the Claude pool reads `unknown` in the base test (`test_claude_without_resets_stays_unknown`).

### 1.3 OpenCode weekly window

Two independent reading paths, merged in `opencode_usage` (`hx/usage.py:260-278`):

- **Measured** — `hx/opencode_go.py:22-42` `fetch_usage`: remote endpoint windows with `percent` (0–100), `status` (e.g. `"rate-limited"`, which forces `utilisation` to `>= 1.0`, L38), `resetsAt` → emitted as `utilisation` (**fraction 0–1**, different unit from Codex/Claude percents) and `resets_at`.
- **Estimated** — `_local_opencode_usage` (`hx/usage.py:281-418`): spend in **dollars** summed from the local sqlite `opencode.db` against dollar caps from `policy.opencode_pool[active_plan]` (`policy.json` go: `5h: 12, 7d: 30, 30d: 60`). Windows per key `5h`/`7d`/`30d` carry `spend`, `cap`, `remaining`, `utilisation` (fraction), optional `calibrated_at` — **and no `resets_at` at all** (L296-298, 389-399). This is a key inventory fact: the estimated path has no reset epoch, because the 5h/7d windows are **rolling** (`now - delta`, L196-200) and only `30d` is calendar-anchored (`_month_start`, L191-193). Pace therefore cannot compute `elapsed` for estimated OpenCode windows — `_window` yields `status: "unknown"` whenever `reset` is None (`hx/pace.py:111-115,126-127`). The test fixtures (`tests/test_pace.py:44-57`) hand `resets_at` values that production never produces.
- **Dashboard calibration** — `policy.opencode_pool.dashboard` (`policy.json` L60-64): a manual user reading `{"at": iso, "used_percent": {window: pct}}`, trusted for at most `MAX_DASHBOARD_AGE = 24h` (`hx/usage.py:204`), added to local spend since the reading (L385-396). Note the dashboard uses percent units while local spend is dollars — conversion at L396 (`cap * pct / 100 + spend_since`).

### 1.4 Devin cloud quota

Not a weekly-window pool, but the policy note at `policy.json:350` records the unknowns relevant to any pacing work: numeric daily/weekly quota, exact refresh time **and time zone** are unknown; daily refresh is documented as more than 1/7 of the weekly. No code reads a Devin weekly window today.

---

## 2. Pace computation (existing)

`hx/pace.py` — all arithmetic in UTC; there is no local-time or Berlin-midnight logic anywhere in the pace path.

- `_window` (`hx/pace.py:97-143`): per-window verdict.
  - `elapsed = 1 - remaining/length_seconds` where `remaining = resets_at - now`, **only** when `0 <= remaining <= length` (L111-115). Outside the window the verdict is `unknown` — this implicitly assumes the provider reset is exactly one window-length after the window start.
  - `pace = used_share - elapsed` (share units, both 0–1 after `_percent`/`_share` normalisation).
  - Statuses: `underused` when `pace <= -under` **and** reset is soon (`remaining <= length * reset_soon`); `ahead` when `pace >= over`; else `on_pace`; `unknown` when pace is not computable (L126-133).
  - Knobs: `pace.under = 0.10`, `pace.over = 0.10`, `pace.reset_soon = 0.50` from `policy.json:156-159` (`knobs`, `hx/pace.py:80-94`); `hold_windows` default `("5h",)` (`hx/pace.py:238-243`).
- `_windows` (`hx/pace.py:146-223`): per-pool adapter — Codex reads `used_percent`/epoch `resets_at` (weekly window is re-labelled `"7d"` when it sits in `primary`, L164); Claude reads `used_percentage` with the three reset-field fallbacks; OpenCode reads `utilisation` fractions.
- `_pool` (`hx/pace.py:246-273`): pool status = worst-of (`ahead` beats `underused` beats `on_pace`), except `ahead` on non-hold windows is downgraded to `on_pace` (L253-255) — this is why a weekly overrun alone never holds the pool today (`tests/test_pace.py:172-183`), with the special case at `hx/pace.py:450-451`: when Codex reports **only** the 7d window, `7d` is added to the holds.
- `deep_verdict` (`hx/pace.py:321-377`): the closest existing thing to weekly-pace logic — Decimal-exact comparisons, eligible when weekly used is ≥ 15 points under elapsed (`DEEP_UNDER = 0.15`) **or** reset < 48 h away with > 20 % remaining (`DEEP_RESET_SECONDS`, `DEEP_MIN_REMAINING`, L24-26). It is report-only: `hx pace` prints it and a test asserts it never launches anything (`tests/test_pace.py:334-352`).
- `build` (`hx/pace.py:436-468`) → report with `pools`, `line`, `deep_line`, `codex_deep`; consumed as a whole-report object everywhere else.

## 3. Admission / report / control paths that consume pace

| Path | Lines | What it does with pace |
|---|---|---|
| `hx pace` CLI | `hx/__main__.py:22-28`, `hx/pace.py:505-513` | Prints `line` + `deep_line` or JSON. Report-only. |
| `hx next` | `hx/next.py:1054-1112` | Builds the report only when stdout is a TTY and not `--json` (L1099-1107); prints the pace line above the unit. No admission effect. |
| `hx balance` (the real admission consumer) | `hx/balance.py:17,145-153,347-385,417-422` | `PACE_ORDER = {underused: 0, free: 1, on_pace: 2, unknown: 3, ahead: 4}` sorts idle workers so underused pools get work first; an `ahead` worker only gets units no other idle worker can take (`alternatives`/`eligible`, L357-363). Assignment rows carry `pace: {pool, status, reason}`. |
| `hx say` brief hold (the control path) | `hx/say.py:103-126, 1130-1131` | `_over_pace`: a brief-bearing message to a worker whose pool is `ahead` is **refused** ("refused: pool ahead of pace") unless `--force`, steering, or control; skipped entirely for `cloud` pool workers and when `policy.pace.hold_briefs` is false; message suggests pools with room (`underused`/`free`). |
| `hx route` | `hx/route.py:1009-1011` | `decide()` builds a fresh `usage_snapshot` per routing decision; route() itself reads pool availability, not pace verdicts. |
| Board (`hx board` / teamboard) | `tools/teamboard/collect.py:25`, `hx/board.py` | The board imports `usage` for seat/member state but **never imports pace and displays no pace, pool, or weekly-window claim** — verified by grep across `collect.py`, `serve.py`, `spars.py`. Any weekly pacing surfacing on the board is greenfield. |

## 4. What does not exist today (the gaps Q-2504 must fill)

1. **No persistence of readings.** Every reading is a point-in-time probe; nothing stores a time series of weekly `used_percent` observations. One-seventh-per-day pacing after a reset needs at minimum: the reset instant, and either a verified post-reset baseline reading or the ability to detect that a reset happened. There is no store, no schema, no writer.
2. **No reset detection.** Nothing compares consecutive observations; nothing notices `used_percent` dropping to ~0 or `resets_at` moving forward. "Verified reset" is a new concept.
3. **No staleness handling for Codex.** `sample_age_seconds` is computed but never turns into a tag; a dormant Codex pane produces a `measured` reading of arbitrary age. Claude has mtime staleness (`hx/usage.py:656-666`); Codex has none. Out-of-order and duplicate delivery are non-issues today precisely because nothing is persisted — they become issues the moment Q-2504 adds a store.
4. **No local-time anchoring.** Berlin midnight/DST is undefined behavior today: all pace math is elapsed-seconds-in-window, not calendar days. A one-seventh-per-day model inherently references days, so Q-2504 must decide the day boundary (presumably Europe/Berlin midnight, matching how the creator experiences the week) and handle CET/CEST transitions; nothing in the codebase does this yet. `zoneinfo` is not imported anywhere in `hx/`.
5. **No reset epoch constant for Codex.** The weekly reset is whatever the provider's `resets_at` says; the cadence (e.g. which weekday/time the week starts) is never anchored or validated.
6. **No notices.** No weekly Claude/OpenCode notice or pacing notice exists anywhere (grep for notice mechanisms finds only the `hx fly` file-claim notices, unrelated). If Q-2504 wants weekly-reset notices for the Claude/OpenCode pools too, that is new surface.
7. **The "reset" word is already taken** in policy: `policy.json:308-310` `reset_grace_min`/`reset_commands` concern provider **session** resets clearing worker pressure holds — unrelated to rate-limit window resets. Q-2504 naming must not collide.

## 5. Smallest data shape and entry points (proposal boundary for Q-2504)

The smallest shape that supports one-seventh-per-day pacing after reset, derived purely from what exists:

```
weekly_pace_state = {
  "pool": "codex",
  "reset_at": <iso instant>,        # provider-reported week end, anchors the week
  "week_start": <iso instant>,      # reset_at - 7d, or the verified post-reset instant
  "observations": [                  # append-only, deduped by (sampled_at, used_percent)
    {"sampled_at": <iso>, "used_percent": <0-100>, "source": "token_count"}
  ],
  "verified_reset_at": <iso | null>, # first observation consistent with a fresh week
  "override": {"by": <lead>, "reason": <str>, "at": <iso>} | null
}
```

Natural entry points, in order of widening blast radius:

1. **Pure function in `hx/pace.py`** beside `deep_verdict`: takes the weekly window dict + persisted state + `now`, returns expected-use-to-date (`elapsed_days/7`), delta, and a verdict. Mirrors the existing `build(snapshot, policy, now)` testability pattern — every existing test injects `now` and a hand-built snapshot, no real clock or I/O.
2. **Persistence** — new small store; nothing existing fits. Closest analogues for conventions: routing log `.hx/routing.jsonl` (`hx/route.py:1034-1040`, JSONL append) and the fly notice ledger. A JSONL append-only log gives duplicate/out-of-order handling for free at read time (sort by `sampled_at`, dedupe).
3. **Surfacing** — the `pace` report (`build`) as a new key, the `line`/`deep_line` formatters, and the two control points: `balance` ordering (`PACE_ORDER`) and `say._over_pace`. Board display is optional greenfield.
4. **sol-orch canonical role**: the brief references a future sol-orch canonical owner. Today every consumer recomputes `pace.build(usage.usage_snapshot(policy), policy)` independently (balance L417, say L110, next L1103, pace command L506) — there is no single canonical pace producer. A canonical weekly-pace record is naturally the first thing sol-orch would own; Q-2504 should therefore write its store as the single writer and keep the pace.py pure function as the only reader-side logic, so sol-orch can adopt the store without moving logic.

## 6. Fake-clock / fixture test matrix for Q-2504

Conventions to follow (from `tests/test_pace.py`): module-level `NOW` frozen datetime; hand-built snapshot dicts; `monkeypatch.setattr(pace, "_utcnow", ...)` and `monkeypatch.setattr("hx.usage._utcnow", ...)`; boundary-value tests at exact thresholds (e.g. L221-256 test exactly-15-points vs 15.01). Expected outputs below are phrased as the verdicts the implementation should produce; the exact status strings are Q-2504's choice.

| # | Scenario | Fixture setup | Expected output |
|---|---|---|---|
| 1 | Dormant unarmed state | No store file exists; fresh snapshot with weekly `used_percent` 34.0, reset in 3d | Verdict degrades to current linear behavior (`on_pace`/existing logic); store created unarmed; no pacing claim, no error |
| 2 | Verified reset | Stored last observation 92% at T-2h; new observation 3% at T, `resets_at` moved forward by ~7d | State arms: `verified_reset_at` recorded; expected-use-to-date computed from the reset instant, not the window end |
| 3 | Berlin midnight boundary | `now` = 23:59:59 UTC (00:59:59 CEST next day) vs 22:59:59 UTC in winter (23:59:59 CET same day) — pair of cases straddling midnight in Europe/Berlin | Day-count increments at Berlin midnight exactly, not UTC midnight; the two cases differ by exactly one day-seventh of expected pace |
| 4 | DST transitions | Two Sundays: last of March and last of October, observations at 01:30 and 02:30 Berlin time; week containing each transition | Elapsed-day math is monotone and continuous across both transitions; no double-counted or missing day; spring-forward 23h day and autumn 25h day both count as one day |
| 5 | No midnight sample | Last observation 18:00 day N; next observation 08:00 day N+2; reset verified before day N | Catch-up is computed purely from the clock, not from observation count: expected use for the days elapsed regardless of sampling gaps; verdict must not treat the gap as zero-use |
| 6 | Stale observation | `sample_age_seconds` large (e.g. 26h) because the Codex pane was idle; store has fresher armed state | Reading tagged untrusted for pacing (Codex currently never emits `stale` — Q-2504 must add this or use the persisted newest observation instead); verdict uses newest persisted observation with explicit age in output |
| 7 | Out-of-order delivery | Append observations: T+3h 40%, then T+1h 30%, then T+2h 35% | Reader sorts by `sampled_at`; effective series is 30/35/40; no regression in computed use |
| 8 | Reset during the day | Reset verified at 14:00 Berlin (not midnight); `now` = 20:00 same day | First partial day counts as the correct fraction (6h/24h of day one's seventh, or whatever rounding rule Q-2504 picks — must be pinned by an exact expected value) |
| 9 | Threshold exact 80 | Computed weekly-use-vs-expected ratio exactly at 0.80, and at 0.80±ε | Boundary behavior pinned: whichever side is inclusive, exact-0.80 case asserted |
| 10 | Threshold exact 90 | Same construction at 0.90 | Same; boundary inclusivity asserted |
| 11 | Threshold exact 100 | Same at 1.00 (weekly fully consumed vs pace) | Same; plus the hold interaction: does exact-100 produce `ahead` in the pool status feeding `say` refusal? |
| 12 | Duplicate delivery | Identical observation appended twice (same `sampled_at` + value); and same instant with *different* value (conflict) | Exact duplicate is a no-op (idempotent re-delivery); conflicting duplicate is deterministic — either first-wins or flagged, asserted either way |
| 13 | Persistence round-trip | Write state at T, re-read in a new process at T+6h with a fresh snapshot | Identical verdict pre/post restart; no dependence on in-memory state |
| 14 | Lead override with reason | State carries `override: {by: "dev-lead", reason: "…", at}`; pool would otherwise be held | Pace verdict reports the override in `reason`; hold behavior follows the override; override without a reason is refused/ignored — asserted |
| 15 | Weekly Claude notice | Claude `seven_day` window crossing its reset with the pacing feature armed | Notice emitted exactly once per reset (dedupe across process restarts); no notice for Codex on the same code path unless specified |
| 16 | Weekly OpenCode notice | Same construction for the OpenCode 7d window — **note the estimated path has no `resets_at`** (section 1.3) | Either the notice uses the measured endpoint's `resets_at`, or the gap is explicitly documented as a known limitation with a test pinning the no-op behavior |
| 17 | Untrusted tags do not pace | Weekly window tagged `stale`/`partial` (the tags `UNTRUSTED_TAGS` anticipates but `codex_usage` never emits) | Window verdict `unknown`, never `ahead` — extends the existing Q1086 parametrized tests (`tests/test_pace.py:115-156`) |
| 18 | Weekly-only Codex hold regression | Codex reports only the 7d window (no primary) | Existing special case (`hx/pace.py:450-451`) still holds briefs; one-seventh pacing composes with rather than replaces it |

## 7. Open unknowns Q-2504 cannot resolve from source (need creator or live evidence)

1. Exact producer type of Codex `resets_at` in a live payload (epoch int in fixtures; parser is liberal). One live rollout sample would pin it.
2. Whether the provider's weekly reset instant is fixed per account or drifts; whether it is anchored to a timezone at all.
3. Whether Anthropic's `seven_day` rate limit object actually carries any of `resets_at`/`reset_at`/`resets_in_seconds` in production — the pace code supports all three but fixtures carry none, suggesting it has never been observed populated.
4. The intended semantics of the 80/90/100 thresholds (percent of weekly budget? of pace-expected use?) — not derivable from anything in the repo.
5. How sol-orch's canonical role will consume the store — the integration point above is inference from the brief, not from code.
6. Whether a Berlin-midnight day model is even the intended one, vs. uniform seventh-of-window elapsed time. The brief names Berlin midnight/DST as test scenarios, which implies it is — but the rounding rule for reset-during-the-day (scenario 8) is a genuine design decision.

## 8. Outside check

Every citation above can be verified at base `2f548b9b3a3c36e2e44c51f0f6428d7950301e60`: `hx/usage.py` (457, 460-470, 505-614, 617-684, 281-418, 191-200, 204, 84-113, 21-23), `hx/pace.py` (24-35, 42-56, 80-94, 97-143, 146-223, 238-243, 246-273, 321-377, 436-468, 450-451, 505-513), `hx/balance.py` (17, 145-153, 347-385, 417-422), `hx/say.py` (103-126, 1130-1131), `hx/next.py` (1054-1112), `hx/route.py` (1009-1011, 1034-1040), `hx/opencode_go.py` (22-42), `hx/board.py` + `tools/teamboard/*` (no pace import — negative claim verifiable by grep), `policy.json` (opencode_pool, thresholds, pace note at 156-159, reset_grace at 308-310, cloud quota note at 350), `tests/test_pace.py` (fixture shapes and boundary-test conventions throughout). The matrix in section 6 is written so each row maps to one synthetic red test implementable with the existing monkeypatch/frozen-NOW fixture style, no live provider needed.
