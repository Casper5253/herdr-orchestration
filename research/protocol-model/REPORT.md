# Q-1313 · What survives a crash or retry in hx coordination

**Goal.** Determine which coordination guarantees survive concurrent callers, a process exit or a lost reply. **Playbook.** Investigation. **Principles applied.** Prove It Works required an isolated production assertion for each implementation finding. Model the Domain made the project, task, seat and routing decision separate identities. Make Operations Idempotent led us to check both the state visible after an interrupted publication and what repeating the same request does to it.

## Result on 2 December 2026

**Measured.** Five proposed guarantees fail on the current checkout at `f260a5d`. Three of the six December 1 failures still reproduce. The original tests for the other three now pass. Two additional tests fail at their intended assertions. All 12 research tests completed, with five failures and seven passes. Read-only Git status showed no tracked changes in the production modules checked. The fixtures use synthetic files and host observations. [Current pytest evidence](scratch/pytest-final.txt) · [December 1 evidence](scratch/pytest-initial.txt)

| ID | What happened in current hx | Smallest failing model checked | Repair |
|---|---|---|---|
| K1 | Both callers entered one lock-protected section during dead-owner recovery. | 2 waiters, 24 states, 6 transitions to failure | [Stable lock ownership](fixes/01-lock-recovery.md) |
| T1 | Reopening after an interrupted task publication allowed a second open task to own the same file. | 2 tasks, 13 states, 3 transitions | [Authoritative admission](fixes/02-file-admission.md) |
| S1 | Closing B/build removed A/build's machine reservation while A remained assigned. | 2 projects and 1 seat, 10 states, 2 transitions | [Project-qualified reservation](fixes/05-session-scope.md) |
| P1 | An interrupted ordinary first checkpoint left its task pointing to a missing file. A successful retry repaired it. | 1 checkpoint, 4 states, 2 transitions | [Checkpoint publication order](fixes/07-first-checkpoint-publication.md) |
| R2 | After the first rollback activated B, losing the reply and retrying reactivated A. Both builds were valid synthetic installs. | 2 builds and 1 retry, 5 states, 3 transitions | [Targeted rollback retry](fixes/08-rollback-retry.md) |

**Inferred impact.** K1 affects subsystems that rely on the shared lock implementation. T1 also fails with exclusive locking because task and lease publication are separate. R2 matters when a caller cannot tell whether its first request took effect. The current two-way rollback can also be requested intentionally. The failed assertion concerns two attempts at one logical request.

**Measured changes since December 1.** T2's generic done command now writes a completion checkpoint. T3's repeated failed status now leaves the attempt count at one. C4's repeated confirmation of one proven lead recovery now consumes one guard charge. The historical witnesses and fix criteria remain available. The current green T2 test establishes the named command path; it does not establish that every legacy snapshot contains a valid checkpoint. [Status writer](../../hx/ledger.py) · [Recovery confirmation](../../hx/context.py) · [T2](fixes/03-completion.md) · [T3](fixes/04-failure-retry.md) · [C4](fixes/06-lead-confirmation.md)

## Conformance with real records

**Measured.** The saved scan read 421 rows from 24 routing journals. Of 299 events with a decision identity, 206 were decisions and 93 were outcomes. Twelve of the 13 outcomes missing a local predecessor matched an earlier decision in another project. Joined replay accepted 92 outcomes. One remained unbound, at Herdr routing line 109 on November 23 at 07:26:40.362644 UTC. Its cause is unknown. No joined decision repeated illegally. The 76 unkeyed outcomes and 46 other journal rows are outside that judgment. [Replay findings](CONFORMANCE.md) · [Timestamped evidence](scratch/replay-current.json)

**Measured.** Thirteen task snapshots contained 438 tasks, including 349 done. Fourteen done rows had no checkpoint reference, six in Herdr and eight in todo-rpg. Their recorded last updates predate the current fix. The snapshots exposed zero exact path overlaps across open, unreleased tasks within a ledger. They contain no sequence of intermediate lock or lease states. [All 14 observations](scratch/replay-current.json)

## Invariant verdicts and bounds

**Measured model results.** BFS exhausts each reachable graph separately. Bounds of one establish single-actor behavior, two distinguish competing owners or publications, and three exercise a third contender against the two-slot limit. Distinct old, previous and target installs expose a torn pair. A repeat is sufficient to distinguish one charge from two. These are witness bounds, not cutoffs proven sufficient for arbitrarily many actors. The checker emits 62 rows covering baselines, historical variants, structural controls and mutations. Eighteen rows identify a mutation target explicitly, and L2 has its own broken variant. [Property definitions](INVARIANTS.md) · [Full state and edge counts, traces and controls](scratch/checker-current.jsonl)

