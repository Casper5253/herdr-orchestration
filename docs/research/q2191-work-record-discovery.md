# Q-2191: authoritative work-record discovery

Base: `d3da6ce97b548e4761bf26882b8cdf9c8ac080cd`

This is read-only repository discovery. It proposes an implementation but makes no production change. No live team pane, laptop pane, real Jotarium service, credential, provider session, or live cloud session was accessed.

## Executive answer

The current who-is-doing-what view is not one state. It is a fresh reconstruction on every board request from hc pane rows, outbox records, project ledgers, routing logs, checkpoints, PROGRESS files, registry rows, and optional Jotarium reads (`tools/teamboard/collect.py:1-6`). That reconstruction is slow by construction, semantically vague, and easy to make stale:

- Every `/board.json` request runs the collector (`tools/teamboard/serve.py:842-848`), while the browser refreshes only every 15 seconds (`tools/teamboard/serve.py:141-178`). If an event exists before collection starts, visibility costs collection latency plus up to one 15 second polling interval; if it just misses an in-flight collection, the architectural worst case is about one polling interval plus two collection latencies. Collector failure serves the prior snapshot as stale (`tools/teamboard/serve.py:849-863`).
- The collector shells out for terminal data with a 20 second subprocess timeout (`tools/teamboard/collect.py:304-325`) and reads hc terminal details (`tools/teamboard/collect.py:328-418`). Since requests do not share a completed collection, worst-case latency is not bounded by the 15 second UI interval.
- The collector scans sender outboxes across roots and filters by file mtime (`tools/teamboard/collect.py:481-512`), then infers assignment from the newest delivered brief, subsequent report/checkpoint evidence, progress-file mtimes, hc times, routing outcomes, and ledger fallback (`tools/teamboard/collect.py:1132-1286`).
- Progress is explicitly inferred: delivered brief means 10%, unrelated later activity can mean 50%, and any report/checkpoint ending means 100% (`tools/teamboard/collect.py:1057-1102`). These are display heuristics, not verified active work.

The smallest viable replacement is a team-local, versioned, per-assignment JSON record plus a small transition API. The record becomes authoritative for assignment lifecycle. Existing outbox, ledger, flying-seat, cloud-slot, routing, and checkpoint files remain evidence and operational side effects, but consumers stop re-deriving assignment truth from them independently.

`hx who` does not currently exist at this base: `hx/__main__.py` defines task, checkpoint, fly, cloud, board, team and related commands, but no `who` parser (`hx/__main__.py:120-182`, `hx/__main__.py:275-315`, `hx/__main__.py:326-411`). Therefore the implementation must add that consumer rather than merely rewire an existing one.

## Existing lifecycle evidence

### 1. Outbox and `hx say`

An outbox record is created with durable intent fields before transport: id, logical sender and sender key, target, exact body/text, created/updated timestamps, initial `pending` state, history beginning with `held`, task id, destination session id, expiry, brief fingerprints, supersession metadata, cloud repo, control marker, and sender-verification marker (`hx/say_outbox.py:122-160`). Its per-record history already carries lifecycle transitions locally; fixtures show `held`, `queued-busy`, and `pending` entries with timestamps and notes (`tests/test_say.py:574-601`).

The transport claim is a sibling `<record>.claim` file created with `O_EXCL`; a live competing claim returns busy, a stale ordinary claim is converted to `uncertain` because the dead claimant may already have delivered, and a stale accepted lead-report claim is specially left available for the print sweep (`hx/say_outbox.py:351-391`). Tests prove both the no-replay stale-claim behavior and that the claim is held until the outcome write finishes (`tests/test_say.py:212-242`).

Transport interpretation is explicit: an explicit host refusal returns to `pending`, a positive integer turn or positive start means `delivered`, and everything else is `uncertain`; the comment states that uncertain needs reconciliation rather than blind replay (`hx/say.py:693-708`). Busy workers are not transport failures: the record becomes `queued-busy` with the note "worker working; queued until idle" (`hx/say.py:1128-1147`). The queued state later precedes `submitted` and then `delivered` in history in the focused fixture (`tests/test_say.py:525-557`).

