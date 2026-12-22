# Team Structure v1.0 (live from 17 Dec 2026)

An experiment, not a final design (Jotarium F-33, inside EXP-P01). Optimise accepted outcomes per unit of resource and human attention, not the number of active agents.

## Seats

| Space | Seat | Role label | Program | Repo (cwd) | Duty |
|---|---|---|---|---|---|
| Leads | Opus | `lead` | Claude Code | any | Co-leads Layer 1. Oversees Pod 2 and owns portfolio priorities, reserved publication/merge decisions and the final call. Talks to Casper. |
| Leads | Astra | `astra` | Codex model and effort from `team_v1.astra` (default gpt-6.3-astra, medium) | herdr-orchestration | Co-leads Layer 1. Oversees Pod 1, handles both pod report inboxes, critical reviews, systems design and longer-term proposals across pods. |
| Leads | Deep Astra | `astra-deep` | Codex model and effort from `team_v1.astra-deep` (default gpt-6.3-astra, high) | herdr-orchestration | Opt-in bounded deep design seat. Its model and effort are independent of Astra. |
| Pod 1 | Sol 1 | `sol1` | Codex gpt-6.2-sol | todo-rpg (Jotarium) | Owns the pod's workstream end to end. |
| Pod 1 | Devin Cloud 1 | `cloud1` | `devin --cloud -r` slot DEVIN-CLOUD-02 (Free) | cloud box | Implementation worker for Pod 1. |
| Pod 1 | Devin Builder 1 | `devin1` | local `devin`, same Free model gate, pinned pane config and dangerous permission mode as the flat Devin pane | todo-rpg (Jotarium) | Policy-defined local implementation builder parented to Sol 1. Counts as one local Devin session against `devin.max_concurrent`. |
| Pod 1 | OpenCode Builder 1 | `opencode1` | OpenCode deepseek-v4.1-flash | todo-rpg (Jotarium) | Policy-defined local builder parented to Sol 1. |
| Pod 2 | Sol 2 | `sol2` | Codex gpt-6.2-sol | herdr-orchestration | Owns the pod's workstream end to end. |
| Pod 2 | Devin Cloud 2 | `cloud2` | `devin --cloud -r` slot DEVIN-CLOUD-01 (Free) | cloud box | Implementation worker for Pod 2. |
| Pod 2 | Devin Builder 2 | `devin2` | local `devin`, same Free model gate, pinned pane config and dangerous permission mode as the flat Devin pane | herdr-orchestration | Policy-defined local implementation builder parented to Sol 2. Counts as one local Devin session against `devin.max_concurrent`. |
| Pod 2 | OpenCode Builder 2 | `opencode2` | OpenCode deepseek-v4.1-flash | herdr-orchestration | Policy-defined local builder parented to Sol 2. |
| OpenCode | DeepSeek | `opencode` | OpenCode deepseek-v4.1-flash | absolute paths | Flying resource: overflow implementation, research, second opinions, stand-in for an unavailable worker. Its own space (OpenCode segfaults in small panes). |

Team seats run Codex without the `codedb` and `davinci_resolve` MCP servers (`-c mcp_servers.codedb.enabled=false -c mcp_servers.davinci_resolve.enabled=false`): measured 17 Dec, a seat drops from about 1,000 MB to about 370 MB.

## Layer 1 decisions from 18 Dec

Opus sets portfolio priorities with Casper. Each lead chooses outcomes, order and acceptance within that scope for one pod. Each Sol decides how to deliver them.

### Who talks to whom (creator, 18 Dec)

Creator, 18 Dec: "Leads (opus, astra) can communicate with eachother but not excessively. Leads talk to pod leads. Pod leads talk to workers (devin). Pod workers ONLY talk to pod leads. Pod leads report to leads. Opencode is allocated to pod, pod lead picks them up, from that point on, rules apply to deepseek similar to devin worker. When opencode is done, its explicitly released back to available resource by the pod lead to the leads."

