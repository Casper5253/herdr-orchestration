# Q-2190 feed discovery

Read-only repository discovery at base `d3da6ce97b548e4761bf26882b8cdf9c8ac080cd`. This report uses tracked fixtures and synthetic examples only; it makes no claim about access to live laptop transcripts, live provider panes, provider internals, or Devin Cloud internals.

## Goal and boundary

The wanted feed is a chronological, text-only list of user-visible assistant statements for each team seat: reports, claims and final messages, without code, tool calls, reasoning or tool outputs. Team structure binds seats to providers: Opus/lead is Claude, Astra and Sol seats are Codex, cloud1/cloud2 are Devin Cloud workers, and DeepSeek/opencode is OpenCode (`docs/TEAM-STRUCTURE-V1.md:5-15`). Communication is hierarchical: workers talk only to their own pod lead, DeepSeek only to the claiming Sol, and pod leads report upward (`docs/TEAM-STRUCTURE-V1.md:23-40`).

The relevant durable delivery record already exists in the outbox: `_write_outbox` stores `id`, validated `sender`/`sender_key`, `target`, original `body`, send `text`, UTC `created_at`/`updated_at`, task and destination `session_id` (`hx/say_outbox.py:122-160`). Delivery updates preserve state/history/receipt evidence in the same record (`hx/say_outbox.py:220-248`), while the caller stores recipient turn/session evidence (`hx/say.py:1291-1295`, `hx/say.py:1360-1374`) and initially binds the destination session (`hx/say.py:1744-1749`). These records are the canonical durable source for hx say statement text and delivery state. They prove the validated logical sender/team and exact outgoing text, but their `session_id` is the destination session (`hx/say.py:1744-1749`), not the sender provider session; they cannot by themselves satisfy exact sender-session binding. Reconcile likewise uses transcript user-input entries only as receipt anchors (`hx/reconcile.py:693-755`); it is not a feed.

## Existing reader posture

Two different readers already demonstrate the required separation:

- `busy_minutes` deliberately exposes only timestamps/identities and keeps message text in transcripts (`hx/busy_minutes.py:1-6`). Its source semantics name the exact turn boundaries per provider and state that Devin Cloud has no durable local timestamped turn source (`hx/busy_minutes.py:48-55`).
- `reconcile` says only command lines, paths, exit codes and timestamps leave a transcript, while message text never does (`hx/reconcile.py:1-10`). Its `entries` are user inputs: Claude user-only at `hx/reconcile.py:399-408`, Codex user-only at `hx/reconcile.py:468-481`, OpenCode user-only at `hx/reconcile.py:553-555`, and local Devin user-only at `hx/reconcile.py:603-604`.

Therefore the safe implementation is a new reader combining two explicit channels: exact-session transcript prose, and durable hx say statement records clearly labelled with logical rather than sender-session binding. It must not widen busy-minute or reconcile output.

## Coverage matrix

