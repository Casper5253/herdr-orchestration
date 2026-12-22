# Q-2504 admission fixtures — bounded named-entry acceptance checklist

Names from the traced route audit (`2ad5a8a`). Hold = positive refusal with reason surfaced; allow = admission proceeds. Canonical actor binding = the identity proof required at that entry. "Disarmed" = pace subsystem absent/unknown.

## Checklist — named entries

| # | Entry | Expected outcome | Actor binding | Retry semantics | Override proof | Disarmed/unknown behavior |
| --- | --- | --- | --- | --- | --- | --- |
| A1 | `hx say` work brief (lead → worker) | hold iff measured crossing un-overridden | sender-member verified lead/worker through host roster | outbox retry inherits original admission — never re-evaluates | audit row before send, record id pre-generated, reason mandatory | unchanged: pace gate inert, all other gates exactly as live |
| A2 | `hx say` control message | always allow — control never pace-gated | same verification | unchanged | n/a — override not applicable | unchanged |
| A3 | `hx say` report/response | always allow | same | unchanged | n/a | unchanged |
| A4 | `hx say --force` by verified lead + reason | pace bypass recorded; other bypasses unchanged | verified-lead at record creation | unchanged | mandatory reason; missing reason = positive refusal even under force | unchanged — force semantics byte-identical when pace absent |
| A5 | `hx say --force` without verified lead identity | unchanged live behavior: bypass (documented exposure) — until the narrow correction lands, then: pace NOT bypassed for work briefs | verification error fails closed | unchanged | n/a | unchanged |
| A6 | `hx ocrun` direct job spawn | hold/allow at new insertion point in `ocrun.main` before execute | **open**: no sender-member inputs exist — machine-local caller only; binding design required before implementation | spawn-level; no outbox involvement | same audit-row-before-spawn pattern | unchanged: inert when pace absent |
| A7 | `cloud_worker.send` direct-spawn path | hold/allow at insertion after enabled-check | cloud worker identity via its own worker record — not a lead override path | slot reservation unaffected | n/a — no override at this entry in v1 | unchanged |
| A8 | direct devin binary session creation | out of enforcement scope — monitoring-only (board surfacing) | n/a | n/a | n/a | unchanged — no behavior change at all |
| A9 | stale lead: pace decision binds lead identity at send time; lead retired/replaced before receipt | decision bound to original verified record — retries do NOT re-verify against the new roster | original record binding | retries carry original admission proof | original audit row remains the proof | unchanged |
| A10 | retired alias (opencode/codex/claude/fly labels post-Q-2503) attempting send | fail-closed unknown-member refusal — pace never reached | canonical role resolution fails first | unchanged | n/a | unchanged — refusal independent of pace |
| A11 | measured lower-bound at 80% with unproven boundary | hold evaluation valid — measured values arm thresholds directly | — | — | — | unchanged |
| A12 | unknown baseline with only lower-bound consumption estimate at 80% | **no enforcement** — notice-only; estimates never arm hard holds; verified epoch required for enforcement-grade arming | — | — | — | this IS the unknown-behavior contract: lower-bound knowledge produces advisory incidents, never refusals |
| A13 | verified epoch + measured crossing at 100% | hard hold — positive refusal with pace reason | — | — | override path A4 only escape | unchanged |

## Implementation prerequisites still blocked

1. Combined Q-2503+Q-2506 base landing (canonical roles, incident machinery) — blocks ALL entries.
2. Actor-binding design for A6 (ocrun machine-local caller identity) — open design problem, not yet decided by Sol2.
3. Incident-store idempotency-by-key verification (I5 from crash design).
4. The narrow `--force` correction for A5 — scoped edit approval pending.
5. Coverage/baseline store implementation itself — the entire upstream chain.

Nothing in this checklist is implementable before prerequisite 1; entries A1-A5 are first-order after it, A6-A7 second-order pending prerequisite 2.
