# Q-2504 final Job 1 — challenge: task-start routes that bypass say.send

Verdict: the earlier claim is **FALSIFIED**. `say.send()` is the only admission path into *team pane seats*, but at least three concrete routes start real new jobs without touching it. Exact chains below; line refs against live `1f6b241`.

## 1. Route inventory — initiating vs retry vs control

### A. Team pane message admission — `hx say` (gated)
`say.send()` (say.py L930) → 9-gate sequence → transport. Initiating NEW work in a pod/Devin pane. This is the only gated surface. Identity evidence: sender member verification, host kind.

### B. Headless one-off runner — `hx ocrun` (BYPASS)
`ocrun.main` (ocrun.py L2769) → argv `--worker opencode|codex|devin` → `ocrun.execute` (L705-ish) → `spawn.Popen` (L567) with a fixed argv, or PowerShell `Start-Process` on Windows (L574). **Any local caller starts a new job with any prompt; zero pace/admission gates, zero identity verification.** The only constraints are model-name shape validation (L53-57) and runtime ceilings (`activity_limits`). `--cloud --worker devin` additionally starts Devin Cloud sessions directly.
Evidence type: none — no caller identity is even collected.

### C. Cloud worker direct spawn — `cloud_worker.send` (BYPASS)
`cloud_worker.send` (cloud_worker.py L632) → `claim_slot` reservation → `_begin_send` → `build_worker_command` → `ocrun.execute` (L705) spawning the devin CLI directly. Gates present: `enabled(policy)`, slot reservation, binary presence — **but no pace gate, no verified-lead anything, no admission identity**. Compare `cloud_worker.send_command` (L825) which DOES route through `say.say` (L863) — the message path is gated, the direct-spawn path is not. Both initiate new cloud jobs.
Note: `queued_job` archive semantics (L638-643) prove this path is also the queue runner's execution engine — queue files become running jobs here with no additional gate.

### D. Devin session creation — devin CLI direct (BYPASS-equivalent)
Local/cloud Devin sessions can be created through the devin binary outside any hx admission — `devin.run_env`/CLI invocations in cloud_worker and ocrun prove the binary is directly executable. No hx-level wrapper gates session creation itself.

### E. Transport retries — NOT new admissions
Outbox sweep/retry (`RETRYABLE_STATES` in say) re-attempts TRANSPORT of an already-admitted record. Correctly outside admission — but only because admission bound the decision at creation. Same for `cloud_worker` reconnect logic (L722 second `ocrun.execute` — retry of the same send, same reservation).

### F. Report/control messages — NOT admissions
Control records and `[team report]` messages move no new work; already correctly exempt from work gates.

## 2. Smallest enforcement insertion points

| Route | Insertion point | Why smallest |
| --- | --- | --- |
| ocrun (B) | `ocrun.main` argument validation, before `execute` — a single seam every headless run passes through | one function; both Popen and Start-Process paths funnel into `execute` but main is where caller intent/model exist |
| cloud_worker.send (C) | immediately after `enabled(policy)` check, before `claim_slot` | single seam covering direct + queue-runner invocations |
| devin direct (D) | NOT enforceable inside hx — the binary is externally executable; honest unknown/residual. Mitigation is inventory/monitoring, not prevention | out of hx trust boundary |

Enforcement semantics for B/C must mirror the say surface: pace-ahead pool → positive refusal unless verified-lead override with reason and audit. But identity evidence differs critically: B/C have NO sender-member/host verification inputs — the operator is a local process. Honest design consequence: the override path for B/C cannot reuse pane-sender verification; it needs its own local identity evidence (or must be operator-only by policy decision — flagged as unknown in the earlier report).

## 3. Falsifiable cases (each disproves a specific wrong claim)

1. "`hx ocrun` inherits admission because it runs tasks" — FALSE: run `hx ocrun` with pool ahead; job starts (no gate exists at L2769-L2839). Test asserts refusal exists after enforcement.
2. "cloud queue jobs are gated because briefs are verified" — FALSE for the direct-spawn path: `cloud_worker.send` consumes `queued_job` files and spawns without say; only the `send_command` message variant is gated (L863).
3. "retry is an admission" — FALSE: reconnect (L722) reuses the same session/reservation; treating it as admission would double-count and double-gate. Test proves no second gate evaluation.
4. "CLI name proves authority" — FALSE: nothing in ocrun/cloud_worker inspects who invoked; `--worker devin` is a choice flag, not an identity. Any fence keyed on argv shape is security theater.
5. "force on cloud path bypasses like say" — there is no force flag here at all; the bypass is structural (no gate), not flag-based.

## 4. Honest residual

Even with B/C gated, the seat pane agents themselves run `hx` commands inside their panes — a pane agent could in principle invoke `hx ocrun` directly. Whether seat agents are trusted insiders (policy decision) or must be fenced is genuinely undetermined by source evidence; recorded as an explicit remaining unknown, not assumed away.