| Provider/seat | Exact session-bound source found | Message type and speaker | Timestamp | Stable event ID | Team/seat attribution | What cannot be known |
|---|---|---|---|---|---|---|
| hx say / all seats | `.hx/outbox` JSON record. Exact statement text, durable id, logical sender/team/target and state exist (`hx/say_outbox.py:45-55`, `hx/say_outbox.py:122-160`) | hx say semantics prove a sent statement/report/claim, not direct provider prose. Author type is the validated seat identity, not a model transcript role | `created_at`, `updated_at`, delivery history (`hx/say_outbox.py:135-160`, `hx/say_outbox.py:220-248`) | durable outbox `id` (`hx/say_outbox.py:130-160`) | validated team/role sender key (`hx/say_outbox.py:45-55`) | exact sender provider session/generation is absent: recorded `session_id` is destination-side (`hx/say.py:1744-1749`); correlation back to a sender transcript `hx say` tool invocation is heuristic and can be ambiguous |
| Claude / lead direct prose | project transcript JSONL whose filename stem equals the bound session id; busy reader enforces that equality (`hx/busy_minutes.py:596-601`) | `event.type`; assistant text blocks can be separated from `tool_use` blocks and user `tool_result` blocks (`hx/busy_minutes.py:614-631`) | event `timestamp` (`hx/busy_minutes.py:611-613`) | no provider event id is proven by tracked fixtures; only line sequence is currently proven (`hx/busy_minutes.py:607`, `hx/busy_minutes.py:626-631`) | fresh trusted HC identity/binding must map terminal to session; member identity validation is at `hx/busy_minutes.py:702-730` and guarded board binding at `tools/teamboard/collect.py:392-418` | whether all real rows carry provider message ids; internal reasoning versus visible text is not distinguishable beyond explicit block type |
| Codex / Astra, Sols direct prose | `rollout-*.jsonl` filename must structurally prove session (`hx/busy_minutes.py:339-345`) and `session_meta.id` must corroborate without contradiction (`hx/busy_minutes.py:545-552`, `hx/busy_minutes.py:568-571`) | `response_item` with `type=message` and `role=assistant` is assistant prose; user messages and other response items are distinguishable (`hx/busy_minutes.py:557-565`) | event `timestamp` (`hx/busy_minutes.py:545-546`) | no durable event id proven by existing fixture; line sequence is the fallback | same trusted HC identity/binding path (`hx/busy_minutes.py:702-730`, `tools/teamboard/collect.py:392-418`) | whether streamed partial assistant messages appear as multiple response items in real data; reasoning content type coverage is not proven |
| OpenCode / DeepSeek direct prose | OpenCode SQLite database, read-only and parameterized by exact validated session id; exactly one session row required (`hx/busy_minutes.py:367-390`) | message rows carry `role`; the separate `part` table can hold text/tool/patch parts. Existing step reader identifies tool and patch parts (`hx/reconcile.py:530-555`); assistant text is not currently extracted because reconcile filters user-only (`hx/reconcile.py:553-555`) | `message.time.created/completed` and part `time_created` (`hx/busy_minutes.py:398-420`, `hx/reconcile.py:530-540`) | message id and part row/id are durable in schema (`hx/busy_minutes.py:381-419`, `hx/reconcile.py:530-541`) | flying ownership plus trusted roster binding is needed; role alone is insufficient because DeepSeek changes allocation (`docs/TEAM-STRUCTURE-V1.md:34-40`) | if schema migration changes part typing or message completion semantics; exact live visibility of incremental text parts |
| local Devin CLI / one-off local Devin direct prose | ATIF export/transcript JSON with exact top-level `session_id` and steps list (`hx/busy_minutes.py:645-658`) | `source=agent` plus presence/absence of `tool_calls`; `message` is assistant text, while tool calls and observations are separate (`hx/busy_minutes.py:665-670`, `hx/devin.py:1277-1310`) | step `timestamp` in transcript readers (`hx/busy_minutes.py:662-670`, `hx/reconcile.py:583-587`) | no provider event id proven; step array index only | local one-off runs are not seats; interactive local Devin can use trusted HC binding if present | export availability/timing for long-running or killed sessions; concurrent same-user writes to a run export are not cryptographically attributable |
| Devin Cloud / cloud1, cloud2 | no durable local timestamped turn source exists (`hx/busy_minutes.py:48-55`). Reusable cloud workers are CLI resumes of provisioned Free sessions (`hx/cloud_worker.py:486-493`); output is stdout text scanned for a final `CLOUD-RESULT` (`hx/cloud_worker.py:511-544`) | unstructured stdout can contain prose and provider errors, but no typed role/content separation is proven. The implementation treats any non-`Agent error` stdout as possible transcript (`hx/cloud_worker.py:547-554`, `tests/test_cloud_workers.py:743-752`) | none durable | none durable | registry proves intended slot/session and current task, not authorship of lines (`hx/cloud_worker.py:702-736`) | chronology, role, event type, stable ids, exact assistant text boundaries, tool/code separation, and whether stdout prose is complete |
| ocrun one-offs | routing outcome rows provide identity/session and measured latency for busy minutes (`hx/busy_minutes.py:921-929`) | OpenCode stream text parts can be concatenated as final message (`hx/ocrun.py:222-243`, `hx/ocrun.py:284-287`); export conversion preserves non-user text parts (`hx/ocrun.py:625-650`) | no per-part timestamp is retained by aggregate parser | session id exists; part ids sometimes exist in stream fixtures (`tests/test_ocrun.py:19-52`) | worker is process/task identity, not team seat unless routed/briefed | not a team-seat feed source; use only as optional task-run evidence |

