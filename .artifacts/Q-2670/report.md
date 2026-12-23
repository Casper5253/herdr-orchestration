# Q-2670 — Reset-specific staging correction (Q-2669 gate regression fixed)

Base: NEW clean branch from exact main `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7`.
Q-2669 `bedbb249` read via git show, not merged. Base diff contains only this unit:
`hx/host.py` (opt-in kwarg), `hx/context.py` (seam-internal reset keying),
`tests/test_q2670_reset_staging.py`, `.artifacts/Q-2670/`.

## The Q-2669 gate regression — reproduced exactly

Applying the Q-2669 hunk on clean main: **`15 failed, 32 passed`** in
`tests/test_host_tools.py` (`gate-red-q2669-patch.txt`). Root causes as briefed:
the unconditional precheck hit every caller, changed Codex `SendNotAttempted`
ordering, and contradicted the documented non-Codex compact key-ordering contract
(Q-919 finding 4: type, Enter, then verify — no settle between keys).

## The corrected design — smallest reset-specific correction

1. `HcHost.send_slash(..., *, require_staging=False)` — opt-in keyword only;
   default path byte-for-byte the proven ordering. The opt-in precheck applies to
   non-Codex kinds (Codex already proves staging through `_enter_refusal`, which
   keeps its complete-screen safety and no-Enter-on-uncertain-screens exactly).
2. `_send_slash(member, command)` — **signature unchanged** (existing test doubles
   patch this two-arg seam throughout the suite). Inside the real implementation,
   `require_staging=True` is passed only when the command belongs to the
   configured reset command set (`policy.context.reset_commands` or RESET_COMMANDS
   values). `/compact` never matches — compact callers preserved exactly.
3. `HerdrHost.send_slash` accepts the kwarg for interface parity; that host has no
   composer access — positive staging is unenforceable there, documented as a
   remaining observation.

## Test evidence — all green, existing tests unchanged

- `tests/test_host_tools.py` + `tests/test_context_session_reset.py`: **60 passed**
  (gate fully restored; the 15 reproduction failures gone)
- `tests/test_context.py` + `test_compaction_admission.py` + `test_compaction_recheck.py`:
  **108 passed** (compact callers bit-exact)
- `tests/test_q2670_reset_staging.py` (ported Q-2669 regression, direct behavior
  assertions): **10 passed** — swallowed keys refused for `/new`; swallowed-Enter
  unverifiable; success path, devin acceptance, nonzero transport, late rotation
  without retyping, reset-unknown wedge, busy/identity refusal all preserved; NEW
  seam-level pin: on the same terminal `/compact` acceptance behavior is unchanged
  from main while `/new` is refused — caller preservation proven behaviorally.

## Remaining observations (not assumed)

- HerdrHost (`herdr agent prompt`) transport has no composer access — staging
  unenforceable on that host; acceptance there stays transport-level.
- Real Devin/OpenCode session rotation unknown — no live success claimed.
- hc key timing on loaded Windows terminals unmeasured — conservative refusal is
  the safe direction.
