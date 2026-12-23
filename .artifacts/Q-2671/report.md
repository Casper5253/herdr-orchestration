# Q-2671 — hardened reset-only staging: complete reads + controller reset intent

Base: exact main `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7` via reused Q-2670
candidate `991bd67b96e9f1bf4b730a8a119f74fa895842e8` (own branch
`cloud/q2671-reset-strict`). Brief commit `1904593781d852ef042ac9bc77b6c95c53ce84fd`.

## Gate gaps closed

1. **`HcHost._staged_command` ignored read returncode and `complete` flag.**
   Partial or nonzero JSON could still parse with the command visible and
   authorize Enter — or, post-Enter, a truncated screen could read as an empty
   composer and pass as acceptance. Hardened: any nonzero read exit, non-dict
   payload, or `complete` other than `True` is no evidence at all (None) —
   never a reason to press Enter, never proof of acceptance. This applies
   uniformly before Enter, after Enter, and before retry/acceptance, for every
   provider kind. Codex's `_enter_refusal` already enforced exactly this and
   is unchanged.

2. **Strictness inferred from reloaded global policy membership.**
   `_send_slash` no longer reloads `usage.load_policy()` nor matches command
   strings. The Controller's reset path marks exactly its own send through a
   thread-local `_RESET_INTENT` for the one `_send_slash` call it makes;
   strictness is the operation property of that send. Consequences, each
   pinned by a focused test:
   - a policy override using a custom reset command string cannot bypass
     strictness (`test_policy_override_cannot_bypass_strictness`),
   - a collision — configured reset command literally `/compact` — never makes
     compaction strict; only the controller's reset send is
     (`test_reset_command_colliding_with_compact_never_makes_compaction_strict`),
   - the 2-arg seam signature is unchanged; every existing test double across
     the suite is untouched.

3. **HerdrHost lacks composer evidence.** Now fails closed: `require_staging`
   refuses before anything is sent (`test_herdr_host_fails_closed_for_strict_reset`
   asserts zero subprocess calls). Limitation, stated explicitly: `herdr agent
   prompt` is a single-shot transport with no staging phase, so a strict reset
   can never be proven on a HerdrHost seat — the refusal says nothing about
   provider acceptance either way, and no provider acceptance is claimed.

## Test evidence (locked venv, Python 3.11.18)

- `tests/test_host_tools.py` + `tests/test_context_session_reset.py` +
  `tests/test_q2670_reset_staging.py`: **76 passed** (existing tests unchanged)
- context/compaction regression: test_context, test_compaction_admission,
  test_compaction_recheck, test_context_devin, test_context_watch: **212 passed**
- new Q-2671 focused tests: incomplete read never authorizes Enter (no Enter
  keypress observed at all), nonzero read likewise, partial post-submit read
  cannot prove acceptance even when the submit really happened, override/collision
  intent tests, HerdrHost fail-closed: all pass.

## Remaining observations

- Real Devin/OpenCode session rotation still unknown — no live success claimed.
- hc key/read timing on loaded terminals unmeasured; races refuse conservatively.
- Pre-existing non-reset behavior unchanged by design: non-strict slash callers
  still decide acceptance post-Enter (documented main behavior).

Scope: `hx/host.py`, `hx/context.py`, `tests/test_q2670_reset_staging.py`,
`.artifacts/Q-2671/` only. No real panes/resets, no browser, no full suite,
no installs beyond the mandated locked venv, no unrelated edits.
