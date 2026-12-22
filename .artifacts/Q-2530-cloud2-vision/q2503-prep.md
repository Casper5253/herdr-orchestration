# Q-2503 — read-only test preparation (prep only, no verification)

Branch: `cloud/q2530-vision-pod2`. Prepared at base `4fd70044d2fa3dc484c1433e739d7e7686edf91f` — **available in this repository** (it is the direct parent of accepted base `2f548b9b`; the fly system is identical at both). No external fetch beyond the approved Herdr repository was used.

## Verification status (required statement)

**The Q-2503 candidate is local uncommitted work on Sol2's machine: exact candidate verification is BLOCKED. Nothing here is a PASS claim.** No `cloud/brief-q2503` ref exists on the approved remote (`git fetch` of `refs/heads/cloud/brief-q2503` returns "couldn't find remote ref"), and no file at either base mentions Q-2503. The words "alias"/"expiry" do not appear anywhere in `hx/fly.py`, `hx/team_structure.py` or `hx/host.py` at base — so the exact semantics of what Q-2503 introduces cannot be confirmed from source. The test matrix below is therefore a proposal against the *current* system, structured around the brief's three named concerns (old aliases, expiry, non-flying preservation); where intent is inferred rather than evidenced, it is marked INFERRED.

## System under test at base (inventory)

`hx/fly.py` (1372 lines) — exclusive ownership of the v1 OpenCode "flying seat", shared between pods:

- **State**: per-team JSONL event log `fly-<team>.jsonl` in the team state dir (`_location`, L38-41), every mutation under `ledger.LeaseLock` on a sibling `.lock` file; appends are fsynced (`_append`, L289-294).
- **Actions**: `allocate` (lead/astra-only, pod1|pod2, requires verified session evidence and optional notice proof), `claim` (allocated Sol claims the seat itself), `release` (+ `release_with_notice`, inbox routing to a lead), `status`, `inbox` (lead reads release notices), `recover` (`--recover-inbox` file-claim recovery), plus notice lifecycle pseudo-actions `<kind>-notice-intent/-unsent/-delivered/-uncertain`.
- **Legacy aliases already present**: `_ACTIONS` retains the Q-2013 names `release-notify-claim`, `release-notified`, `release-notify-failed` explicitly "so an existing log remains readable… legacy uncertain state, never positive proof" (L16-21). This is the established pattern any new "old alias" handling must follow.
- **Ownership identity**: holder + terminal + session triple (`is_holder`, L281-286); allocation binding pod/allocator identity/`release_mode` (`_allocation_fields`, L229-243); conflicting allocation bindings are hard errors (`_ownership`, L261-264).
- **Release modes**: `normal` vs `file` (`_explicit_release_mode`, L44-50); mode pinned per allocation lifecycle, changing it requires release + fresh allocate.
- **No expiry concept exists at base**: nothing in the log, status, or validation is time-aware beyond ordering; staleness appears only as binding evidence checks in recovery (L1053) and a lifecycle-stale refusal in outcome recording (L1280). INFERRED: Q-2503 adds time-based expiry of something — most plausibly claims, allocations, or notice intents.

## Existing test coverage (regression baseline / golden)

| File | tests | covers |
|---|---|---|
| `tests/test_q2013.py` | 21 | legacy release-notify actions, notice state machine |
| `tests/test_q2002_scope_correction1/2/3.py` | 16/9/6 | scope corrections on fly claims |
| `tests/test_q2043.py`, `test_q2045.py`, `test_q2100.py` | 21/10/15 | allocation/claim/release lifecycle, identity binding |
| `tests/test_q2372_file_release.py`, `test_q2377_file_release.py` | 14/14 | file-only release mode |
| `tests/test_q2411_recover.py` | 12 | file-claim recovery |
| `tests/test_q2446_orphaned_claim.py` | 15 | orphaned claim recovery |
| `tests/test_release_inbox.py` | 5 | lead release inbox |
| `tests/test_team_structure_v1.py` | — | v1 roster preconditions |

Entry points for integration tests: `fly.command(action, task, …)` (L1168) is the CLI-equivalent seam; `allocate`/`change`/`release_with_notice`/`status` are the library seams. All existing tests are synthetic — fake host members, tmp-path state dirs, injected notifier/proof verifier; no live host needed. `_now()` (L296-297) is the single clock seam — an expiry feature can only be tested deterministically if it reads time through this or a similar injectable seam; **a candidate that reads wall-clock time inline is untestable in the existing style and that itself is a finding**.

## Proposed synthetic integration test cases for the Q-2503 candidate

INFERRED throughout — confirm against the actual candidate diff before use.

**A. Old aliases (backwards compatibility)**
1. A log written entirely with pre-change action/field names still parses and yields identical `status()`/ownership output as before the change — byte-identical ownership dicts on a fixed recorded fixture log. (Mirrors the Q-2013 legacy-action contract.)
2. An alias-mapped old action is never treated as *positive* proof of a current state: aliased historical entries inform but do not authorize retry/claim, matching the existing "legacy uncertain state, never positive proof" rule.
3. Mixed log: old-format events followed by new-format events for the same lifecycle — ownership resolves to the new-format truth without a conflicting-binding error.
4. Nonexistent/garbage alias entries are ignored or hard-error exactly as undocumented actions are treated at base — no silent promotion.

**B. Expiry**
5. Unexpired claim/allocation at exact boundary minus epsilon: behaves as today (holder retained).
6. At the exact expiry boundary: assert which side is inclusive — pin it with a dedicated test either way.
7. Expired claim: `status()` reports the seat available; a fresh allocate/claim succeeds without manual release; the expired holder's release afterwards is a no-op or explicit error, never a double-release of the new lifecycle.
8. Expired pending notice intent: outcome recording refuses with the existing stale-lifecycle error or the new expiry-specific one — assert which, exactly.
9. Clock seam: every expiry test injects time through the seam; a test that the production path never reads wall-clock directly (e.g. monkeypatching `_now` and showing full control) — FAILS on a candidate with inline time reads.
10. Events arriving out of order across the expiry boundary (delayed notice outcome for an already-expired intent) leave the log consistent — no resurrection of an expired allocation.

**C. Preservation of non-flying behavior**
11. Roster without v1 seats: `hx fly` refuses with the same error as at base (`test_team_structure_v1` fixtures).
12. Non-flying seats (claude/codex/devin) and non-flying actions: untouched code paths — golden-run the full existing fly test files above as the regression baseline; all must pass unmodified. Any needed modification to a pre-existing test is itself a red flag requiring explicit justification.
13. A team state dir with no fly log at all: behavior identical to base (seat available, no phantom allocation).
14. `hx say` pace-hold and ledger paths that import fly but never claim: unaffected — spot test that importing and calling `release_route`/`status` on a foreign-team member still returns None/error exactly as at base.

## What I did not do

No tests written (prep only), no tests run, no installs, no merge, no live anything. The candidate diff is invisible to this worker; every case above must be re-scoped against the real diff once Sol2 publishes it.
