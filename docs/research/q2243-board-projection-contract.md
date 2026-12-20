# Q-2243 board projection contract

Published brief: `a6ef1867ca1989b7c8531f9e760190a74d8a52d3:cloud-briefs/Q-2243.md`.
Base inspected: `9a04806e309e9fad757298b576b861c07b1f9042`.
Discovery input: `f4eb7fbf4aebb11436700f4b01b48bca366cf76c:docs/research/q2191-work-record-discovery.md`.
Held core input: `e9c324e570ecd6caf6f23525955f0ba3eecd955b:hx/work_record.py` and `tests/test_work_record.py`. Below, `f4eb7f:` and `e9c324e:` abbreviate those two exact commit prefixes.

This is a read-only source contract. It does not implement, wire, measure, or validate live behavior. The Q-2238 core candidate and Q-2224 feed candidate remain held; this report imports neither.

## 1. Current board boundary

Current collector inputs are pane presence/status, outbox records, routing logs, checkpoints, progress files, ledger data, cloud registry data, and optional read-only Jotarium metadata (`tools/teamboard/collect.py:1-6`). The important separation is already visible in tests: pane status is display telemetry, not assignment execution proof (`tests/test_teamboard_collect.py:986-1023`).

Current inference behavior:

| Current field/behavior | Source and meaning today | Contract consequence |
| --- | --- | --- |
| `worker.status`, `agent.status` | Raw pane working/idle/offline normalized at `tools/teamboard/collect.py:185-196`; rows carry `status_source="pane"` at `tools/teamboard/collect.py:1745-1784` | Remains presence/freshness telemetry only. It must never authorize active work. |
| `task` / `current_task` | Latest delivered brief becomes current; report or checkpoint ends it (`tools/teamboard/collect.py:1158-1233`); ledger fallback follows at `tools/teamboard/collect.py:1270-1285` | Not authoritative. Replace with exact work-record scope when available; otherwise show unknown/no authoritative record. |
| `last_task` | First later report/checkpoint ends the latest brief (`tools/teamboard/collect.py:1160-1216`) | A report is a statement, not completion proof. Only terminal execution evidence may close. |
| `project` | Inferred from brief root, cwd, or ledger (`tools/teamboard/collect.py:1227-1238`, `1274-1279`) | Display-only project label. Exact authority is `team` plus canonical `repo_root`. |
| `progress` | Reported `PROGRESS.md` line if present, otherwise inferred 10/50/100 percent (`tools/teamboard/collect.py:1057-1102`) | Optional display metadata. Never evidence of active execution or completion. |
| `started_at` | Brief delivery/start time or latest signal (`tools/teamboard/collect.py:1753-1765`; browser fallback `tools/teamboard/serve.py:190-200`) | Not the same as verified active start. Projection currently lacks a state-specific active-start timestamp. |
| `last_signal` | Newest outbox/progress/checkpoint/hc/routing signal (`tools/teamboard/collect.py:1181-1190`) | Freshness/display telemetry only, not ordering or execution authority. |
| `title`/parent/blockers | Jotarium detail first, brief fallback, ledger fallback (`tools/teamboard/collect.py:1022-1032`; adapter normalization `tools/teamboard/jotarium_adapter.py:189-283`) | Optional display metadata joined only by exact scope. It never changes assignment state. |
| terminal title fallback | A working pane title can become a task with `ref=None` (`tools/teamboard/collect.py:1754-1765`) | Display-only anonymous activity; never an authoritative assignment. |
| cloud registry | Registry busy/current_task is rendered as Working (`tools/teamboard/collect.py:222-287`, `1866-1926`) | Registry state is slot health/reservation telemetry, not execution truth; this is already stated in Q-2191 (`f4eb7f:docs/research/q2191-work-record-discovery.md:64-72`). |
| aliases/history | Agent aliases and history rows are assembled at `tools/teamboard/collect.py:1630-1729`; browser history filtering uses aliases at `tools/teamboard/serve.py:360-363` | Aliases are display routing keys only, never proof that two sessions or owners are the same worker. |

The browser largely consumes the collector shape without adding authority: fallback derivation copies worker task/last_task/status/project/progress into agent rows (`tools/teamboard/serve.py:188-212`), renders current versus last task (`tools/teamboard/serve.py:227-268`, `334-358`), and the TUI does the same (`hx/board.py:179-274`, `318-341`). Therefore the correction belongs before those consumers, not in browser or TUI duplication.

## 2. Authoritative projection inventory