The durable outcome boundary is precise. `_write_state` is called only after transport interpretation and optional reconciliation. The adjacent comment says the claim is kept until the outcome is durable (`hx/say.py:1368-1374`). If the outcome write fails, the code first tries to write `uncertain`; if even that fails it retains the claim and reports uncertainty (`hx/say.py:1375-1386`). If the process is interrupted after transport started, non-report records are converted to `uncertain` where possible (`hx/say.py:1403-1413`). Delivery reservations are released in `finally`, independently of outcome (`hx/say.py:1414-1418`).

There are two distinct mutual-exclusion mechanisms. The per-record claim serializes work on one outbox record; the delivery reservation serializes sends to one target. `hx say` admits delivery through the ledger with the destination session id (`hx/say.py:721-737`). The ledger explicitly keeps host I/O outside the leases lock, records agent/holder/session/acquired time in the delivery reservation, and requires matching holder on release (`hx/ledger.py:461-513`). Neither mechanism is assignment state; both are transport fences that the authoritative record may cite but must not duplicate as truth.

Refusals and holds are also heterogeneous. A composer warning can produce durable `failed` with `no_send=True`; a missing composer is `uncertain`; a nonempty composer preserves `queued-busy` or `pending` (`hx/say.py:893-919`). Route/report/flying-seat validation failures also write `failed` before transport (`hx/say.py:997-1028`). The work record therefore cannot treat every refusal as one retryable pending state.

Lead reports are special. Before transport, a report intent to the lead is written as `accepted` and kept for the lead (`hx/say.py:1209-1216`). If transport becomes uncertain, the report is also accepted once and never resent (`hx/say.py:1351-1359`). The fixture proves that an unconfirmed report has exactly one transport attempt and ends in `accepted` with "kept for the lead, do not retry" (`tests/test_say.py:604-623`). This is statement acceptance, not proof the worker really completed the task.

Sweep/retry is a separate lifecycle. `_classify_sweep` can expire a record for age, a done Jotarium item, a closed task, or a newer delivered equivalent; otherwise retryable states are resent (`hx/say_intent.py:165-208`). The retry classifier explicitly consults Jotarium (`hx/say_intent.py:37-57`); that is transport expiry logic and must not become a dependency of the work-record API.

### 2. Ledger task ownership and close

A ledger task has owner, status, dependencies, file ownership, worktree, base commit, timestamps, attempts, checkpoint and revision (`hx/ledger.py:692-710`). Assignment sets owner/status/updated/revision and rebuilds derived file leases inside the ledger mutation (`hx/ledger.py:774-865`). Session reservations are separate lease state keyed by agent and include session id, holder, state, acquisition time, task id, and project for task-bound holds (`hx/ledger.py:1005-1046`). Release requires matching holder where present and deletes the reservation (`hx/ledger.py:1048-1060`).

`complete_task` is a useful transaction model: it computes the closing revision inside the dual lock, invokes the checkpoint writer with that revision, only then commits the ledger, releases task reservations, rebuilds leases, and saves both files (`hx/ledger.py:1081-1117`). Its docstring states the crash boundary exactly: a crash before commit leaves the ledger at the old revision and the checkpoint validates as stale (`hx/ledger.py:1087-1095`). Explicit release uses a `released` tombstone so derived file leases do not grow back, while task-bound session holds are removed (`hx/ledger.py:928-959`).

The ledger is therefore authoritative for file/task ownership, not for active execution. It lacks terminal generation, provider session binding at claim time, transport outcome, report acceptance, and orphan/replacement semantics.

### 3. Replacement and reset/session fences

`hx context` already treats replacement as proof-based rather than name-based. Reset requires an idle worker, reserves a tokened reset lease, sends the reset outside that reservation, and succeeds only when a different provider session is observed; otherwise the reservation becomes `reset-unknown` (`hx/context.py:1027-1126`). Clearing that hold requires either a changed live provider session or bounded accepted-reset evidence plus an idle empty composer, then repeats identity validation immediately before comparing the whole lease in the mutation (`hx/context.py:170-234`).

Obsolete compaction cleanup is stricter still: the replacement fingerprint includes name, team, role, provider kind, terminal address, terminal creation time and positive provider session (`hx/context.py:267-298`); release requires exact prior lease identity, no held session still present in the roster, a unique current replacement, repeated fresh proof, and a compare of every complete lease record before deletion (`hx/context.py:348-409`). These are the right identity rules for work-record binding generations.

### 4. Flying seat claim/release

