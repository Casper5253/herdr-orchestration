# Q-2504 Job 2 — new-task admission entry points, bypass fences, lead override design

Static trace of exact live `1f6b2412d338d114be7c084ae2f9bd0f29b9760f`, compared against Q-2503/Q-2506 accepted candidate contracts. No source changes.

## 1. The real admission entry point and its gate sequence

`hx say` delivery is the single work-admission path into a seat: `say.send()` (say.py L930+) runs these gates **in this exact order** (L1030-1135):

1. `_steering_refusal` (say_routing.py L300-ish): `--now`/explicit steering requires the **verified team lead** AND a Codex seat inside the Herdr app (`HcHost`); unverified sender or non-lead → positive refusal. This is the strongest identity fence in the system.
2. Unverified-marker gate (L1037-1038): `unverified sender may only report to the lead` — marker + work = failed.
3. `_v1_admission` (say_routing.py L308-344): flying-seat ownership fence (legacy `opencode` role — `fly.status`/`is_holder`, retiring under Q-2503) and heavy-brief RAM hold (`<2 GB free` + `Heavy: yes` → pending, divert to cloud). `control=True` bypasses the RAM hold but NOT the flying-ownership fence.
4. `_validate_brief_for_receiver` (L1044-1049): brief structure validation — skipped when `force` or control.
5. `_obsolete_state` / followup supersession transitions.
6. Cloud-slot checks (L1063-1070): cloud roles must be Devin panes with no `cloud_pane_problem`; non-slot Devin seats subject to `devin.devin_usable` — skipped when `force`/control.
7. Published cloud brief contract (L1080-1104): `Cloud brief` pointers require verified Free attached pane + owning Sol/lead sender identity, exact outbox task binding, `cloud_brief.verify` digest, report-owner validation; inline cloud work is refused entirely (`cloud work requires a published brief carrying the cloud policy`); control messages to cloud require `_bound_cloud_control` receipt binding.
8. `_under_pressure` (L1123): memory pressure → pending — bypassed by `force` and `steering`.
9. `_over_pace` (L1125): pool `ahead` + brief-pointer → positive refusal `refused: pool ahead of pace` — bypassed by `force`, `steering`, control. Cloud pool exempt inside `_over_pace` itself (L104).

### Bypass identity summary (what actually bypasses what)

| Flag/state | Bypasses | Never bypasses | Identity fence |
| --- | --- | --- | --- |
| `force` (CLI `--force`) | pace refusal, pressure, brief validation, devin usability, cloud inline rule | flying ownership, steering verification, unverified-sender gate, published-brief binding | NONE — any local caller can pass `--force` |
| `control` record state | RAM hold, brief validation, devin usability, pace | flying ownership, cloud receipt binding | set at record creation, still sender-bound |
| `steering` (`--now` or lead-to-codex-lead) | pressure, pace | everything else | **verified lead only**, HcHost + codex seat — the model fence |
| lead_seat steering (implicit) | pressure/pace partially | validation gates | inferred by destination kind+role |

The critical exposure: **`--force` is identity-free**. Any process that can run `hx say` locally can override pace/pressure/validation. For a verified lead override of pace holds, force must NOT be the mechanism.

## 2. Verified lead override design (never generic force)

- **Identity**: reuse the existing verified-lead fence machinery — the sender member must verify as the team lead exactly as `_steering_refusal` checks (sender `unverified` flag absent, `_is_lead(sender, policy)`, correct host kind). Under Q-2503 the role canonicalizes to `sol-orch`; the fence must resolve through the coordinator role mapping, not hardcode `lead`.
- **Reason mandatory**: override without a non-empty reason is a positive refusal at validation time — not a warning, a refusal. Reason is outcome metadata recorded on the outbox record (`override_reason`), never message text interpretation.
- **Audit record**: durable append to a dedicated audit log (`.hx/overrides.jsonl` or ledger-adjacent) `{at, sender, sender_session, target, record_id, gate_overridden, reason}` written BEFORE the send attempt, so even a failed delivery leaves the audit. Q-2506 incident machinery can additionally escalate override-of-critical-pool events to the director as informational incidents.
- **Scope**: per-gate, not global — overriding pace does not bypass flying ownership, cloud binding, or unverified-sender gates. Never a generic force.
- **Q-2506 notification integration**: override events and pace-threshold crossings deliver through durable incidents (`opened_at` stable, 15m chief escalation inclusive, uncertain terminal) — dedupe keyed on occurrence, restart-safe.

## 3. Q-2503/Q-2506 integration dependencies and risks

- **Canonical sol-orch migration (Q-2503)**: `_is_lead`/lead verification resolves through `coordinator.role`/`lead_peer` — both end up `sol-orch` post-integration, so lookup paths agree. Risk: any override fence hardcoding the literal string `lead` breaks silently after relabel; the fence must resolve canonically. Legacy flying-ownership fence (`fly.status`) is retired wholesale — Q-2503 replacement is alias-based activation, so the admission path loses one gate and gains nothing unless intentionally re-added.
- **Q-2506 durable notifications**: incident identity binds address+created_ms+session+turn; override audit and pace notices inherit once-only delivery + 15m escalation for free IF keyed correctly. Risk: escalation after watcher exit depends on the stall scheduler reconciling watch kinds; a pace incident opened but never reconciled pends forever.
- **Pre-relabel incidents** pend `recipient-unverified` then deliver after relabel with no state repair — override audit must not assume immediate deliverability.
- **Risk cases**: (a) force-as-override muscle memory — migration must surface refusals pointing at the new override path; (b) double fence — steering already bypasses pace for lead-to-lead messages, the override must not create a second divergent path for the same act; (c) audit-before-send ordering under crash — audit row exists without outcome; acceptable, audit records intent not result.

## 4. Focused synthetic tests (post-gate, frozen-clock fake style)

1. Unverified sender override attempt → positive refusal, no audit row.
2. Verified lead override without reason → positive refusal.
3. Verified lead override with reason → send proceeds, audit row written before delivery attempt, record carries `override_reason` metadata only.
4. Override does not bypass flying-ownership-or-successor gate / cloud binding / unverified gate (one case each).
5. `--force` no longer bypasses pace for work briefs (migration behavior) — or if retained for genuine control, prove control-only semantics.
6. Override audit survives process restart; Q-2506 incident for the override dedupes on restart via occurrence key.
7. Canonical role resolution post-Q-2503 relabel: legacy `lead` and canonical `sol-orch` both verify through coordinator mapping.
8. Pace weekly 80/90% crossings deliver exactly one incident per window identity per threshold; 15m escalation inclusive boundary through real incident path.
9. Stale pace evidence (untrusted tag) → no gate evaluation at all, admission unchanged (unknown never blocks, never silently allows critical).

## 5. Minimal board contract

Per pool row: `{pool, weekly_used, weekly_pace_status, day: {date, baseline_used, consumed_today, allowance, daily_status}}` — `null`/absent for unknown, never zero; staleness rendered as age, untrusted as unknown. Override surface: count of overrides in the current Berlin day with reason metadata (no message content). No new board writes before the combined integrated base is approved — this is a contract proposal only.
