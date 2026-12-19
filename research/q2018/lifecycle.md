# Q-2018 seat-supervisor lifecycle design

Base `dc908afc83785287a50a6a7b913a4e9faf09ab01`, original design `e508eeddae7e4b42125979be16518031c1a58d6b`. Revised to incorporate Astra's 19 Dec architecture decision. The design is conditionally approved for fake-host implementation and tests. Production transport, activation, and replacement of the current watcher remain held.

## Decision and existing behavior

Use one hidden event-driven supervisor per team with one label-filtered host stream. Triggered point reads verify identity or reconcile a snapshot/gap. The existing watcher remains the operational backstop pending a separate production decision.

- `hx/team_watch.py` rescans the roster. Its `seen`, `retried`, `delivery_retried` and `notices` are process memory. Startup idle is a baseline; existing generation checks fence replacements.
- Q-2104, Q-2113 and Q-2115 already fence completion ownership, blocked-command receipts, positive no-send retries and replacement generations. Keep those guarantees.
- `hx say` owns ordinary outbox and delivery states. `hx fly` already records durable lifecycle intent, positive no-send, delivered and uncertain notices. The supervisor must link to existing receipts and retain unresolved evidence.
- A parent-scoped `hc wait --children` omits parentless or differently parented seats. A continuous roster poller misses edges between scans. Neither supplies the intended event-driven team observation.

## Evidence and limits

The exact synthetic probe `python research/q2018/probe_restart_uncertain.py` was independently run on the original design. It exited 1 with `reproduced=true`: one fake notification attempt returned uncertain, the first watcher returned 1, restart returned 0 with no events, and there were zero durable lifecycle records. This proves loss of uncertainty evidence on restart. The probe observed no duplicate send.

The narrow existing watcher selection passed independently (64 tests):

```sh
python -m pytest -q tests/test_team_watch.py tests/test_team_watch_compaction.py tests/test_watch_compaction.py tests/test_watch_compaction_fix1.py tests/test_q2104.py
```

Local installed `hc schema --json` and `hc events --help` establish the subscription contract. Evidence is in `.artifacts/q2018/host-schema-evidence.json`. `events.subscribe` supports label filtering, a matching-terminal snapshot with sequence fence, ordered fact-change notifications, 15-second heartbeats and `missed` with a fresh snapshot. No resume cursor parameter is evidenced. `Status.kind` permits `permission`, `question` or `auth` when the provider supplies it. That schema alone does not establish that Devin emits question metadata.

A live observation at t92 turn 18 initially showed `Devin went to sleep` after Q-2018 source reads with no result. The same turn later showed the exact Q-2018 result and published commit. The delivered pointer was not repeated. The attempted bounded same-task control was refused before transport. This is the pending-result case, and the saved evidence is `.artifacts/q2018/t92-turn18-late-result.txt`.

## Observation and stream state

Use `hc events --json --label team=dev` (or the configured team equivalent). Use the documented `events.subscribe` semantics, without an invented follow or since option. Persist a fresh local stream epoch on every connection and every fresh snapshot. The cursor is an observation fence, independent of lifecycle and notice identity.

```json
{
  "v": 1,
  "team": "dev",
  "stream_epoch": "local-unique-epoch",
  "snapshot_seq": 9281,
  "last_processed_seq": 9294,
  "last_heartbeat_ms": 1794205754477,
  "state": "ready"
}
```

1. On startup and reconnect, suspend actions until a fresh snapshot is durably installed. Allocate a new local epoch. A working snapshot can establish a baseline for subsequent events. Idle or done alone is baseline only.
2. In the current epoch, ignore duplicate observations and events at or below the snapshot fence. Filtered sequence gaps do not imply loss because unrelated facts can use sequence values. Distinguish duplicate redelivery from invalid ordering. A genuinely out-of-order regression invalidates the batch and suspends actions.
3. On `missed`, disconnect, invalid order or heartbeat loss after three 15-second intervals, mark the stream degraded, discard buffered old-epoch input and reconcile from a fresh snapshot under a new epoch. No side effects while degraded. Never infer a missed transition from the snapshot or reconnect gap.
4. Perform triggered exact generation/turn/status and provider-binding lookup for events lacking those fields before any action. Unreadable identity fails closed. An exit ends that generation and cannot prove task completion.
5. A sanitized transcript proving actual team coverage, epoch changes and generation lookup is required before live integration. Only a schema read has been performed so far.

## Durable seat and task state

Key each seat generation by `(team, role, address, created_ms, verified_provider_session)`. Turn, provider kind, current status, dispatch receipt, task, work evidence and park state are attributes, not the generation key. Session IDs come only from verified binding evidence. Replacement or unreadable binding retires old source-bound proof and requires reconciliation.