The flying-seat log is the strongest existing lifecycle model. It is an append-only event sequence. Claim events include event id, holder, task, terminal, provider session, allocation id, allocator identity and allocator terminal/session (`hx/fly.py:411-420`). Release events retain both releasing actor and original holder identity, including holder terminal/session and claim/allocation ids (`hx/fly.py:423-432`). Ownership is computed from the latest claim/release, with allocation reset after release (`hx/fly.py:85-113`).

Crucially, exact identity is required. `is_holder` requires the same logical holder, same terminal, and the same provider session (`hx/fly.py:120-125`). Claim requires positive provider session evidence, a current pod allocation, the correct allocated Sol role, live same-team terminal identity, and a task reference (`hx/fly.py:445-471`). Repeated identical claim is idempotent only for the exact current holder (`hx/fly.py:467-468`). Release notices have their own lifecycle states and must be reconciled with proof before retry when uncertain (`hx/fly.py:556-620`).

This design already demonstrates the needed rule: a role name alone is not a durable execution identity. A replacement provider session must not inherit proof from the prior session merely because it occupies the same role.

### 5. Devin Cloud worker slots

The cloud-worker registry is machine-local, not repository state. A slot name is stable while its session id is replaceable after manual creator reprovisioning; workers are only resumed and there is deliberately no new-session path or metered fallback (`hx/cloud_worker.py:1-8`). Slot status is one of available, busy, attaching, attached, unavailable (`hx/cloud_worker.py:25-26`). Registry mutation is serialized by a lock and atomic JSON write (`hx/cloud_worker.py:90-103`).

Claiming a slot writes `busy`, `current_task`, a random reservation id, and `dispatched=False` (`hx/cloud_worker.py:152-172`). Beginning send requires the same reservation/task and then flips `dispatched` to true (`hx/cloud_worker.py:242-254`). Completion archives the queued job and clears the claim only when the reservation is still owned (`hx/cloud_worker.py:630-647`). Success requires both exit code zero and a parsed CLOUD-RESULT matching task/session (`hx/cloud_worker.py:736-745`). Provider unusability marks the slot unavailable and records a replacement request; ambiguous acceptance after a close while Thinking is never replayed and leaves ownership for manual inspection (`hx/cloud_worker.py:749-770`). Other failures intentionally leave the slot busy (`hx/cloud_worker.py:771-777`).

Cloud completion evidence is narrower than ordinary prose. The parser scans backward for a `CLOUD-RESULT` line and requires non-placeholder branch and commit fields (`hx/cloud_worker.py:511-533`); a matching result must also have the worker branch for the task and either no session contradiction or the same session (`hx/cloud_worker.py:536-544`). This is why a transcript/error without an exact result cannot be treated as completion.

Replacement identity is explicit. The same-free-slot check refuses changed session id or changed claim/reservation (`hx/cloud_worker.py:614-627`); fixtures prove no reconnect side effect after replacement (`tests/test_cloud_workers.py:347-393`). A diagnostic after transcript output is not treated as safe retry and the task remains held (`tests/test_cloud_workers.py:743-752`).

The registry is authoritative for slot availability/reservation, not for assignment execution. `current_task` plus `last_activity` cannot say whether the prompt was accepted, is actively being worked, completed, failed, or is orphaned.

### 6. Receipts, checkpoints, and transcript evidence

`hx.reconcile` is not a work assignment store. It is a transcript reader for checkpoint validation and step harvest; it resolves which sent brief a worker session received, and its module contract says only command lines, file paths, exit codes and timestamps leave a transcript while message text never does (`hx/reconcile.py:1-10`). `brief_for_task` picks the newest lead/task brief for a target (`hx/reconcile.py:681-690`); `brief_receipt` requires exactly one matching worker session and rejects ambiguity (`hx/reconcile.py:693-702`). `steps_in_window` then bounds harvested steps between that receipt and the next brief or report (`hx/reconcile.py:705-726`). Checkpoint harvest uses the outbox record plus that receipt before appending step evidence (`hx/checkpoint.py:704-760`).

This is important design evidence: a post-fact transcript receipt can corroborate that a specific provider session received a brief, but it is asynchronous, provider-specific, sometimes ambiguous, and not a general active-work signal. The authoritative record may cite it as receipt evidence during reconciliation; consumers must not each redo this matching logic.

### 7. Current board behavior