`WorkRecordStore.project` in the held Q-2238 candidate returns exactly `record_id`, `team`, `repo_root`, `task_id`, `assignment_generation`, `owner`, `transport_target`, `dispatch_state`, `execution_state`, `health_state`, `active`, `closed`, `binding_generation`, `session_id`, `generation`, `updated_at`, and `conflict_count` (`e9c324e:hx/work_record.py:971-994`). Its `active` boolean means stored `active_verified` plus `health_state == "ok"`; it is not a fresh liveness check (`e9c324e:hx/work_record.py:974-988`).

Field-to-field contract:

| Projection field | Board / future `hx who` use | Trust boundary |
| --- | --- | --- |
| `record_id` | Stable diagnostic/correlation key | Not a display ordering key. |
| `team` | Exact scope component | Never infer team from pane prefix alone. |
| `repo_root` | Exact scope component; derive display project label only afterward | Canonical authority; cwd inference remains legacy display fallback. |
| `task_id` | Assignment key and display ref when it is already a canonical item ref | Does not prove Jotarium status, title, kind, or parentage. |
| `assignment_generation` | Exact assignment generation | Separate generations must remain separate; retry of the same generation may join. |
| `owner` | Intended logical assignee | Preserve even when transport target differs; ownership is not execution proof. |
| `transport_target` | Actual recipient/seat named at dispatch | Preserve separately from owner; do not choose one silently. The current owner-override fixture shows why (`tests/test_teamboard_collect.py:714-753`). |
| `dispatch_state` | Intended/held/queued/delivered/refused/expired/cancelled/uncertain display input | Transport state only. |
| `execution_state` | Main assignment state input | Reported and closed are distinct; active states still need freshness handling. |
| `health_state` | Conflict/binding/corruption display input | `conflicting_evidence` and `binding_lost` must not be hidden. |
| `active` | Stored verified-active bit | Not enough for a current active assertion without fresh exact binding proof. |
| `closed` | Terminal row partitioning | Drives current versus last task when true. |
| `binding_generation` | Binding/replacement identity | Replacement never inherits active proof. |
| `session_id` | Binding evidence label | Not fresh proof; do not join provider endpoints across replacement sessions. |
| `generation` | Record mutation version and idempotency diagnostic | Not a progress percentage and not cross-record ordering authority. |
| `updated_at` | Last authoritative record update | Not active-start time and not a winner selector across records. |
| `conflict_count` | Ambiguity/conflict badge | Positive count must be visible. |

Unavailable or insufficient in the projection:

- exact provider, terminal address, pid, terminal creation time, and proof verification time;
- fresh host/provider evidence independent of the stored proof;
- state-specific delivered-at, active-start, report, or close timestamps;
- title, parent chain, blockers, progress, and display project name;
- a `current_for_seat` or `current_for_task` query API promised by the discovery design but not present in the held implementation (`f4eb7f:docs/research/q2191-work-record-discovery.md:212-226`).

Consequently, a current-active assertion requires an additional trusted freshness input: positive host/provider evidence bound to the same team/repo/task/assignment generation and exactly matching the stored execution binding tuple (`provider`, `address`, `pid`, `terminal_created_ms`, `session_id`). The tuple comparison itself must happen in one shared projection adapter. Because the current projection exposes only `session_id`, the exact binding contract is incomplete and must be resolved before wiring. Pane `working`, pane title, registry busy, outbox destination session, or a bare matching session id are insufficient.

## 3. Visible assignment-state rules

These rules are for one future read-only adapter. They are not new inference in Jotarium, the browser, `hx/board.py`, or each consumer.

Precedence:

1. **Coverage unknown/corrupt**: if a record cannot be validated or projected, show unknown coverage plus the diagnostic. Do not show zero assignments and do not silently substitute legacy inference.
2. **Conflicting**: `health_state=conflicting_evidence` or positive `conflict_count` displays `conflicting`; suppress active even if a stored active bit exists. Q-2238 proves conflict makes projection inactive across re-read (`e9c324e:tests/test_work_record.py:534-563`).
3. **Terminal**: execution `closed`, `released`, `failed`, or `cancelled` displays that terminal state in `last_task`/history, not current work (`e9c324e:tests/test_work_record.py:592-617`).
4. **Reported**: execution `reported` displays `reported`: an accepted statement about the assignment, distinct from terminal close. Report visibility must not erase unknown execution evidence (`f4eb7f:docs/research/q2191-work-record-discovery.md:188-196`).
5. **Active only with fresh proof**: stored `active_verified`/`active=true` can display `active_verified` only when the trusted freshness input exactly matches the full binding tuple. Without that input, or with a stale/mismatched/replaced tuple, current execution is `unknown` with the stored proof exposed as historical evidence.
6. **Delivered unverified**: execution `delivered_unverified` displays exactly that. Delivery is transport acceptance, not started work (`e9c324e:tests/test_work_record.py:341-361`).
7. **Dispatch-only states**: dispatch `intended`, `held`, `queued`, `refused`, `expired`, or `cancelled` displays the corresponding non-active state. Dispatch `uncertain` or execution `active_unknown` displays `unknown`. Q-2238 proves non-delivered states cannot become active (`e9c324e:tests/test_work_record.py:378-392`).
8. **Binding lost/replacement**: health `binding_lost` or a replacement without fresh proof displays `unknown` or `delivered_unverified` according to the post-replacement execution state; never inherited active (`e9c324e:hx/work_record.py:937-955`).
9. **Otherwise unknown**: missing evidence, unsupported combinations, or partial coverage display `unknown`, never a guessed state.

