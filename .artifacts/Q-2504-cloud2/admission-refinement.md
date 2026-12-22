# Q-2504 follow-up Job 2 — refined admission plan: routes, fences, atomicity, fail-closed force

Refinement of `admission-control.md` against exact live source. No implementation while the combined gate pends.

## 1. Every real new-task entry route

| Route | Path | Gates applied today |
| --- | --- | --- |
| Direct CLI message | `hx say <worker>` → `say.send()` (say.py L930) | full 9-gate sequence of the first report |
| Cloud brief pointer | `hx say` body `Cloud brief …` / `hx cloud worker send --published-ref` → same `send()` | full sequence PLUS published-brief contract (L1080-1104) |
| Ledger assignment | `hx task assign` → `ledger.assign_task` (L774/857) — writes owner/status/rev only | **NO admission gates at all** — assignment is a ledger fact; notification is a separate say path |
| Orchestrated dispatch | `hx next`/`balance` pod balancing → leads send briefs via `say` | inherits whatever the lead's say path applies |
| Retried/resumed delivery | outbox sweep/retry inside say (`RETRYABLE_STATES`) | conditional re-verification, NOT a fresh admission — original gates were evaluated at creation |
| One-off/queue-control messages | `hx say` with control record state | control flag relaxes RAM/brief/devin/pace gates per the first report's table |

The structural fact: **all work admission to a seat funnels through `say.send()`**; ledger assignment is not an admission (it moves no message). Therefore exactly one gate surface needs the override design — no parallel paths to fence. The cloud route is the same surface with a stricter contract, already verified.

## 2. Where verified lead identity and mandatory reason are actually available

- **Verified lead identity**: available at send time, and ONLY at send time — `_steering_refusal`'s inputs (sender member, host kind, policy lead role) exist inside `send()`. No downstream consumer (sweep/retry) can re-verify identity: retries must inherit the original admission decision, never re-evaluate override authority. Consequence: the override decision is recorded on the outbox record AT CREATION (`override_reason` + verified-lead proof fields), and retries treat it as established fact.
- **Reason**: a new CLI parameter (`--override-pace <reason>` shape — exact naming at integration) — must be a distinct parameter, never parsed out of message text. Empty/missing reason with the override flag = positive refusal before any write.
- **Not available**: in `balance`/`next` automation — orchestrated sends are machine-originated and must never carry override authority; only interactive verified-lead CLI invocations can.

## 3. Audit atomicity on crash/retry

Order of operations inside `send()` when override is used:
1. Verify lead identity (fail-closed: any verification error = refusal).
2. Validate reason non-empty (fail-closed).
3. Append audit row to `.hx/overrides.jsonl` — append-only, one JSON object per line, opened with O_APPEND semantics; file-write atomicity per line as with `team_stalls._append_log` (L142) — the tree's existing audit pattern.
4. Write the outbox record carrying `override_reason` metadata (part of the normal atomic record write, `say_outbox` L70-76 tmp+replace).
5. Attempt delivery.

Crash cases: crash after 3 before 4 → audit row without a record: CORRECT-by-design (audit records intent; the row names the intended target/gate so an orphan is explainable). Crash after 4 before 5 → normal retry path resumes; override already bound on the record. Retry must NEVER re-append audit rows: dedupe key = the outbox record id written into the audit row at step 4... — refinement: step 3 cannot know the id yet, so the sequence is 3 writes `{…, intended target/gate/reason}` then step 4's record id is appended as a second line `{"bind": record_id, "override_seq": …}`. Simpler correct alternative: generate the record id FIRST (it is a random hex id — say L1044-ish shows ids exist before writes), include it in the audit row, single append. Take the simpler alternative — one line, atomic, complete.

## 4. The `--force` exposure — smallest fail-closed change

Current: `force` bypasses pace refusal, memory pressure, brief validation, devin usability, and the cloud inline-brief rule — with zero identity checking (any local caller). The smallest fail-closed change preserving existing safety gates:

- Remove `force` from the pace-refusal bypass ONLY (say.py L1125: drop the `not force` exemption) and route genuine override intent through the verified-lead path. Everything else force bypasses is UNCHANGED in this correction round.
- Effect: `--force` remains for genuine control/recovery semantics (its documented purpose, say.py L94/L118 usage text) but can no longer override pace for WORK briefs. Force+work-brief+pace-ahead now hits the verified-lead override requirement: refusal message must name the override path, not force.
- Fail-closed direction: if override verification itself errors (host detection failure, role resolution failure), the refusal stands — never degrade to allow.
- Preserved gates untouched: flying/successor ownership, unverified-sender, cloud binding, steering verification, pressure. Nothing in the change weakens an existing fence; it strictly removes one identity-free bypass.

Risk note honestly stated: `--force` bypassing pressure/validation/devin-usability remains identity-free after this change. That is out of scope for the minimal correction but must be enumerated as residual exposure in the integration plan — recommend the same treatment in a follow-up task rather than widening this one.

## 5. Explicit test matrix (post-gate synthetic, frozen-clock style)

| # | Case | Expected |
| --- | --- | --- |
| 1 | force + work brief + pool ahead, no override | refused `pool ahead of pace`, refusal names override path |
| 2 | force + control record + pool ahead | passes (control semantics unchanged) |
| 3 | verified lead + override + empty reason | positive refusal, nothing written |
| 4 | verified lead + override + reason | audit row with record id written before delivery; record carries override metadata; delivery proceeds |
| 5 | unverified sender + override attempt | positive refusal at identity step; zero writes |
| 6 | non-lead verified member + override | positive refusal |
| 7 | crash simulation: audit written, delivery never attempted | orphan audit row explainable; retry of same record does NOT duplicate audit |
| 8 | retry of override record after restart | no re-verification needed; inherited decision honored |
| 9 | orchestrated (balance/next) send with override parameters | impossible by construction — automation path has no override parameter; test proves absence |
| 10 | host-detection failure during override verification | refusal stands (fail-closed) |
| 11 | canonical role post-Q-2503: `sol-orch` and legacy `lead` both verify | both pass through coordinator mapping |
| 12 | override does not bypass cloud-binding/ownership gates | those refusals still fire first/independently |

## 6. Ordered integration dependencies

1. Combined Q-2503+Q-2506 base lands and passes its local gate (canonical roles + incident machinery) — hard prerequisite, since override identity resolves through coordinator mapping and notices dedupe through incidents.
2. Pace daily baseline store (Job 1 design) — independent of override, can parallel.
3. Override implementation in `say.send()` — single surface.
4. Weekly/daily threshold notices wired into Q-2506 incidents.
5. Board surfacing last (reads only).

## 7. Remaining unknowns honestly stated

- Whether `--force` should KEEP any work-brief capability at all or become control-only — policy decision for Sol2, not determinable from source.
- Exact override CLI shape (`hx say` flag vs dedicated subcommand) — integration-time decision, no semantic difference.
- Retention/pruning policy for `.hx/overrides.jsonl` — undefined anywhere in the tree; needs a policy answer.
- Whether orchestrated dispatches should ever be eligible for pace override (currently: never) — if pods need emergency automation, that is a NEW identity problem (machine identity), explicitly out of scope here.