The collector treats `delivered` and `swept` as active brief states and `accepted`, `delivered`, and `swept` as report states (`tools/teamboard/collect.py:50-53`). Delivery time falls back from `delivered_at` to `updated_at` and then `created_at` (`tools/teamboard/collect.py:452-457`), so mutation time can masquerade as delivery time. Report time deliberately uses `created_at` first (`tools/teamboard/collect.py:460-465`). Brief discovery depends on a `.hx/briefs/` pointer in the body (`tools/teamboard/collect.py:41-44`, `tools/teamboard/collect.py:945-989`).

The active-task algorithm chooses the latest brief. A report after that brief ends the task; a checkpoint can also end it. Otherwise the brief is active regardless of whether the worker actually began execution (`tools/teamboard/collect.py:1158-1233`). If no brief is active or recent, cwd/routing signals and finally an open ledger task are used as fallback (`tools/teamboard/collect.py:1234-1286`). Agent status itself comes from the pane and remains separate from task inference (`tools/teamboard/collect.py:1745-1784`).

Focused fixtures document both intended behavior and ambiguity:

- A delivered brief becomes current; a later report moves it to last task; a newer delivered brief replaces it; a `queued-busy` brief must not replace the prior current task (`tests/test_teamboard_collect.py:160-198`).
- An open ledger owner can override the actual brief recipient, so the owned task appears on the ledger owner and not the transport target (`tests/test_teamboard_collect.py:714-753`). That may be correct for file ownership, but it proves transport target and ownership authority are currently conflated.
- Pane status and brief/report state are deliberately separate: an idle pane can still display the old brief as current until a report arrives (`tests/test_teamboard_collect.py:987-1023`). Thus pane "working" is not verified task execution and a delivered brief is not verified active work.
- The collector is intended to be read-only (`tests/test_teamboard_collect.py:1050-1063`).

The measurable local data gaps are therefore concrete: delivery time can be a fallback mutation time; `queued-busy` correctly is not current but there is no positive distinction between delivered and actually started; ledger owner and transport recipient can diverge; pane working is not task proof; cloud busy/current_task is displayed as working despite no acceptance or execution proof; accepted reports are statement evidence rather than completion proof; and no `hx who` consumer exists. These gaps can be measured with fixture/scripted events locally without any claim about real laptop panes or real Jotarium data.

## Lifecycle matrix and safe authoritative hooks

"Hook" below means the point at which the implementation should update the authoritative work record. Because separate JSON files cannot commit atomically, hooks must be idempotent and reconcilable. The ordering rule is: never mark verified active before positive evidence; a missing mirror write is repaired by reconciliation; a mirror write whose referenced evidence never appears becomes `orphaned_intent`, never active.

