# Q-2517 proof hardening Job 2 — static review of changes against all six findings

Commit `4bfe166cf01ac89a6646cc9511b4e16f63dd13d5` on `cloud/q2517-proof-hardening-pod2`. **No tests were run**: the canonical `.artifacts/cloud-env/Q-2517` venv pre-exists on this machine and policy prohibits deletion, reuse or alternate setup — the fixtures are committed UNEXECUTED. No new test evidence is claimed; the only executable proof remains the original `02d38be` gate (76/76) whose blobs this branch's base shares but whose test file has since changed.

## Finding-by-finding verdict

| Finding | Status | Evidence |
| --- | --- | --- |
| F1 live-worker not time-bound | **FIXED** | `live_worker_after` (new) requires a parseable timestamp strictly after the direction instant — `created_ms` (epoch ms, the field host members actually carry) or ISO activity fields. Timestamp-less or pre-direction members yield no coverage → `stale_followup` fires. The fail direction is correct: creator direction surfaces. The unrelated in_progress-path use of `live_worker` (item coverage, no direction instant) is deliberately unchanged. |
| F2 ref-less revert invisibility | **FIXED within window** | `reverted_shas` scans `git log main` bodies for exact `This reverts commit <sha>` lines — git's own immutable metadata, never message interpretation. `_proof_for` now requires an explicit scan outcome: sha in reverted set → never closes; scan `None` (missing/unreliable history) → degraded, NO closure for anything. Wire-level: `audit()` adds a top-level `degraded` list surfacing exactly this. Fail-closed throughout. |
| F3 object-existence vs reachability | **UNCHANGED — still open** | Not required by this correction round (F1/F2 scope). The landed-log conjunction already prevents independent exploit. Hardening (`--is-ancestor`) remains an integration option. |
| F4 multi-round checkpoints | **UNCHANGED — open** | Out of scope, conservative direction, documented for integration. |
| F5 hardcoded main/14d window | **PARTIALLY IMPROVED** | The revert scan inherits the same `main`+14d window — consistent evidence horizon. Failure of the scan now surfaces via `degraded` instead of pure silence, but the landed-scan blindness itself is unchanged and still fail-invisible. |
| F6 revision-unbound follow-up | **UNCHANGED — open** | Pre-rollout verification item, documented. |

## Preservation check against the previous proof

- Normal proof-backed path preserved: `reverted=set()` (clean scan) + valid proof chain → `proof_close` with `LANDED_ACTION` unchanged; the happy-path fixture pins this explicitly.
- All existing negative cases (HOLD, subject-only, cross-ref, revert-in-subject, stale rev) remain review or stronger — degraded default can only tighten, never loosen.
- No mutations introduced: scan is read-only git log; coverage logic reads inputs only.
- Existing actions (`LANDED_ACTION`/`REVIEW_ACTION`/`SEND_BACK_ACTION`) untouched.

## Remaining limitations stated honestly

1. Revert scan window is 14 days like the landed scan: a proof commit landed inside the window but reverted by a commit outside it (rare ordering) escapes detection. Direction: false proof-close — accepted residual, stays in the director protocol (spot-check per batch).
2. Manual reverts without `git revert` metadata and without a ref in subject remain invisible — same mitigation.
3. `created_ms` as post-direction evidence proves session RENEWAL, not attention: a worker whose session restarted after the send-back counts as coverage even if it never read the direction. Strongest cheap evidence in the schema; anything stricter needs activity timestamps the schema may not carry — director decision open.
4. Unexecuted fixtures: seven new tests unverified; AST parse passed but semantic verification awaits a compliant environment.

## Exact local focused commands (for the compliant gate machine)

```sh
locked_python="$HOME/.pyenv/versions/3.11.18/bin/python3.11"
# … policy chain verbatim from the brief …
.artifacts/cloud-env/Q-2517/bin/python -m pytest tests/test_jotarium_audit.py -q
.artifacts/cloud-env/Q-2517/bin/python -m pytest tests/test_next.py tests/test_balance.py tests/test_checkpoint.py -q
.artifacts/cloud-env/Q-2517/bin/python -m hx.cloud_env capture --task-id Q-2517
```

## Acceptance criteria for the gate

1. `test_jotarium_audit.py` — all pass including the 7 new F1/F2 fixtures (expected count 83, unverified until run).
2. Neighbor files (next/balance/checkpoint) unchanged-pass.
3. cloud-env proof commit equals the final candidate commit.
4. Director review of F1's evidence-semantics decision (created_ms) before activation.

Full four-part local gate and director review remain mandatory before any activation.