```json
{
  "v": 1,
  "generation": {
    "team": "dev", "role": "cloud2", "address": "t46",
    "created_ms": 44, "provider_session": "ses-a"
  },
  "provider_kind": "devin",
  "turn": 7,
  "observed_state": "idle",
  "dispatch": {
    "task_id": "Q-2018", "outbox_id": "dispatch-receipt-id",
    "created_ms": 1794205750000, "work_deadline_ms": 1794292150000
  },
  "work_evidence": {
    "baseline_epoch": "local-unique-epoch", "baseline_seq": 9281,
    "working_turn": 6, "attention_turn": 7,
    "proof_expires_ms": 1794205780000
  },
  "result": {
    "state": "pending-result", "result_receipt": null,
    "read_only_rechecks": 0, "next_recheck_ms": 1794205760000,
    "owner_escalated": false
  }
}
```

- `working -> idle/done` or a turn advance can establish an attention observation. Sleep, startup idle and turn advance alone cannot finish work, clear a claim, withdraw a task or authorize a new dispatch.
- Enter durable `pending-result` for attention without exact task result. Bounded read-only rechecks may reconcile late evidence for the same generation, task/dispatch and turn. Escalate unresolved cases once to the owner. Never retry inputs to obtain evidence.
- A task finishes only with an exact matching result or verified owner reconciliation. Old results, replacement seats, unbound reports and unrelated turns cannot complete the current dispatch. Receipt acceptance establishes transport only.
- Effective expiry is the earlier of the original work deadline (policy default 86400 seconds from creation) and any shorter proof expiry. Revalidate at action time. Reconnect, restart and reroute cannot refresh the deadline. Missing binding or expired proof requires reconciliation.

Park is a separate durable record keyed by team and role, surviving replacement and restart:

```json
{"v": 1, "team": "dev", "role": "cloud2", "parked": true, "changed_by": "verified-owner-or-lead", "generation_at_change": ["t46", 44, "ses-a"], "reason": "owner decision", "at_ms": 1794205754477}
```

Only a verified owner or lead may explicitly change park, recording the generation and reason. No source actions while parked. Unpark establishes a fresh baseline without replaying terminal notices, and cannot reset work deadlines.

## Logical notice identity and delivery

A stable notice ID hashes a canonical encoding of team, role, address, creation, verified session, task/dispatch, turn, normalized state, notice kind and stable cause where applicable (for example a verified blocked-command ID). Exclude event sequence, stream epoch, authority token, timestamps, text and destination changes. Repeated equivalent observations across epochs therefore load the same record. Bind destination generation separately, and invalidate on owner drift. Never create a second equivalent intent on reroute.

```json
{
  "v": 1,
  "id": "sha256-of-logical-identity",
  "source": {
    "team": "dev", "role": "cloud2", "address": "t46",
    "created_ms": 44, "provider_session": "ses-a", "task_id": "Q-2018",
    "dispatch_outbox_id": "dispatch-receipt-id", "turn": 7,
    "normalized_state": "idle", "notice_kind": "pending-result-attention",
    "stable_cause_id": null
  },
  "observation": {"stream_epoch": "local-unique-epoch", "event_seq": 9294},
  "destination": {
    "team": "dev", "role": "sol2", "address": "t91",
    "created_ms": 70, "provider_session": "owner-session"
  },
  "state": "ready",
  "original_deadline_ms": 1794292150000,
  "proof_expires_ms": 1794205780000,
  "outbox_id": null,
  "attempts": []
}
```

States are `ready`, `claimed`, `pending-pre-send`, `not-sent`, `delivered`, `accepted`, `uncertain`, `stale-source`, `stale-owner`, `expired` and parked or reconciliation holds. The existing outbox remains the transport authority. Record its ID and evidence with the notice. Text is a minimal operational line, not screen or report content. Retain unresolved receipts and compact deduplication records across restart. Time-based deletion must never re-enable a send.

- `ready -> claimed` is durable before transport. Revalidate source, target ownership, binding, park and expiry under the authority exclusion below.
- Retry only positively proven pre-transport refusal with fresh checks while the original intent is still current. Unknown or ambiguous outcome is uncertain, which is terminal for automatic replay.
- `accepted`, `delivered` and `uncertain` never replay. Neither accepted nor delivered alone implies a recipient read a report or did work. Reconcile unresolved receipts without new input.
- On owner drift or stale/expired source, hold for owner reconciliation without creating an equivalent notice using a new destination. Keep the stable ID.

## Authority and takeover exclusion