| Lifecycle event | Existing source and boundary | Safe hook / authoritative transition |
| --- | --- | --- |
| Brief intent created | Atomic outbox record creation, initial `pending` with history `held` (`hx/say_outbox.py:122-160`) | After the outbox write returns, upsert `brief_intended` with `evidence.outbox_id`. If hook write fails, reconciliation scans the outbox record. Never active. |
| Delivery claim acquired | `<record>.claim` created exclusively (`hx/say_outbox.py:362-391`) | Optional `delivery_started` event keyed by claim path/process. Not required for correctness because claim is process-local transport state. |
| Target delivery reservation | admission writes agent/holder/session/acquired time and release requires matching holder (`hx/ledger.py:461-513`) | Transport fence evidence only. Do not create or activate assignment state from the reservation. |
| Refused before transport | explicit unsent reason maps back to `pending`; route/composer refusals can instead write terminal `failed`, and a nonempty composer can preserve `pending`/`queued-busy` (`hx/say.py:693-703`, `hx/say.py:893-919`, `hx/say.py:997-1028`) | Record the exact refused/held state only after the durable state write. Preserve reason and retryability. Neither state is active. |
| Worker busy | Durable `queued-busy` state before any send (`hx/say.py:1128-1147`) | `brief_queued` after `_write_state`; assignment is intended/queued, not verified active. |
| Transport delivered | Positive integer turn or positive start (`hx/say.py:693-708`) and durable outcome write (`hx/say.py:1368-1374`) | `brief_delivered` after durable outcome. Capture target logical identity plus address, pid, created_ms, provider session, and turn from the fresh destination proof. This is delivered work, not yet verified active execution. |
| Working / active start | There is no single existing authoritative source. The board maps provider raw working-like states to display working (`tools/teamboard/collect.py:185-196`) and even maps a busy cloud slot to Working (`tools/teamboard/collect.py:244-287`), while only flying-seat claim carries exact task/holder/session proof (`hx/fly.py:411-420`). | For flying-seat work, exact claim is `active_verified`. For ordinary pane or cloud work, do not infer active merely from busy/working; use `delivered_unverified` or `active_unknown` until exact task-specific evidence exists. |
| Transport uncertain | No positive turn/start (`hx/say.py:693-708`) | `delivery_uncertain` after durable outcome. Do not retry blindly; active unknown. Report special handling may still accept the statement. |
| Retry decision | Sweep classifies resend/expire/keep (`hx/say_intent.py:165-208`) | `retry_scheduled` / `retry_attempted` keyed by outbox id plus attempt generation. A repeated equivalent delivered intent expires the older one without a new assignment generation. |
| Expired/cancelled/failed delivery | Sweep expiry and durable `_write_state` paths (`hx/say_intent.py:181-191`; `hx/say.py:1368-1386`) | `dispatch_finished` with terminal delivery state. If never delivered, no active interval exists. If uncertain after possible transport, state is unknown rather than failed or active. |
| Report intent accepted | Lead report intent writes accepted before transport (`hx/say.py:1209-1216`); uncertain transport also becomes accepted (`hx/say.py:1351-1359`) | `report_accepted` keyed by report outbox id. This ends claimed execution only when it references the same assignment/task and actor binding, but remains a claim/report event rather than independent proof of all work. |
| Report delivered/swept | report states accepted/delivered/swept (`tools/teamboard/collect.py:50-53`) | `report_visible` may update communication substate. It must not overwrite dispatch/execution proof or resurrect a released assignment. |
| Ledger assigned | owner/status/revision mutation (`hx/ledger.py:774-865`) | `assignment_intended` or `owner_changed`. Ledger owner is file/task ownership. It can propose intended assignee but cannot by itself prove active execution. |
| Flying-seat claim | append-only claim event with exact holder/terminal/session (`hx/fly.py:411-420`, `hx/fly.py:445-481`) | `active_claimed` only after exact holder proof. Store claim id as evidence. Verified active begins here for flying-seat work, subject to continued fresh binding checks. |
| Flying-seat release | append-only release preserving holder identity (`hx/fly.py:423-432`, `hx/fly.py:556-620`) | `active_released` / `assignment_completed_or_released` after release event. Uncertain release notice is communication uncertainty, not continued ownership. |
| Cloud reservation | slot becomes busy with reservation/current task (`hx/cloud_worker.py:152-172`) | `cloud_reserved` as intended assignment, with reservation id. Not active. |
| Cloud dispatch begun | reservation validated and `dispatched=True` (`hx/cloud_worker.py:242-254`) | `cloud_dispatched` as transport attempted. Not active. |
| Cloud accepted/running ambiguity | close while Thinking leaves ownership for inspection (`hx/cloud_worker.py:757-770`) | `execution_unknown`, never retry or mark active/completed. |
| Cloud report accepted | exact CLOUD-RESULT parsed and same slot reservation completes (`hx/cloud_worker.py:736-745`) | `report_accepted` plus terminal success only when task/session/reservation match. |
| Cloud failure | unavailable, disconnected, exit, missing result (`hx/cloud_worker.py:749-777`) | Distinguish slot health (`unavailable`) from assignment state. Exit/missing result usually means `execution_unknown`, not task failure, unless exact evidence proves no acceptance. |
| Task failed | closing as failed increments attempts inside the ledger close transaction (`hx/ledger.py:1099-1116`) | `assignment_failed` only after exact ledger close/commit. A transport, provider, or slot failure is not automatically task failure. |
| Ledger close | checkpoint writer inside close transaction (`hx/ledger.py:1081-1117`) | `assignment_closed` after ledger commit. Because cross-file atomicity is impossible, reconciliation handles checkpoint written but ledger uncommitted and ledger closed but mirror missing. |
| Ledger release/orphan release | released tombstone and session holds removed (`hx/ledger.py:928-959`) | `assignment_released`; preserve history, clear active. Explicitly record actor and reason. |
| Replacement session | exact-session guards in fly/cloud plus proof-based reset/replacement fences (`hx/fly.py:120-125`; `hx/cloud_worker.py:614-627`; `hx/context.py:170-234`; `hx/context.py:348-409`) | Start a new binding generation only after fresh proof. Never copy active state from old binding. Mark prior interval `binding_lost` or `unknown` unless it has a positive end event. |
| Orphan reconciliation | source evidence missing, contradictory, closed, replaced, or expired | `reconciled_orphan` / `execution_unknown` with evidence diff. Never silently delete history or infer zero work. |

