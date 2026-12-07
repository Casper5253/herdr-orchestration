# herdr-orchestration

`hx`: a small control plane for a three-agent coding team (Claude Code as lead, Codex, OpenCode) running side by side in Herdr panes. It routes work by subscription headroom, picks model and effort, tracks task ownership, and compacts agent context at task boundaries. It is standard-library Python plus a few hooks and skills, with no server or database.

## What's here
- `hx/`: the CLI. `hx usage` (budget per pool), `hx route` (worker, model, effort), `hx task` and `hx checkpoint` (ledger and handoff state), `hx context` and `hx compact` (protected compaction), `hx ocrun` (one-off OpenCode, Codex or Devin SWE-2.1 worker in a visible window), `hx next` (the next unit of work that does not need the creator).
- Devin SWE-2.1 worker (free until 10 Dec 2026): `hx ocrun --worker devin --model swe-2-1-xhigh --cwd <repo> --prompt-file brief.md`. Design in `docs/ARCHITECTURE.md` (Devin section), evidence in `docs/audit/devin.md`, worker permissions in `team/devin-worker.config.json`, live check `python -I tests/live_devin_acceptance.py`.
- `hooks/`: Claude Code status line, PreCompact and SessionStart(compact) hooks.
- `skills/`: `herdr-team` (collaboration contract) and `hx-router` (lead playbook), shared by all three agents.
- `team/`: Herdr team launcher and per-agent trust config (`-Devin` adds a Devin SWE-2.1 pane). `install.ps1` installs it.
- `policy.json`: model ladders, pool caps and context limits.
- `docs/`: `ARCHITECTURE.md`, `FINDINGS.md`, `MUSE_MAIL.md`, and provider audits.

## Related
- [agent-memory](https://github.com/Casper5253/agent-memory): the shared Obsidian memory (session capture, project notes, `mem search`).
- Skills reach all three agents through [pstack](https://github.com/cursor/plugins/tree/main/pstack) by Lauren Tan, which is not part of this repo. `install.ps1` copies the two skills above into a local pstack install and runs its sync.

## Use
Windows, Python 3.11+, Herdr 0.9, and the three agent CLIs.

    python -m pytest tests -q
    powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
    hx usage
    hx route --kind feature --size medium
    hx next --weight light

`install.ps1` backs up every file it replaces as `*.bak-<timestamp>`. Paths in `team/claude-settings.json` point at this repo's location on the author's machine; adjust them for yours.

One-off `hx ocrun` briefs report through the final message. Use this report step:

    End with a final message listing changed files, test results, and unfinished work.

Ocrun refuses a Report step that requires `hx say`. Each run gets its own
`ocrun-<worker>-<task>` sender label and loses the caller terminal identity.
The JSON result includes `sender`, a final-message preview, and `final_message_file`
pointing to the full `final.md` in the run directory. Failed runs print their
classified failure reason to stderr. Persistent teammate panes still use `hx say`.

## Check receipts

Workers run their final full check through `hx check` from the repo or worktree root:

    hx check -- npm run check

It runs the command on a clean or dirty tree and writes `.hx/receipts/<tree>-<slug>.json` with the repo, the exact git tree, the base HEAD commit, command, start and end, duration, exit code and the last 40 output lines. For a clean tree the tree is HEAD's and the file is named by the commit. For a dirty tree the tree includes tracked changes and untracked files that are not ignored. It is built through a temporary index, so the real index, working files and HEAD stay untouched, and the file is named by the tree. It exits with the command's code. Report the receipt path with the result.

Receipts also record `lock_wait_s`, `memory_wait_s` and `memory_wait_timed_out`, the seconds spent waiting for the heavy-run lock and for free memory, and whether the memory wait timed out. Run any command under the same lock and memory wait with `hx heavy -- <command ...>`. It writes no receipt, exits with the command's code, and prints one line when it has to wait and why. `hx heavy --status` shows the same holder as `hx check --status`.

The lead verifies the receipt instead of rerunning a check a worker already ran on the same code:

    hx check verify HEAD --command 'npm run check'

`verify` exits 0 only for a passing receipt whose tree equals that commit's tree and whose command matches. A commit with a different tree fails and says the trees differ. A rerun of the same tree and command replaces its receipt atomically; a failed run stays visible and fails verification.

## Context boundaries

`hx task done <id>` validates the completion checkpoint, runs the owning agent's context decision, and returns it in `boundary`. For pane work without a ledger task, run `hx boundary <agent>`. Both append a disposition to the project's `.hx/context-boundaries.jsonl`: `keep`, `defer`, `unknown`, `refused`, or `recovery-needed`, with session telemetry and `readiness` (`ready` or `held`). These operations recommend recovery; they do not execute compaction.

`hx say` holds worker messages at or above the policy's pressure threshold and exits 1 with recovery commands. Use `hx say --force <agent> '<message>'` for intentional recovery/control messages. Reports to the lead remain reachable. Unknown or stale telemetry retains the existing send behavior.

`hx say` also keeps an ordinary brief in the outbox while the target has an active or unknown compaction operation. Run `hx say --pending` after `hx context recover` verifies the operation. Initial reports to the lead and initial sends with `--control` or `--force` can bypass the compaction hold. Pending retries always wait for the hold to clear. Use `hx compact <agent> --quick` for a manual compaction. It records the operation before it types `/compact`.

A worker reset starts a new provider session only on its first message, so hx still reads the old session and would hold the message that creates the new one. Send the reset through `hx reset <agent>` (from Python, so a leading `/` is not mangled) or record one you sent yourself with `hx boundary <agent> --reset-sent`. Either clears the pressure hold for that worker until a different session id is sampled, for at most `context.reset_grace_min` (default 10 minutes). After that an unchanged session holds again as a fake reset. `hx reset` refuses a busy agent and the Claude lead.

An idle pane without a registered task gets concrete recovery steps: register and checkpoint the work, then protected native compaction. Every provider recovers with `/compact`; `hx compact` types it as keys and presses Enter once more when the provider's command menu keeps it staged (Devin and OpenCode). `/clear` (OpenCode `/new`) is only a manual reset through `hx reset`. No working agent is cleared automatically.

For the Claude lead, use a stable work-item key, for example `hx boundary dev-claude --work-item release-203`. Pass the same key to `hx context self-compacted dev-claude --session <session> --work-item release-203` after following the returned steps. A task boundary uses its task id; otherwise the saved lead checkpoint's Objective supplies a stable fallback key. Without either, the decision asks for `--work-item`. The loop guard is per item; the cooldown remains per session.

Journal write failures are reported as command failures. Task completion has already saved its validated checkpoint/status at that point; retry the boundary operation to record the disposition after repairing storage.
