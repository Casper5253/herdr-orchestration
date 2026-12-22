# Q-2511 producer contract Job 1 — actual split/coverage producer schemas, field by field

Static trace of exact live `1f6b241`. Every field traced from real source; nothing invented.

## 0. Headline finding — the pure draft's coverage allowlist can never pass in production

`load_evidence` (busy_minutes.py L1211+) emits per-seat coverage rows in exactly three states: `unknown`, `incomplete`, and **`partial`** — the best achievable state, emitted when active-session evidence reads cleanly: *"`<kind>` active-session evidence readable; earlier replacement coverage unknown"*. The state `complete` exists ONLY in the aggregate-level summary computation (L294) and in synthetic test fixtures — **no production code path ever emits a per-seat `complete` row**. The held pure draft (`0bb1545`) allowlists only `complete` for publishing minutes, so as drafted the adapter degrades ALL production coverage to unknown and working minutes can never publish. Smallest correction at integration (not now — correction cap reached): allowlist `partial` with its documented generation caveat, or extend producers per section 3.

## 1. Field-by-field trace

| Contract field | Real source | Verdict |
| --- | --- | --- |
| seat identity | interval rows carry `seat` set by load_evidence (L1278 `row["seat"] = seat`); aggregate keys `seats[seat]` by roster seat; coverage rows carry `seat` | **AVAILABLE** — but the aggregate seat ROW does not carry `seat` inside itself; only the dict key (as documented in the draft) |
| team | **NOWHERE** — intervals, coverage rows, aggregate output carry no team field; seating comes from `load_roster`/policy context | **UNOBTAINABLE from data** — team binding is purely caller-contextual |
| session/generation | `spec.get("session_id")` from roster, validated by `_valid_session_id`; evidence files matched BY session id (rollout filename + `_codex_rollout_session` content check; claude path match; devin transcript name); aggregate re-validates `session_id` per interval ("belongs to a replacement session" L194-199) | **AVAILABLE and enforced twice** — generation binding is the strongest evidence in the system |
| as_of | `aggregate` output top-level `"as_of": iso(as_of)` (L309) plus `window.start/end/date` incl. `day_end_clipped` | **AVAILABLE at top level** — not inside seat rows; producer copying is annotation, not invention |
| timezone | `timezone_name` param, output `"timezone"` (L309); window math in `_window` with zoneinfo | **AVAILABLE** |
| interval start/end | per-provider readers: opencode `time.created/completed`, codex user/assistant response_items, claude transcript input/assistant events, devin CLI steps, ocrun outcome timestamp+latency_s — semantics enumerated verbatim in SOURCE_SEMANTICS (L74-81) | **AVAILABLE** with per-provider semantic caveats |
| freshness/sampling | none — readers scan current files at call time; no scan timestamp per row, no sample-age concept | **UNOBTAINABLE per-row** — freshness exists only as the scan instant itself |
| devin-cloud | SOURCE_SEMANTICS: "no durable local timestamped turn start/end source is available" — permanent unknown (L78) | **STRUCTURALLY UNOBTAINABLE locally** |

## 2. Sampling gaps traced precisely

1. **Generation gap (the big one)**: `partial` state exists precisely because evidence binding is per-current-session — any EARLIER session of the same seat is invisible by construction. Same-role replacement = permanent evidence hole for the replaced generation.
2. **In-flight turns invisible**: every reader is post-hoc (turn end required); a turn happening right now contributes zero minutes and zero presence evidence.
3. **Window clipping drops edge evidence**: rows are bounded to the day window post-hoc (L1290-1296) — cross-midnight intervals are clipped, not split-attributed.
4. **ocrun rows are outcome-point evidence** (end timestamp minus measured latency) — no start events exist.
5. **opencode shared legacy db merges historical rows** (Q-2503-era reconciliation) — pre-binding rows can carry weaker identity proof.

## 3. Smallest backward-compatible producer additions (proposal, no implementation)

| Missing | Smallest addition | Unknown semantics when absent |
| --- | --- | --- |
| team binding | producer annotates rows with `team` from the same policy context that built the roster — annotation, not new measurement | rows without `team` = unknown team → adapter must refuse cross-team use (current draft behavior already correct) |
| per-row scan freshness | annotate `scanned_at` (the load_evidence call instant) on coverage rows | absent = freshness unknown → staleness degradation in adapter |
| complete-grade coverage | new state `complete` only when evidence proves continuous coverage across generations (requires durable session-generation history that does not exist today — DO NOT implement cheaply; keep `partial` as the honest ceiling) | until then `partial` must be the allowlisted publishing state with caveat surfaced |
| in-flight presence | out of scope for busy_minutes; belongs to host/pane evidence in the watcher poll | unknown |

## 4. Concrete fixture cases (for the post-gate integration tests)

| # | Case | Input shape | Required outcome |
| --- | --- | --- | --- |
| P1 | foreign team same role | coverage row `{seat: "devin1", state: "partial", team: "other"}` fed to team `dev` adapter | dropped — no coverage, unknown minutes |
| P2 | missing as_of | split_row without `as_of` | not published (current draft correct) |
| P3 | invalid as_of | `as_of: "not-a-date"` | not published |
| P4 | future as_of | window dated after the poll instant | not published — future evidence is corrupt evidence |
| P5 | device restart | identical evidence files re-read after restart | identical interval set (readers are deterministic), identical minutes — no duplication because identity dedupe keys on content |
| P6 | same-role replacement | roster session_id flips s-1→s-2 mid-day; s-1 evidence files still on disk | s-1 rows excluded by binding validation ("belongs to a replacement session" / missing bound evidence); earlier generation minutes UNKNOWN — `partial` caveat row present; never silently attributed |
| P7 | partial-as-ceiling | well-formed single-generation evidence | coverage `partial`, minutes publish WITH caveat, never rendered as complete-grade |
