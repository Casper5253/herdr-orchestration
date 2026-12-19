# Draft: Team Structure v1.0 architecture and evidence

**Status:** editorial draft for review only. It is not a published knowledge-bank entry and does not amend the source documents.

**Source snapshot:** `43cef962e7b68b5f4a4a47c34cf49613b7853d5d`, using only tracked Herdr documentation. Every claim below is labelled as a **design rule**, **target**, **observation**, **risk**, or **unknown**. Design rules are decisions about how the team should operate; they are not evidence that the design works.

## Executive summary

Team Structure v1.0 is a dated operating experiment, live from 17 Dec 2026, inside Jotarium F-33 and EXP-P01. Its stated objective is to optimise accepted outcomes per unit of resource and human attention, not the number of active agents. That objective is a design goal, not a measured result. [Team Structure v1.0](../TEAM-STRUCTURE-V1.md#team-structure-v10-live-from-17-dec-2026)

The structure has two layers of authority, two implementation pods, one flying implementation seat, and a communications boundary intended to keep routine coordination out of the lead seats. The surrounding `hx` architecture supplies deterministic routing, task/file ownership, checkpoints, usage measurements, compaction control and observability. [Architecture — Goals and non-goals](../ARCHITECTURE.md#goals-and-non-goals) The architecture document is a v1 design dated 2026-10-16, with a later Devin amendment dated 2026-11-26; Team Structure v1.0 is the newer 17 Dec experiment overlay, so older provider-order statements must be read as dated context rather than silently merged. [Architecture](../ARCHITECTURE.md#hx-routing-usage-and-context-control-for-the-herdr-team) and [Architecture — Devin SWE-2.1 worker](../ARCHITECTURE.md#devin-swe-21-worker-updated-2026-11-26)

The tracked record contains useful point-in-time measurements of memory use, cloud-seat behaviour and a partial workload sample. It does **not** contain enough evidence to say that the two-pod topology causes better throughput, quality, cost or attention use than a flat topology. The correct reading is: a bounded experiment was designed and instrumented; some operational facts were measured; the comparative outcome remains unknown.

## Architecture at a glance

### Design goals

- **Design rule:** maximise useful work across separate provider subscriptions and keep routine routing, usage checks, checkpointing and compaction deterministic; judgment remains with the lead/review seats. The original architecture initially put OpenCode first, while the later routing-balance section balances Devin and OpenCode toward about 50/50 when both are idle in the active routing-balance window; treat provider ordering as time-dependent rather than a permanent hierarchy. [Architecture — Goals and non-goals](../ARCHITECTURE.md#goals-and-non-goals) and [Architecture — Devin SWE-2.1 worker](../ARCHITECTURE.md#devin-swe-21-worker-updated-2026-11-26)
- **Dated design rule:** the original CLI design listed daemons, databases, brokers, dashboards and vector stores as non-goals. Later tracked documentation describes the team board and its optional opinion-sheet integration; the earlier dashboard non-goal belongs to the original design. [Architecture: Goals and non-goals](../ARCHITECTURE.md#goals-and-non-goals) and [Opinion sheets](../opinion-sheet.md#opinion-sheets)
- **Design rule:** evaluate the team by accepted outcomes per unit of resource and human attention, not activity. [Team Structure v1.0](../TEAM-STRUCTURE-V1.md#team-structure-v10-live-from-17-dec-2026)

### Layered authority

- **Design rule:** Opus sets portfolio priorities with the creator, oversees Pod 2, owns reserved publication and merge decisions, and has the final call. Astra oversees Pod 1, handles both pod report inboxes, performs critical review, and owns systems design and longer-term proposals across pods. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)
- **Design rule:** each lead chooses outcomes, order and acceptance for one pod; each Sol decides how to deliver them. [Team Structure v1.0 — Layer 1 decisions](../TEAM-STRUCTURE-V1.md#layer-1-decisions-from-18-dec)
- **Design rule:** Sols own their workstreams end to end. Sol 1 pairs with Cloud 1; Sol 2 pairs with Cloud 2. The cloud seats are implementation workers. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)
- **Design rule:** the flying OpenCode seat is an overflow implementation, research, second-opinion and stand-in resource, not a third permanent pod. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)

### Ownership

Ownership exists at three levels:

1. **Workstream ownership:** a Sol owns its pod's workstream end to end. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)
2. **Unit ownership:** every unit gets its own Jotarium child item, named in the worker brief and labelled with the seat doing the work; the label moves at hand-off. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)
3. **File ownership:** the ledger records owned files for a task and refuses an assignment whose files are already owned by another open task, unless a separate worktree is used. Canonical paths and task base commits bind later validation. [Architecture — Ledger](../ARCHITECTURE.md#3-ledger-hx-task) and [Architecture — binding amendments](../ARCHITECTURE.md#review-round-1-hx-codex-f61a26b-binding-amendments)

These are coordination controls. They prevent double-booking and make diffs attributable; they do not prove that the work accepted under them is correct.

## Communication conventions

### Who communicates with whom

**Design rule:** leads may communicate with each other only for decisions and reserved actions, batched and at most one message per subject. Pod workers communicate only with their own pod lead. Ordinary inter-pod messages are denied and coordination goes through Astra. Routine delivery, stalls and routing are assigned to tooling rather than Astra. [Team Structure v1.0 — Who talks to whom](../TEAM-STRUCTURE-V1.md#who-talks-to-whom-creator-18-dec) and [Team Structure v1.0 — Astra's time goes to its strengths](../TEAM-STRUCTURE-V1.md#astras-time-goes-to-its-strengths-creator-18-dec)

A compact rendering of the route table is:

| Sender | Allowed ordinary destination | Boundary |
|---|---|---|
| Opus | Astra, Sol 1, Sol 2 | never a worker |
| Astra | Opus, Sol 1, Sol 2 | never a worker |
| Sol 1 | Cloud 1; Astra for reports, merge requests and release/RAM matters; Sol 2 only for `DEFECT` | not Cloud 2, ordinary Sol 2 coordination, or Opus |
| Sol 2 | Cloud 2; Astra for reports, merge requests and release/RAM matters | not Cloud 1, ordinary Sol 1 coordination, or ordinary Opus messages |
| Cloud worker | only its own Sol | no one else |
| Claimed flying seat | only the claiming Sol | no one else; unclaimed it waits |
| Deep Astra | Astra | no one else |

### Turn and message hygiene

- **Design rule:** a seat never waits inside a turn; it ends the turn and is woken by the finish note or next message. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)
- **Design rule:** ordinary `hx say` is used for reports and follow-ups; in the v1 Codex lead seats, one message per seat per turn means a new follow-up replaces a held follow-up from the same sender for the same recipient, task and session. Reports and new briefs keep separate records. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)

### Reserved boundary and defects

- **Design rule:** Sol 2 has a purpose-limited direct route to Opus for `MERGE`, `PUSH`, `GOLIVE`, a request for `hx activate`, and one recorded flying-seat release exception. Progress reports and transcripts must not cross that boundary. [Team Structure v1.0 — What reaches Opus](../TEAM-STRUCTURE-V1.md#what-reaches-opus)
- **Design rule:** incidents use `DEFECT <what> evidence=<path>`. Workers report to their Sol; Sols and leads report to Sol 2; Sol 2 deduplicates, records impact and ownership, and requires a regression that fails on the observed case before the fix. [Team Structure v1.0 — Report setup failures to Sol 2](../TEAM-STRUCTURE-V1.md#report-setup-failures-to-sol-2)
- **Target:** manual keypresses needed for `hx say` and messages reaching Opus outside reserved actions should both be zero. The source explicitly says missing observations must remain unknown; it does not provide a measured zero. [Team Structure v1.0 — Report setup failures to Sol 2](../TEAM-STRUCTURE-V1.md#report-setup-failures-to-sol-2)

### Briefs, reports and receipts

- **Design rule:** a cloud brief is self-contained: repository, exact base commit, fresh task branch, acceptance command, pod-lead report owner and final `CLOUD-RESULT` form. A short published pointer carries the credential-free repository URL, ref, commit and relative path. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Design rule:** cloud workers push only their own `cloud/<item>-<slug>` result branches. Protected refs, history rewrites, publication, deployment, secrets and out-of-scope network access remain denied. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Design rule:** every report keeps the team format, and pod leads add `METRICS: assigned=<iso> done=<iso> escalations=<n> handoffs=<n> rework_rounds=<n> cloud_runs=<n>`; aggregation is scripted rather than manual. [Team Structure v1.0 — Measurements kept for the experiment](../TEAM-STRUCTURE-V1.md#measurements-kept-for-the-experiment)
- **Design rule:** `hx` observability appends routing decisions and outcomes to a routing log, with duration, tokens and cost where known. This is an audit trail, not proof of acceptance. [Architecture — Observability](../ARCHITECTURE.md#6-observability)

### Two gates and independent review

- **Design rule:** gate 1 belongs to the owning Sol: verify the worker receipt, run the risky targeted check, and obtain cross-family review for consequential changes. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)
- **Design rule:** gate 2 belongs to Astra: read the receipt and diff stat and open one risky hunk; gaps return to the Sol. Tooling merges then go through the reserved route. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)
- **Design rule:** the author is never the reviewer. A Sol reviews its cloud worker; consequential changes get review from the other Sol, Astra or Opus. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)
- **Design rule:** release evidence must bind to the exact revision; a Jotarium release's Linux browser receipt is verified against the exact release commit before a go-live request. [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow)

The practical lesson for a future practitioner is to keep review evidence revision-bound. A passing test or receipt without the exact commit is weaker evidence than the same result tied to the reviewed diff.

## Flying-seat lifecycle

**Design rule:** a lead allocates the flying seat to a pod; the pod's Sol checks status, claims it for a task, briefs it, gates it exactly like the pod's cloud worker, releases it, and reports the release on the route above. Only the holder briefs it. [Team Structure v1.0 — The flying DeepSeek seat](../TEAM-STRUCTURE-V1.md#the-flying-deepseek-seat)

This makes ownership explicit at allocation, claim, use and release. It also prevents the flying seat from becoming an unowned third channel. The tracked documentation does not provide outcome evidence showing that this lifecycle reduces blocked work or total lead time.

## Free cloud and RAM boundaries

### Cloud boundary

- **Design rule:** cloud workers run in Free mode only. A dead slot is marked unavailable and escalated; a new cloud session must not be started in its place, even in Free mode. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Design rule:** the cloud box cannot read laptop files and cannot use `hx say`; briefs must be published and self-contained. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Design rule:** before a Sol runs a cloud worker's branch locally, it inspects the commit range and test isolation and reviews once. Whole-repo suites and builds run on cloud workers by default. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec)
- **Unknown:** the documented 1,000-character and nine-line direct-message limits are conservative transport limits. The source explicitly says they do not establish an exact provider rendering threshold. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)

### RAM admission

- **Design rule:** one-off and headless runs are a last resort: a pod uses its own panes first, at most one headless run at a time is allowed across the team, and Astra approves it after checking free RAM. [Team Structure v1.0 — Who talks to whom](../TEAM-STRUCTURE-V1.md#who-talks-to-whom-creator-18-dec)
- **Observation, 17 Dec, one 16 GB laptop:** documented idle costs were Claude lead 510-630 MB, Codex seat about 370 MB, Devin Cloud pane 80-200 MB and OpenCode about 400 MB. All seven seats idle left 3.0 GB free; the creator's browser alone held about 3.8 GB. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec)
- **Observation:** the Jotarium go-live browser stage peaked at 10.7 GB in Q-1913; the rain job was about 2 GB. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec)
- **Observation, 17 Dec:** disabling two MCP servers lowered a Codex team seat from about 1,000 MB to about 370 MB. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)
- **Design rule:** with 2.0 GB or more free, one heavy local run at a time is allowed; between 1.2 and 2.0 GB, no new heavy local run starts and whole suites/builds go to cloud; under 1.2 GB, the flying seat is parked after its current turn, then Astra if idle. Busy seats are not killed. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec)
- **Design rule:** admission must leave 1.2 GiB free after the proposed stage and active reservations. A short OS lock covers the memory reading, reservation check and publication; unreadable records block new launches; cloud jobs and dry runs skip the check. [Architecture — Local ocrun RAM admission](../ARCHITECTURE.md#local-ocrun-ram-admission)
- **Unknown:** the Team Structure table writes GB while the architecture writes GiB. Treat the exact unit semantics as unresolved unless the implementation or a newer decision defines them. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec) and [Architecture — Local ocrun RAM admission](../ARCHITECTURE.md#local-ocrun-ram-admission)

## What the observations establish — and what they do not

### Established within their narrow scope

- **Observation, 17 Dec:** the stated MCP configuration reduced the measured memory footprint of a Codex team seat from about 1,000 MB to about 370 MB. This supports the RAM motivation for that configuration on that machine and date. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats)
- **Observation, 17 Dec, partial interval only:** between 09:40 and 13:00 SGT, Sol 2 was busy for 130 minutes, Astra for 75 minutes and Sol 1 for 67 minutes. DeepSeek sat idle after 10:25 SGT. Cloud 2 had eight turns in 190 minutes, but those turns have no busy duration. The source itself says these records cannot establish a full split. [Team Structure v1.0 — Daily workload target](../TEAM-STRUCTURE-V1.md#daily-workload-target)
- **Observation, 18 Dec incident:** Cloud 2's finished report sat unread for hours because the cloud pane was a child of the lead terminal and the turn-end note did not reach its Sol. This motivated explicit Sol responsibility for watching cloud workers; it is one operational incident, not a rate measurement. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Observation, 17 Dec point-in-time quota reading:** Codex showed 14% of its weekly window used with 0.8 of 7 days elapsed. That reading motivates the deep-session trigger; it is not a utilisation trend. [Team Structure v1.0 — Astra deep sessions](../TEAM-STRUCTURE-V1.md#astra-deep-sessions)

### Targets, not outcomes

- **Target:** 20% of busy seat minutes for both leads combined, 20% for both Sols and 60% for workers. [Team Structure v1.0 — Daily workload target](../TEAM-STRUCTURE-V1.md#daily-workload-target)
- **Target:** at least half of Astra's busy minutes should be design rather than coordination. [Team Structure v1.0 — Astra's time goes to its strengths](../TEAM-STRUCTURE-V1.md#astras-time-goes-to-its-strengths-creator-18-dec)
- **Target:** manual `hx say` keypresses and out-of-boundary messages to Opus should both be zero. [Team Structure v1.0 — Report setup failures to Sol 2](../TEAM-STRUCTURE-V1.md#report-setup-failures-to-sol-2)

The partial 17 Dec sample cannot confirm or refute these targets: it omits worker busy durations, covers only part of a day, and does not supply a denominator for all seats. No causal improvement should be inferred from it.

## Divergences, risks and unknowns

- **Divergence:** the original architecture says OpenCode is spent first, while the later routing-balance design balances Devin and OpenCode toward about 50/50 when both are idle in the active routing-balance window. The v1 seat map itself uses Free Devin cloud workers. Read provider ordering as dated policy, not a timeless fact. [Architecture — Goals and non-goals](../ARCHITECTURE.md#goals-and-non-goals) and [Architecture — Devin SWE-2.1 worker](../ARCHITECTURE.md#devin-swe-21-worker-updated-2026-11-26)
- **Divergence:** Team Structure v1.0 lists the flying OpenCode seat as `deepseek-v4.1-flash` and the Devin/OpenCode routing design also names that model, but the findings log says `deepseek-v4.1-flash` was unusable on the account because it required Global regions and was excluded. The finding has no date in the tracked entry, so treat the operational availability of that exact model as unresolved rather than silently choosing one document. [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats), [Architecture — Devin SWE-2.1 worker](../ARCHITECTURE.md#devin-swe-21-worker-updated-2026-11-26), and [Findings log, item 5](../FINDINGS.md#findings-log)
- **Risk:** route complexity can fail socially even when tooling works. The unread-cloud-report incident shows a delivery ownership gap despite an existing messaging system. [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker)
- **Risk:** memory measurements are machine- and date-specific. They justify admission controls on that laptop but do not generalise to other machines or later versions. [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec)
- **Risk:** denied command lists are guardrails, not a sandbox. The architecture explicitly warns that string rules cannot be complete. [Architecture — Devin SWE-2.1 worker](../ARCHITECTURE.md#devin-swe-21-worker-updated-2026-11-26)
- **Unknown:** whether the split of busy minutes ever reached the 20/20/60 target. [Team Structure v1.0 — Daily workload target](../TEAM-STRUCTURE-V1.md#daily-workload-target)
- **Unknown:** whether accepted outcomes per unit of resource or attention improved. The tracked source defines the metric but does not report a completed comparison. [Team Structure v1.0](../TEAM-STRUCTURE-V1.md#team-structure-v10-live-from-17-dec-2026)
- **Unknown:** whether reducing lead/Sol coordination caused quality or latency costs elsewhere, because missing observations are explicitly supposed to remain unknown rather than be filled in. [Team Structure v1.0 — Report setup failures to Sol 2](../TEAM-STRUCTURE-V1.md#report-setup-failures-to-sol-2)

## What a valid comparison with a flat topology would require

This section is an editorial synthesis, not a decision already recorded in the sources.

A valid comparison would need at least:

1. A predefined unit of comparison: accepted outcomes, rework rounds, defect escapes, lead time, human attention, provider cost and resource use.
2. Comparable task mix and difficulty in the two topologies, or a task-level model that adjusts for them.
3. Complete busy-minute capture for leads, Sols and workers, including concurrent seats and deep sessions.
4. A flat-topology baseline using the same workers, models, review standards and acceptance rules.
5. Predeclared handling for missing observations, blocked time, interrupted work and incomplete coverage.
6. Enough independent units or time windows to separate topology effects from one-off incidents, learning effects and task mix.
7. Blind or otherwise independent acceptance where feasible, so the same seats do not define both the topology and the outcome.
8. Explicit separation of decision, target, observation and causal claim in the final report.

Without those pieces, a small or incomplete sample can at most generate hypotheses. It cannot establish that the two-pod topology is better or worse than a flat topology.

## Practitioner checklist

When applying or recreating the structure:

1. Treat route rules, gates and targets as decisions to test, not results.
2. Give every unit a clear owner, exact task reference and exact base revision.
3. Keep worker reports on the owning Sol route; do not route around a pod lead.
4. Keep the flying seat's allocate/claim/brief/gate/release chain explicit.
5. Bind receipts and tests to exact revisions before review.
6. Preserve negative evidence and failed regressions with the exact revision, not just final passes.
7. Treat unknown measurements as unknown; do not turn missing data into zero.
8. Reconcile dated or conflicting source documents before operationalising a model, quota or memory value.
9. Keep Free-cloud and RAM boundaries separate: provider cost, process admission and local memory pressure are different constraints.
10. Publish causal claims only after an adequate comparative design exists.

## Claim/source checklist

| Claim group | Primary tracked source |
|---|---|
| Experiment objective and date | [Team Structure v1.0](../TEAM-STRUCTURE-V1.md#team-structure-v10-live-from-17-dec-2026) |
| Seats and pod layout | [Team Structure v1.0 — Seats](../TEAM-STRUCTURE-V1.md#seats) |
| Layered authority and communication matrix | [Team Structure v1.0 — Who talks to whom](../TEAM-STRUCTURE-V1.md#who-talks-to-whom-creator-18-dec) |
| Reserved Opus boundary | [Team Structure v1.0 — What reaches Opus](../TEAM-STRUCTURE-V1.md#what-reaches-opus) |
| Defect route | [Team Structure v1.0 — Report setup failures to Sol 2](../TEAM-STRUCTURE-V1.md#report-setup-failures-to-sol-2) |
| Two gates and independent review | [Team Structure v1.0 — Authority and flow](../TEAM-STRUCTURE-V1.md#authority-and-flow) |
| Cloud brief/result and Free-mode rules | [Team Structure v1.0 — Talking to a cloud worker](../TEAM-STRUCTURE-V1.md#talking-to-a-cloud-worker) |
| Flying-seat lifecycle | [Team Structure v1.0 — The flying DeepSeek seat](../TEAM-STRUCTURE-V1.md#the-flying-deepseek-seat) |
| RAM measurements and rules | [Team Structure v1.0 — RAM](../TEAM-STRUCTURE-V1.md#ram-16-gb-laptop-measured-17-dec) and [Architecture — Local ocrun RAM admission](../ARCHITECTURE.md#local-ocrun-ram-admission) |
| Ledger/file ownership | [Architecture — Ledger](../ARCHITECTURE.md#3-ledger-hx-task) and [Architecture — binding amendments](../ARCHITECTURE.md#review-round-1-hx-codex-f61a26b-binding-amendments) |
| Routing/observability substrate | [Architecture — Goals and non-goals](../ARCHITECTURE.md#goals-and-non-goals) and [Architecture — Observability](../ARCHITECTURE.md#6-observability) |
| Incomplete workload evidence and targets | [Team Structure v1.0 — Daily workload target](../TEAM-STRUCTURE-V1.md#daily-workload-target) and [Team Structure v1.0 — Astra's time goes to its strengths](../TEAM-STRUCTURE-V1.md#astras-time-goes-to-its-strengths-creator-18-dec) |
| Model availability divergence | [Findings log, item 5](../FINDINGS.md#findings-log) |