## Safe and unsafe event examples

Safe events, given exact session binding and schema validation:

1. Claude assistant event with only `type=text` blocks and no `tool_use`: synthetic fixture shape at `tests/test_q2002_busy_minutes.py:583-590` shows adjacent text and tool events. Only the text-only assistant event may enter the feed.
2. Codex `response_item`/`type=message`/`role=assistant` with output text, as in `tests/test_q2002_busy_minutes.py:326-335`. Function calls and user input items at the same fixture lines must not enter.
3. OpenCode `part` with `type=text` whose parent message role is `assistant`; user text and tool/patch rows are explicitly separate in the synthetic schema at `tests/test_step.py:124-152`.
4. Local Devin agent step with nonempty `message` and no `tool_calls`; local export parsing already treats a message-only final step as the finished result (`hx/devin.py:1294-1310`). A step with `tool_calls`, even if it also has text, is unsafe unless a future schema proves the text is user-visible prose.
5. A delivered hx say outbox record is a safe statement row when labelled `delivery_statement`: its `id` is stable, its logical sender/team is validated, and its body/text/created time are exact. It must carry `sender_session_binding: "unproven"` unless separately corroborated.

Unsafe or non-feed events:

- Claude `tool_use` blocks and user `tool_result` blocks (`hx/busy_minutes.py:620-629`; tracked shape `tests/fixtures/durable-steps/sessions/lead.jsonl`).
- Codex `function_call`, `custom_tool_call`, outputs and user events (`hx/reconcile.py:456-470`; synthetic call/output rows `tests/test_step.py:100-119`).
- OpenCode `tool` and `patch` parts (`hx/reconcile.py:542-552`; synthetic rows `tests/test_step.py:137-144`).
- Local Devin `tool_calls` and observation results (`hx/reconcile.py:589-604`; export rejection inspection `hx/devin.py:1287-1293`).
- Devin Cloud unstructured stdout. Example `I started editing.\nAgent error: out_of_quota` proves only that output existed, not an attributable assistant statement (`tests/test_cloud_workers.py:743-752`).
- Fenced code inside otherwise visible prose must be redacted or excluded by the feed renderer; it is not safe to paste raw markdown verbatim.
- Reasoning blocks, tool payloads, tool outputs, commands, diffs and generated file content are never feed text, even when encoded inside JSON strings.

## Smallest proposed implementation

Implement a new read-only module `hx/feed.py` plus a narrow CLI/board adapter later; do not modify `hx/say` delivery, host binding, reconcile or busy-minute semantics. Merge two event channels: exact-session direct transcript prose and outbox `delivery_statement` rows. Do not mine arbitrary tool payloads: reports and claims are already preserved as exact outbox statement text, so command arguments can remain excluded. File ownership:

- `hx/feed.py`: provider-specific extraction and sanitization.
- `tests/test_feed.py`: synthetic tracked fixtures only.
- `docs/TEAM-STRUCTURE-V1.md` or a small design note: one paragraph documenting coverage limits after implementation.
- Optional later `tools/teamboard` renderer: consumes sanitized feed rows; no transport or binding logic.

Proposed row shape:

```json
{
  "version": 1,
  "event_id": "provider:session:stable-or-sequence",
  "provider": "claude|codex|opencode|devin|devin-cloud",
  "session_id": "validated session id",
  "team": "validated team label",
  "seat": "role label",
  "terminal_generation": {"address": "t1", "created_ms": 1, "pid": 123},
  "timestamp": "UTC ISO-8601",
  "sequence": 12,
  "kind": "assistant_text|delivery_statement",
  "text": "plain user-visible prose or exact hx say statement only",
  "sender_session_binding": "exact|unproven",
  "completeness": "complete|partial|unknown",
  "source": {"path": "opaque source label", "locator": "line/row/step"},
  "warnings": []
}
```

