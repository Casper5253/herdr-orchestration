# Q-2712 — reset launcher proof parsing and close outcomes source audit

Base: exact `bc65b0aeedc90f031de90890deba66b7c84322b8` (sol2/q2684-seat-free), brief `5a2deba81f63040dfaa69073f64955fabf9f3d21`. Read-only audit of the PowerShell adapter in `team/Start-HerdrAppTeam.ps1` (1374 lines at base). Line anchors exact. No product edits, no tests run, no live host. Astra Q-2704 owns correction.

## P1 — proof-critical issues

**1. Wait-ResetProof never validates the session (ps1:719-748).** The proof requires only `Free`, matching address, nonempty pid ≠ old pid (`if ($check.Free -and $check.Address -ceq $Address -and $check.Pid -and ($Info.OldPid -eq '' -or $check.Pid -cne $Info.OldPid))`, :723-725). Session is captured into the outcome but never gated: an **empty** session passes, and a session **identical to the old one** passes. Counterexample: provider resumes or fails to rotate — outcome prints `session=<old>` or `session=pending` as if proven. For a context-reset proof, same-session must at minimum be a named, per-provider decision; empty session must fail.

**2. OldPid empty bypass (ps1:724).** `($Info.OldPid -eq '' -or …)` — when the first Get-SeatFree read yields empty pid (product prints `pid: null` per Q-2710 probe 4-class holes), the entire freshness check is bypassed: the old, never-replaced process satisfies "proof". The bypass exists because empty input is possible, but the adapter treats it as absence-of-requirement instead of absence-of-proof.

**3. Wait-ResetClosed treats a missing/null terminals list as proof of closure (ps1:709-714).** `@($listing.terminals | Where-Object { $_.address -eq $Address })` — if `hc ls` exits 0 but the JSON lacks `terminals` or it is null (schema drift, hc regression), `$found.Count -eq 0` → **return $true** — the launcher relaunches while the old window is alive: two live windows, one role. Counterexample exact: `hc ls --json` prints `{"terminals": null}` or `{}` with exit 0. Closure proof must require a well-formed listing (array present) AND the address absent-or-finished within it.

**4. `2>&1` merge corrupts the close-listing parse (ps1:705).** `$out = & $hostTools.hc ls --json 2>&1 | Out-String` — any stderr line (warning, deprecation, lock contention notice) is merged into stdout, `ConvertFrom-Json` throws, the bare `catch {}` swallows it, and the loop runs to timeout: outcome `unclear … window did not close` — misdiagnoses an unreadable-listing infrastructure failure as a seat state. (Compare Invoke-Planned :222-238, which separates rows by type — the close-wait does not reuse it.)

## P2 — coercion and outcome-text issues

**5. Get-SeatFree string coercion launders type evidence (ps1:686-690).** `[string]$data.pid` turns JSON `0` into `'0'` — a nonempty, truthy PowerShell string — so downstream `-not $check.Pid` cannot distinguish pid 0 from a real process; JSON null and JSON 0 collapse differently than the product intends. Neither layer defends against the Q-2710 product holes (pid 0, missing session, missing created_ms all pass `free:true`): the adapter amplifies rather than contains them because it never validates nonempty address/pid/session when `free` is true.

**6. Outcome text asserts more than was proven (ps1:803-807).** The `reset` line prints `composer=empty status=… lease=none` verbatim — claims inherited entirely from the product's `free` verdict, which Q-2710 measured as incorrectly accepting seven hostile classes. And `session=pending` (:805) when the session is empty is wrong wording: the proof has already terminated — nothing is pending; the session is absent.

**7. `missing` conflates absence with unproven (ps1:774-781).** A healthy new window that fails proof is reported `missing $role ($($proof.Reason))` — operationally the opposite of absent. An operator trusting the text may kill or abandon a healthy seat. Unclear-vs-missing needs a third outcome or precise reason taxonomy.

**8. No window-generation anchoring anywhere (adapter-wide).** Address string equality is the only window identity in both Wait-ResetClosed and Wait-ResetProof. If hc recycles the address within the proof window, `-ceq` passes for a different window; since the product JSON carries no `created_ms` either (Q-2710 probe 3), neither layer can detect it. Counterexample: kill t12, hc hands t12 to an unrelated new terminal whose pid happens to differ — accepted as the reset proof.

## P3 — lesser

**9.** Get-SeatFree `2>$null` (ps1:659) discards exactly the stderr that would explain unparseable/absent output; every failure collapses to `cannot read seat`.
**10.** The second-read revalidation (ps1:859-868) guards races only: two consistent-but-wrong reads (deterministic product defect) pass — informational, inherited from any single-source design.

## What is already correct (do not regress)

- Invoke-Planned (:241-246) DOES throw on nonzero native exit with redacted output — the `hc kill` nonzero path correctly becomes `unclear … kill failed`, verified by existing test.
- Double seat-free read with equality revalidation before kill (:859-868).
- `$data.free -eq $true` strict boolean compare plus exit-code AND (ps1:693): exit-3-with-free-json cannot pass.
- JSON shape gate: arrays/scalars/null rejected via `-isnot [pscustomobject]` (ps1:679).

## Existing fake-host coverage (tests/test_q2684_window_reset.py, 11 tests)

Harness in-file lines ~60-180 models seat-free/hc/herdr-app as a Python state machine. Covered: pid-change between the two reads → `seat changed`; working/blocked status; stuck window → unclear without opening a second; kill failure naming repair; missing seat; dry-run; muse/lead refusal. **Not covered — exactly the P1/P2 counterexamples**: null/empty terminals listing, stderr noise on hc ls, pid 0, empty session, unchanged-session proof, address recycling, `session=pending` text, missing-vs-unproven wording.

## Windows fixture recipe for Astra (extends the existing harness)

The harness already keys behavior off state hooks (`afterFirstSeatFree`, `seatFreeReasons`, `killFail`, `killStuck` — tests/test_q2684_window_reset.py:288,434-445). Add these hook shapes and rows:

1. `{"hcLsTerminalsNull": true}` — hc ls exits 0 printing `{"terminals": null}` after the kill; assert outcome is NOT a relaunch (today: relaunches — reproduces issue 3).
2. `{"afterKillHcLsStderr": "warning: rate limited"}` — stderr noise merged into stdout; assert outcome names unreadable listing, not `window did not close` (issue 4).
3. seat-free returning `"pid": 0` on the post-relaunch read; assert proof fails (today: passes — issues 2/5).
4. post-relaunch session equal to pre-reset session; assert outcome does not claim proven reset for rotation-required providers (issue 1).
5. post-relaunch `"session": null`; assert no `session=pending` text and proof fails (issues 1/6).
6. hc recycling the killed address onto the relaunched window (state hook copying the old address); document whether proof can distinguish it at all — it cannot today (issue 8); fixture proves the need for created_ms in the product JSON.
Each row: run launcher with `-Reset opencode` against the harness, capture the outcome lines exactly as the existing tests do (`line.strip().startswith(("reset ","refused ","missing ","unclear "))`, :384), assert outcome text and exit behavior, and record before/after — the harness pattern already isolates all host interaction.

## Limits

Read-only audit at base bc65b0ae; no PowerShell execution here (Linux VM, no pwsh); line anchors verified against exact base source but runtime behavior of the fixtures is analytic, matching the existing harness semantics. The product-side holes referenced are measured in Q-2710 (7 reproductions) — this audit covers only how the adapter parses, gates and reports, not the product contract itself.
