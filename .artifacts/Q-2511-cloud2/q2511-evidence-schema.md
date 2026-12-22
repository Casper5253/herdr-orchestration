# Job 2 — live durable data schema for the Q-2511 observation producer

Static tracing only — no code run, no live queries, no live reads of real state (all evidence is schema-level, from source at live `1f6b241`). Builds on the patch plan in report `c94d590`. Exact line evidence throughout; absences stated as absences.

## 1. Evidence that exists, durable and exact

### 1.1 Working-time intervals (per provider) — `hx/busy_minutes.py`

Uniform interval row shape across all providers: `{seat, source, session_id, identity, start, end}` with ISO-aware UTC strings; `identity` is a per-turn unique key (`session_id:message-id` for OpenCode, `busy_minutes.py` L447). Per-provider readers:

| reader | line | binding proof | timestamps |
|---|---|---|---|
| `opencode_intervals` | L393 | session must exist exactly once in the seat DB (`ambiguous duplicate`/`missing bound` refusals L415-419); symlink refused; read-only URI | user `time.created` → assistant `time.completed`, epoch-ms via `_epoch_ms` L384 |
| `codex_intervals` | L559 | rollout filename **and** in-file session line must match (`_codex_rollout_session` check in `load_evidence` L1246) | rollout JSONL timestamps |
| `claude_intervals` | L622 | `*/<session>.jsonl` path binding | transcript timestamps |
| `devin_intervals` | L671 | `session_id` field inside transcript must equal bound session, duplicate keys rejected (`_json_object_without_duplicates`) | per-step `timestamp`, user→agent-end pairing via `TurnPairer` |
| `ocrun_intervals` | L906 | cwd-allowed store roots only | store records |

**Date ownership already exists**: `aggregate()` clips every interval to the reporting window from `_window(as_of, timezone_name)` (L107, L172-176) and dedupes across overlapping evidence by identity (`seen_identities` L183+). Untrustworthy start/end are per-seat issues, never silent zeros (L206-215). `load_evidence` emits **coverage rows** `{seat, state, reason}` with states `unknown`/`incomplete` and exact reasons — e.g. `"missing session identity"`, `"missing bound codex session evidence"`, `"ambiguous duplicate codex session evidence"` (L1236-1260) — and its docstring states the exact Q-2511 semantic: "Missing evidence is unknown, never zero" (L1211). **`devin-cloud` kind is explicitly, permanently unknown** (`SOURCE_SEMANTICS` entry, L1241-1242): cloud builders have no local interval evidence — a fact the observation producer must honor rather than fabricate around.

### 1.2 Message delivery receipts — `hx/say_outbox.py` + `hx/say.py`

Outbox record fields (L139-158): `id, sender, sender_key, target, body, text, created_at, updated_at, state, history[], delivered, delivered_at, task_id, session_id, expires_at, supersedes, control, unverified_sender, brief_fingerprints?`. `state` enum (L172-176): `pending, queued-busy, accepted, swept, delivered, uncertain, failed, cancelled, expired`. `history` entries are `{state, at}` pairs with ISO timestamps — a durable per-message timeline including first-held (`_history_first_held` L193). Outcome recording in `say._record_outcome` writes terminal states with reasons following the positive-unsent doctrine: `failed` means a provable pre-transport refusal; `uncertain` means transport outcome unknown and must never be retried blindly.

**This is the accessibility evidence source**: a builder whose recent inbound control/work messages are `failed` with admission/attach refusal reasons, or stuck `pending` beyond freshness, or `uncertain` — exactly the three substates the Q-2511 pure candidate's `classify_idle` already distinguishes (`refusal/stuck/uncertain`, `admission_blocked/attach_blocked`).

### 1.3 Assignment/queue evidence — `hx/ledger.py`

Tasks carry `owner` and `status` in `OPEN_STATUSES = {"open","assigned","in_progress","review"}` (L414); assignment writes `owner`+`status:"assigned"`+`rev` increment+`updated` ISO timestamp (L855-862); leases are recomputed atomically. **Exists**: per-task owner binding and open/assigned distinction — sufficient for "eligible queued work but unassigned" (routing) vs "no eligible work" (no-work). **Absent**: there is no per-builder *eligibility* bit — eligibility must be derived (task owner empty ∧ status open ∧ builder kind matches task requirements), and there is no durable "queue depth" aggregate; the producer must compute it per poll from the ledger, never cache it as evidence.

### 1.4 Host/roster identity — `hx/host.py`

`Member` fields: `team, role, name, address, kind, status, session_id, created_ms, pid, turn` (+`session_reason`). Post-Q-2503, the flying `opencode` role is gone and `sol-orch` is canonical coordinator. `canonical_watch_recipient` (Q-2506, team_stalls L344-369) shows the verification standard the producer should reuse for recipients.

## 2. Signals that are absent or structurally stale — no signal exists here