One team-scoped interprocess exclusion primitive must cover both takeover and send. It must not be stealable on TTL alone. Choose an OS-backed lock or equivalent process-death-released exclusion with verified semantics; the existing expiring lease primitive is insufficient unless it can provide this exclusion. The synthetic implementation must prove two contenders cannot simultaneously initiate transport, including during a hung holder or takeover. No exactly-once external delivery guarantee is possible.

```json
{
  "v": 1, "team": "dev", "fencing_token": 17,
  "holder": {"terminal": "t-supervisor", "pid": 1234, "created_ms": 100},
  "heartbeat_ms": 1794205754000,
  "state": "active"
}
```

1. The hidden process acquires the shared exclusion before claiming authority. Verify its own identity, increment a durable fencing token under exclusion, and load state atomically. Unreadable state fails closed.
2. For each action, under the same exclusion serialize durable claim, revalidation of authority token and stream health, exact source and target identities/bindings, current owner, park and effective deadline, transport initiation and outcome persistence. A check followed by a released lock does not fence transport.
3. A healthy holder may update its heartbeat. A live hung holder blocks takeover and alerts the owner; heartbeat expiry or TTL alone is never permission to steal. A contender waits or reports the blocker, with no side effect on the affected lifecycle.
4. After process death and acquisition of the exclusion, the new holder increments the token and reconciles every orphaned claim as uncertain. Unless positive durable pre-transport refusal was recorded, death before/after transport is ambiguous. Suppress further action for affected lifecycles until resolved. Never treat a predecessor's accepted, delivered or uncertain receipt as retryable.
5. Persist clean close atomically with the current token under exclusion. Reconnection does not itself permit takeover, clear work or reset proof expiry.

## Owner routing, RAM and compaction

Resolve canonical policy and current verified ownership. Cloud1/Cloud2 notify their owning Sol. Flying seat routes only to its verified current holder. Sols route to Astra. Astra and Deep Astra route to the lead. Follow existing Q-2013 exceptions, with no self-notification or fallback on ambiguous ownership. A holder/owner replacement invalidates the original target generation. Do not consume, rewrite or swallow ordinary reports.

The configured peer owns lead compaction. All other compaction admission, leases, proof and recovery remain under `hx context`; the supervisor supplies observations only. Preserve the free RAM floor of 1.2 GiB after budgets and reservations, comparing unrounded bytes (minimum 1,288,490,189 bytes). Higher applicable gates remain in force. No model calls, heavy run, production transport, or activation are authorized by this design.

## Synthetic implementation and acceptance

The next implementation is fake-host only: isolated state, fake clock/event streams, mock transport and fake contender/process death. No actual user input, compaction, registry, secrets or production watcher edits. Use the existing exact probe as a baseline for the durable state test; keep its expected-failure artifact separate from the normal suite until a synthetic replacement demonstrates the fixed semantics.

1. Implement the adapter and durable state shape in a scratch implementation, using documented snapshot and event semantics. Exercise duplicate events across epochs, filtered noncontiguous sequences, missed snapshot, disconnect, invalid order, three-heartbeat loss, stale generation and target changes. Do not infer completion from a fresh idle snapshot.
2. Build authority exclusion and atomic state transitions together. Test two contenders including takeover during send, a live hung holder, process death before/after transport, durable orphaned-claim uncertainty, unreadable state and stale fencing token. Verify durable state plus fake call counts.
3. Test original deadlines, shorter proof expiry, exact owner/park rights, park through replacement/restart, unpark baseline, positive no-send retry only, accepted/delivered/uncertain terminal deduplication, and owner drift without equivalent reroute.
4. Test attention/pending-result using same-turn sleep then late result; no task closure, new dispatch or input from idle/sleep/turn alone. Test exact task/dispatch result or verified owner reconciliation and once-only escalation after bounded read-only rechecks.
5. Re-run the exact uncertain-restart proof against the synthetic lifecycle implementation; prove durable uncertainty and zero duplicate fake calls. Retain the 64 existing watcher regressions and absence of state/transport mutation outside scratch. Verify the 1.2 GiB threshold on unrounded bytes after budgets/reservations and higher gates.
6. Document test commands/results and cross-check 20 deterministic synthetic runs with restart/race/loss/repetition. This does not substitute for the original separately authorized real scratch-team 20/20 delivery check.

## Remaining production gates

- Capture the sanitized exact host lifecycle transcript showing team coverage, epoch changes and generation lookup before live integration. The installed schema is documentation evidence, not live event-stream acceptance.
- Approve the exact interprocess exclusion primitive, persisted data schema and bounded reread/escalation constants with the fake-host evidence. Any retention policy must preserve terminal deduplication and unresolved receipts.
- Preserve current watcher and compaction; no production transport, activation, replacement, or live acceptance under this decision. An absent reliable receipt verifier leaves uncertain terminal for replay.