Rules:

1. Do not emit transcript rows unless positive owner/team identity and exact fresh HC session binding were established first. Reuse the trusted-owner and roster validation patterns already used for busy evidence (`hx/busy_minutes.py:702-730`, `tools/teamboard/collect.py:392-418`); never use first/last/majority team as authority. Emit outbox rows only after validating sender key/team/role and record schema, and mark their sender-session binding unproven.
2. Open the provider source only after filename/DB-row/export `session_id` proof. Reject malformed ids, path escapes, links, duplicates and contradictory metadata using the existing evidence-file posture (`hx/busy_minutes.py:302-355`).
3. Never join events across replacement sessions. A session replacement starts a new keyed stream even if terminal address, team, role and task are unchanged.
4. Extract only explicit user-visible assistant text types. Do not parse screens as durable evidence; pane text may corroborate a live trial but is not a feed source. Current pane transcript matching is explicitly visual receipt evidence only (`hx/host.py:281-299`).
5. Strip fenced code blocks and inline/tool artifacts conservatively from transcript prose. If stripping changes meaning or cannot be proven, omit the event and mark `partial`; never leak code to satisfy completeness. Never apply this sanitizer to arbitrary tool payloads to make them eligible.
6. Stable IDs: prefer provider-native message/part ids where proven (`opencode` message/part ids); otherwise use `sha256(provider + session + timestamp + sequence + normalized text)` plus line/row/step locator. Sequence-only IDs are stable within one immutable transcript read, not across rewritten transcripts; rewritten or appended conflicting transcripts must produce a new source generation warning, not silent correction.
7. Sort by `(timestamp, provider, session_id, sequence)`; equal timestamps keep deterministic sequence order. Late events merge by `event_id`; exact duplicate ids replace nothing and are counted once, while same locator with different text is a corruption warning.

## Risks and edge cases

- Historical replacement: current HC bindings cannot prove earlier sessions already replaced; rows for those sessions are recoverable only when a durable outbox/routing/session record binds them, otherwise coverage is unknown.
- Duplicated events: Codex already has duplicate user representations within distance two and one second (`hx/busy_minutes.py:572-580`); assistant events need independent exact-id/content dedupe, not that user-specific rule.
- Late events: out-of-order timestamp rows must not reorder history destructively. Keep source sequence and merge idempotently.
- Intermixed text/tool/code: split at structured block/part/step boundaries. If text and tool use share an event and the schema does not identify visible text, omit the event rather than guessing. A shell command containing `hx say` remains a tool call; use the durable outbox record for the statement instead of parsing arbitrary command text.
- Corrupt/missing source: malformed JSONL/JSON/SQLite rows produce explicit coverage gaps; missing evidence is not a zero-message feed.
- Devin Cloud: no coverage claim is possible from local durable sources. Unstructured stdout may be archived as raw diagnostic evidence but must not appear in the assistant feed.
- Cloud visibility gaps: interactive attached cloud panes have only visual screen evidence and registry binding; neither provides durable typed chronology.
- Privacy/safety: feed text can itself contain secrets or pasted private data. Redaction must be defense-in-depth, but redaction does not make unsafe tool/code content eligible.

## Acceptance tests for the implementation

Use tracked synthetic fixtures only.

