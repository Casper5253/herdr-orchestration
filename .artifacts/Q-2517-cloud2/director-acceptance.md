# Q-2517 integration readiness Job 2 — director operational acceptance protocol

Built from the accepted candidate's exact audit output schema (`hx/jotarium.py` at `02d38be`) and the real tracked Jotarium schema evidence. No live data accessed.

## 1. Audit output contract the director will see

`hx jotarium audit --json` emits `{generated_at, items: [...], groups: {class: [refs]}}`. Each actionable item row carries: `ref`, `class`, `action`, plus class-specific evidence fields. `groups` is the director's small report — one line per class with its refs. There is no automatic XP, payout or status mutation anywhere; the audit is read-only and every closure is manual.

## 2. The three actionable flag classes — synthetic examples and protocol

### Class `proof_close` — verified completion, close it
```json
{"ref": "Q-2411", "class": "proof_close",
 "action": "Commit proof links this item; verify then close",
 "sha": "9f4e…full-40-char…", "subject": "Q-2411 pace baseline store", "date": "2026-12-21"}
```
Evidence chain the director can re-verify: item `jotarium` field names the ref → task done → completion checkpoint `.hx/checkpoints/Q-2411.md` header `# Checkpoint: Q-2411` + `ledger_rev` == current rev → `### committed (base..HEAD)` token resolves via `git rev-parse` to the exact full sha of a landed commit. **Protocol**: spot-check one commit per batch (`git show <sha>`), close item manually, done.

### Class `review` — commit activity without proof, human judgment required
```json
{"ref": "Q-2503", "class": "review",
 "action": "Commit activity names this item without completion proof; review what landed and say what is left",
 "sha": "aa12…", "subject": "revert: Q-2503 partial alias work", "date": "2026-12-22"}
```
Ambiguous-evidence cases that land here BY DESIGN: subject-only matches, red-test commits, partials, reverts (revert overrides proof), identical-subject-different-sha, stale checkpoints (ledger_rev mismatch after any post-close mutation), missing/ambiguous hash tokens. **Protocol**: the director reads the actual commits and decides — the audit deliberately never auto-resolves ambiguity. Expected volume driver: active work-in-progress tasks. No closure without reading.

### Class `stale_followup` — creator sent back, untouched ≥30m
```json
{"ref": "Q-2511", "class": "stale_followup",
 "action": "…follow up…", "untouchedMin": 47}
```
Fires only when the last creator send-back has no coverage evidence (follow-up/child/card/live worker) for ≥30min inclusive boundary. **Protocol**: either respond (creates coverage, flag clears next scan) or explicitly accept the stall. Owner of follow-up: the pod lead who owns the item's lane; owner of manual closure: the director alone.

`effort_default` is the fourth row type (done items with ALL of duration/complexity/impact unestimated — null or schema defaults) — informational, feeds estimation hygiene, never blocks. `missing` lists exact fields.

## 3. Proving the exact live bundle and real creator follow-up WITHOUT real data access now

The proof is replayable entirely on synthetic fixtures because every input seam is injectable:
1. **Bundle identity**: the exact deployed audit behavior is fixed by candidate sha `02d38be` — after integration, `git log` the deployed base and confirm the jotarium diff is byte-identical (`git diff 02d38be <base> -- hx/jotarium.py` empty). That IS proof of the exact bundle — no behavior sampling needed.
2. **Creator follow-up realism**: fixtures already simulate the full state machine — send-back timestamp, coverage kinds, clock injection via `find_unattended(now=…)`. Before rollout, the ONE real-world assumption to verify against production data (post-release, read-only): that real Jotarium items actually carry the `jotarium`-field refs the linker expects — validate by running the audit read-only on live and inspecting `groups` sizes for sanity (huge `review` group = linking broken; empty everything = refs missing).
3. **Ambiguous commit evidence**: the identical-subject-different-sha and short-token fixtures prove the negative space; a pre-rollout probe list below covers the positive space.

## 4. Schema mismatches / input assumptions to verify before rollout

| Assumption in candidate | Verification step pre-rollout |
| --- | --- |
| Checkpoint files named `<task-id>.md` live in `.hx/checkpoints/` with `### committed (base..HEAD)` | confirm on one real completed task in the production repo |
| `ledger_rev` tracks task revision monotonically | compare one real checkpoint's rev vs live task rev |
| Item `duration/complexity/impact` null-or-default semantics match production data distribution | read-only sample of done items: if most legit items are short/normal/normal deliberately, expect effort_default noise — calibration decision for the director, not a code change |
| Creator-only/no-XP marker does not exist | CONFIRMED absent in schema (documented in candidate); if a future schema adds one, audit needs a one-line exclusion — flagged as watch item |
| Effort audit applies only to work-like questType | verify the questType vocabulary in production matches the candidate's exclusion set |

## 5. Step-by-step fixture → expected classification table

| Step | Fixture action | Expected class |
| --- | --- | --- |
| 1 | done task + checkpoint with exact full sha of landed commit | `proof_close` |
| 2 | same but checkpoint sha is 7-char short form | `proof_close` (resolved via rev-parse to full sha in output) |
| 3 | same but landed commit sha differs, subject identical | `review` |
| 4 | proof present but newest matching commit subject says revert | `review` |
| 5 | checkpoint ledger_rev stale by one mutation | `review` |
| 6 | creator send-back 29min ago, no coverage | absent (below wall) |
| 7 | creator send-back exactly 30min ago | `stale_followup` (inclusive) |
| 8 | send-back 47min ago but live worker evidence exists | absent |
| 9 | done work item, all three effort fields null | `effort_default` with `missing: [duration, complexity, impact]` |
| 10 | done item, duration=dayPlus only | absent (one non-default proves estimation) |
| 11 | project-kind done item, all defaults | absent (kind excluded — containers paid by bonus rules) |

## 6. What remains unknown at acceptance time

- Real-world distribution of review-vs-proof ratios (first live read-only run informs, never blocks).
- Whether directors want effort_default in the small report or separate — display decision, no code impact.
- Production checkpoint-rev drift frequency: if tasks mutate post-close often, `review` volume rises — that is CORRECT conservative behavior, not noise.

No live release or creator review performed; protocol is acceptance-ready pending the combined gate.
