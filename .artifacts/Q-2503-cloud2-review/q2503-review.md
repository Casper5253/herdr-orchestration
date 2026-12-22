# Q-2503 — independent adversarial static review (corrected candidate)

Reviewer: cloud worker pod2, static only — no tests run, no installs, no live host, no execution of candidate code. Snapshot integrity verified: decompressed JSON SHA256 `8f025c9d…bd5dc` and patch SHA256 `80f13eab…e1582` both match the brief exactly; base `4fd70044d2fa3dc484c1433e739d7e7686edf91f` confirmed in the snapshot header. The patch was applied to a pristine archive of the base in scratch and inspected as a whole tree; the patch applies cleanly with zero rejects.

## Verdict: PASS (static only)

No correctness defect blocking go-live was found. The compatibility alias is genuinely fail-closed, the flying seat is fully retired with no residual callers, generic routing is preserved, and historical data is neither deleted nor mutated. Findings below are residual risks and probes for the lead's live verification, not blockers. Static review cannot execute the synthetic tests; the PASS is conditional on Sol2's post-LIVE focused run of `tests/test_q2503_coordinator_retire_flying.py` plus the golden files named in the brief.

## 1. Compatibility alias (core of the contract)

`hx/coordinator.py` (new, 330 lines):

- **Fail-closed on every degenerate state** — verified by reading `alias_status` (L93-190): missing file → `not-activated`; unreadable/malformed JSON → `unreadable`; wrong `kind`/`team`/`canonical_role`/`window_seconds` → `invalid`; aliases not covering configured set → `invalid`; unparsable or inverted timestamps, or `(expires - activated)` deviating from the window by >1s → `invalid`; naive (tz-less) timestamps rejected in `_parse_instant` (L64-71). In every one of these states `active` is False and `resolve_target` (L271-298) raises `ValueError` naming the replacement. This satisfies "missing/unreadable activation evidence fails closed" exactly.
- **Exactly one week, no extension**: `activate_alias` (L207-268) refuses to rewrite any existing evidence — if a prior activation exists and is expired it refuses permanently ("refusing to rewrite the original window"), and a repeated activation during the live window is idempotent and byte-identical (test `test_repeated_activation_is_idempotent_and_never_extends_the_original_window` compares `alias_state.read_bytes()` before/after). Boundary is inclusive-exclusive the right way: `current >= expires` → expired, so the instant at exactly +7d is dead (test `test_alias_window_before_at_and_after_expiry` asserts `edge["active"] is False` at exactly `start + 7d`).
- **Expiry and expiry-only semantics in routing**: after expiry, input `astra`/`dev-astra` raises with a notice naming `sol-orch` — it never silently falls through to a stale live seat.
- **Atomic durable state**: `_write_state` (L82-100) writes via mkstemp + fsync + `os.replace` in the same directory — no torn reads.
- **Resolution correctness** (`resolve_target` L271-298): `dev-astra` (team `dev`) and bare `astra` both canonicalize; `astra-deep` is untouched because alias matching is exact (`legacy not in coordinator_aliases` — `"astra-deep" != "astra"`); cross-team input `other-astra` passes through unresolved (test `test_alias_does_not_cross_team_or_rename_deep_astra`). The bare canonical role is re-prefixed by the single caller `say_routing.resolve` (L20-30), so team prefix and ownership are preserved; the resolution happens before roster lookup, so the alias never creates a second identity.
- **CLI** (`hx/__main__.py` L234-251, L468-488): `hx alias activate` is lead-only, verified-terminal-only, and pinned to the caller's own team (`team != member["team"]` → error) — no remote activation. `hx alias status` is read-only for everyone.
- **Notice quality**: every resolution prints the expiry timestamp to stderr (test asserts `activated_expiry(start) in out`), satisfying "clearly names replacement and expires".

## 2. Flying functionality removal — verified complete

- `hx/fly.py` deleted in full (-1372 lines); `hx fly` parser block removed from `__main__.py` (test `test_fly_cli_is_retired_and_board_has_no_flying_row` asserts `"fly" not in subparsers.choices`).
- Whole-tree grep of the patched tree for `fly`/`flying` in `hx/`, `tools/`: zero live references remain except the deliberate user-facing retirement message in `say_routing.py` L259 and test names. No import of `fly` survives anywhere — including `tools/teamboard/collect.py` (L22), `hx/say.py`, `hx/busy_minutes.py`, `hx/doctor.py`, `hx/board.py`, `hx/__main__.py`.
- Board/serve flying rows removed (`board.py` +1/-4, `serve.py` +1/-4, `collect.py` hierarchy no longer emits `flying`), launcher no longer launches the seat, `policy.json` drops the `opencode` seat while keeping `opencode1`/`opencode2` independent.
- Routing matrix hard-refusal (`say_routing.py` L254-262): any verified member still carrying role `opencode` or `astra` gets a precise refusal naming the retirement/relabel path — verified seats can't silently keep the old topology.
- Obsolete tests deleted wholesale: q2043/q2045/q2100-partials/q2155/q2372/q2377/q2411/q2446/q2457/release_inbox/team_structure_v1 flying cases — consistent with "obsolete tests and code only used by flying seat".