| Properties | Exhaustive bounds and verdict | What the check distinguishes |
|---|---|---|
| K1 / T1 | 1, 2, 3 waiters or claimants. K1 explores 5/24/112 states. T1 explores 5/13/29. Each first fails at 2. | A generation-aware abstract lock control explores 5/18/61 states cleanly. Ledger-authoritative admission explores 5/9/13 cleanly. |
| T2 / T3 | Current normal status paths, 1 task, 6 states. Both pass. Historical mixed paths, 9 states, both fail. | Skipping checkpoint publication breaks T2. Counting the same failed request twice breaks T3. |
| S1 | 1 or 2 projects with the same local ID and one seat, 3/10 states. Fails at 2. | Records carry a project-local task identity into a machine-wide close operation. |
| B1 / B2 | 1 accepted, stable outbox identity, 11 states, both pass. | The model detects acceptance before persistence and re-submission after an ambiguous effect. A fresh invocation that creates a new identity and a live claimant outlasting its term are outside this guarantee. |
| C1 / C2 | 1 worker, one delivery contender and budgets of 1/2, 24/58 states, both pass. | Mutations admit overlap or disregard the last idle observation. This models effective reservations and sampled host status. Actual idle between the final sample and host action is unverified. |
| C3 / C-budget | At budget 1, one-send and configured-budget rules pass. At budget 2, strict one-send fails in 9 steps and the configured bound passes. | Current decision code admits count 1 and refuses count 2. Allowing an extra charge breaks C-budget. The second eligible compaction is policy behavior. |
| C4 | 1 physical recovery and 2 confirmations, current identity-aware control 6 states, passes. Historical increment-before-cleanup graph 9 states, fails. | The original fault test now passes after an interruption between guard publication and pending cleanup. |
| D1 | 2 contenders with 0/1/2 fixed panes, 12/9/3 states. With 3 contenders, 28/16/4. All pass. | Relaxing capacity admits a third counted session. The source samples panes before locking the slot table. The proof assumes a fixed roster and unexpired, intact slot records. A changing host roster remains unverified. |
| H1 / H2 | 1/2 stable step identities, 4/15 states for H1. One completion and one append, 8 states for H2. Both pass. | Appending without identity merge duplicates a step. Removing the shared checkpoint lock loses an acknowledged append. Real hx preserved the step in both serialized orders. |
| V1 | 2 trees × 2 commands × 2 exit classes, 90 states, passes. | Ignoring tree identity accepts an unrelated passing receipt. Explicit command matching and complete receipt replacement are assumptions of this projection. |
| R1 / R2 | R1, 3 distinct installs and 7 states, passes. R2, 2 installs and 5 states, fails. | Publishing a mixed pair breaks R1. An explicit fixed rollback target eliminates the R2 witness in 4 states. |
| P1 / P2 | 1 first publication, 4 states. P1 fails. Every state has a path to a usable checkpoint with retry for P2. | Refusing repair when the reference already exists traps one state. Real retry produced a checkpoint that passed validation. |
| I1 / I2 | 1/2 projects with the same task ID, 5/25 states. Verified lookup and repair both pass. | Trusting the stale index returns a closed task. Disabling total sync traps 5 of 9 states with a stable ledger. A real interrupted close left a raw index entry that verified lookup filtered and total sync removed. |
| L1 | Outbox 11, worker 24/58 and activation 7 states. Every state has a path to disposition, release or a fixed target, respectively. | Removing stale-claim resolution, worker release or pointer replacement strands 2, 10 or 6 states at the checked control bounds. This is possible recovery with the named operator actions. A permanently held brief can remain pending. |
| L2 | After the last exit, all 7 activation states reach the fixed target under available artifacts and successful operations. Cumulative winning counts are 1, 2, 3, 5, 7. | Disabling resume from the already-installed phase leaves one trapped state. |

## How to check the evidence

From the repository root, run one command at a time in PowerShell. The first command prints expected negative witnesses and exits zero. Replay reads the current corpus, which can change. Pytest names every pass and failure. Its expected exit code at this checkout is 1.

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:TMPDIR = (Resolve-Path research/protocol-model/scratch).Path
$env:TEMP = $env:TMPDIR
$env:TMP = $env:TMPDIR
python -B research/protocol-model/check_model.py
python -B research/protocol-model/replay.py
python -B -m pytest -q -rA --capture=sys -p no:cacheprovider --confcutdir=research/protocol-model/repro --tb=line research/protocol-model/repro
```

The five expected failing test IDs begin with `test_k1_`, `test_t1_`, `test_s1_`, `test_p1_` and `test_r2_`. Each failed at the property assertion. An exception during setup is a different result. [Original six fixtures](repro/test_invariants.py) · [Continuation fixtures](repro/test_publication.py) · [Current output](scratch/pytest-final.txt)

**Where the model meets the source.** The state map identifies the writers, source functions, durable boundaries and host observations. The three lifecycle diagrams distinguish current transitions from historical shortest witnesses. The checker uses predecessor links for shortest paths, backward reachability for possible recovery, and a separate all-successor fixed point for L2. [State and action map](STATE-MAP.md) · [Diagrams and shortest traces](STATECHARTS.md) · [Checker](check_model.py) · [Graph engine](engine.py)

**Evidence limits and next check.** The study establishes finite model results and isolated behavior in the loaded source. It does not measure power loss, actual host delivery or a globally consistent snapshot of live providers. The highest-value follow-up is to recheck the subsystem composition after K1 and T1 change, including competing checkpoint, lease and index writers. A second target is ownership of the interval between a pane sample and slot publication, including expiry while provider work is still running. Live routing history supports decision/outcome conformance only. It cannot settle either question.
