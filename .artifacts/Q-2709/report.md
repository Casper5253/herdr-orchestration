# Q-2709 — canonical seat-free source audit

Base: exact `ef44a5930b121091c9b1f2675545e98e075ff6b5`. Read-only audit of existing interfaces for the Q-2684 Round-2 `hx seat-free <role>` command: exit 0 only for proven-safe close, exit 3 with reason otherwise, address/PID/session proof, under 3 seconds. This is an audit of base source, not of the uncommitted implementation. Line anchors are against the exact base.

## 1. Identity proof interfaces (what "this is still the seat" can mean)

- `hx/host.py:538-556` — `Member` fields. The close-relevant tuple: `address`, `created_ms` (window generation), `pid`, `kind`, `team`, `role`, `session_id`, `session_reason`.
- `hx/host.py:558` — `_TERMINAL_FIELDS = ("address","created_ms","pid","kind","team","role")` — the canonical terminal-generation tuple every identity comparison uses.
- `hx/host.py:225-231` — `_same_terminal(before, live)`: all terminal fields equal AND `before.session_id in (None, live.session_id)`. Note the asymmetric tolerance: a None before-session passes any live session (Codex first-message bootstrap). A seat-free close must NOT inherit that tolerance — it proves the negative, so tolerance weakens it.
- `hx/host.py:562-572` — `_same_bound_member`: strictest existing contract — requires positive int `created_ms`/`pid` on both sides (bool excluded by `type(...) is int`), non-empty address+session_id, and equality across `name/team/role/kind/address/created_ms/session_id/pid`. This is the shape a close proof should reuse.
- `hx/context.py:265-273` — `_positive_provider_session`: session counts as positive only for `session_reason` of `"v2 binding"`, `"v1 binding accepted…"`, or `"agent_session"`. **The devin fallback `devin-pane:<address>` never qualifies** — it is invariant across a same-address reset/replacement (see also `hx/context.py:167-171` `_different_window`, which special-cases it). Consequence: a devin seat can never supply positive session proof from session fields alone; close-proof for devin must lean on the terminal-generation tuple (address+created_ms+pid) plus live re-read, and treat session as absent evidence — never as positive proof.
- `hx/context.py:255-263` — `_valid_seat_identity`: minimal well-formedness (team/role/kind/address + numeric non-bool created_ms).

## 2. Pane admission (what "no key stream in flight" means)

- `hx/ledger.py:136-172` — `key_stream_reason(leases, agent, session_id, now, control=False) -> ("blocked"|"busy", reason) | None`. THE canonical admission check, designed to run **inside the leases lock**:
  - compaction operations → `("blocked", "compaction <phase>")` — durable, will not clear in a wait window.
  - reset states (`RESET_STATES`) → `("busy", "reset <state>")`.
  - `delivery_hold` (ledger.py:114-133) → `("busy", "delivery in flight")` — a live per-target send reservation bounded by `acquired_at` only, stale after `DELIVERY_STALE_SECONDS`; unparseable stamps count abandoned.
- For close-admission the blocked/busy distinction is almost irrelevant — both mean unsafe (exit 3); the distinction matters only for the reason text.
- `hx/say_queue.py:191-199` shows the canonical revalidation shape: reload leases, call `key_stream_reason`, treat `ValueError/OSError` as *admission unavailable* — fail-closed. A seat-free command must copy this exactly: any failure to obtain the admission verdict is itself a reason, never a pass.

## 3. Composer/status read interfaces (what "idle and empty" can mean)

- `hx/say_receipts.py:79-90` — `_read_composer(detected, name, kind, require_complete=False) -> (screen, staged|None)`. Critical contract: on ANY exception the read returns `("", None)` — unreadable and empty are distinguishable only by the `staged is None` vs string distinction, NOT by screen content. When `complete is False` and `how` is not screen/history (or require_complete), staged is None. **A close decision must require a complete read** (`require_complete=True` exists precisely for this); an incomplete or failed read is a reason, not evidence of empty.
- `hx/host.py:273-282` — `_composer_empty(staged, kind)` — kind-specific emptiness incl. paste summaries (`_opencode_paste_summary` host.py:284).
- `hx/host.py:336-357` — `pane_state(screen, kind)` — busy/idle classification from the screen.
- `hx/host.py:575-577` — `_same_status` + `SETTLED`: **`done` flips to `idle` once anyone — hx included — looks at the seat.** This is a read side effect (section 5) and means close-admission must never depend on distinguishing done from idle.

## 4. Outbox/queue coverage (what "no owed work" means)

