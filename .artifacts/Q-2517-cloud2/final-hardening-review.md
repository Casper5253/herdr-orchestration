# Q-2517 final hardening — static review of actual changes and remaining limits

Branch `cloud/q2517-proof-hardening-pod2`, code commit `1e9e626` (fast-forward on `7bb3381`). **No tests executed** — canonical venv occupied, reuse/delete/alternate prohibited. Fixtures committed unexecuted; AST parse verified only. No test claims.

## What actually changed (Job 1)

### Creator direction coverage — tightened to bound evidence only
- `live_worker_after` deleted entirely. `send_back_coverage` coverage is now exactly three kinds: revision-bound follow-up item, post-direction child item, post-direction Needs-you card. Session presence/creation/activity timestamps can never suppress `stale_followup`.
- The ordinary in-progress `live_worker` coverage path is untouched, as mandated.
- One pre-existing test contradicted the mandate (`test_a_live_worker_answers_a_send_back`) and was corrected to assert the mandated behavior — the ONLY existing test changed for semantic reasons.
- `datetime.fromtimestamp` overflow/malformed risk eliminated by removal, not guarding.

### Proof-close — reachability + tree-integrity replaces revert-metadata scan
- `reverted_shas` removed. New chain per proof sha: (1) `merge-base --is-ancestor <sha> main` — verified reachability against the existing trusted branch evidence (`main`, same evidence `landed_commits` already uses — no guessed branch); (2) `diff-tree --root --name-status` exact changed paths; (3) per-path comparison `sha:path` vs `main:path` blob equality — modified/added must be byte-identical, deletions must stay absent, rename sources must stay absent with targets identical; (4) ANY changed path, empty/unreadable diff, ambiguous evidence or git error excludes the sha. Global git unavailability → `validated=None` → degraded, zero closures, surfaced in the existing top-level `degraded` output.
- `_proof_for` semantics: proof = sha in checkpoint proof set AND in validated set; `validated=None` never closes. Subject/object-existence alone never closes — unchanged invariant, now stronger.
- Subsumes the earlier revert scan: manual reverts (no metadata, no ref token) change the paths → sha excluded — the original F2 hole closed by construction rather than heuristics.

## Fixtures added first (unexecuted)

8 new finals: unbound new session never suppresses; timestamp-less presence never suppresses; old direction flags at wall with correct untouchedMin; revision-bound follow-up still covers (preservation); validated-membership required; manual-revert-not-validated; malformed/missing scan degraded; cross-ref leak impossible with validation. One existing test corrected per mandate; happy-path and audit-level pins moved to the new seam (`verify_proof_trees` monkeypatched to echo input — deterministic).

## Remaining limits — honestly final

1. **Strictness cost**: ANY later modification to a proof commit's paths — including legitimate follow-up polish — downgrades proof_close to review. Accepted per brief ("conservative downgrade acceptable"); directors should expect most aged proofs to read review. This is the price of closing F2 by construction.
2. Merge commits as proof commits yield empty/unusual diff-tree shapes → excluded (incomplete evidence). Proof commits are expected to be ordinary work commits; merge-shape proofs degrade to review.
3. `main` remains the hardcoded trusted branch (same evidence as landed scan; no new guessing introduced). Non-main repos degrade to zero closures — now at least surfaced via `degraded` rather than silent.
4. Reverts that perfectly restore byte-identical content are indistinguishable from never-reverted — philosophically correct outcome (the work IS present), noted for the director.
5. Unexecuted fixtures — semantic verification pending a compliant environment.

## Precise local focused commands and expected results

```sh
# on a machine where .artifacts/cloud-env/Q-2517 does NOT exist:
locked_python="$HOME/.pyenv/versions/3.11.18/bin/python3.11"
test -x "$locked_python" && test "$("$locked_python" --version)" = "Python 3.11.18"
printf '%s  %s\n' 6f6d8c1be1458954ab89199955644ccd810ec5c4e1dd107e69a90626598fde3b requirements-test.txt | sha256sum -c -
"$locked_python" -m venv --without-pip .artifacts/cloud-env/Q-2517
"$locked_python" -m pip --isolated --python .artifacts/cloud-env/Q-2517/bin/python install \
  --no-deps --only-binary=:all: --disable-pip-version-check --no-input -r requirements-test.txt
.artifacts/cloud-env/Q-2517/bin/python -m pytest tests/test_jotarium_audit.py -q
.artifacts/cloud-env/Q-2517/bin/python -m pytest tests/test_next.py tests/test_balance.py tests/test_checkpoint.py -q
.artifacts/cloud-env/Q-2517/bin/python -m hx.cloud_env capture --task-id Q-2517
```

Expected: `test_jotarium_audit.py` all-pass (82 tests: prior 76 + 8 new − 1 rewritten + 1 rewritten = net count unverified until run — treat count as approximate); neighbors unchanged-pass; proof commit equals final candidate commit. Any failure in the 8 new fixtures most likely indicates fixture-construction defects (unexecuted), not necessarily logic defects — triage before assuming either.

Full local four-part gate and director review remain mandatory before activation. No further corrections beyond this round.
