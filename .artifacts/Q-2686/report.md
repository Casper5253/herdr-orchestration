# Q-2686 — fresh-window reset admission evidence audit

Base exact `16a2a7b54512c7b1ca04dc71caf0a069ec536d6e`. Read-only audit of product
source; no overlapping changes with OpenCode2's Q-2684 implementation. Audience:
the reviewer of that implementation. Companion machine-readable artifact:
`fixture-matrix.json`; executable consistency anchors:
`tests/test_q2686_admission_matrix.py` (locked venv).

## 1. What a fresh-window -Reset means in current shapes

Close-and-reopen one safe worker seat, preserving role/cwd/model/pod. No `/new`
or `/clear` typing. Every fact below is line-anchored in the exact base source.

### 1.1 Close surface
- `herdr-app do terminal.kill --terminal <address>` — the launcher already uses
  it for setup shells (Start-HerdrAppTeam.ps1:981) and names it in the legacy
  seating hint (line 572). It removes the app pane; whether the underlying hc
  terminal process dies with it is NOT established anywhere in source — **pin
  on Windows before relying on it** (see §6).
- `hc` has no in-source kill verb used by the launcher; `hc run` spawns. The
  closed window then appears in `hc ls --all` as `state: "finished"` — the
  system already models finished windows (`HcHost.finished_window`,
  host.py:1450): a window is proven finished only when (a) exactly one row
  with the old address exists and its state is `finished`, (b) exactly one
  live replacement row exists, (c) `hc get` on the old address still returns
  it with matching `created_ms`. This is the exact shape a close-reopen proof
  needs.

### 1.2 Reopen surface
- `hc run --bg --outlive-parent [--parent <addr>] --name dev-<role> --cwd <cwd>
  --label team=<team> --label role=<role> [--label pod=N] [--label slot=...]
  --json -- <argv>` → stdout JSON `{"address": "t..."}` (launcher lines
  877–926). argv per role is reconstructed exactly as the launcher builds it
  (lines 414–520): codex/opencode via powershell wrapper, devin builder argv
  with `--model <policy.devin.models.medium>` — exact case-sensitive match
  enforced on reuse (line 613-620). Pod/slot labels are validated on reuse
  (lines 606-611): a reopened seat with wrong/missing labels is a conflict,
  so the reset MUST reapply the same labels.
- Model preservation: `Member.launch_model` is parsed from foreground argv
  `-m`/`--model` for codex/opencode (host.py ~1276); devin model only from argv.

### 1.3 Fresh identity proof — what "new window" means
`hc get <addr> --json` fields actually consumed by product code:
`address, name, state (live|finished), created_ms, pid, cwd, cols, rows,
labels{team,role,pod,slot,service}, status{app,state}, foreground{argv}`.
- `created_ms` is the terminal GENERATION: same address reused by a new window
  is detectable only by changed `created_ms` (and `pid`). `_different_window`
  (context.py:170) is the canonical comparison — address AND
  `terminal_created_ms` must both match a recorded identity, else it is a
  different window. A fresh-window reset produces a NEW `created_ms` by
  construction; any lease recorded against the old generation must not
  transfer — `_lease_identity_matches` (context.py:325) already refuses it.
- seat identity tuple (`_seat_identity`, context.py:249): team, role,
  provider_kind, address, terminal_created_ms — all five required, created_ms
  numeric (`_valid_seat_identity`).
- stale same-address/new-PID is NOT a fresh proof by itself: pid reuse and
  wrapper processes make pid evidence weaker than created_ms; treat
  same-created_ms + new-pid as the SAME window, never fresh.

### 1.4 Session proof per provider
`_session` (context.py:685) + `_positive_provider_session` (context.py:268):
- session is positive only when `session_reason` is "v2 binding",
  starts with "v1 binding accepted", or is "agent_session".
- binding file `<state>/hc-bindings/<address>.json`: v2 must name this
  terminal, this `created_ms` generation, this provider kind, and a provider
  pid that is the terminal pid/foreground/descendant (host.py:1104-1140).
  **A v2 binding keyed to the OLD generation is positive proof the new window
  has no session yet — generation mismatch is the fresh-window signal.**