## 3. Preserved generic routing, pods, cloud and history

- Pod OpenCodes preserved and generalized rather than hacked: `context.py` L43-46 now resolves opencode-kind seats through `team_structure.builder_seats(policy)` instead of a hardcoded role set; `doctor.py` iterates builder seats generically with per-seat DBs (`opencode_db.seat_db_path`).
- **History reconciliation verified**: `tests/test_ocrun_opencode_db.py` L136-137 plants `ses_legacy` in the *old shared* DB and asserts `usage.opencode_usage` spend = 3.0 = 2.0 (new isolated seat store) + 1.0 (legacy shared) — scan-time merging of historical records is intact. The scan enumeration in `opencode_db.py` is record-merge based (docstring L1-8), no central mutable registry — nothing mutates historical rows.
- The fly JSONL logs themselves become pure on-disk evidence: no code path reads or writes them at all, which trivially satisfies "must not mutate on normal paths"; nothing deletes them.
- Cloud Free trust (Q-2458) untouched — no diff in `team_structure.py` beyond the two-line `v1_seats` coordinator generalization (L38-43).
- `seat_name_compound_roles: ["sol-orch", "astra-deep"]` is load-bearing and correct: `host.py` L639-649 parses `dev-sol-orch` into team `dev` + role `sol-orch` only because the compound is registered; the candidate adds it in policy and the launcher validates `team_v1` defines the coordinator role (ps1 L106-108) before any mutation.
- Net line count strongly negative as required (≈ +530 including the new module/tests, ≈ -4,300 across product+tests; `fly.py` alone -1372).

## 4. Residual risks — not blockers, probe-worthy

1. **Hard-cutover dead window (by design, verify operationally)**: immediately after deploy and *before* the lead relabels + activates, legacy input `astra` raises `not-activated` and the still-live astra seat is unreachable by name; simultaneously `_v1_route_refusal` refuses any verified seat still carrying role `astra`. The launcher's own message (ps1 L566) prescribes the correct order — relabel first, then `hx alias activate` — but the reverse order leaves a fully mute coordinator in between. Probe: after relabel but before activation, `hx say astra` must fail closed with the activation notice; after activation it must resolve.
2. **Misconfiguration hijack surface**: `resolve_target` itself does not validate that configured aliases don't collide with real roles — only `activate_alias` does (L228-233). A hand-edited policy with `aliases: ["sol1"]` would rewrite sol1 input to the coordinator without activation ever being possible. Probe: synthetic policy with colliding alias → expect either activation-time refusal (present) or a resolution-time guard (absent — accepted risk, config is operator-owned).
3. **Single-team state file**: one global `coordinator-alias.json` keyed by a single `team` field — a second team can never activate. Fine for the one-team deployment; note if multi-team is ever a goal.
4. **Dead leftover**: `_configured_receiver_model` (`say_routing.py` L63-66) still special-cases `role == "opencode"` — unreachable now, harmless, but it is exactly the kind of residue the contract asked to sweep.
5. **Unverifiable statically**: the contract's "list installed skill/source references outside repo for lead" is a deliverable to the lead, not repo content — cannot be checked here. No docs/skills inside the repo retain live `astra`-coordinator references (docs/TEAM-STRUCTURE-V1.md rewritten consistently, verified).

## 5. Proposed synthetic integration probes (post-LIVE, fake host/clock)

1. Input matrix `{"astra", "dev-astra", "sol-orch", "dev-sol-orch"}` × {before activation, active window, exactly at expiry, after expiry} → same live member or exact fail-closed error; assert exactly one resolution path, never a duplicate identity, and the stderr notice names `dev-sol-orch` + expiry.
2. Tamper probes on the state file: truncate mid-JSON, flip `team` to another label, shift `expires_at` ±2s beyond the 1s tolerance, drop one alias from `aliases` — each must fail closed *without rewriting the file* (byte-compare before/after, as the candidate's own tests do).
3. Replay race: outbox message written pre-rename targeting `dev-astra`, replayed post-relabel inside the window → `_deliver` re-resolves through `resolve()` (say.py L975) and lands on `dev-sol-orch` with the original session id — conversation continuity proof.
4. Legacy-seat liveness: synthetic roster with an unrelabeled `astra` seat → every send to or from it refused with the relabel instruction; launcher dry-run with legacy astra + flying pane live prints the exact `hc label` lead command and mutates nothing (already covered by `test_q2503_all_live_legacy_director_and_flying_panes_refused_without_mutation` — run it).
5. Golden behavior: the brief's five golden files on base vs candidate, plus busy-minutes parity — `busy_minutes` no longer depends on fly ownership; probe that a roster with no opencode seat at all produces identical busy rows to base minus the opencode column.
6. History: legacy shared `opencode.db` + new per-seat stores → usage scan sums both (mirrors `test_ocrun_opencode_db.py`); fly JSONL files byte-identical before/after any `hx say`/board/stall operation.
