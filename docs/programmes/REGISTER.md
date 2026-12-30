# Programme register: how the team works together

One place for two programmes. The director keeps the tables current; the lead keeps the decisions.
Evidence stays in `.artifacts/<item>/`; this page only points to it.

- **COMM, Q-3450**: agents reliably reach each other. Package: `.artifacts/briefs-29dec/comm`.
- **CE, Q-3456**: more accepted work out of the weekly allowance, with fewer pauses. Package: `.artifacts/briefs-29dec/context`.

## Who talks to whom (creator, 30 Dec 2026)

"You are the chief of staff, you talk to me and the director (sol), director handles the pod leads, pod leads handle the pod workers."

| Role | Seat | Talks to |
|---|---|---|
| Chief of staff | `lead` (Opus) | the creator, the director |
| Director | `sol-orch` | the lead, both pod leads, the deep Astra |
| Pod leads | `sol1`, `sol2` | the director, their own workers |
| Workers | `devinN`, `cloudN`, `opencodeN` | their own pod lead |
| Specialist | `astra-deep` | the director, who sponsors it |

This replaces every older line that lets the lead write to a pod, or a pod to the lead.

## Workstreams

| Item | Programme | Work | Owner | State | Evidence |
|---|---|---|---|---|---|
| Q-3460 | COMM | Inventory of writers, direction of the day | sol-orch | in progress | `.artifacts/Q-3460/decisions.tsv` |
| Q-3461 | COMM 1A | Why text stays in the Codex box; smallest repair | sol1 | sol1 and devin1 working | `.artifacts/Q-3460/Q-3461.md` |
| Q-3462 | COMM 1B | Coordination without typing into a text box | astra-deep | started after lead reconciliation | `.artifacts/Q-3460/DELIVERY.md` |
| Q-3463 | CE-02, CE-03 | Check the replay, write the trial card | sol2 | received, offline only | `.artifacts/CE-001/FINDINGS.md`, `.artifacts/Q-3460/Q-3463.md` |
| Q-3452 | support | One limit of 70 percent for all team programs | sol2 | received, devin2 handoff pending | `.artifacts/Q-3460/Q-3452.md` |
| Q-3458 | CE | The `/pace` skill | lead | in progress | |
| Q-3457 | both | Principles, goals and empirical research as core skills | lead | after `/pace` | |

## Gates

| Gate | Question | Who decides | State |
|---|---|---|---|
| COMM 1 | Which direction, and is chat still the main channel? | creator | open |
| COMM 2 | May a disposable pilot run? | creator | open |
| COMM 3 | May one non-critical seat use it for real? | creator | open |
| COMM 4 | May the lead seats move? | creator | open |
| CE trial | Is the trial card fair and complete? | lead | open |
| CE defaults | New limit per role, stored where every start reads it | lead, after the trial; creator is told | open |

## Decisions

| Date | Decision | Why |
|---|---|---|
| 30 Dec | No live change to message delivery before gate 1. The eleven commits after `77aff20` stay inactive. | The package forbids unverified live changes; several of those commits touch how Enter is pressed. |
| 30 Dec | COMM and CE never experiment on the same seat at the same time. | A change in one would spoil the other's measurement. |
| 30 Dec | No limit changes before the trial card, although the running limits are not the intended ones. | Measured 10:25: all three Sol seats started at 80 thousand (`~/.codex/config.toml`), Astra at 160 (launcher). The 300 and 400 of 29 Dec were set by hand per session and vanished with the restart. Sol 1 compacted about four minutes after its brief. |

## Stop at once

A changed human draft, a wrong recipient, a duplicate or uncertain outside effect, lost work without a record, or a program that types without being on the list. Keep the evidence, tell the director, never resend blindly.
