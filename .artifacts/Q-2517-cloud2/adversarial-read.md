# Q-2517 director-check Job 1 — independent adversarial source read of exact draft `d3d0a31`

Static read only; no code edits, no test claims. Prior proof covers `02d38be` blobs only. Line refs are to `hx/jotarium.py` at the draft commit. Verdicts: DEFECT (wrong output on realistic input), GAP (spec-letter met, wall weakened), LIMITATION (documented behavior the director must know).

## F1 — DEFECT: live-worker coverage is not time-bound — creator direction can be permanently missed

`send_back_coverage` (L274-287): the first three coverage kinds (`_follow_up_after` L232, `_child_after` L245, `_new_card_after` L258) all correctly require creation `>= review["instant"]`. The final fallback `live_worker(item.get("assignee"), live)` (L286) has NO time binding — it is current-state evidence. Minimal fake: item rejected by creator at T0; assignee's worker continuously live since T0−2h, never addresses the rejection; no follow-up/child/card ever created. At T0+30m and forever, the item NEVER flags `stale_followup`. The 30-minute wall is dead for exactly the long-lived-worker items it exists for. Matches the spec's letter (live worker listed as coverage, no time qualifier) but defeats the Q-2517 goal — director decision needed: bind worker evidence to post-send-back activity, or accept permanent coverage by policy.

## F2 — DEFECT (narrow, worst direction): revert invisible when the reverting subject omits the ref

`landed_commits` (L680+) scans `git log main` newest-first; `landed_by_ref` keeps the NEWEST commit per ref via `setdefault` (L519-527) — ordering correct. Revert detection `_REVERT_SUBJECT` inspects only that representative commit (L556-557). Hole: proof commit `9f4e…` "Q-100 pace gate" in checkpoint; later `aa11…` "Revert broken pace gate" reverts it without the `Q-\d+` token in subject — the revert never enters the ref's set, representative stays the proof commit → `proof_close` on reverted work. False-positive closure evidence is the worst direction for this audit. Honest integration options: keep director spot-check mandatory (already protocol), or add file-overlap revert heuristic at integration — out of scope for the pure draft.

## F3 — LIMITATION with hardening option: object-existence is not reachability

`git_commit_resolver` (L390-413) `rev-parse --verify <sha>^{commit}` proves object existence, never mainline reachability. Not independently exploitable — the commit must also appear in `git log main` to create the row — but proof strictly means "checkpoint named this object", not "this object is landed". One-line hardening (`git merge-base --is-ancestor`) available at integration.

## F4 — GAP: multi-round checkpoints lose later commits

`_committed_section` (L370) `lines.index` reads the FIRST `### committed (base..HEAD)` header only. Reopened/redone tasks with appended later rounds yield proof only from round one → false `review` for legitimate rework. Conservative direction; trivial fix (concatenate sections) at integration.

## F5 — LIMITATION: hardcoded `main` and 14-day window are fail-invisible

`git log main --since=14.days` (L684). Non-`main` default branch → EMPTY landed silently, entire proof_close/review class absent with no error. Work landed >14d ago invisible → long-open items never close-proofed. Both should surface as explicit degraded output at integration.

## F6 — LIMITATION: revision-unbound follow-up coverage

`_follow_up_after` (L224-243): when the review event revision is None, the equality check is skipped — any post-instant follow-up counts, even one answering superseded direction. Under-flags mildly. Verify revision presence in production schema pre-rollout.

## Verified sound — no defect

- Rejection persists until new acceptance; card answers cannot clear rejections (L185-200).
- 30m boundary inclusive (`>=`, L543) — matches spec exactly.
- Effort: all-three-missing rule, kind exclusion for containers, default-equality — as accepted in correction rounds; `not item.get(field)` safe for enum-string schema.
- Rev-staleness invalidation (L444-449) — sound, conservative.
- Outstanding send-back skips landed/effort evaluation (`continue` L551) — correct: creator direction dominates closure bookkeeping.
- Naive timestamps assumed UTC (L168) — schema emits Z UTC; marginal.

## Operational ordering requirement

Proof validity requires the completion checkpoint written after the final ledger mutation (rev equality). Any post-close task mutation — even cosmetic — stales the proof permanently. Director protocol rule: never mutate a done task; annotate elsewhere.
