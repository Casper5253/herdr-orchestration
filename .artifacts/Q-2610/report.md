# Q-2583 offline replay — 23 Dec `hx reset` failed 7/7

Source: `origin/main` exact `9445803705605a516f0460981d3015f457830887`, files
`hx/context.py` (1460+ lines), `hx/host.py` (1755), `hx/ledger.py`, `hx/__main__.py`.
Fixture: `fixture-reset-replay.json` (same directory). Scope honored: read-only
inspection, no implementation, no real panes, no installs, no Windows emulation.

## Root causes — one per provider, all three confirmed structural in source

### 1. Codex "not configured" — missing default entry, fails before any key

`RESET_COMMANDS = {"opencode": "/new", "devin": "/clear", "claude": "/clear"}`
(context.py:46). `_reset_command` (context.py:523–527) falls back to
`policy.context.reset_commands`, then raises
`no reset command is configured for codex` (context.py:1162–1165) — before the
lease reservation and before a single key is typed. The manual fix (`/new`,
enter, enter) proves codex resets fine; the two-enter staging it needs is
already implemented in `host.send_slash` (host.py:1536–1553). This is a
defaults/config gap, not a technical blocker. Note the error message itself
already tells the operator the manual fallback including `hx boundary <name>
--reset-sent` — the design anticipated the gap but shipped it anyway.

### 2. Devin "keys not accepted" — verification failure indistinguishable from transport failure

`reset` sends via `_send_slash` → `host.send_slash` (host.py:1510–1553). For
non-codex kinds: type keys, Enter, settle, then `_staged_command`
(host.py:1597–1625) must verify the composer. That verifier returns `None` —
"no evidence at all" — unless the pane state is in `SETTLED` **and**
`_composer_text(text, kind)` identifies a composer by fixed position. Any
`hc keys` nonzero exit, or a None/False verification, collapses into the same
`accepted=False` → `host did not accept the reset keys` (context.py:1224–1226)
— exactly the incident wording. The manual `/clear`+enter succeeding shows the
keys themselves work; what fails is the guarded evidence chain. Two distinct
hypotheses (fixture B1/B2) must be separated on Windows: transport failure vs
composer-identification failure on Devin's web-like input surface.

### 3. OpenCode "outcome unknown" — verification unsatisfiable by design

After accepted keys, `reset` polls up to `verification_timeout_seconds`
(default 10) for a **new provider session id** (context.py:1228–1241) and
raises `reset keys went out but no new provider session was observed; outcome
unknown` otherwise. But the same file documents — in
`clear_verified_reset_hold`'s docstring (context.py:174–176) — that **OpenCode
keeps the pre-reset session id until its first message**. An idle worker sends
no message; the demanded proof cannot arrive. The reset can fully succeed and
still be reported "outcome unknown". Additionally the manual recovery needed
**Escape first** — composer-state cancellation the reset path never performs
(`escape` appears nowhere in the reset/send path; verified by grep).

### 4. The 7/7 multiplier — the wedge

Every unverified failure leaves `sessions["reset:<name>"]` in state
`reset-unknown` (context.py:1221–1224 and 1244–1251). The next reset for that
seat is blocked inside the leases lock: `a reset for <name> is still
unverified; its reservation blocks another send` (context.py:1187–1192). One
bad evening therefore wedges every seat for every subsequent attempt — the
failure count compounds across retries, not just seats.

### 5. There is no `reset --all`

`hx/__main__.py` (lines 306–310) defines `reset` with exactly one `agent`
positional. No batch driver exists at this commit; the 7/7 tally is per-seat
invocation. The test plan below treats batch-summary behavior as a
specification gap to pin, not existing behavior.

## Expected behavior (specification for the fix, not implementation)

1. Codex default entry `"codex": "/new"` in `RESET_COMMANDS` or shipped policy,
   relying on the existing codex two-enter staging in `send_slash`.
2. Transport failure vs verification failure must produce distinct outcomes;
   a keys-accepted-but-unproven reset must not wedge the seat the same way a
   never-sent one does.
3. OpenCode verification must accept the proof shape the codebase itself
   documents — accepted keys + idle pane + reset record — rather than only a
   session-id flip that cannot happen before the first message.
4. Composer-state cancellation (Escape) must precede typing when the screen
   shows pending input, at least for opencode.
5. A wedge escape hatch: an operator-verified path to clear `reset-unknown`
   without waiting for a session that cannot appear.
6. Any future batch reset must report a per-seat summary table (seat, provider,
   outcome category, refusal reason) — never a bare count.

## Focused test plan (Windows builder reproduces; offline-derived)

| # | Dimension | Setup | Expected evidence |
|---|---|---|---|
| 1 | idle empty, codex | idle codex pane, empty composer, policy without codex entry | today: ValueError before keys; after fix: `/new` typed, two enters staged per send_slash, new session verified |
| 2 | idle empty, devin | idle local devin builder | separate the B1/B2 hypotheses: log whether `hc keys` exited nonzero (transport) vs `_staged_command` returned None (verification). Pin what Devin's composer looks like in `hc read --json` |
| 3 | idle empty, opencode | idle opencode pane, empty composer | keys accepted; document whether the session id flips at `/new`, at first message, or never — the verification redesign depends on this fact |
| 4 | busy pane | seat mid-turn | reset must refuse at the READY check (context.py:1159-1160) without touching keys; confirm no key stream starts |
| 5 | stale screen | pane with partial scrollback/incomplete read, or content below codex status line | `_enter_refusal` produces SendNotAttempted with the specific reason; confirm the reason strings are distinguishable in the error surface |
| 6 | identity | role alias (`sol2` vs `dev-sol2`), wrong-team name, cloud seats | alias resolves before keying state (context.py:529-537); cloud seats refused by design (context.py:580-604) with the lead-owned recovery message; count them separately in any tally |
| 7 | verification | opencode reset that worked but session id unchanged | documents the unsatisfiable proof; after fix, accepted+idle+record clears |
| 8 | wedge | force one unverified failure, retry reset same seat | reproduce `reservation blocks another send`; verify the escape hatch clears it |
| 9 | batch summary | drive reset across all v1 seats | per-seat outcome table: configured/not-configured, refused-cloud, transport-failed, verification-failed, verified — never a bare 7/7 |

## Replay limits (explicit)

- Nothing executed: no PowerShell, hc, herdr, or providers on this VM. The
  fixture encodes source-derived control flow plus labeled hypotheses; screen
  mocks are illustrative, not observed behavior.
- Real provider facts that MUST be pinned on Windows before the fix: whether
  OpenCode's session id ever flips at `/new` without a message; what Devin's
  composer region looks like to `hc read`; whether Devin accepts `/clear` as
  typed keys at all or only through its own input focus; codex `/new` menu
  staging behavior on the current version.
- Whether the incident's devin seats were local builders or cloud seats
  matters: cloud seats are refused by design (a correct refusal, not a bug).
  The tally breakdown in the incident report does not say.
