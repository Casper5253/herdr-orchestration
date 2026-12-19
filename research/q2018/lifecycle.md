# Q-2018 seat-supervisor lifecycle design

Base: `dc908afc83785287a50a6a7b913a4e9faf09ab01`. This is an architecture and synthetic-evidence unit only. It proposes no production watcher rewrite and does not change provider proof, compaction, the launcher, the external stall watch, or activation.

## Decision

Build **one hidden event-driven authority per team**, not a model watcher and not a fleet of per-seat waiters. Its normal input is a single host event stream. Triggered point reads are allowed only to verify identity after an event or during startup/gap reconciliation; they are not the steady-state observation loop.

Do not implement against the event stream yet. The repository proves only that `hc events*` and `hc schema*` were deliberately admitted as read-only commands (`team/boundary.json`, and commit `81f79aa` in the OpenCode overlay). It does **not** prove their output schema, scope, ordering, retention, follow mode, or whether events cover terminals outside the caller's children. The minimal host capability below must be evidenced first.

## What exists now

Already implemented and preserved:

- `hx/team_watch.py` is a roster rescanner. `seen`, `retried`, `delivery_retried` and `notices` are process memory. Startup idle is only a baseline, and replacement generations are fenced by `(address, created_ms, session_id)`.
- Q-2113: a blocked-command notice re-observes its exact source before sending. Positive pre-send `pending` can retry; `accepted`, `uncertain`, exceptions, changed sources, and lookup failures are held without replay.
- Q-2115: a ready replacement is a new baseline, while a later working-to-idle transition in that exact generation is observable once.
- Q-2104: repeated cloud-finish observations do not repeat terminal `accepted`/`uncertain` notifications; child and parent address/creation/turn ownership are fenced, and durable outbox delivery IDs do not replay terminal receipts.
- `hx/say.py` already has the durable outbox states `pending`, `accepted`, `uncertain`, `delivered`, cancellation/expiry, positive no-send classification, and transport-versus-work distinction.
- `hx/fly.py` already has the right lifecycle shape for notices: durable lifecycle id, intent before transport, positive `unsent`, terminal `delivered`, and non-replayable `uncertain`. It also explicitly expects Q-2018/provider evidence to own verified notice receipts.
- OpenCode publishes OSC 7501 records with `state`, `app`, and optional `kind`; hc consumes those records. This proves structured state input exists inside hc, but not an external global subscription API.

Current gaps:

- The watcher polls every roster and cannot observe work that starts and ends between scans.
- `hc wait --children` is parent-scoped; it cannot cover parentless or differently parented team seats. `send_checked(wait=True)` waits only after a targeted send and is not passive observation.
- The supervisor's uncertain notice lifecycle is not durable. The probe below reproduces this through the production watcher entry point.
- `hc events` semantics are unknown on this VM because no `hc` executable exists here. No global event subscription may be invented.

## Synthetic proof

Command:

```sh
/home/ubuntu/.venv-hx/bin/python research/q2018/probe_restart_uncertain.py
```

Observed result: exit 1, `reproduced=true`. First run: synthetic `dev-devin` at `t46`, `created_ms=44`, `session_id=ses-a`, turn 7 moved `working -> idle`; exactly one fake notify attempt returned `uncertain`; the production watcher emitted `notice-held` and returned 1. Second run over the same unchanged idle seat: zero events, zero further attempts, and zero durable lifecycle records. The gap is exact: the uncertain receipt exists only in watcher memory, so restart removes all reconciliation evidence. This probe is synthetic evidence for design, not a normal-suite production red.

Narrow existing watcher selection at the same base:

```sh
/home/ubuntu/.venv-hx/bin/python -m pytest -q tests/test_team_watch.py tests/test_team_watch_compaction.py tests/test_watch_compaction.py tests/test_watch_compaction_fix1.py tests/test_q2104.py
# 64 passed
```

## Required host capability

Before production implementation, capture sanitized `hc schema` / `hc events --help` output and a small synthetic event transcript on the laptop. Minimum contract:

```json
{
  "v": 1,
  "seq": 9281,
  "at_ms": 1794205754477,
  "type": "terminal-status|terminal-created|terminal-exit|heartbeat|gap",
  "address": "t46",
  "created_ms": 44,
  "team": "dev",
  "role": "cloud2",
  "status": {"app": "devin", "state": "idle", "kind": null},
  "turn": 7
}
```

Required semantics:

1. `hc events --json --follow --since <seq>` covers every terminal visible to `hc ls`, independent of parentage.
2. `seq` is monotonic per host. Duplicate redelivery is allowed; loss is not silently allowed. A retention gap must produce an explicit `gap` or nonzero error carrying the first available sequence.
3. Events carry terminal `address`, terminal generation `created_ms`, provider `app`, provider `state`, optional structured `kind`, and turn when hc knows it. If turn/session is absent, the supervisor performs one triggered `hc get` before side effects.
4. The command is read-only and produces no terminal input.
5. Receipt verification is separate: either hc exposes proof that a notice was accepted by the target terminal, or `verify_notice_receipt` remains unavailable and `uncertain` stays terminal without retry.

If any item is absent, implementation is blocked on an hc-core capability change or exact schema evidence. The fallback is not a hidden poller; it is no event-driven supervisor.

## Proposed ownership and state

One authority file per team, one event cursor, per-seat lifecycle records, and notification records. All JSON writes are atomic; every side effect is fenced by the authority token.

State that must survive restart: authority generation/fencing token, event cursor/degraded marker, per-seat baseline/work/idle proof with exact generation and park bit, notification intent/claim/attempts/terminal receipt state, and references to existing outbox/handoff records. State that must not survive as executable truth: in-flight ordering buffers, screen reads, point-in-time roster snapshots, and any crashed side-effect claim. A crashed claim is evidence only for `uncertain`, never for replay.

```json
{
  "v": 1,
  "kind": "authority",
  "team": "dev",
  "fencing_token": 17,
  "holder": {
    "terminal": "t-supervisor", "pid": 1234, "address": "t-supervisor",
    "created_ms": 100, "session_id": null
  },
  "acquired_ms": 1794205750000,
  "heartbeat_ms": 1794205754000,
  "expires_ms": 1794205780000
}
```

Claim protocol:

1. Start only as a hidden service terminal with a verified own hc identity. A model seat never owns it.
2. Acquire `state/supervisor/<team>/authority.lock` through the existing lease-lock primitive. Write authority atomically with a monotonically increasing fencing token.
3. Before every externally visible action, re-read authority and verify the same token, terminal, generation and live pid. A stale holder never acts.
4. Heartbeat only while event processing is healthy. Expiry lets another hidden service recover the lock, but recovery first reconciles and never treats a crashed predecessor's in-flight action as safe to repeat.
5. Clean shutdown writes `closed` with the same token. A replacement starts a new authority generation; it does not inherit in-flight claims as executable.

Event cursor:

```json
{"v": 1, "team": "dev", "last_seq": 9281, "last_event_ms": 1794205754477, "degraded": false}
```

Seat lifecycle:

```json
{
  "v": 1,
  "team": "dev",
  "role": "cloud2",
  "identity": {
    "name": "dev-cloud2", "address": "t46", "created_ms": 44,
    "session_id": "ses-a", "turn": 7, "status": "idle", "kind": "devin"
  },
  "baseline": {"first_seq": 9000, "first_status": "working", "first_turn": 6},
  "work_proof": {"start_seq": 9100, "start_turn": 6, "generation": ["t46", 44, "ses-a"]},
  "idle_proof": {
    "event_seq": 9281, "status": "idle", "turn": 7,
    "proven_by": "working-to-idle-event-or-turn-advance",
    "expires_at": "2026-12-19T14:00:00Z"
  },
  "parked": false,
  "updated_ms": 1794205754477
}
```

Identity rules:

- Exact identity is `(team, role, address, created_ms, session_id, turn, status)`. A change in address/creation/session is a replacement generation. A newer turn on the same generation is newer work.
- `session_id` comes only from verified binding evidence, never labels or screen text.
- Startup idle is not completion. Completion proof requires a same-generation working-to-idle/done event or an observed turn advance after a known working baseline. Blocked/error are attention states, not idle proof.
- Idle proof expires at the lesser of the work TTL and any policy proof TTL. Expiry, replacement, status regression, unreadable identity, or a newer turn retires it without input.

Notification lifecycle:

```json
{
  "v": 1,
  "id": "sha256-of-source-and-notice",
  "team": "dev",
  "kind": "blocked-command|completion-attention|reconciliation-required",
  "source": {
    "role": "cloud2", "address": "t46", "created_ms": 44,
    "session_id": "ses-a", "turn": 7, "status": "idle", "event_seq": 9281
  },
  "target_role": "sol2",
  "target_name": "dev-sol2",
  "text": "one-line operational notice",
  "text_sha256": "...",
  "state": "ready|claimed|pending-pre-send|delivered|accepted|uncertain|not-sent|stale-source|expired",
  "attempts": [
    {"at_ms": 1, "fencing_token": 17, "result": "pending", "reason": "blocked"}
  ],
  "created_ms": 1794205754477,
  "updated_ms": 1794205754480
}
```

Transition rules:

1. Create or load the deterministic notification intent before transport. Claim it with the authority token.
2. Re-observe source identity immediately before send. Any change is `stale-source` and no send occurs.
3. `delivered` means only transport acceptance under `say`'s existing receipt rules. `accepted` and `uncertain` are terminal and never retry. A positive pre-send refusal is `pending-pre-send` and may retry only while the exact source remains current.
4. Crash after transport but before outcome write leaves `claimed/inflight`; recovery marks it `uncertain`, never resends. This is the same rule as the outbox stale-claim rule.
5. `not-sent` is used only when pre-send proof is positive. Unknown is never rewritten as no-send.
6. Notification text is a one-line operational notice. Screens and report bodies are never copied into supervisor state; reports stay in the existing outbox.

Durable delivery integration:

- Do not duplicate `hx say` semantics. The supervisor calls the existing `say.notify`/outbox adapter and records only source, target, outcome and reason.
- Existing outbox ids remain the delivery authority for ordinary messages. Supervisor notification ids are lifecycle ids, not proof of provider work.
- Q-2104's cloud-finish adapter remains the compatibility seam until the same parent/child address/creation/turn checks are represented in the supervisor state machine.
- No accepted or uncertain receipt is ever replayed, including after process restart, repeated event delivery, or out-of-order redelivery.

## Owner routing and boundaries

Canonical routing is data-driven from `policy.json` and the Q-2013 route rules:

- `cloud1` belongs to `sol1`; `cloud2` belongs to `sol2` through `team_v1.<role>.parent`. Cloud completion/attention goes to the owning Sol.
- Non-cloud seats route through the canonical lead/Astra policy path, never a hard-coded raw name. If both Astra and the configured lead exist, use the existing Q-2013 ownership resolution rather than adding a parallel table.
- The flying DeepSeek seat follows its verified current holder; unclaimed DeepSeek waits and is not briefed.
- Ordinary worker reports remain owned by their pod lead through `hx say`. The supervisor never sweeps, consumes, summarizes, or rewrites reports, so it cannot swallow a report.

Compaction boundary:

- The supervisor emits only a completion/pressure observation. `hx context` remains the sole owner of decide/compact admission, leases, session reset and proof.
- No compaction starts when identity is ambiguous, when RAM is below the accepted floor, or when the seat is parked. The tracked sources are inconsistent about the exact unit (`1.2 GB` in docs/TEAM-STRUCTURE-V1.md, `1.2 GiB` in policy.json); Astra must choose one value before implementation.
- The hidden process itself is small and starts no model or headless run.

Explicit park:

```json
{"v": 1, "team": "dev", "role": "cloud2", "parked": true, "reason": "owner command", "at_ms": 1}
```

Park is durable and generation-bound. While parked the supervisor records events but performs no notification or recovery action. Unpark triggers one reconciliation snapshot; terminal `accepted`/`uncertain` history is still never replayed.

## Restart, loss, repetition and ordering