## Proposed smallest authoritative record

Use one authoritative assignment record per team/task/assignment generation — not one global mutable row and not one copy per consumer — stored in machine-local team state. Recommended location:

`~/.herdr-team/state/work-records/<team>/<record-id>.json`

with one sibling lock, for example `work-records.lock`. A machine-local store matches the machine-wide lease/registry model already used for sessions and cloud slots (`hx/ledger.py:1-18`, `hx/cloud_worker.py:1-8`). Repository `.hx` files remain evidence and project-local artifacts. The exact path can be environment-overridden for tests, following the cloud registry pattern (`hx/cloud_worker.py:41-49`).

Schema version 1:

```json
{
  "version": 1,
  "record_id": "wr_<uuid>",
  "assignment_generation": 1,
  "generation": 7,
  "team": "dev",
  "repo_root": "/canonical/project/path",
  "repo_key": "stable-canonical-repo-key",
  "task_id": "Q-2191",
  "jotarium_ref": "Q-2191",
  "title": "Work record discovery",
  "owner": "dev-sol2",
  "owner_role": "sol2",
  "transport_target": {
    "name": "dev-sol2",
    "role": "sol2",
    "address": "w1:p2",
    "outbox_session_id": "session-at-write-or-null"
  },
  "execution_binding": null,
  "dispatch_state": "delivered",
  "execution_state": "delivered_unverified",
  "health_state": "ok",
  "created_at": "2026-12-20T07:59:00+00:00",
  "updated_at": "2026-12-20T08:00:00+00:00",
  "closed_at": null,
  "evidence": {
    "brief_outbox_id": "...",
    "report_outbox_id": null,
    "ledger_rev": 12,
    "fly_claim_id": null,
    "fly_release_id": null,
    "cloud_slot": null,
    "cloud_reservation": null,
    "routing_decision_id": null
  },
  "transitions": [
    {
      "seq": 1,
      "event_id": "outbox:<id>:created",
      "type": "brief_intended",
      "at": "2026-12-20T07:59:00+00:00",
      "actor": "dev-lead",
      "payload": {"outbox_state": "pending"}
    }
  ],
  "unknowns": []
}
```

State fields deliberately remain separate:

- `dispatch_state`: `intended`, `held`, `queued`, `delivered`, `refused`, `expired`, `cancelled`, `uncertain`, or `not_applicable`.
- `execution_state`: `intended`, `not_started`, `delivered_unverified`, `active_verified`, `active_unknown`, `reported`, `closed`, `released`, `failed`, `orphaned`, or `unknown`.
- `health_state`: `ok`, `replacement_required`, `evidence_corrupt`, `binding_lost`, `conflicting_evidence`, or `unknown`.

This separation is the core correctness rule. Intended assignment is not active work. A queued or refused brief is not active. A delivered brief is at most `delivered_unverified` until a positive exact binding/work signal exists. A report is a statement event and does not erase unknown execution evidence.

`owner` is the intended logical assignee. `transport_target` records where the brief was actually sent, including the session captured at write time as historical evidence. `execution_binding` is null until fresh proof establishes the executing terminal/provider session; when present it contains address, pid, created_ms, provider, session id, binding generation and verification time. This shape prevents both failure modes called out in the brief: a refused brief cannot become active merely because it has a target, and a fresh replacement session cannot inherit a stale role/binding.

### Update model

1. Every mutation is a compare-and-swap under the work-record lock. The writer supplies `record_id`, `assignment_generation`, expected `generation`, a transition type, an idempotency key, actor evidence, and payload references.
2. `generation` increases by exactly one per accepted mutation. `assignment_generation` increases only when a task is intentionally reassigned/restarted as a new assignment, not for provider process replacement or retry of the same assignment.
3. `event_id` is deterministic where the source has durable identity, for example `outbox:<record-id>:state:<state>:<updated_at>`, `fly:<claim-id>`, or `cloud:<slot>:<reservation>:dispatched`. Duplicate event ids return the existing record without change, making retry-safe hooks possible.
4. Illegal regressions are rejected. Terminal `closed`, `released`, or `cancelled` cannot move back to active. A later contradictory event is stored as a conflict/unknown transition or rejected loudly; it must not silently rewrite history.
5. Wall-clock timestamps are evidence, not ordering authority. Ordering authority is lock-serialized `generation`/transition `seq` plus source-specific immutable ids.
6. Session/terminal identity is a binding generation, not a role decoration. Before any `active_verified` transition the implementation revalidates address/pid/created_ms/provider/session against fresh host evidence. A replacement produces a new binding generation and starts with no inherited active proof.
7. A compact projection may be stored in each record for readers, but `transitions` remains the audit trail. If projection and transitions disagree, readers expose `evidence_corrupt`; they do not repair silently in a read path.

