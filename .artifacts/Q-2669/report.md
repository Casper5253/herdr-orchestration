# Q-2669 — Minimal offline correction: reset transport acceptance gap

Base: NEW clean branch from exact origin/main `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7`.
Gap demonstrated by Q-2666 exact `56b1edca` (read via git show, not merged). Base
diff contains only this unit: `hx/host.py` (one focused hunk), `tests/test_q2669_reset_acceptance.py`,
`.artifacts/Q-2669/` — no inherited failing tests.

## The correction (minimal, one hunk in `HcHost.send_slash`)

After the command keys are typed and BEFORE the first Enter is ever pressed, the
composer must now observably hold exactly the typed command
(`_staged_command(...) is True`) — positive staging evidence. Otherwise the send
is refused (`return False`). Rationale written at the fix site: an empty composer
before typing and an empty composer after a real submit are the same observable,
so absence alone can never prove acceptance; swallowed keys (exit 0, nothing typed)
must not pass as a successful send. Codex behavior unchanged in substance — its
`_enter_refusal` already demanded exactly this staging; the pre-check now makes it
uniform across kinds. The verification side is untouched: transport acceptance is
NOT equated with a verified provider reset — `Controller.reset` still requires the
new provider session id.

## Red-before / green-after (both runs in artifacts)

- RED (unfixed code): `1 failed, 8 passed` — `test_swallowed_keys_are_not_accepted`
  fails exactly on the demonstrated gap: swallowed keys were accepted, then
  mis-reported as outcome unknown (`red-run.txt`).
- GREEN (corrected): `9 passed` (`green-run.txt`).
- Focused regression: existing `tests/test_context_session_reset.py` — 13 passed,
  unchanged.

## What the tests prove (direct behavior assertions, portable stateful fake host)

Preserved: successful reset verifies end-to-end (exactly one real submission);
devin `/clear` acceptance path; nonzero transport refusal; late rotation verifies
the reservation with zero retyped keys; reset-unknown wedge blocks retype before
keys; busy + cloud-identity refusals before keys; compact/other slash callers
(`/compact` submit) unaffected.

Corrected: transport swallow no longer accepted — refused before any Enter is
pressed; swallowed Enter after verified staging still correctly unverifiable
(zero submissions, error raised).

## Remaining observations explicitly identified (not assumed)

- Real Devin session rotation: unknown — no live success claimed. If Devin panes
  never expose a rotating provider session, the new-session verification cannot
  succeed for them regardless of this fix; pinning that on Windows is prerequisite
  to any further correction.
- Real OpenCode rotation timing (first message after `/new`): unknown, same caveat.
- hc key delivery timing: the pre-Enter staging read uses the existing
  SLASH_ENTER_SETTLE_SECONDS settle; whether that suffices on loaded Windows
  terminals is unmeasured — if reads race, staging evidence may be missed and
  sends refused conservatively (safe direction).
- No policy guesses made; no provider contract assumptions beyond the cited
  composer-staging semantics already embedded in the codebase.
