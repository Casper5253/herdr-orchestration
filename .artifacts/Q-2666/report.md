# Q-2666 — Strengthened reset evidence: actual entry-point replay before product fix

Base: NEW task branch directly from exact origin/main `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7`
— not stacked; base diff contains only `tests/test_q2666_reset_evidence.py` +
`.artifacts/Q-2666/` (verified: no Q-2583/Q-2589 tests inherited). Prior result read
via git show at `fbc01a49`.

## What is strengthened over Q-2583 (valid critique addressed)

1. **Stateful composer lifecycle**: the fake terminal is a real state machine —
   composer empty before typing, observably HOLDS the command once typed, clears
   only on an actual submit. Empty composer can no longer be confused with a
   successful reset: the harness tracks `submissions` — positive proof a command
   was executed — independently of anything the code under test observes.
2. **Success and failure proven independently**: the full success path
   (session rotation → reset-verified, exactly one real submission) passes as a pin,
   separate from every failure case.
3. **POSIX-shim class covered**: the transport swallow (rc 0, nothing typed) is now
   modeled explicitly — the exact failure class the Q-2583 shim could not represent.
4. **Source contract cited** in the test file header: host.py HcHost.send_slash
   staging contract and context.py verification, with line references.

## Exact run status: `2 failed, 5 passed`, pytest exit status 1

### Pins (PASS — success and safe paths, independently proven)

| test | proof |
|------|-------|
| `test_pin_success_reset_verified_with_session_rotation` | full correct path: keys land, composer holds `/new` mid-protocol, submit executes, session rotates, `reset-verified` — exactly one real submission |
| `test_pin_transport_nonzero_exit_is_refused` | nonzero keys exit correctly not accepted; zero submissions; error before verification |
| `test_pin_busy_refusal_before_keys` | non-idle seat refused before any host interaction |
| `test_pin_stale_evidence_verified_escape` | after unverified failure, late session rotation lets the retry verify with zero additional keys — stale-evidence escape safe |
| `test_pin_identity_refusal_for_cloud_seat` | cloud-protected Devin seat refused before any key — identity guard safe |

### Replays (FAIL — smallest failing assertions + necessary observations)

**`test_replay_swallowed_keys_empty_composer_passes_as_accepted`**: transport
swallow — every key exits 0, nothing ever typed, `submissions == []` proven — yet
the acceptance contract reads the empty composer as `staged is False` → ACCEPTED.
Smallest failing assertion: acceptance must require positive evidence the command
was ever staged. **Necessary observation that does not exist in the contract**:
positive staging evidence (composer held the command at some point) or
provider-side reset confirmation.

**`test_replay_submitted_vs_never_landed_indistinguishable`** — the inversion,
proven exactly: in the same harness, **swallowed keys read as `accepted=True`
while typed-but-unsubmitted reads as `accepted=False`**. The contract rewards
total silence over partial evidence: a partial landing (command visibly staged,
enter lost) is correctly refused, but complete silence is accepted. This is the
sharpest form of the Q-2583 confusion — now demonstrated with a lifecycle where
the composer states are not aliased by construction.

## What the code cannot distinguish — summary for the correction design

1. empty-before vs empty-after-successful-submit (composer observable identical)
2. total transport silence vs successful submission (acceptance inverted, proven)
3. MISSING REAL OBSERVATIONS (marked, not invented): whether real OpenCode rotates
   its session id only on first message post-/new; whether Devin panes report any
   rotating provider session at all; hc terminal timing of key delivery vs rc.
   These must be pinned on Windows before the correction relies on them.

## Reproduction

```
.artifacts/cloud-env/Q-2666/bin/python -m pytest tests/test_q2666_reset_evidence.py -q
# 2 failed, 5 passed — exit status 1 (full output: full-run.txt)
```