- devin: no provider session exists at all; `_session` falls back to
  `devin-pane:<address>` — for a fresh-window reset this string is UNCHANGED
  across the reset (same address!), so it can never prove rotation. Devin
  fresh-window proof must rest on the finished-window + new-generation
  evidence, not any session id.
- opencode keeps pre-reset session ids until first message (context.py
  ~174-176) — irrelevant for fresh-window (no /new typing), but means an
  opencode session id may lag even on a genuinely new window.

### 1.5 Busy/screen observation
- `status.state` ∈ SETTLED {idle, done} (host.py:21) is the only settled
  evidence; anything else (working/blocked/unknown/unreadable) is not.
- composer: `hc read <addr> --json --lines N` → `{text, complete, why, how}`;
  post-Q-2671 `complete is not True` or nonzero exit = NO evidence at all.
- `empty_composer` (context.py:333) additionally refuses: working composer,
  "queued follow-up inputs"/"esc to interrupt"/"esc to cancel" anywhere on
  screen, content below the codex status line. **"queued follow-up inputs" is
  the pending-queued-brief signal visible on screen** — a seat with queued
  input is not idle-empty even when the composer looks empty.
- UNREADABLE vs EMPTY is fully distinguishable: unreadable = nonzero rc,
  unparseable JSON, `complete` not true, or non-settled state → None/no
  evidence; empty = complete read, settled, composer region present and
  holding nothing. They must never share a verdict.

### 1.6 Lease admission shapes (the lock-keyed gate)
`key_stream_reason` (ledger.py:136) — the one admission rule inside the
leases lock every key-stream path checks:
- ("blocked", …) compaction operation in any phase for this agent
- ("busy", …) reset entry in RESET_STATES {"resetting","reset-unknown"}
- ("busy", …) delivery in flight (`delivery_hold`, stale after 300s)
For fresh-window reset the same gate applies BEFORE killing: a seat with an
in-flight delivery or operation must be refused, because killing destroys the
evidence those operations depend on.
Lease entries carry `token` (uuid, `_valid_operation_token`), `requested_at`,
`accepted_at`, `command_accepted`, owner, and the seat identity fields —
`reset_at`/`reset_grace_min` bounded records in context-resets.json.

### 1.7 Pending session-bound briefs
Outbox (say_outbox.py): states pending/queued-busy are RETRYABLE; records are
keyed per sender and carry the target session generation implicitly through
delivery. A pending or queued-busy brief for the seat means work is owed to
the OLD window's context — killing the window strands it. Admission must
refuse (or explicitly re-queue with reviewer-visible intent); the observable
is the outbox record state plus the on-screen "queued follow-up inputs" text.

### 1.8 Launcher role exclusions
- lead (`role=lead` or policy `lead_role`): never a reset target — it is the
  grid anchor; the launcher refuses to strip a lead of a worker role
  (lines ~792-795) and a second lead is a hard conflict.
- muse (`labels.service=muse` / `role=muse`): a service, `kind` forced to
  "service" at the host boundary (hc_member); not a provider seat at all.
- cloud seats (cloud1/cloud2) are devin `--cloud` sessions resumed with `-r
  <session-id>`: a fresh-window reopen of a cloud seat RESUMES THE SAME
  provider session — that is not a reset of context, only of the window.
  Any -Reset of a cloud seat must be excluded or explicitly redefined.

## 2. Two-look race windows (the audit's core timing evidence)

The proven pattern (`clear_verified_reset_hold`, context.py:180-246):
1. snapshot `_reset_identity_state` = (session, turn, status, address, team,
   role, created_ms, pid, session_reason)
2. gather proof
3. RE-READ agent_info and require byte-identical identity state, else refuse
4. mutate leases inside the lock, comparing the whole lease object so a
   concurrent claimant is never overwritten.
Races this does NOT close, and a fresh-window design must answer:
- between the identity recheck (step 3) and the kill: a user or the provider
  can type — the lease lock is the only closed serialization; the kill itself
  is outside it unless the reservation is taken first (proven pattern: reset
  lease `resetting` state taken inside mutate_leases before any host action).