1. **No direct reachability probe exists anywhere.** Nothing in the codebase pings a seat to test liveness; reachability must be *assembled* from receipt evidence (§1.2) plus host status. A member `status` field alone is explicitly insufficient — it is terminal-reported, not transport-proven. Where receipts are absent or old, the correct output is `unknown`, never inferred-reachable.
2. **No durable idle-since marker.** Nothing records when a builder *became* idle; `idle_since` must be synthesized by the watcher from observed status transitions (the Q-2506 finish-incident pattern is the model) and is therefore watcher-epoch evidence, not host evidence — it resets if the watcher restarts unless persisted. **The Q-2506 incident store is the right persistence**, reusing `opened_at`.
3. **No evidence-of-work-in-progress beyond intervals**: intervals close at turn completion; an in-flight turn has no end yet — current activity must come from host `status`/screen digest (team_stalls already does exactly this), never from interval data.
4. **`devin-cloud` (cloud1/cloud2) intervals**: structurally absent (§1.1) — cloud builder working-time is permanently unknown locally; the board must render unknown, not zero, for cloud seats unless a cloud-side artifact feed is added later.
5. **`body`/`text` of outbox records contain message content** — present but **must not be copied** into observation rows or the board (redaction, §3).
6. **Staleness gradient**: interval evidence is as fresh as the last completed turn (potentially hours stale for an idle builder — but that is fine: idle builders *should* have no new intervals); receipt evidence is fresh per message; host status is live but unproven. The observation schema must carry per-field `evidence_at` rather than one global timestamp, or freshness logic will be wrong for mixed-age evidence.

## 3. Minimal adapter interface (specification, not implementation)

```
build_observation(role, *, member, receipts, ledger_tasks, intervals_coverage,
                  queue, now) -> observation dict
```
pure function, all inputs injected (fake-friendly, mirrors the pure candidate's boundary):

- `member`: verified host Member or None — supplies identity + `session_id` for interval binding.
- `receipts`: list of `{state, history_last_state, history_last_at, reason, target}` for recent inbound messages to this builder, **pre-redacted**: never pass `body`/`text`; pass a content-free `evidence_pointer` (outbox record path) instead. Derivation: `refusal = any(state=="failed" with admission/attach refusal reason)`, `stuck = any(state=="pending" and age > freshness)`, `uncertain = any(state=="uncertain" unresolved)`. `reachable` may only be True when a *delivered* receipt exists within freshness **or** host verified working-status with matching session; absent proof → field omitted → classify_idle yields unknown.
- `ledger_tasks`: `(open_eligible_count, assigned_to_builder_count)` computed from §1.3 — feeds `queued_eligible`/`assigned`/`unassigned`.
- `intervals_coverage`: the per-seat coverage row from `busy_minutes.load_evidence` — propagates unknown/incomplete instead of guessing; working minutes come from `busy_minutes.aggregate` output for the report date, never recomputed.
- Output adds `evidence_at` per evidence class and `episode` = durable incident key when opened through the Q-2506 machine.

**Dedupe and escalation**: as in the patch plan — notices become `"idle"`-kind incidents in the Q-2506 store; the occurrence binds episode start + cause, so restart-safe once-only delivery and 15m chief escalation come free. **Cause-scoped resolution**: an idle incident resolves when its specific cause clears — accessibility: a delivered receipt or verified working turn after the refusal; routing: the eligible task becomes assigned; no-work: never an incident-worthy cause at all (no escalation for no-work — contract: "no-work when no eligible work" is information, not defect); unknown: resolves when fresh evidence reclassifies.

**Redaction and cross-team fences**: observation rows carry role, cause enum, timestamps, evidence pointers (paths) — never message text, never rules content (preserving Q-2510's path-only standing rules: rows may reference the rules *path* but must not inline it, and the rules system itself is orthogonal — observations never trigger rule regeneration). Team fences: the producer filters `member.team == this team` exactly like `canonical_watch_recipient`; ledger tasks are team-scoped by ownership already; interval evidence paths are per-seat so cross-team contamination requires a session-id collision — already refused as ambiguous by the readers themselves.

## 4. Concrete fake fixtures that distinguish the four causes without guessing

Each fixture is one builder, fixed clock `T`, observation built by the adapter:

1. **accessibility**: member idle, session valid; receipts = one `failed` with reason `"refused: v1 route..."` at T−30m, no delivered since; ledger empty → expect cause `accessibility`, notice fires at T when idle_since ≤ T−10m, defect key accessibility.
2. **routing**: member idle; receipts = one `delivered` at T−5m (fresh proof of reachability); ledger = one open unassigned eligible task → `routing` ("eligible queued work is unassigned").
3. **no-work**: same as 2 but ledger empty → `no-work`, never a defect, never an escalation, board-only.
4. **unknown-A (no receipts at all)**: member idle, receipts empty → `reachable` field absent → `unknown`; with idle_since missing entirely, the notice must still fire at the 10m wall using watcher-episode opened_at (the gap-1 fix from the patch plan).
5. **unknown-B (stale)**: last delivered receipt T−3h, evidence older than freshness → `unknown`, never upgraded to accessibility by the *absence* of failures.
6. **uncertain-is-not-accessibility-proof**: receipts = one `uncertain` at T−20m → classified accessibility-uncertain per the pure candidate's existing precedence but never retried blindly (positive doctrine), and never treated as proof of unreachability for defect recurrence counting without a second independent episode.
7. **devin-cloud**: kind devin-cloud coverage row state unknown → working_minutes unknown/None on the board, and no-work/routing classification still possible from receipts+ledger (evidence classes independent).
8. **cross-team**: member of `other` team injected → producer yields no row at all.
9. **boundary**: idle_since exactly T−10m → notice fires (inclusive, matching Q-2506's inclusive 15m precedent); T−9m59s → silent.
10. **resolution scoping**: accessibility defect open; a delivered receipt arrives while an unrelated routing defect is also open → only the accessibility defect resolves.
