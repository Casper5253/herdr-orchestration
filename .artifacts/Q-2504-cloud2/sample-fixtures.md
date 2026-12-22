# Q-2504 sample fixtures — exact provider rate-limit fields, units, and synthetic I/O

Traced from exact live source. Tags in use: `measured` (provider-attributed reading), `estimated` (locally computed rolling projection — opencode fallback, usage.py L408/415), `unknown`; `UNTRUSTED_TAGS = (unknown, stale, partial)` — note **estimated is NOT untrusted** but is softer evidence (locally derived, not provider-attributed).

## 1. Per-provider exact field inventory

### Codex (rollout JSONL `token_count` events — usage.py L473-615)
```
rate_limits.primary/secondary: {used_percent: 0-100 number, window_minutes: int,
                                resets_at: epoch seconds int}
```
- weekly reset identity: the `resets_at` VALUE of the window whose `window_minutes == 10080` (structural, `codex_weekly_window` L460 — exactly-one-of rule)
- observation timestamp: the rollout event's own `timestamp` ISO — exposed only as `sample_age_seconds` int; **staleness computed but never enforced downstream**
- tag: `measured` iff every relevant percent validates 0–100

### Claude (status file `claude-status[-session].json` — usage.py L617+)
```
rate_limits.five_hour/seven_day: {used_percentage: 0-100, resets_at | reset_at |
                                  resets_in_seconds: number}
context_window: {used_percentage: 0-100, …}
```
- percent key is `used_percentage` (NOT used_percent — the unit-spelling mismatch)
- reset can be a RELATIVE projection (`resets_in_seconds` → synthesized timestamp in pace.py L184-194 — a projection, never provider truth)
- observation timestamp: **file mtime** — staleness IS enforced here (`thresholds.stale_seconds` default 3600): stale file → tag `unknown` with error string
- weekly identity: resets value of `seven_day` — weaker than codex because reset can be relative-synthesized

### OpenCode (opencode.db spend rows + dashboard — usage.py L260-420)
```
pool.windows.{"5h","7d","30d"}: {spend: currency number, cap: number|null,
                                 remaining: number|null, utilisation: 0-1 fraction|null}
```
- units are FRACTIONS 0–1 not percents (pace `_share` vs `_percent` handles both)
- measured path (dashboard): tag `measured`, `sample_age_seconds: 0` by construction (L271)
- estimated path (local db windows): tag `estimated`; windows computed from `_window_start` rolling anchors — **no `resets_at` exists at all**; rolling windows reset continuously, so there IS no epoch identity — weekly-identity semantics cannot apply
- reset identity for measured path: provider-given if present in windows dict — often absent

## 2. Synthetic input/output cases (exact shapes)

| # | Input | Required output |
| --- | --- | --- |
| S1 | codex secondary `{used_percent: 81.0, window_minutes: 10080, resets_at: 1767225600}` (epoch int) | weekly identity `1767225600`; used 0.81 share; crossing evaluation valid |
| S2 | same but `used_percent: "81"` string | invalid type → tag unknown; NO evaluation, never coerced |
| S3 | claude seven_day `{used_percentage: 79.5, resets_in_seconds: 43200}` | reset projected +12h from scan; identity unstable across scans (projection drifts) → epoch pinning must come from first-verified observation, documented weaker |
| S4 | opencode measured 7d `{spend: 81.5, cap: 100.0, utilisation: 0.815}` | fraction 0.815 = 81.5% — unit conversion exact, no double-scaling |
| S5 | opencode estimated windows without any resets_at | no epoch identity obtainable → weekly threshold machinery does not arm at all; unknown, never inferred |
| S6 | stale claude file mtime 2h old, limit 3600s | tag unknown with error; zero evaluation |

## 3. Boundary cases — the epoch discipline cases

| # | Case | Required behavior |
| --- | --- | --- |
| B1 | Berlin DST spring-forward: scan 2026-03-29, weekly identity stable | allowance unchanged (calendar contract); Berlin day arithmetic via zoneinfo only; no 24h assumptions |
| B2 | reset mid-day: identity R1 samples morning, R2 appears 14:00 | R1 rows close with final values; R2 baseline from first post-reset sample; day carries compound keys; NEVER merge across identities |
| B3 | epoch mismatch: sample identity R2 while baseline row keyed R1 | R2 sample must not write into R1 row — mismatch is a new-row signal, never an overwrite |
| B4 | counter regression within one identity (85 → 40) | regression recorded, row flagged inconsistent; NOT a reset proof — a lower-bound rule may never self-arm from the regression alone; requires independent verified epoch (identity change) |
| B5 | missing midnight sample: first sample of day at 09:00 | consumption unknown-lower-bound; boundary never assumed proven |
| B6 | repeated identical sample twice | idempotent — same value same identity is a no-op append-or-ignore, never double-counts |

**Epoch discipline rule** binding B2-B4: the ONLY self-arming reset signal is the window identity change observed in a trusted sample. Counter drops, time passage, local midnight — none of these arm anything independently.