Concurrent writers for one record serialize in lock acquisition order; there is no cross-machine ordering claim. Facts that are safe in either order may be applied as idempotent transitions. Facts that depend on the current state must supply `expected_generation`; a generation mismatch is retried by rereading or reported as conflict, never overwritten. If two incompatible terminal transitions both have valid evidence, the record enters `conflicting_evidence` rather than choosing first/last/majority.

## Consumer API

Create one `hx.work_record` module with a narrow API:

- `record_event(event, *, expected_generation=None) -> WorkRecord` for lifecycle writers.
- `get(record_id) -> WorkRecord | None`.
- `current_for_seat(team, owner, binding=None) -> list[WorkRecord]`.
- `current_for_task(repo_root, task_id) -> WorkRecord | None`.
- `iter_current(team=None, repo_root=None) -> iterator`.
- `project_current(records, live_bindings=None) -> list[Projection]`; this is the only place that compares a stored execution binding with a fresh terminal/provider snapshot and downgrades stale active state to `binding_lost`/`unknown` for display.
- `reconcile(scope) -> ReconcileReport` for explicit startup/doctor/repair scans.

Consumers:

- `hx board` / `tools/teamboard/collect.py` reads `iter_current` and calls `project_current` with the same fresh pane snapshot it already uses for presence/status. hc remains freshness/presence evidence, not assignment inference. Existing inference can remain temporarily behind a `legacy_inference` compatibility flag, clearly labelled, but must not override an authoritative record.
- A new `hx who` command uses the same `iter_current`/`project_current` calls and prints the same state names. It must not implement a second inference or binding engine.
- Pod 1/Jotarium overview should consume either a read-only exported projection or the Python API in-process. It must not query or mutate Jotarium from hx. The existing Jotarium adapter boundary is read-only and isolated (`tools/teamboard/jotarium_adapter.py:1-8`); keep it that way.

## Migration and reconciliation

Migration is a one-time synthesis pass, then continuous reconciliation:

1. Scan outbox records, ledger tasks, flying-seat logs, cloud registry, routing logs, checkpoints and PROGRESS files.
2. Create records only where task identity and team/repo identity are positive. Mark synthesized records `source=migration` and preserve evidence ids.
3. Delivered briefs without proof of execution become `delivered_unverified`, not active. Queued/pending/refused records become intended dispatch states. Accepted reports become `reported` only for matching task/actor evidence; ambiguous reports become `unknown`.
4. Ledger-open work without a delivered brief is `assignment_intended` if owner is positive; it is never active merely because status is open/assigned.
5. Busy cloud slots become `cloud_reserved`/`execution_unknown` unless a matching exact CLOUD-RESULT or fresh provider evidence exists. Replacement requests set slot health, not automatic task failure.
6. Conflicting records are quarantined as `conflicting_evidence`; no majority vote and no first/last winner.
7. Orphan detection can run read-only in `hx doctor` and board server startup. Mutation belongs in explicit `hx work reconcile` (implementation name may differ) or in the lifecycle writers; ordinary reads remain read-only.

Corruption tests should cover invalid JSON, missing required identity, duplicate record ids, duplicate event ids, nonmonotonic generation, illegal terminal regression, event payload referencing absent evidence, contradictory outbox/ledger/cloud state, and replacement binding. Corruption must produce unknown/conflict, never guessed active or zero work.

## Baseline and candidate trial protocol

No live trial was run in this unit. The following separate-team protocol is the smallest meaningful comparison.

### Current baseline measurements

On the separate test team, measure locally:

