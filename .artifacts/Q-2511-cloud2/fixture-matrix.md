# Q-2511 fixture matrix — producer/adapter compatibility (synthetic, exact spellings)

Field spellings traced from live source: receipts use outbox record fields (`id`/`target`/`state`/`session_id`/`supersedes`/`evidence_pointer`-style paths, `at` ISO-8601 Z, `reason` outcome metadata); coverage rows `{seat, state, reason}` with production states `unknown`/`incomplete`/`partial`; split rows annotated `{minutes, seat, as_of}`; member `{team, role, name, kind, status, session_id, address, turn, created_ms, pid}`; queue `{open_eligible, assigned_to_builder, at, team}`. Clock fixed at `2026-12-22T12:00:00Z` unless stated. Owner column: ADAPTER = pure-draft test layer (`tests/test_q2511_builder_idle.py` post-gate), PRODUCER = busy_minutes/reader layer (`tests/test_q2002_busy_minutes.py` shape), INTEGRATION = post-gate watcher wiring tests.

## Matrix

| # | Fixture (exact input) | Expected output + rejection reason | Owner |
| --- | --- | --- | --- |
| M1 | legacy pre-binding opencode row: interval lacks `session_id` entirely | aggregate issues "interval session identity is unproven"; excluded from minutes | PRODUCER |
| M2 | receipt `{"id":"m1","state":"delivered","at":"2026-12-22T11:58:00Z","target":"dev-devin1","session_id":"s-1"}` member session `s-1` | reachable True | ADAPTER |
| M3 | same receipt, `at:"2026-12-22T12:00:01Z"` (future) | receipt dropped — future evidence is corrupt evidence | ADAPTER |
| M4 | same receipt, `at:"not-a-timestamp"` | dropped — malformed | ADAPTER |
| M5 | same receipt, `at:"2026-12-22 11:58:00"` (naive) | dropped — tz-aware required | ADAPTER |
| M6 | same receipt, `session_id:"s-replaced"`, member session `s-1` | dropped — foreign generation | ADAPTER |
| M7 | same receipt, `target:"other-devin1"` identical everything | dropped — foreign team same role name collision impossible | ADAPTER |
| M8 | member session replaced mid-poll: `created_ms` = 11:55 epoch-ms, `idle_since` = 11:30Z | idle_since dropped — anchor predates generation | ADAPTER |
| M9 | active replacement: roster `session_id` flips s-1→s-2, evidence files for both exist | only s-2-bound rows read; s-1 evidence invisible; coverage `partial` caveat | PRODUCER |
| M10 | coverage `{"seat":"devin1","state":"partial","reason":"devin active-session evidence readable; earlier replacement coverage unknown"}` + split `{minutes: 42.0, seat:"devin1", as_of:"2026-12-22"}` | minutes publish as LOWER-BOUND-GRADE with caveat surfaced downstream — NEVER asserted complete | INTEGRATION (contract correction) |
| M11 | coverage state `complete` in production-shaped input | treated as fixture-only synthetic; integration must never require it | ADAPTER (documents M10 dependency) |
| M12 | timezone boundary: interval 23:30–00:30 UTC across Berlin midnight (CET, UTC+1) | clipped at window boundary by aggregate; minutes attributed per intersection, never raw sum | PRODUCER |
| M13 | DST transition day 2026-03-29 (Berlin spring-forward) | window computed via zoneinfo — 23h day; no crash, no double-count | PRODUCER |
| M14 | overlap: two same-identity intervals 10:00-10:30 and 10:15-10:45 | union 45m, dedupe key collapses identical rows, distinct sessions add | PRODUCER |
| M15 | overlap across seats: devin1 10:00-11:00 + opencode1 10:30-11:30 | both count fully — per-seat minutes independent | PRODUCER |
| M16 | missing `at` on queue facts | no queue facts emitted — unknown, never zero-eligible assumption | ADAPTER |
| M17 | queue `at` 20min stale | rejected — stale | ADAPTER |
| M18 | split_row `as_of:"2026-12-23"` (future day) vs poll 2026-12-22 | rejected — future window evidence corrupt | ADAPTER (gap in draft — correction at integration) |
| M19 | split_row minutes as string `"42"` | rejected by numeric validation in assess — unknown minutes | ADAPTER |
| M20 | coverage for `seat:"opencode1"` fed to devin1 adapter | dropped — foreign seat | ADAPTER |
| M21 | member kind/status `working` but `session_id` absent | status never emitted as working — unproven | ADAPTER |
| M22 | stuck pending `{"id":"m9","state":"pending","at":"2026-12-22T11:30:00Z",…}` newest-of-id | stuck True — current unresolved proof even with newer delivered of OTHER ids | ADAPTER |
| M23 | history-shaped input: m9 pending 11:30 + m9 delivered 11:45 both supplied | per-id resolution: delivered wins; NO stuck | ADAPTER |

## Layer ownership summary

- PRODUCER fixtures (M1, M9, M12-15): belong to the busy_minutes test style — frozen-NOW monkeypatch + synthetic evidence trees, already proven pattern in `test_q2002`.
- ADAPTER fixtures (M2-8, M11, M16-23): extend the held draft's test file post-gate.
- INTEGRATION fixtures (M10): cannot exist before the coverage-contract correction; owning layer is the integration commit's own focused tests.