Startup recovery:

1. Claim authority and load cursor, seats and notifications.
2. Resume `hc events --since last_seq`. If a gap is explicit or the cursor is unavailable, perform one bounded roster snapshot as reconciliation. This is recovery, not the normal polling loop.
3. Same-generation durable `work_proof` plus current idle/done and turn advance can complete exactly once. Absent that proof, current idle is only a new baseline. Emit `reconciliation-required` rather than inventing completion.
4. Rebuild replacements from exact generation. Retire source-bound notifications from older generations as `stale-source` without sends.
5. Process pending notification records before new events, but re-observe every source first.

Event rules:

- Exact duplicate `(seq,address,created_ms,status,turn)` is idempotent.
- Lower/equal sequence is ignored after cursor update.
- A sequence gap enters degraded mode: record events, reconcile once, and suppress side effects until the causal order is known.
- Out-of-order redelivery never regresses status or turn. Newer turn on the same generation invalidates older proof.
- Terminal exit is terminal for that generation. It is not completion and cannot authorize input.

## Comparison and rejected alternatives

| Approach | Verdict | Reason |
|---|---|---|
| Keep and harden the current roster poller | Reject as end state | It still polls, still misses edges between scans, and violates the creator's no-polling-loop requirement. A bounded startup/gap snapshot remains useful only as reconciliation. |
| Per-seat `hc wait` children | Reject | Parent-child scope cannot cover all seats, multiplies authorities, and makes duplicate/restart ownership harder. |
| Direct screen scraping | Reject | Screen text is not a stable event API, risks private transcript capture, and cannot prove turn/session identity. |
| Event-driven single authority | Proposed | Matches the host's structured state model, gives one ordering/ownership point, and can persist exactly-once lifecycle effects. |

Rejected assumptions: global `hc events` semantics are proven; an idle status alone proves finished work; an accepted transport receipt proves a report was read; uncertain can be retried; a terminal address alone is a stable identity; polling reconciliation can guarantee no missed event.

## Integration sequence

1. Evidence gate: capture sanitized `hc schema`, `hc events --help`, and a short synthetic terminal lifecycle transcript. Astra approves the exact data shape before production code.
2. Implement a read-only event adapter in scratch with recorded fixtures for repeated, lost and out-of-order events. No notification or compaction wiring.
3. Implement durable authority/seat/notification state in scratch. Re-run the restart-after-uncertain probe against the state machine: zero duplicate sends and durable terminal uncertainty.
4. Parallel-run the adapter against the existing watcher in synthetic tests only, comparing events and proving Q-2104/Q-2113/Q-2115 behavior unchanged.
5. Migrate one notice kind behind the authority, then cloud completion, then pending-delivery triggers. Keep `hx context` ownership unchanged.
6. Remove the continuous poller only after the host event contract and scratch acceptance pass. A slow watchdog may detect a dead event stream, but must not become the observation mechanism.

Future acceptance gate:

```sh
python research/q2018/supervisor_scratch_check.py --runs 20
python research/q2018/probe_restart_uncertain.py
```

The future scratch gate must pass 20/20 deterministic runs with restart, duplicate, lost and out-of-order cases; zero live calls, zero manual input, zero duplicate terminal notifications, and no plaintext screen transcript. The current probe remains expected-failure evidence until production implementation.

## Architecture approval still needed

- Exact approved owner-route table for cloud, flying, ordinary worker, Astra and lead notifications.
- Final state schema and retention/expiry values.
- Whether `hc events` already satisfies the minimum contract or requires hc-core work.
- Whether a verified notice-receipt capability can exist; without it, uncertain remains terminal and manual reconciliation is required.
- Final RAM floor value, resolving the current GB/GiB inconsistency, and exact park/control interface.

## Immediate blockers

1. No `hc` executable exists on this cloud VM, and the repo has no tracked `hc events` schema or transcript. Exact host capability is unproven.
2. No verified global notice-receipt API exists; `host.verify_notice_receipt` is absent and only referenced as a future capability in `hx/fly.py`.
3. Production implementation must wait for Astra's approval of the data shape.
