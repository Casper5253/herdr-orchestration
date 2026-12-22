# Q-2517 director-check Job 2 — operational acceptance checklist and focused fixture list

No new test evidence claimed: prior proof covers `02d38be` blobs; the live draft has byte-identical blobs but no compliant fresh-env run. Full four-part local gate remains mandatory.

## 1. Acceptance checklist (director signs each line before first relied-upon run)

- [ ] Deployed diff byte-identical: `git diff 02d38be <deployed-base> -- hx/jotarium.py` empty.
- [ ] Four-part local gate passed on the integrated base (not just the draft blob lineage).
- [ ] Production branch check: `git log main` resolves in the production repo (F5) — if default branch differs, audit is silently blind; fix or pin before use.
- [ ] One real completed task's checkpoint manually inspected: `# Checkpoint: <id>` header present, `### committed (base..HEAD)` section present, `ledger_rev` == task rev.
- [ ] First live read-only run sanity: nonzero items total, `groups` keys subset of expected classes; a `review` majority on week one is NORMAL (active wip).
- [ ] Director protocol acknowledged: proof_close still gets one `git show` spot-check per batch (F2 hole); never mutate done tasks (ordering rule).
- [ ] F1 decision made explicitly: live-worker coverage time-binding fix OR accepted-as-policy, recorded in the rollout note.

## 2. Fail-closed expectations — exact outputs for missing/stale source

| Input condition | Required output |
| --- | --- |
| checkpoint file missing for done task | no proof → `review` (never error, never close) |
| checkpoint header task-id mismatch | no proof → `review` |
| ledger_rev stale by any mutation | no proof → `review` |
| hash token under 7 chars / non-hex / ambiguous | ignored token; if no other token proves → `review` |
| `git log main` fails or empty | NO landed rows at all — and this absence must be treated as audit-degraded, not as "nothing to review" |
| items/tasks/live input malformed | item skipped; never guessed |
| naive timestamp | treated as UTC — no crash |

## 3. Fixture list with expected classification (focused, synthetic, no live data)

| # | Fixture | Expected |
| --- | --- | --- |
| X1 | cross-task contamination: task A's checkpoint names commit X; item ref belongs to task B | commit X proves nothing for B → `review` |
| X2 | revert in subject with ref ("Revert 'Q-1 …'") newest | `review` even with proof present |
| X3 | revert without ref in subject (F2 hole) | DOCUMENTED `proof_close` — regression-test the hole honestly until integration decides |
| X4 | red-test commit naming ref, no checkpoint | `review` |
| X5 | partial work commit + done task + checkpoint naming a DIFFERENT sha | `review` |
| X6 | send-back exactly 30:00.000 ago | `stale_followup` (inclusive) |
| X7 | send-back 29:59 ago | absent |
| X8 | send-back 47m + follow-up created 10m after send-back | covered, absent |
| X9 | send-back 47m + follow-up created BEFORE the send-back | `stale_followup` |
| X10 | send-back + worker live since before send-back, nothing else | CURRENT draft: covered/absent (F1 defect demonstrated); post-decision: expected per director ruling |
| X11 | done task, effort all null | `effort_default`, missing lists all three |
| X12 | done subtask (kind subtask) same | `effort_default` — subtasks included |
| X13 | done project/feature, all defaults | absent (exempt containers) |
| X14 | done item, duration dayPlus only | absent — single non-default proves estimation |
| X15 | deliberate short/normal/normal | `effort_default` — known inherent false positive, documented |
| X16 | multi-round checkpoint, round-2 commit | CURRENT: round-2 commit does NOT prove (F4) → `review` |
| X17 | no mutations check: every fixture runs audit twice | zero writes — input item bytes identical before/after, no files created outside checkpoint reads |

## 4. Specific gaps in the existing test file (inspection, no edits)

The candidate tests cover: proof happy path incl. short-sha resolution, HOLD regression, subject-only-no-proof, revert precedence, checkpoint validation (header/rev/path/charset), 30m boundary, effort variants, end-to-end positive. Gaps — none of these exist today:
1. **No fixture for F1** (pre-existing live worker defeating the wall) — the single most important missing test.
2. **No fixture for F2** (ref-less revert) — the false-proof hole is untested in either direction.
3. **No multi-round checkpoint fixture** (F4).
4. **No cross-task checkpoint contamination test** (X1) — task A's checkpoint proving task B's ref is currently impossible by construction (refs come from the OWNING task's jotarium field), but no test pins that property.
5. **No `git log main` failure-mode test** — silent blindness unasserted.
6. **No double-run no-mutation assertion** (X17) — read-only property is implicit, never pinned.

All six belong in the post-gate integration test round, not in this draft.