- States (`hx/say_outbox.py:17-18`): `RETRYABLE_STATES = {pending, queued-busy}` — work owed, retry will come. `FINISHED_STATES = {delivered, swept, failed, cancelled, expired}`. **`uncertain` is in neither set** — it is an unresolved middle state (created at `hx/say_outbox.py:477` for stale claims and at `:264` by mapping receipts `queued`/`staged`): keys may or may not have landed. An unresolved `uncertain` record with this seat as receiver OR sender must block close with its own reason — it is neither retryable-work nor finished.
- Staged delivery specifically: `_write_state` mapping at `hx/say_outbox.py:264` — receipt `staged` means typed into the composer but submit unproven; the text can sit in the target composer indefinitely. Closing a seat with an outbound staged/uncertain record abandons the resolution; closing the RECEIVER of one strands evidence.
- Cross-project discovery — `hx/say_queue.py:53-72` `roots(roster)`: projects = own project root + every roster member's cwd walked upward until a `.hx/outbox` parent or `.git` boundary. Coverage gaps a close-audit must state:
  1. cwds that are non-absolute, UNC, or nonexistent are silently skipped (`:57-58`);
  2. a project with `.hx/outbox` only above the git root is found only if no `.git` intervenes first (`:60-65`);
  3. projects where NO roster member works are invisible — a queue in a foreign project with no member in the roster cannot be seen at all;
  4. `Index.queued` (`:75-100`) skips symlinks/reparse points and non-`.json` files, and only yields state `queued-busy` — `pending` records are NOT yielded by this path (they are the drain loop's own queued work; pending records surface through `_record_state` in scan paths, not the Index queue scan). A close-check scanning for owed work must use `directory_entries`/`records_for` (`hx/say_outbox.py:324-394`), not only the Index.
- `hx/say_queue.py:216-237` `gone(record, roster)`: the canonical obsolete-identity detection — receiver check requires `_same_bound_member(live, live)` self-consistency, a recorded original session, and mismatch detection over `_TERMINAL_FIELDS + session_id + devin_resume_fingerprint`. Note `missing <side>` when the seat is absent from the roster — absence is evidence of neither survival nor replacement ("Missing live evidence is not evidence that a session was replaced").

## 5. Side effects of reads (a close-check must not cause what it measures)

1. **Status flip**: reading seat status/listings can turn `done` into `idle` (`hx/host.py:575-577` comment). Benign for close, but the audit record should capture pre-read status.
2. **`say_queue.Index` is NOT read-only**: `archive()` (`hx/say_queue.py:103-130`) renames finished records into `outbox-archive` and touches markers — only safe in the watch. A seat-free command must use scan-only entry points and never instantiate the archiving watch path.
3. **Composer reads are capture-only** but each `hc keys`-family read is a subprocess; the under-3-second budget implies at most a small constant number of pane reads — one roster/listing read + one composer read + one leases-lock admission check is the realistic envelope.
4. `delivery_hold` staleness depends on clock parse — unparseable `acquired_at` counts abandoned BY DESIGN (ledger.py:124-126); do not "fix" this in close logic, it is the fail-open direction for a reservation but the safe direction for a wedge.

## 6. Fail-closed paths the command must implement (synthesis)

Exit 3 with reason unless ALL hold:
- roster contains exactly one live seat matching team+role, terminal-generation tuple well-formed (`_valid_seat_identity`), pid positive int, created_ms positive;
- for non-devin: positive provider session (`_positive_provider_session` non-empty); for devin: treat session as absent and require the generation tuple re-verified in a second read (byte-identical revalidation pattern as `clear_verified_reset_hold` uses);
- `key_stream_reason` verdict None inside the leases lock; lock/admission failure → exit 3 `admission unavailable`;
- complete composer read, `_composer_empty` true, `pane_state` not busy; incomplete/failed read → exit 3;
- no outbox record in ANY discovered project root with this seat as sender or receiver in `RETRYABLE_STATES` or `uncertain`; discovery itself incomplete (unreadable root, skipped cwd) → exit 3 with the coverage reason, NOT silent pass;
- total budget under 3s — every subprocess read needs a timeout and timeout = unreadable = exit 3.

## 7. Prioritized synthetic test matrix for Astra Q-2704

P1 (safety-critical, must exit 3):
1. queued-busy record addressed to the seat in a SECOND project root (cross-project coverage — the brief's named case);
2. `uncertain` record with the seat as receiver — unresolved, neither retryable nor finished;
3. `uncertain` record with receipt `staged` — typed-but-unsubmitted delivery in the seat's composer;
4. pending (not just queued-busy) record in another project — covers the Index-vs-scan gap of section 4 item 4;
5. compaction operation active (`blocked`) and reset in flight (`busy`) and live delivery reservation — three separate rows, distinct reason strings;
6. admission verdict unavailable (leases lock unreadable/OSError) — fail-closed, never exit 0;
7. devin seat whose only session is `devin-pane:<address>` — no positive session proof available; close must either use the strengthened generation-tuple path or refuse — never treat the pane alias as a provider session;
8. same-address replacement: created_ms differs between decision read and confirm read → exit 3 stale identity (the two-read revalidation);
9. pid differs, created_ms equal (same-window process restart) → exit 3;
10. composer read incomplete (`complete is False`, `how` not screen/history) → exit 3 unreadable, never read as empty;
11. composer holds unrelated text / pane busy → exit 3;
12. undiscoverable project root (member cwd UNC or missing) with reason naming the coverage gap — never silent pass.

P2 (positive and ambiguity):
13. clean seat: idle, complete empty composer, no holds, no owed work in any discovered root → exit 0, total runtime < 3s enforced by test;
14. seat absent from roster entirely → exit 3 (absence is not proof of safe close; `gone()` semantics);
15. done-vs-idle flip across the audit's own reads must not change the verdict (SETTLED equivalence);
16. Codex seat with session_id None pre-first-message — the `_same_terminal` tolerance must NOT apply to close-proof.

P3 (non-mutation):
17. the audit performs zero outbox mutations: no archive moves, no claim files left behind, no state writes — assert directory trees byte-identical before/after (except at most read-side-effect status flips in the roster source).

## Limitations

- Read-only audit of base `ef44a593`; no commands executed, no live panes, no Windows. Timing feasibility (3s) is analytical: the read count is bounded but hc/herdr-app subprocess latency on the builder is unmeasured here.
- Coverage gap 3 (foreign project with no roster member) is structural in `roots()` — the close command cannot close it without a wider scan policy; it must surface as a stated limitation in reason text, not a hidden pass condition.
