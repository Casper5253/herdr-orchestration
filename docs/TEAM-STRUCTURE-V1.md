# Team Structure v1.0 (live from 17 Dec 2026)

An experiment, not a final design (Jotarium F-33, inside EXP-P01). Optimise accepted outcomes per unit of resource and human attention, not the number of active agents.

## Seats

| Space | Seat | Role label | Program | Repo (cwd) | Duty |
|---|---|---|---|---|---|
| Leads | Opus | `lead` | Claude Code | any | Co-leads Layer 1. Owns Pod 2, portfolio priorities, releases and the final call. Talks to Casper. |
| Leads | Astra | `astra` | Codex gpt-6.3-astra, medium | herdr-orchestration | Co-leads Layer 1. Owns Pod 1, critical reviews, systems design and longer-term proposals across pods. |
| Pod 1 | Sol 1 | `sol1` | Codex gpt-6.2-sol | todo-rpg (Jotarium) | Owns the pod's workstream end to end. |
| Pod 1 | Devin Cloud 1 | `cloud1` | `devin --cloud -r` slot DEVIN-CLOUD-02 (Free) | cloud box | Implementation worker for Pod 1. |
| Pod 2 | Sol 2 | `sol2` | Codex gpt-6.2-sol | herdr-orchestration | Owns the pod's workstream end to end. |
| Pod 2 | Devin Cloud 2 | `cloud2` | `devin --cloud -r` slot DEVIN-CLOUD-01 (Free) | cloud box | Implementation worker for Pod 2. |
| OpenCode | DeepSeek | `opencode` | OpenCode deepseek-v4.1-flash | absolute paths | Flying resource: overflow implementation, research, second opinions, stand-in for an unavailable worker. Its own space (OpenCode segfaults in small panes). |

Team seats run Codex without the `codedb` and `davinci_resolve` MCP servers (`-c mcp_servers.codedb.enabled=false -c mcp_servers.davinci_resolve.enabled=false`): measured 17 Dec, a seat drops from about 1,000 MB to about 370 MB.

## Layer 1 decisions from 18 Dec

Opus sets portfolio priorities with Casper. Each lead chooses outcomes, order and acceptance within that scope for one pod. Each Sol decides how to deliver them.

| Owner | Decides alone | When to involve the other lead |
|---|---|---|
| Astra, Pod 1, `todo-rpg` and other repos outside `herdr-orchestration` | Accept, return or merge Pod 1 work. Allocate spare DeepSeek time across queues. Pick a consequential design question to challenge with the owning Sol or write a proposal for the next cycle. | Send Opus only the release instruction or a decision that changes scope, risk, budget or another pod's plans. |
| Opus, Pod 2, `herdr-orchestration` | Accept, return or merge tooling work. Own all main pushes, `hx activate`, Jotarium go-live and communication with Casper. | Ask Astra for a specific independent judgment when the answer could change a decision. |

Repo ownership determines gate 2 even when the other pod supplies the work. Only the owning lead reads the routine report. A lead who authors a change routes it to the other lead for independent review. For a conflict, send the decision needed, evidence and proposed tradeoff once. Opus has the final call on disagreements, scope, significant risk, and spend. Only Opus brings creator decisions to Casper.

On 18 Dec, Sol 1 sent Cloud 1 to recover the browser receipt for the already pushed `9066f062` under Q-1992. Astra checks that exact revision and sends Opus only the go-live request once it passes. In parallel, Sol 2 assigned Q-2000 to Cloud 2 under Q-1994. Astra challenged the wake and timing assumptions in the plan. Opus alone takes the routine tooling merge report.

### Daily workload target

Aim for 20% of busy seat minutes for both leads combined, 20% for both Sols and 60% for workers. On 17 Dec between 09:40 and 13:00 SGT, Sol 2 spent 130 minutes busy, Astra 75 and Sol 1 67. DeepSeek sat idle after 10:25 SGT. Cloud 2's eight turns in 190 minutes give no busy duration. Those records cannot establish a full split.

At the daily report, compare the board's shares with accepted outcomes and rework. Count concurrent seats separately and include deep sessions in lead time. Flag gaps in coverage. If leads exceed their share, remove duplicate reading and return routine work to Sol. If workers fall short, check blocked handoffs first. Give a free worker the next ready unit while the previous receipt goes through review. Keep long tests and implementation with workers.

## Authority and flow