| From | May message | Never |
|---|---|---|
| Opus | Astra, Sol 1, Sol 2 | a worker |
| Astra | Opus, Sol 1, Sol 2 | a worker |
| Sol 1 | Cloud 1, Devin Builder 1, OpenCode Builder 1; Astra (reports, merge requests, RELEASED/RAM); Sol 2 only for `DEFECT` | Cloud 2, Pod 2 builders, ordinary coordination with Sol 2, Opus |
| Sol 2 | Cloud 2, Devin Builder 2, OpenCode Builder 2; Astra (reports, merge requests, RELEASED/RAM); Opus only for reserved merge/publication or the recorded Pod2 allocator release exception | Cloud 1, Pod 1 builders, ordinary coordination with Sol 1, ordinary Opus messages |
| Cloud 1, Cloud 2, Devin Builder 1/2, OpenCode Builder 1/2 | their own Sol | anyone else |
| DeepSeek (`dev-opencode`) | the Sol that claimed it | anyone else; unclaimed it waits |
| Deep Astra | Astra | anyone else |

- Both pod leads report to Astra for Layer 1 review, including Pod 2 tooling gates, and both send merge requests to Astra first. Opus receives reserved merge or publication decisions after Astra's check. Ordinary inter-pod messages are denied; coordination goes through Astra.
- Leads to leads: decisions and reserved actions only, batched, at most one message per subject. No progress updates, no copies.
- DeepSeek lifecycle: a lead allocates it to a pod (`ALLOCATE opencode pod1|pod2` to that Sol). The Sol claims it with `hx fly claim <Q>`, briefs it, and gates its work exactly like the pod's Devin. When the work is done, the Sol runs `hx fly release` and tells Astra `RELEASED opencode <Q> <outcome>`. For Pod 2, the recorded allocator controls one narrow release exception: when it was Opus, Sol 2 may send `RELEASED` directly to Opus; otherwise release reports go to Astra. Only the holder briefs it.
- Every worker brief's Report line names its pod lead (`hx say sol1` or `hx say sol2`), never `lead` or `astra`.
- One-off and headless runs (`hx ocrun`) are a last resort: RAM is tight. A pod uses its own panes first. At most one headless run at a time across the team. Astra approves it and checks free RAM first.

Astra handles both pod inboxes and allocates DeepSeek. Opus owns reserved integration and creator decisions.

### Astra's time goes to its strengths (creator, 18 Dec)

Creator, 18 Dec: "I want to also optimize astra towards its actual strengths (design, systems, deep thinking and research)".

- Coordination is the tools' job, not Astra's: the seat supervisor (Q-2018) and the hx say route table (Q-2013) carry delivery, stalls and routing. Defect intake goes to Sol 2, whose pod owns the hx fixes; Astra sees a defect only when it needs a design decision.
- Astra keeps one design track open at all times, with a named Jotarium item: systems design and reviews of the team's own tooling (Q-2018 shapes first), product and game design (couple planner directions, Q-2008), research, and horizon pages. Gate 2 for Pod 1 takes priority, then the design track. Routine relaying never does.
- Larger bounded design work goes to the deep seat when RAM allows; Astra sets its brief and reviews its result.
- Measure it: at the day report, split Astra's busy minutes into design and coordination. Target at least half design. If coordination wins, move the cause into a tool or to a Sol.


### Report setup failures to Sol 2

Every seat reports each incident once, even after a workaround succeeds: workers to their pod lead, pod leads and leads to Sol 2, who files it. Include stuck messages, hand keypresses, crashes, holds, refused runs and wrong wakes. The pod lead relays its workers' lines to Sol 2.

`DEFECT <what> evidence=<path>`

Sol 2 checks open Jotarium defects first. Add repeat evidence to the existing item. Otherwise create a child of F-33 with the label `defect`. Record the impact, owner and whether the cause needs a fix now. Give the worker a regression that fails on the observed case before the fix. Keep the failing and passing results with the exact revision.

At the day report, count manual keypresses needed for `hx say` and messages reaching Opus outside the reserved actions below, including automatic wakes. Both counts should be zero. Record missing observations as unknown.

### What reaches Opus