Multiplicity and identity rules:

- Group authoritative records by exact `(team, repo_root, task_id, assignment_generation)`. Do not overwrite or choose between multiple rows by latest timestamp.
- If multiple records or owners claim the same display scope, show honest ambiguity/conflict with each record id and preserve separate `owner` and `transport_target` values.
- A new assignment generation is a separate assignment. A replacement provider session is a new binding generation, never a joined endpoint.
- A pane row may display both presence telemetry (`working/idle/offline`) and assignment truth (`intended`, `delivered_unverified`, `active_verified`, `unknown`, etc.). These are parallel facts; neither collapses into the other.
- `started_at` in existing consumers should remain pane/display telemetry until the projection exposes authoritative state timestamps. Add `authoritative_updated_at` separately rather than relabelling it as active start.

## 4. Display metadata join contract

Jotarium title, parent chain, blockers, ledger title, brief title, and progress are optional metadata. Join them only when scope is exact:

1. canonical task/ref equality;
2. same team when the metadata source carries team scope;
3. same canonical repo root or brief path when the metadata source carries repo scope;
4. same assignment generation when available; otherwise mark metadata scope as unproven rather than applying it across generations.

A mismatch suppresses or annotates the metadata; it never changes assignment truth. A busy pane with no record may show anonymous display activity, but the assignment column says `no authoritative record/unknown`. Conversely a valid authoritative row may show `Title unavailable` if metadata is absent or mismatched. Progress percent remains worker-reported or inferred display metadata, never proof of active work or completion.

## 5. Proposed future adapter fixture matrix

The implementation brief should build these fixtures in the focused board adapter tests using synthetic records and existing fixture style. "Visible state" means assignment state, not pane status.

| Fixture | Input evidence | Expected visible assignment state | Why |
| --- | --- | --- | --- |
| Positive exact active | Valid record: delivered, execution `active_verified`, health ok; freshness input matches full provider/address/pid/created/session binding and exact team/repo/task/generation | `active_verified` | Both stored proof and fresh exact identity agree. |
| Stored active without fresh input | Same record but no freshness input | `unknown` with stored-proof note | Projection cannot prove current liveness. |
| Stored active with stale binding | Fresh input has same seat but different pid/created/session or older proof | `unknown` with `binding_mismatch` detail | Replacement never inherits proof. |
| Delivery unverified | Delivered record, no active proof, busy pane | `delivered_unverified` | Pane working does not prove task execution. |
| No record plus busy pane | Valid busy pane title/status, no work record | `unknown` / no authoritative assignment | Anonymous display activity only. |
| Held/queued/refused | Delivered never occurred; dispatch held, queued, or refused; busy pane | `held`/`queued`/`refused` | Non-delivered states cannot project active. |
| Freshness wrong scope | Valid active record but proof references another task, repo, team, or generation | `unknown`; no cross-scope join | Exact scope is required. |
| Conflicting owners/records | Two records claim overlapping display scope or contradictory evidence exists | `conflicting` with all record ids/owners | No latest, first, or majority winner. |
| Multiple generations | Terminal generation 1 plus delivered-unverified generation 2 | Generation 1 terminal in last/history; generation 2 `delivered_unverified` | Assignment generation is part of identity. |
| Replacement binding | Delivered record with old active proof, explicit replacement to new binding, no fresh proof yet | Post-replacement `delivered_unverified`; old proof inactive | Q-2213/Q-2238 replacement semantics. |
| Accepted report not close | Exact owner/task report accepted, no close transition | `reported`, still not `closed` | A report is statement evidence. |
| Actual close | Report followed by exact matching close evidence | terminal `closed` in last/history | Only terminal evidence closes. |
| Corrupt record plus valid record | One corrupt scoped record and one valid independent record | Corrupt scope unknown with diagnostic; valid record still displays | Missing evidence is not zero; partial coverage is explicit. |
| Metadata match | Valid record plus exact scoped title/progress metadata | Assignment state unchanged; title/progress shown | Metadata is display-only. |
| Metadata mismatch | Same task ref but wrong repo/team/generation metadata | Metadata suppressed or marked mismatched; assignment truth unchanged | Ref-only joining is unsafe. |
| Owner/transport divergence | Owner opencode, transport recipient codex, delivered unverified | Show both owner and transport target; do not silently assign to either alone | Current fixture proves this divergence exists (`tests/test_teamboard_collect.py:714-753`). |
| Cloud busy registry | Registry busy/current_task but no authoritative record/fresh binding | Slot telemetry busy/working; assignment unknown | Registry is reservation/health state, not execution. |