- Sol decides decomposition, worker assignment, task branches, local commits and up to three fix rounds. Sol sends the reviewed result to the repo owner for merge.
- Information flow, two gates (creator, 17 Dec afternoon: "workers report to the pod leads, pod leads check/verify as a gate 1. then if ok it reaches leads who spot check and commit. leads should work pretty much in parallel and distribute load"). This replaces the morning's pods-to-Astra relay.
  - Workers (cloud panes, the flying seat) report to their pod lead only.
  - Gate 1, the pod lead: checks the receipt (`hx check verify`, the worker's evidence), runs only the targeted check for the risky part, gets cross-family review from a cloud pane or DeepSeek for consequential changes, then sends one line to its project lead: `MERGE <repo> <sha> receipt=<path> jotarium=<Q>`. The branch is on origin before the line goes.
  - Gate 2, the leads, in parallel and split by repo: Opus owns herdr-orchestration (only the lead seat can `hx activate`); Astra owns todo-rpg and every other repo. The owning lead spot-checks (reads the receipt and the stat, opens one risky hunk), merges locally, closes the Jotarium item and tells the pod. Pushing `main` stays with the lead seat, because Codex seats need approval for git push and no wrapper routes around that (Q-1969, 17 Dec): Astra sends `PUSH todo-rpg <sha>` and Opus pushes in one command. Cloud panes push their own `cloud/` branches. Golive of Jotarium stays with Opus: Astra sends `GOLIVE todo-rpg <sha> receipt=<cloud browser receipt>`.
  - Pod 1 (Jotarium work) sends to Astra; Pod 2 (hx work) sends to Opus. A pod on the other repo's work sends to that repo's lead.
  - A pod lead's turn is a gate, not a build: brief, check, send. Implementation and long test runs go to the pod's cloud pane or the flying seat. A pod lead busy for more than 20 minutes on one item is building; it hands the rest to a worker.
  - Astra chooses the next ready flying unit with the Sol who owns it. Either Astra or that Sol claims it. Only the holder briefs and releases the seat. The worker reports to the owning Sol.
  - Every unit gets its own Jotarium child item, created by whoever starts it (creator, 17 Dec: "I havent seen a lot of jotarium tasks come in recently"; kickoff rule: one item per unit, not one per project). A pod lead creates one under the parent item for each worker brief, fix round, review and live proof, names it in the message to the worker (`Jotarium: Q-…`), sets it `in_progress` with the label `seat:<seat>` for the seat doing the work (`seat:dev-cloud1`, `seat:dev-opencode`, `seat:dev-sol1` …) and swaps that label at each hand-off (the assignee field cannot hold a seat: agent tokens may only assign their own family), and closes it with `review: none` when its gate passes. Leads and Astra do the same for their own work (`seat:dev-lead`, `seat:dev-astra`). Jotarium's Agent work boxes read exactly this (Q-1974), so an item without the right seat label and status makes the creator's view wrong. Leads close the parent at merge.
  - Escalations (scope, spend, risk, a creator call) go to Opus. Astra and Opus settle cross-pod matters between themselves.
  - Opus faces the creator and runs no waiter. If Opus runs low on usage, Astra keeps reversible work moving. When Opus will be out for more than an hour while a push, go-live or creator card waits, Astra takes the lead seat with `Set-HerdrLead.ps1 -To <astra terminal>` and resumes from `.hx/checkpoints/lead.md`. Opus never routes around a Sol to its worker.
- No raw hc writes for pod leads (creator, 17 Dec: "sol 2 keeps running into permission requests. can we solve this structurally"). Codex applies the strictest matching rule, so `hc keys|label|put|send|run ...`, even with `--help`, always prompts. Read `~/.herdr-team/hc-help.txt` for hc help. Use `hx fly claim|release` for the flying seat and `hx cloud worker keys cloud2 ctrl+u` for your own cloud pane (use your pane role). Team Codex launchers disable both computer-use plugins. Capture browsers headless.
- Never wait inside a turn. A seat waiting on a worker, a background run or a reply ends its turn. The finish note or the next message wakes it. Codex can steer a running turn, but a seat waiting on a background terminal can still delay its response.
- Use ordinary `hx say` for reports and follow-ups. They steer running Codex turns in the v1 lead seats (lead, Astra, Sol 1 and Sol 2). New brief pointers stay held until the recipient is idle. The team lead can use `hx say --now` to steer a new brief. `--force` stays for recovery and control.
- One message per seat per turn. In the v1 Codex lead seats, a new follow-up replaces held follow-ups from the same sender for the same recipient, task and session. Reports and new briefs keep their own records.
- Direct agent-to-agent messages are fine when they save a handoff; the owner of the item stays the owner, and the message is logged by `hx say`.
- Independent assurance: the author is never the reviewer. Sol reviews its cloud worker's diff; for consequential changes the other Sol, Astra or Opus reviews.

## Astra deep sessions

Creator, 17 Dec: "we need to create an alley where we can enable astra to do these intricate design sessions either instead of or in parellel with the current approach of team coordination ... track Astra usage or Codex usage and see at the end of the day or at the end of the week ... that we still have quite a bit left. Then we can just give it a big bounded task".

- Astra handles bounded reviews and horizon design alongside Pod 1. A longer deep session runs in a second Astra seat (`dev-astra-deep`, launcher flag, same pod-free Leads space, about 370 MB), so coordination never stops and the design work gets a clean context.
- Trigger: Codex has only a weekly window on this plan (measured 17 Dec: 14% used, 0.8 of 7 days elapsed). Opus checks at the day report and at each weekly reset minus two days. If the weekly used share is at least 15 points under the elapsed share, or the reset is under 48 hours away with more than 20% left, Opus opens one deep session.
- One bounded brief per session, with an outcome and a stop: a design document, a prototype or a redesign proposal the pods can build from, never open-ended work. Astra hands the result to Opus; Opus turns it into pod items.
- Queue (the creator's picks): Kintsugi game design and graphics (chill-game, three.js); algo-trading next-level redesign (algo-trading, QuantLab) before the pods build it; process evaluations of this team. The queue lives in Jotarium under the Astra deep sessions item.

## Talking to a cloud worker

- The cloud box cannot read local files and cannot run `hx say`. Send it a self-contained brief with `hx say cloud1 '<text>'` (or `cloud2`): repo URL, base commit, a fresh branch name `cloud/<item>-<slug>`, the acceptance command, and "finish with one line: CLOUD-RESULT branch=<b> commit=<sha> tests=<cmd> <result>". The session keeps its last branch between briefs, so always name a fresh one.
- Network and git inside the cloud box (Opus, 17 Dec; scoped by Q-1972): the local laptop Devin deny list does not apply there. `hx say` appends the cloud-only prompt policy from `team/boundary.json` to a verified, attached Free v1 `cloud1`/`cloud2` pane; local Devin panes, print workers and unverified panes keep the local policy. On the disposable cloud VM, in its own fresh private branch `cloud/<item>-<slug>` only, a cloud worker may `git clone` and `git fetch` the team's own GitHub repos, `git checkout`/`git switch` to its base and private branch, and `git add` plus a local `git commit`. It may also install the repo's own locked dependencies and test tooling on the cloud box (`npm ci`, `npx playwright install --with-deps <browser>`, `pip install -r` of the repo's lockfile): the box is disposable and Free. It may push only its own task branch with `git push origin cloud/<item>-<slug>` (lead decision, 17 Dec, cc70d35: every cloud result reaches the pod lead as a pushed branch, with no further approval). Every other remote write stays denied, and the policy explicitly disallows protected `main`/foreign refs, force and history rewrites (`--amend`, reset, rebase, filter, reflog, clean, branch force/delete), deployment and publishing (`gh`, `npm publish`, deploy commands), secrets (`.env`, `.ssh`, credential files), and out-of-scope network commands (`curl`, `wget`, `ssh`, and friends). Nothing else from the network, and never secrets. Start every cloud brief with "First `git fetch origin` and check out <base sha>". Never point a cloud brief at a local path such as `~/.claude/skills/...`: paste what it needs.
- Its pane is a child of the pod's Sol: when it ends a turn, hc types a note into Sol's composer. Read it with `hc read dev-cloud1`.
- Fetch its branch locally, review the diff, run the targeted tests, then send the merge request. Never let a cloud test touch the real `~/.herdr-team` state or the live Jotarium.
- Free mode only. The footer must read `Cloud · Free`. Never start a new cloud session in a slot's place; a dead slot is marked unavailable and Opus opens a Jotarium do card for Casper.

## The flying DeepSeek seat

1. Check availability with `hx fly status`, then claim the seat with `hx fly claim Q-123` using the current task reference.
2. Brief it with `hx say opencode 'New brief: read <abs path> and do exactly that.'`. Only the holder briefs it.
3. Release with `hx fly release` when its report is in.

## RAM (16 GB laptop, measured 17 Dec)

Idle seat costs: Claude lead 510-630 MB, Codex seat about 370 MB, Devin Cloud pane 80-200 MB, OpenCode about 400 MB. All seven seats idle left 3.0 GB free (the creator's Chrome alone holds about 3.8 GB). Heavy runs: Jotarium go-live browser stage peaks at 10.7 GB (Q-1913), the rain job at about 2 GB.

| Free RAM | Rule |
|---|---|
| 2.0 GB or more | One heavy local run at a time (a build, one browser spec, a test suite). |
| 1.2-2.0 GB | No new heavy local run. Unit tests for touched files only. Whole suites and builds go to a cloud worker. |
| under 1.2 GB | Park the flying seat after its current turn, then Astra if idle. Never kill a busy seat. Tell Opus. |

The threshold alone does not prove fit (Astra, critique 5): start a heavy local stage only if free RAM minus that stage's measured incremental peak stays at or above 1.2 GB. A stage with no measured increment runs on a cloud worker. Check with `hx usage` (memory block, measured) before starting anything heavy.

Before running a cloud worker's branch locally, Sol inspects its commit range (stray commits) and test isolation (no real `~/.herdr-team` or live data), then reviews once. Fixes and slot recovery count against the original job's METRICS. Whole-repo test suites and builds run on the cloud workers by default.

## Measurements kept for the experiment

Every report keeps the herdr-team format. Pod leads add one line to their report: `METRICS: assigned=<iso> done=<iso> escalations=<n> handoffs=<n> rework_rounds=<n> cloud_runs=<n>`. Aggregation is a script, never Opus by hand.
