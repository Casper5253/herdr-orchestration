# Q-2517 integration readiness Job 1 — conflict map and independence verdict

Static read-only comparison. Candidate `02d38befc60bcb0d9cec84e0321f3105e1d95797` (audit feature), live `1f6b241`, combined Q-2503+Q-2506 scratch tree. No merges, no edits.

## 1. Mechanically verified facts

| Check | Result | Method |
| --- | --- | --- |
| Candidate files changed base→live | **NONE** | `git diff 2f548b9 1f6b241 -- hx/jotarium.py tests/test_jotarium_audit.py` is empty |
| Live commits beyond candidate base | exactly 3: `1f6b241`+`14d9232` (Q-2510 devin-rules), `cc5dc43` (codex keys) | `git log` |
| Candidate patch applies to live | **CLEAN** | `git apply --check` passes (689-line patch, 2 files) |
| Candidate imports | only `hx.ledger`, `hx.spawn`, `hx.usage` — no fly/coordinator/team_stalls coupling | candidate source |
| `hx/checkpoint.py` in combined Q-2503+Q-2506 tree vs live | **IDENTICAL** | direct diff of scratch tree |
| `hx/ledger.py` combined vs live | **no diff** | direct diff |

## 2. Overlapping hunks: zero

The candidate touches `hx/jotarium.py` and `tests/test_jotarium_audit.py` only. Nothing in live-newer commits or the Q-2503/Q-2506 patches touches either file. There is no hunk-level conflict, no textual overlap, and no semantic interference surface: the audit is a read-only analyzer with no shared mutable state.

## 3. Integration dependencies that DO exist (semantic, not textual)

1. **Checkpoint schema contract**: proof resolution depends on `.hx/checkpoints/<id>.md` containing `### committed (base..HEAD)` and `ledger_rev: <n>` headers exactly. `checkpoint.py` is unchanged in the combined tree — the contract survives integration intact. Obligation: any future checkpoint-schema change must preserve both tokens or migrate the audit.
2. **Canonical director role (Q-2503)**: the audit itself never resolves roles — it is a pure reporter. The DIRECTOR consuming audit output will operate under canonical `sol-orch` post-Q-2503, but the audit takes no role input and has no migration obligation.
3. **CLI dispatch**: `hx jotarium audit` is registered in `hx/__main__.py` — live `__main__.py` did change under Q-2503 (coordinator/devin-rules imports; the known hand-splice hunk). The candidate adds a dispatch entry; the splice must carry the `jotarium` registration forward. Since the candidate applies clean to live today and `__main__.py` is not in its diff, the only obligation is ordering: integrate Q-2503's `__main__` changes FIRST, then confirm the jotarium registration survived — it is already IN live, not added by the candidate (the candidate only edited jotarium.py + its tests).
4. **Q-2506 incidents**: zero interaction — audit has no notification path.

## 4. Independence verdict

**The candidate can be applied independently after Q-2503/Q-2506 without weakening the exact proof gate.** Justification: the proof gate's entire evidentiary chain (checkpoint headers, `ledger_rev` equality, git rev-parse resolution, exact full-sha equality) depends on files that are byte-identical across live and the combined tree. Nothing the candidate reads is mutated by either integration.

## 5. Narrow integration probes (post-combined-base, expected results)

| # | Probe | Expected |
| --- | --- | --- |
| 1 | Apply candidate patch to combined base | `git apply --check` clean |
| 2 | `test_jotarium_audit.py` focused run in locked venv | 76/76 pass (as at candidate gate) |
| 3 | End-to-end positive: fixture checkpoint short-sha resolves via real audit path to `proof_close` with full 40-char sha | identical to candidate-gate behavior |
| 4 | HOLD regression: unrelated sha + done task → `review` | unchanged |
| 5 | `hx jotarium audit` CLI smoke on fixture repo under canonical sol-orch roles | dispatch intact, output schema unchanged |
| 6 | Revert-subject precedence over proof | `review` class retained |

No new implementation in any probe — all fixtures already exist in the candidate test file.