1. `hc ls` latency and per-terminal detail latency, cold and warm. Include timeout behavior because each subprocess currently allows 20 seconds (`tools/teamboard/collect.py:304-325`).
2. `/board.json` collector latency cold/warm, with controlled numbers of project roots, outbox files, brief files, ledger tasks, routing rows and cloud slots. Since every request collects synchronously (`tools/teamboard/serve.py:842-848`), measure p50/p95/pmax per request and duplicate work under two concurrent refreshers.
3. Event-to-visible latency: script a brief delivery or report, then poll the browser-visible JSON until the correct row appears. Use the architectural model above: collection latency plus up to one 15 second polling interval when the event precedes collection, and up to one interval plus two collection latencies after an in-flight miss (`tools/teamboard/serve.py:141-178`); stale fallback can extend either when collection fails (`tools/teamboard/serve.py:849-863`).
4. Correctness probes against `hc ls`: script brief delivered, queued busy, refused before transport, uncertain transport, retry, report accepted, ledger close, fly claim/release, cloud replacement, and orphan cleanup. Record what the current board says and whether it matches the scripted ground truth.

### Candidate measurements

Repeat the same events with the candidate implementation:

1. Hook write latency p50/p95/pmax and failure rate. The authoritative write should be local JSON under a lock and should not call hc, Jotarium, providers, or the network.
2. `hx who` and board read latency from the projection. These reads should not rescan all outboxes or invoke hc for assignment truth.
3. Event-to-visible latency with the same 15 second UI unchanged, proving improvement comes from authoritative state rather than hiding latency.
4. Correctness assertions: queued/refused never active; delivered but unproven is `delivered_unverified`; active requires exact fresh binding; replacement never inherits active state; uncertain remains unknown; report accepted is visibly distinct from verified completion; retry is idempotent; concurrent duplicate events keep one record and monotonic generation.
5. Fault injection: kill a process after transport but before outcome write; corrupt a record mid-write; replay the same event; write two competing events; replace the session during cloud uncertainty; remove ledger/outbox evidence. Expected outcomes are uncertain/conflict/orphaned states and no blind retry or false active row.

## File ownership for the implementation

Recommended ownership split, deliberately narrow:

- `hx/work_record.py` — new schema, validation, state machine, locking, compare-and-swap, idempotency, projection reads, reconciliation primitives.
- `hx/say.py` and `hx/say_outbox.py` — hooks only at already-durable outbox boundaries; no transport-policy changes.
- `hx/ledger.py` — emit or expose exact revision evidence at assign/close/release boundaries, but do not make ledger readers depend on board state.
- `hx/fly.py` — claim/release hooks keyed by existing immutable event ids.
- `hx/cloud_worker.py` — reservation/dispatch/finish/replacement hooks keyed by slot/reservation/session.
- `tools/teamboard/collect.py` — replace assignment inference with consumption of the work-record API; keep pane and display joining local.
- `hx/board.py` — no second state logic; consume board output as today.
- `hx/__main__.py` — add the new `hx who` CLI consumer and, if desired, an explicit reconcile command.
- `tools/teamboard/serve.py` — optionally serve a cached projection without changing browser behavior; not the authoritative writer.
- `tests/test_work_record.py` plus focused integration tests for say/ledger/fly/cloud/board consumers.

Do not change team ownership rules, scope enforcement, `hx say` delivery semantics, lead-seat authority, session/team fences, provider CLIs, or the pinned Python runtime as part of this design implementation.

## Main risks and open unknowns

- Cross-file atomicity is impossible. The design needs deterministic event ids plus reconciliation; pretending one hook is atomic would repeat the current ambiguity.
- The exact definition of verified active differs by provider. Flying-seat claim has exact proof, but ordinary pane brief delivery only proves transport acceptance. Unless there is a positive post-delivery work signal, ordinary interactive work may remain `delivered_unverified` even when the pane says working. That is honest and preferable to false precision.
- Current outbox `session_id` is the destination captured when written (`hx/say_outbox.py:136-160`), not fresh proof at execution time. It cannot be reused blindly after replacement.
- The ledger owner override fixture shows that ownership and delivery recipient can diverge (`tests/test_teamboard_collect.py:714-753`). The record must store both intended owner and actual transport recipient/binding instead of choosing one silently.
- The collector's fallback delivery time can use update/create time (`tools/teamboard/collect.py:452-457`), so migrated timestamps may be approximate. Migration must preserve confidence/unknowns.
- No current `hx who` exists. Its exact output format is therefore a product decision for the implementation brief, not discovered fact.
- This unit did not measure real laptop panes, live hc output, live board latency, real Jotarium behavior, or live cloud-provider timing. Those are reserved for the outside separate-team check.
