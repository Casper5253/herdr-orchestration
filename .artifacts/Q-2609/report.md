# Q-2589 offline replay — 23 Dec new-Devin-outside-pod placement failure

Source: `origin/main` exact `9445803705605a516f0460981d3015f457830887`, file
`team/Start-HerdrAppTeam.ps1` (1093 lines). Fixture: `fixture-incident-replay.json`
(same directory). Scope honored: read-only inspection, no product implementation,
no real panes, no Windows emulation claims, no changes to any actual layout.

## Incident replay (what happened, mapped to source)

A new local Devin builder terminal (v1 structure, outside the cloud-worker pod
slots) is live in hc but has no app pane. The launcher enters the v1 builder
placement loop (lines 1008–1023):

1. Lines 1015–1017 — anchor = the pod root (Sol) terminal, place = `down`
   (`Get-BuilderPlace`, lines 355–378, when the anchor is ≥80×40).
2. Line 1018 — `Wait-AppPane(anchor)` passes; the Sol pane exists.
3. Line 1019 — `pane.focus --terminal <sol>` is issued and **never verified**.
4. Line 1020 → `Place-AppTerminal` (lines 380–389) — `terminal.keep --terminal
   <devin> --place down` exits 0 on the first try. The retry loop only retries
   the literal error `no running terminal` (line 387); a silent success breaks
   immediately.
5. Line 1021 → `Wait-AppPane(<devin>)` (lines 391–398) — polls `herdr-app ls`
   at 250 ms for 15 s. The devin terminal never appears with a truthy `pane`
   (`Get-PanesFromState`, lines 301–309, counts only `$t.pane` truthy). **This
   is the observed 15-second wait for a nonexistent pane.**
6. Line 396 — throws `herdr-app shows no pane for t42; refusing to focus it.`
   Launcher dies mid-run.

Manual recovery as reported: `terminal.park`, `pane.focus <Sol>`, `terminal.keep
--place down` — after which the pane materialized.

## Root cause

**Confirmed from source:**

- The placement protocol is optimistic open-loop control. `pane.focus` has no
  readback (step 3); `terminal.keep` success is inferred from exit code alone;
  correctness is inferred only indirectly, by waiting for a pane to appear —
  with zero remediation when it does not.
- The launcher contains **no `terminal.park` anywhere** — verified by grep over
  the whole tree at this commit. The manual fix's first step is an operation the
  launcher never performs. A rerun therefore repeats the identical failure loop
  forever, despite the header's "Safe to run twice" claim (line 7).
- The two failure modes are indistinguishable in output: keep failing with
  `no running terminal` for 15 s and keep silently misplacing both end in a
  15-second wait + throw, but only the first is transient.
- In the v1 path, `$panes` is the startup snapshot (line 409) and is never
  refreshed inside the placement logic — unlike the flat path, which re-reads
  it per role (line 1067). Within-run staleness is latent, not the incident
  cause, but the duplicate-run guarantee depends entirely on a fresh snapshot
  at startup.

**Inference (not verifiable offline, marked as hypothesis in the fixture):**

- That `park` was *necessary* in the manual fix implies the terminal was in an
  invisible placed/parked state the whole time — either auto-attached on
  creation, kept relative to a wrong anchor (focus race: focus is a UI action,
  keep resolves against whatever is focused when the app processes it), or
  parked in a way `herdr-app ls` does not report with a truthy `pane`. Which of
  these the real app does is exactly what the Windows reproduction must pin down.

## Reproduction limits (explicit)

- No PowerShell, hc, herdr-app or Windows on this VM: nothing was executed.
  The fixture is a synthetic transcript consistent with the launcher's parsing
  and the mocked shims in `tests/test_hc_team_launcher.py` — it is a logical
  replay, not a behavioral emulation of the real app.
- The real semantics of `terminal.keep` (silent no-op vs misplacement),
  `terminal.park`, focus settling, and whether a background tab yields a truthy
  `pane` in `herdr-app ls` are **unknown** and must be pinned on Windows before
  trusting any of the hypotheses above.
- Exact trigger for why *this* devin terminal was in the bad state (fresh
  creation auto-attach? earlier crashed launcher?) is not determinable from
  the repo alone.

## Actionable test plan for Devin2 (Windows, real app)

Ordered, each step independently valuable:

1. **Pin the app contract** (read-only probes on a scratch terminal):
   - create a terminal, do NOT place it: does `herdr-app ls` show it? with what
     `pane` value?
   - `terminal.keep` it into a tab vs a split: in each case does the terminal
     get a truthy `pane` when its tab is backgrounded?
   - `terminal.keep` the same terminal twice: second call — error, no-op, or
     move? Does the pane list change?
   - `terminal.park` then `keep`: confirm park resets placement state.
   - focus race: script `pane.focus` + immediate `terminal.keep` in a loop
     (50 iterations, logging which pane keep anchored to); measure how often
     the anchor is wrong under load.
2. **Reproduce the incident** with the fixture as script: live unplaced devin
   terminal, run the launcher steps 1–5 verbatim, confirm the 15 s timeout.
   Then execute the manual recovery and confirm it succeeds — establishing
   that the fixture's state model matches reality.
3. **Distinguish failure modes**: assert that `no running terminal` retries
   and silent-misplacement timeouts produce recognizably different evidence in
   a reproduction log (they currently do not in launcher output).
4. **Duplicate/restart cases** from the fixture: rerun after healthy placement
   (expect zero do-commands); rerun after crash-mid-placement (currently
   permanent failure — pin this as the regression test for any fix).
5. Only then propose the remediation loop (fixture `expected_safe_ordering`):
   focus readback → keep → pane+space verification → one park-reset retry →
   loud diagnostic. That implementation is out of scope here by the brief.