1. Claude mixed events: emits only assistant text-only blocks; excludes user text, `tool_use`, `tool_result`; preserves order and timestamps.
2. Codex mixed rollout: emits only assistant `message` items; excludes function/custom calls, outputs, reasoning, user duplicates; duplicate assistant id/content counted once.
3. OpenCode DB: exact one bound session; emits assistant text parts in part order; excludes user text, tool and patch parts; malformed session ids never reach SQLite.
4. Local Devin export: exact `session_id`; emits no-tool agent `message` steps; excludes tool/observation steps; duplicate keys reject the document as they do in busy evidence (`hx/busy_minutes.py:636-651`).
5. Cross-session sequence: identical text in replacement sessions yields distinct events keyed by session and never joined.
6. Late arrival: re-reading a transcript with an inserted older event merges by id without duplicating or rewriting existing rows.
7. Corruption: contradictory metadata, symlink/path escape, malformed row, missing session and rewritten same-locator text all yield explicit gaps, not silent omissions.
8. Fenced code: prose containing fenced code is either stripped with a fixture-proven marker or omitted as partial; the raw fence/code never appears.
9. Outbox statement: a delivered report/claim row appears once under its durable id, with exact logical sender/team/target and `sender_session_binding=unproven`; duplicate/corrupt records are gaps.
10. Devin Cloud: unstructured stdout produces zero transcript-prose rows and a `cloud visibility unknown` coverage row; its hx say outbox rows may still appear as delivery statements with the same binding caveat.
11. Existing invariants: current `hx say` delivery, lead seat behavior, identity boundaries, board behavior and busy-minute outputs remain unchanged.

## Separate-team real trial proposal

After implementation and independent review, run one separate-team trial, not in the production team:

1. Provision one Claude, one Codex, one OpenCode and one local Devin synthetic team seat in an isolated HC/team environment. Do not use production transcripts or private data.
2. Send known unique text to each seat. Script each seat to produce: (a) a plain assistant sentence, (b) a representative shell/read tool call, (c) an edit/write call, (d) prose containing fenced code, and (e) a final report sentence. Use only synthetic repositories/files.
3. Capture the exact input time, session id, terminal address/generation/pid and outbox record. After completion, freeze copies of the provider sources used by the test as tracked synthetic artifacts with any machine-specific paths normalized.
4. Compare feed rows to the scripted expected text: exact order, exact prose, timestamps within measured clock skew, no missing finals, no duplicates, and zero occurrences of command lines, file contents, tool output, reasoning markers or fenced code. Separately compare hx say report/claim rows with outbox ids and recipient-visible messages.
5. Measure latency as `feed_visible_time - source_event_time` per event, and end-to-end as `final_feed_time - final_provider_event_time`. Record polling/scan cost separately.
6. Repeat after replacing one session mid-test. Assert pre/post replacement rows remain separate streams and no endpoint is joined across sessions.
7. For Devin Cloud, run the same known-text trial only if a creator-approved separate Free cloud slot already exists. Expected result under current evidence is a documented visibility gap; unstructured stdout must not be promoted into feed rows.

## Human terminal-reading baseline protocol

Before automation is accepted, measure the manual baseline once per provider type in the same separate team:

1. Give a human reviewer a randomized list of 20 known assistant statements across four seats, including interleaved tool activity and one session replacement.
2. Ask the reviewer to use only terminal/pane reading to reconstruct speaker, exact prose and order. Record start time, first correct row time, all-rows-complete time, errors, duplicated/missed rows and number of pane switches.
3. Repeat with the feed prototype. Use identical tasks and a different randomized ordering. Record the same measurements plus feed latency/cost.
4. Baseline metrics: median minutes per reconstructed statement, error rate, missed-statement rate, duplicate rate, and attention switches per statement. A useful target is lower time and error than manual reading while never increasing incorrect attribution; do not claim success from speed alone.
5. Preserve anonymized timing rows and fixture inputs as trial evidence. Do not record production private messages.

## Conclusion

Claude, Codex, OpenCode and local Devin have enough structured local evidence for cautious exact-session direct prose if binding is already established and extraction remains whitelist-based. hx say reports/claims have a stronger durable statement record but weaker sender-session binding. Devin Cloud has neither durable typed prose nor local event ids: the only currently evidenced cloud output is unstructured process stdout plus registry/session metadata. The smallest safe implementation is a separate feed reader that labels those two epistemic classes explicitly and keeps cloud coverage unknown, not an expansion of delivery receipts, screen scraping or busy-minute evidence.