## 6. Compatibility impact

Assertions that should intentionally change only under a future implementation brief:

- `tests/test_teamboard_collect.py:160-198` currently expects a delivered brief to become current and a later report to end it at 100%. Future behavior should distinguish delivered/unverified, reported, and terminal close.
- `tests/test_teamboard_collect.py:199-218` treats a checkpoint as ending the task. A checkpoint can corroborate or accompany close evidence, but is not itself necessarily terminal execution proof.
- `tests/test_teamboard_collect.py:714-753` expects ledger owner to win over the transport recipient completely. Future rows must preserve owner and transport target separately.
- `tests/test_teamboard_collect.py:844-943` allows terminal-title or open-ledger fallback to become current work. In authoritative mode those become intended/unknown or display-only anonymous work unless a record exists.
- `tests/test_teamboard_collect.py:986-1023` is directionally correct about pane separation, but its report-to-last-task assertions must change when report and close are separated.
- `tests/test_teamboard_collect.py:1246-1327` expects cloud registry busy/current_task to render as Working. Slot status may remain working as telemetry, but assignment state must be unknown without authoritative proof.
- Headless run inference around `tools/teamboard/collect.py:1288-1449` remains legacy inference until run lifecycle writers emit authoritative events.

Assertions that should remain valid:

- `queued-busy` must not replace delivered/current work (`tests/test_teamboard_collect.py:194-198`).
- reported progress file parsing and display-source distinctions (`tests/test_teamboard_collect.py:234-280`).
- Jotarium/brief/ledger title fallback as metadata and adapter-error fallback (`tests/test_teamboard_collect.py:1221-1237`; `tests/test_teamboard_adapter.py:17-56`).
- read-only collector behavior (`tests/test_teamboard_collect.py:1042-1063`).
- exact attached-cloud-seat matching and suppression of private session leakage (`tests/test_teamboard_collect.py:1329-1348`).
- TUI stale-frame behavior and generic rendering (`tests/test_teamboard_board.py:43-85`).
- read-only Jotarium query restrictions (`tests/test_teamboard_adapter.py:46-80`).

## 7. Smallest implementation ownership and sequence

Recommended sequence, each requiring separate allocation:

1. **Authoritative writers** in existing lifecycle modules (`hx/say.py`, `hx/say_outbox.py`, `hx/ledger.py`, `hx/fly.py`, `hx/cloud_worker.py`, and the relevant ocrun boundary): emit durable work-record transitions only after their existing durable facts. No transport-policy changes.
2. **Read-only projection adapter**: one new small module, preferably `hx/work_record_view.py`, mapping validated projections plus injected freshness snapshots into the state vocabulary above. It must not read hc, Jotarium, provider files, or board state and must not duplicate projection logic in consumers.
3. **Binding projection contract amendment**: before consumer wiring, decide how the adapter receives exact provider/address/pid/created/session binding data, because current `project` omits most of the tuple. This is a core-contract blocker.
4. **Collector integration**: `tools/teamboard/collect.py` consumes adapter rows, preserves pane/display telemetry separately, and keeps legacy inference only behind a clearly labelled compatibility path that never overrides authoritative rows.
5. **Consumers**: `hx/board.py` and `tools/teamboard/serve.py` consume the enriched board shape without state logic; a future `hx who` uses the same adapter output. `tools/teamboard/jotarium_adapter.py` remains read-only metadata only and gains no projection logic.
6. **Separate-team measured trial**: follow the Q-2191 protocol for correctness and latency before merge/activation (`f4eb7f:docs/research/q2191-work-record-discovery.md:242-263`).

## 8. Blockers and non-goals

Blockers before implementation:

- Q-2238 core candidate is still held pending independent local and separate-team gates.
- exact binding tuple/freshness contract is absent from the current projection;
- writer hooks and authoritative state timestamps do not exist yet;
- provider-specific fresh active evidence is undefined for ordinary pane and cloud work;
- multiple-record presentation/product behavior needs approval when exact scopes collide;
- no current `hx who` output format exists.

Non-goals for that implementation unless separately allocated: Jotarium schema changes, hx-initiated Jotarium calls, transport/routing policy changes, live provider/browser validation in unit tests, or merging the held feed candidate. Wiring should not begin until the held core is accepted and the exact binding contract is agreed.