- between kill and hc run: another launcher run can adopt the empty role —
  the reuse validation (cwd/program/pod/slot) is the only guard; a
  same-name foreign squatter is a hard conflict, which is safe but means the
  reset can fail halfway; the recovery path is simply rerunning the launcher
  (it already restores missing seats).
- lease-then-kill ordering inversion: killing first and leasing after leaves
  the pane unguarded during the entire close/reopen window.

## 3. Restart-of-missing-seat recovery (already proven)

The launcher's rerun path IS the recovery: roles not live are recreated with
identical argv/labels (lines 914-930, 1036-1068); placement restore handles
pane-less live terminals (lines 966-1028). A fresh-window reset that kills
and fails before reopen leaves a state the launcher already knows how to
heal — the safest failure posture is exactly this, and it should be the
documented recovery contract.

## 4. Admission matrix

Machine-readable in `fixture-matrix.json`; every row distinguishes the states
the brief names. Headline rules:
- unreadable (any) → refuse; never confuse with empty
- stale same-address + same created_ms (even new pid) → same window, refuse
  as "not fresh"
- provider session id changed but composer non-empty → refuse: rotation
  without emptiness is ambiguous evidence
- nonzero rc output anywhere in the chain → no evidence, refuse
- pending/queued-busy outbox or on-screen queued input → refuse (work owed)
- reset/compaction/delivery lease in any state → refuse
- busy/transition between the two looks → refuse; only byte-identical
  identity across looks admits

## 5. The Q-2683 runner launcher_error concern — confirmed and corrected

Verified against `.artifacts/Q-2683/harness/Invoke-PlacementReplay.ps1`:
`$launcherError` is set only in the `catch` — a native nonzero exit of the
child powershell does NOT throw in PowerShell, so a launcher that exits 1
without a terminating error yields `launcher_error = false` in the facts.
Consequences inside the classifier: (a) incident scenario — mostly harmless,
since `reached_incident` plus the A4 pin still carry the verdict, but a
silent early exit with a t42 keep could misclassify; (b) control scenario —
B1 is protected because it ANDs `-not $launcherError`... but a nonzero-exit
control that still prints 'devin2 t42 placed' would classify clean-control on
a failed run. Recommended correction (one line): set the fact from
`[bool]$launcherError -or $exitCode -ne 0`. Evidence needed to prove any
Windows placement claim without executing on Linux: (1) the corrected runner
executed on the Windows builder producing proof-incident.json classified
`expected-incident-reproduction` AND proof-control.json classified
`clean-control` — both required, since control is the only harness-fidelity
gate; (2) the complete command_log in both proofs showing the expected
herdr-app verb sequence; (3) launcher pre/post hashes equal; (4) a pinned
fact sheet for real `terminal.keep`/`park`/focus semantics (Q-2609 step 1)
recorded ON the same machine, because the fake's focus-anchored model is a
hypothesis until then.

## 6. What is actually observable vs what must be pinned on Windows

Observable today (in source, exact): terminal generation identity, finished
windows, binding-file sessions with generation binding, complete/incomplete
screen reads, queued-input screen text, lease admission states, outbox
states, role/label identity.
Must be pinned on Windows before relying: whether `terminal.kill` ends the hc
terminal process or only the pane; whether a killed terminal's address can be
reused and how created_ms behaves then; whether `hc run` output shape is
stable across versions; devin --cloud resume behavior on a fresh window.
Refusal guidance: when any of these is unpinned or unreadable — refuse. No
bypass is proposed anywhere in this audit.

## 7. Artifact notes

`reference/Invoke-PlacementReplay.q2683.ps1` is a verbatim copy of the Q-2683
runner at `f2b040a11c2a88f2679ae956a61c47fe9e08612b` (branch
cloud/q2683-placement-harness-correction), included because the harness lives
on that branch, not in this tree — the §5 concern is audited against this exact
file, and the focused tests pin its shape.
