Load the poteto-mode and herdr-team skills. Use poteto-mode, Feature playbook. Open your report with the goal, the playbook and the principles you applied.

Jotarium: Q-1258

## Goal
Add property tests to Jotarium that come from bugs we already fixed, starting with the reward economy. The creator shared poteto's prompt "turn every bug we've ever fixed into a property test" and said "lets just log this all, explore it and where relevant implement", then chose to build it (Q-1249). We have no property tests anywhere yet. `fast-check` is already installed as a dev dependency (lead did it; package.json and package-lock.json are changed, leave them).

## Do
1. Find the pure domain functions that pay XP, gold and rewards, settle, and run maintenance (start in `src/shared/domain`, `src/shared/update.ts`, `src/server/commands`). Name the data shape and the invariants first.
2. Seed the properties from real past fixes. Read these commits with `git show`: e1c75bf (a task with children pays its own value), 423df50 (crowns pay once), 0e6a87a (ritual reward cap), b0c64f0 (treat notice says paid, not gained), plus any other economy fix you find in `git log`. Also the decision that a completion pays exactly once (search docs for D-82).
3. Write fast-check properties, at least: a completion pays exactly once whatever the replay or order of commands; settle and maintenance are idempotent (running twice equals running once); no balance or count ever goes negative; a capped reward never exceeds its cap. Put them next to the code as `*.property.test.ts` so vitest picks them up. Keep runs fast (numRuns that keeps the whole file under 5 s).
4. Prove each property is real: for each, temporarily reintroduce the original bug in your working copy, show the property fails with a shrunk counterexample, then restore the fix. Record each failing counterexample in the report. Leave the code exactly as it was afterwards.
5. If a property finds a real current bug, stop and report it with the counterexample; do not fix it in this brief.
6. Run only the new test files plus `npm run typecheck`. Do not run the full check (lead does it).

## Rules
Work in this checkout (todo-rpg, main). No git writes, no installs, never delete files, never print tokens, never port 4180 or the real save. Only add test files; no product code changes.

## Report
When done or blocked, run `hx say lead '[team report from dev-opencode] STATUS: done|blocked. WHY: ... CHANGED: ... TESTS: ... NOTES: ...'` as your last action. No apostrophes inside the quotes. If that fails, write the same text to `.artifacts/q1258/report.txt`.