Astra and Sol 2 send requests to Opus via `hx say lead` (Astra for Pod 1's reserved actions and design decisions, Sol 2 for Pod 2). Sol 2's direct route is purpose-limited: merge/publication commands (`MERGE`, `PUSH`, `GOLIVE`, `ACTIVATE`) and the recorded Pod2 allocator release exception only; ordinary Sol 2 messages to Opus are denied. Batch compatible actions in one message when possible. Keep the exact revision and evidence with each action. Never forward a progress report or transcript.

- `MERGE herdr-orchestration <sha> receipt=<path> jotarium=<Q> defect=<Q> test=<name>` from Sol 2 to Opus only after Astra's gate 2 check; Sol 2 first sends the merge request to Astra after gate 1. Name the defect closed and the test that proves it. For unrelated work, use `defect=none` and name the check performed.
- `PUSH <repo> <sha>`, `GOLIVE todo-rpg <sha> receipt=<cloud browser receipt>` or a request for `hx activate` with the reviewed revision.
- Something Casper must see or decide, or a genuine disagreement requiring Opus's final call. Give the decision needed, evidence and proposed tradeoff.

Opus owns portfolio priorities, tooling merges, pushes to main, activation, go-live and communication with Casper. Astra owns local merges for Jotarium and other repos outside `herdr-orchestration`. A lead who authors a change asks the other lead for independent review as part of the merge.

### Daily workload target

Aim for 20% of busy seat minutes for both leads combined, 20% for both Sols and 60% for workers. On 17 Dec between 09:40 and 13:00 SGT, Sol 2 spent 130 minutes busy, Astra 75 and Sol 1 67. DeepSeek sat idle after 10:25 SGT. Cloud 2's eight turns in 190 minutes give no busy duration. Those records cannot establish a full split.

`hx split` is the read-only daily comparison, and the board shows the same aggregate. It uses an explicit reporting timezone and as-of instant: local midnight inclusive to the next local midnight exclusive, clipped at the as-of instant. Intervals are aware elapsed time across DST and prior-day starts. Duplicate or overlapping intervals for one seat union; simultaneous seats add. A reused role never joins endpoints across a replacement session, and a mirrored headless run counts once. Unknown identities stay unclassified. Missing, malformed, disconnected or partial evidence is incomplete coverage, never an observed zero; reliable zero and unavailable evidence stay distinct.

Observable evidence is deliberately narrow and team-scoped. The CLI and board first verify their own team from the launching seat, then bind exact same-team role labels to the expected provider and validated session. Foreign teams, conflicting or duplicate identities, malformed session ids, links and unattributable project roots are not read as evidence. Transcript files are eligible only when their names prove the bound session before any content is opened; contradictory whole-file session evidence is rejected. Current bindings cannot prove earlier replacement sessions, so real evidence remains partial unless an injected trusted coverage proof says otherwise. UTC is always available through the standard library even when the machine has no zone database; named zones use their own rules when present.

Claude: a user transcript input starts a turn and the last non-tool assistant transcript event before the next input or transcript end ends it. Codex: `user_message`/user `response_item` starts it and the last assistant `response_item` before the next input or transcript end ends it. OpenCode: user `time.created` starts it and assistant `time.completed` ends it. Local Devin CLI: a user step starts it and the last agent step without tool calls before the next input or transcript end ends it. ocrun: the outcome timestamp is the end and its measured `latency_s` is the duration. Devin Cloud has no durable local timestamped turn start/end source, so its coverage is unknown rather than zero. Assignment time, delivery time, current working state, stale Thinking, file timestamps, turn counts, token counts and queued messages are not busy intervals.

At the daily report, compare the board's shares with accepted outcomes and rework only when coverage is complete; partial output is observed-only and is not the full split. Count concurrent seats separately and include deep sessions in lead time. Flag gaps in coverage. If leads exceed their share, remove duplicate reading and return routine work to Sol. If workers fall short, check blocked handoffs first. Give a free worker the next ready unit while the previous receipt goes through review. Keep long tests and implementation with workers.

## Authority and flow

- Sol decides decomposition, worker assignment, task branches, local commits and up to three fix rounds. Sol sends the reviewed result to the repo owner for merge.
- Gate 1 belongs to the owning Sol. Check the worker's receipt with `hx check verify`, run the targeted check for the risky part and obtain cross-family review for consequential changes. Cloud workers push their own `cloud/` branches before handoff. Send Astra `MERGE <repo> <sha> receipt=<path> jotarium=<Q>`.
- At gate 2, Astra reads the receipt and diff stat and opens one risky hunk. Return gaps to the Sol. For tooling, Sol 2 sends the checked merge line to Opus for the merge after Astra accepts the gate. For other repos, Astra merges locally and requests the push. The merging lead closes the item and Astra tells the pod.
- For an already pushed Jotarium release, verify the Linux browser receipt against the exact release commit. Send only the go-live request once it passes.
- Pod operations
  - A pod lead's turn is a gate, not a build: brief, check, send. Implementation and long test runs go to the pod's cloud pane or the flying seat. A pod lead busy for more than 20 minutes on one item is building; it hands the rest to a worker.
  - A lead allocates DeepSeek to a pod; that pod's Sol claims, briefs, gates and releases it (see Who talks to whom). DeepSeek reports to that Sol only.
  - Every unit gets its own Jotarium child item, created by whoever starts it (creator, 17 Dec: "I havent seen a lot of jotarium tasks come in recently"; kickoff rule: one item per unit, not one per project). A pod lead creates one under the parent item for each worker brief, fix round, review and live proof, names it in the message to the worker (`Jotarium: Q-…`), sets it `in_progress` with the label `seat:<seat>` for the seat doing the work (`seat:dev-cloud1`, `seat:dev-opencode`, `seat:dev-sol1` …) and swaps that label at each hand-off (the assignee field cannot hold a seat: agent tokens may only assign their own family), and closes it with `review: none` when its gate passes. Leads and Astra do the same for their own work (`seat:dev-lead`, `seat:dev-astra`). Jotarium's Agent work boxes read exactly this (Q-1974), so an item without the right seat label and status makes the creator's view wrong. A child item is created with explicit `kind: subtask` — a task can hold a child only then; a subtask cannot hold children (Jotarium returns invalidParent), so when the starting item is itself a subtask the new item is a sibling under that subtask's owning task (Q-2026). Leads close the parent at merge.
  - Opus faces the creator and runs no waiter. If Opus runs low on usage, Astra keeps reversible work moving. When Opus will be out for more than an hour while a push, go-live or creator card waits, Astra takes the lead seat with `Set-HerdrLead.ps1 -To <astra terminal>` and resumes from `.hx/checkpoints/lead.md`. Opus never routes around a Sol to its worker.
- No raw hc writes for pod leads (creator, 17 Dec: "sol 2 keeps running into permission requests. can we solve this structurally"). Codex applies the strictest matching rule, so `hc keys|label|put|send|run ...`, even with `--help`, always prompts. Read `~/.herdr-team/hc-help.txt` for hc help. Use `hx fly claim|release` for the flying seat and `hx cloud worker keys cloud2 ctrl+u` for your own cloud pane (use your pane role). Team Codex launchers disable both computer-use plugins. Capture browsers headless.
- Never wait inside a turn. A seat waiting on a worker, a background run or a reply ends its turn. The finish note or the next message wakes it. Codex can steer a running turn, but a seat waiting on a background terminal can still delay its response.
- Use ordinary `hx say` for reports and follow-ups. They steer running Codex turns in the v1 lead seats (lead, Astra, Sol 1 and Sol 2). New brief pointers stay held until the recipient is idle. The team lead can use `hx say --now` to steer a new brief. `--force` stays for recovery and control.
- One message per seat per turn. In the v1 Codex lead seats, a new follow-up replaces held follow-ups from the same sender for the same recipient, task and session. Reports and new briefs keep their own records.
- Workers can clarify details directly with their Sol. Keep reports on the routes above.
- Independent assurance: the author is never the reviewer. Sol reviews its cloud worker's diff; for consequential changes the other Sol, Astra or Opus reviews.

## Astra deep sessions

Creator, 17 Dec: "we need to create an alley where we can enable astra to do these intricate design sessions either instead of or in parellel with the current approach of team coordination ... track Astra usage or Codex usage and see at the end of the day or at the end of the week ... that we still have quite a bit left. Then we can just give it a big bounded task".

- Astra handles bounded reviews and horizon design alongside Pod 1. A longer deep session runs in a second Astra seat (`dev-astra-deep`, launcher flag, same pod-free Leads space, about 370 MB), so coordination never stops and the design work gets a clean context.
- Trigger: Codex has only a weekly window on this plan (measured 17 Dec: 14% used, 0.8 of 7 days elapsed). Opus checks at the day report and at each weekly reset minus two days. If the weekly used share is at least 15 points under the elapsed share, or the reset is under 48 hours away with more than 20% left, Opus opens one deep session.
- One bounded brief per session, with an outcome and a stop: a design document, a prototype or a redesign proposal the pods can build from, never open-ended work.
- Queue (the creator's picks): Kintsugi game design and graphics (chill-game, three.js); algo-trading next-level redesign (algo-trading, QuantLab) before the pods build it; process evaluations of this team. The queue lives in Jotarium under the Astra deep sessions item.

## Talking to a cloud worker

- The cloud box cannot read laptop files and cannot run `hx say`. Prepare a self-contained brief in the target repository using `hx cloud worker send DEVIN-CLOUD-01 --prompt-file .hx/briefs/q123.md --task-id Q-123 --prepare` (use the slot belonging to your pod). It writes `cloud-briefs/Q-123.md` with the full cloud boundary policy. Include the repository, exact base commit, fresh task branch, acceptance command, `Report: sol1` or `Report: sol2` owner, and final CLOUD-RESULT form. Review the file, commit it, and arrange lead publication on a branch dedicated to that brief. Then run `hx cloud worker send DEVIN-CLOUD-01 --prompt-file cloud-briefs/Q-123.md --task-id Q-123 --published-ref cloud/brief-q123`. hx verifies the published branch tip and exact committed file, and sends a short pointer with the explicit credential-free repository URL, ref, commit and relative path. The provider fetches that repository and reads the full file even when its previous checkout was a different project. No push is performed by either command. The direct attached-cloud message path rejects messages over 1,000 characters or nine lines including the automatic boundary policy. Short explicitly marked controls use `Control: continue Q-123` (or status, pause, stop, resume) only for the currently working, verified published task and session. The compact cloud summary retains its existing full policy. New task instructions use the published brief and its full boundary policy. These conservative limits do not establish an exact Devin rendering threshold.
- Network and git inside the cloud box (Opus, 17 Dec; scoped by Q-1972): the local laptop Devin deny list does not apply there. `hx say` appends the cloud-only prompt policy from `team/boundary.json` to a verified, attached Free v1 `cloud1`/`cloud2` pane; local Devin panes, print workers and unverified panes keep the local policy. On the disposable cloud VM, in its own fresh private branch `cloud/<item>-<slug>` only, a cloud worker may `git clone` and `git fetch` the team's own GitHub repos, `git checkout`/`git switch` to its base and private branch, and `git add` plus a local `git commit`. It may also install the repo's own locked dependencies and test tooling on the cloud box (`npm ci`, `npx playwright install --with-deps <browser>`, `pip install -r` of the repo's lockfile): the box is disposable and Free. It may push only its own task branch with `git push origin cloud/<item>-<slug>` (lead decision, 17 Dec, cc70d35: every cloud result reaches the pod lead as a pushed branch, with no further approval). Every other remote write stays denied, and the policy explicitly disallows protected `main`/foreign refs, force and history rewrites (`--amend`, reset, rebase, filter, reflog, clean, branch force/delete), deployment and publishing (`gh`, `npm publish`, deploy commands), secrets (`.env`, `.ssh`, credential files), and out-of-scope network commands (`curl`, `wget`, `ssh`, and friends). Nothing else from the network, and never secrets. Start every cloud brief with "First `git fetch origin` and check out <base sha>". Never point a cloud brief at a laptop path such as `~/.claude/skills/...`: put every instruction the worker needs in the published brief.
- Python test setup (Q-2137): the tracked `requirements-test.txt` is the authoritative test lock, including the exact interpreter version in its first line, exact package pins and optional Windows-only pins. Brief preparation binds the lock SHA256 to the generated Linux setup command, which creates a fresh venv without bootstrap packages and installs only the locked wheels using `--no-deps`. If the lock, exact interpreter, existing pip or required wheels are unavailable, the worker reports a setup blocker. No alternative pip install, dependency resolution, interpreter download or reused venv. Every new or replayed published pointer requires the generated environment section matching the actual committed lock or no-lock state; previously published briefs must be prepared and published again before a new dispatch. In-flight bound controls retain their existing policy and receipt. Brief authors can declare `Result kind: python` for Python tests, `Result kind: transport-only` for a pre-assignment read receipt, or `Result kind: non-python` for other evidence; the default is Python when the lock exists and non-Python when it does not. A no-lock Python request cannot produce passing Python evidence. Transport-only receipts must name the exact published brief commit and cannot establish implementation or test acceptance. The worker runs Python tests using the fresh venv and captures its inventory using the brief command after the final commit. The Sol uses `hx cloud worker verify-result --task-id Q-123 --brief-commit <published SHA> --result-commit <candidate SHA> --kind python --proof <receipt.json>` before accepting any Python test result; the result kind must match the published brief, and the Python path invokes the environment verifier. Missing lock, missing proof, changed lock, non-isolated venv, wrong platform/interpreter or any extra, missing or mismatched package refuses the Python test result. The verifier checks reported inventory; the Sol still independently reviews and tests the result.
- Watching the cloud worker is the owning Sol's job (creator, 19 Dec: "how do we make sure the pod leads pick up on the cloud workers actions and messages. this is their responsibility"). Its report exists only on its own screen. Every cloud pane is a child of the lead's terminal, not of its Sol, so hc's turn-end note never reached the Sol (18 Dec: Cloud 2's finished report sat unread for hours). The lead's stall watch (`~/.herdr-team/stall_watch.py`) sends the owning Sol a ping the moment its cloud ends a turn. On that ping, and before the Sol ends any turn while its cloud works, Sol 1 runs `hc read dev-cloud1` and Sol 2 runs `hc read dev-cloud2`; the owning Sol gates the result and gives the next unit in the same turn. A cloud seat left idle is a Sol defect.
- Fetch its branch locally, review the diff, run the targeted tests, then send the merge request. Never let a cloud test touch the real `~/.herdr-team` state or the live Jotarium.
- Free mode only. The footer must read `Cloud · Free`. Never start a new cloud session in a slot's place; mark a dead slot unavailable and tell Astra. Astra asks Opus to open a Jotarium do card for Casper.

## Policy-defined local builders

`policy.json` `team_v1` is the inventory. A builder entry names its role in the seat key and describes `kind` (`devin` or `opencode`), `pod`, parent Sol and space. An unlisted builder does not exist; the launcher refuses an unknown kind before starting anything. The launcher starts only missing seats, leaves verified live seats and panes alone, and parents each builder process to its Sol. Builders brief and report through ordinary `hx say` only on the parent-Sol route; there is no claim or release lifecycle.

A local Devin builder uses `team/devin-pane.config.json` copied into `~/.herdr-team/state/<team>-<role>/config.json`, `--permission-mode dangerous`, the same pricing and promotion gate as the flat Devin pane, and counts as a local Devin session in `devin.max_concurrent`. Paid Devin models stay refused.

Builders tile inside their pod only when the measured target pane can split downward without dropping below 80 columns by 20 rows. Devin tiles below its Sol; an OpenCode builder tiles below the cloud-worker column when that column exists. Otherwise the builder gets its own tab in the pod space. This keeps OpenCode away from the measured 37-by-16 crash size.

A builder's working folder is its pod repository and it may write only inside that folder. To hand it a separate worktree, the parent Sol creates or selects the worktree inside the pod repository owner's normal worktree location, then briefs the builder with that absolute path as the only write root. Example: `hx say devin2 'New brief: work only in C:/path/to/herdr-orchestration-Q-123; read the brief at <abs path> and do exactly that.'` The Sol remains responsible for checking that the brief names the worktree, the builder stays inside it, and no git write or merge is delegated.

## The flying DeepSeek seat

1. A lead allocates the seat to a pod. That pod's Sol checks `hx fly status`, then claims it with `hx fly claim Q-123` using the current task reference.
2. Brief it with `hx say opencode 'New brief: read <abs path> and do exactly that.'`. Only the holder briefs it.
3. When its work passes gate 1, the Sol runs `hx fly release` and sends `RELEASED opencode <Q> <outcome>` on the route above: normally to Astra, with only the recorded Pod2 allocator exception to Opus.

## RAM (16 GB laptop, measured 17 Dec)

Idle seat costs: Claude lead 510-630 MB, Codex seat about 370 MB, Devin Cloud pane 80-200 MB, OpenCode about 400 MB. All seven seats idle left 3.0 GB free (the creator's Chrome alone holds about 3.8 GB). Heavy runs: Jotarium go-live browser stage peaks at 10.7 GB (Q-1913), the rain job at about 2 GB.

| Free RAM | Rule |
|---|---|
| 2.0 GB or more | One heavy local run at a time (a build, one browser spec, a test suite). |
| 1.2-2.0 GB | No new heavy local run. Unit tests for touched files only. Whole suites and builds go to a cloud worker. |
| under 1.2 GB | Park the flying seat after its current turn, then Astra if idle. Never kill a busy seat. Tell Astra. |

The threshold alone does not prove fit (Astra, critique 5): start a heavy local stage only if free RAM minus that stage's measured incremental peak stays at or above 1.2 GB. A stage with no measured increment runs on a cloud worker. Check with `hx usage` (memory block, measured) before starting anything heavy.

Before running a cloud worker's branch locally, Sol inspects its commit range (stray commits) and test isolation (no real `~/.herdr-team` or live data), then reviews once. Fixes and slot recovery count against the original job's METRICS. Whole-repo test suites and builds run on the cloud workers by default.

## Measurements kept for the experiment

Every report keeps the herdr-team format. Pod leads add one line to their report: `METRICS: assigned=<iso> done=<iso> escalations=<n> handoffs=<n> rework_rounds=<n> cloud_runs=<n>`. Aggregation is a script, never Opus by hand.

### File-only lead handoff

For a lead using file pickup, the holding Sol keeps the ID printed when claiming OpenCode and runs `hx fly release --inbox CLAIM_ID --outcome "review complete"` with that ID. A delayed command carrying an earlier ID cannot release a newer claim. The team log stores the notice and release in one record. The allocating role reads it with `hx fly inbox`, even after OpenCode closes. Each line is JSON with the release ID, timestamp, holder and notice. Use the ID to recognize an entry already read. This command does not acknowledge the entry or establish that a person read it.

The allocating lead can make one new allocation require this route with `hx fly allocate pod1 --file-only-release` (or `pod2`). The flag applies only to that allocation lifecycle: the allocation, claim and release records carry `release_mode: file`; an ordinary `hx fly release` for that current claim refuses before terminal transport and names the exact inbox command. Retrying the same allocation without the flag does not downgrade it, and changing mode requires closing the lifecycle and allocating again. A fresh allocation defaults to the normal terminal release path, so file mode cannot leak into a later claim or pod.

The usual release still sends a terminal notice. File pickup only applies to a new release by its exact holder. Resolve any prior uncertain terminal delivery separately. Keep ordinary pod reports in the agreed task report file while the lead uses file pickup.

A prior unresolved terminal notice does not deadlock a later, independently bound file-only claim. The exact current holder may post `hx fly release --inbox CURRENT_CLAIM_ID` once when the log proves the old release used a different claim and allocation and occurs before the current allocation and claim. That write neither resends nor reconciles the old notice. Explicit proof for the old notice still reconciles only its own fenced lifecycle and never closes the current claim. A file-mode claim without a unique prior file allocation ID, exact file mode and coherent allocator identity is malformed: status and every release path fail closed rather than falling back to terminal release or synthesizing the missing binding.

Cross-version limitation: older runtime versions ignore the new flag and `release_mode` fields. Do not mix versions for an opted-in live allocation; upgrade every seat that may allocate, claim, release or read the log before relying on enforcement. The file-release inbox itself already existed, so an older reader can still read a written inbox record, but it cannot enforce the opt-in refusal.
