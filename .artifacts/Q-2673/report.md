# Q-2673 — Windows launcher placement-replay harness, prepared for local execution

Base: clean branch from exact main `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7`.
Brief commit `3d7f6e872819dd9d44e9d19c7104800d8c50d90b`. Q-2589 result
`0cf28b6f` and Q-2609 fixture `04ec92ea` read via `git show` only — nothing inherited.

## What is delivered

`.artifacts/Q-2673/harness/` — portable PowerShell package a local Windows
builder runs against the REAL unmodified `team/Start-HerdrAppTeam.ps1`:

- `Fake-Host.ps1` — synthetic stateful host implementing the complete external
  surface (hc ls/get/label/run/wait; herdr-app ls + space.new/space.rename/
  pane.focus/terminal.keep/terminal.kill; hx muse status/cloud worker reserve/
  attach/devin-rules init). Fails closed (exit 3) on anything else. Logs every
  invocation before acting. `terminal.keep` models focus-anchored placement and
  the incident silent-no-op (exit 0, zero state change — the Q-2609 hypothesis).
- `Invoke-PlacementReplay.ps1` — isolation preflight (refuses unless all three
  tools resolve inside the shim dir and USERPROFILE/HOME/policy/registry env
  are harness-local), seeds a fully-launched v1 team, executes the real
  launcher in a child process, evaluates assertions, writes proof JSON,
  cleans up in `finally`.
- `README.md` — exact invocation, expected failing assertions, proof format,
  cleanup, limits.

**Windows execution is pending** — no PowerShell on this VM and installation is
denied by policy; nothing here was executed against the real launcher. The
harness PS1 itself is syntax-checked only by static balance heuristics; first
real run may surface trivial syntax fixes that do not alter the design (stated
in README). Stated seam note: no production edits were needed — the launcher's
PATH-first `Resolve-HostTool` design is a sufficient isolation seam; had
resolution been install-dir-first, the minimal seam needed would have been a
`$env:HERDR_HOSTTOOLS_DIR` override, which does not exist today.

## Scenario coverage vs brief

- failed 15s pane wait + restarted worker outside pod: incident scenario — t42
  (devin2, pod 2) live with correct identity/cwd, no pane anywhere, keep
  exits 0 silently; expected failure artifacts A1–A4
- already correct placement: P2 pin (zero keeps for already-paned terminals)
  plus control scenario B1–B3 (honest placement completes in Pod 2)
- correct identity/role/pod: P3 pin (labels diffed before/after)
- unrelated panes untouched: P1 pin (no keep/kill on foreign terminals)
- safe failure: P4 pin (no partial/mis-space placement after the failure)

## Executable evidence in the locked venv (15 passed)

`tests/test_q2673_harness_static.py` machine-checks against exact sources:
(1) isolation coverage — every native invocation in the launcher is mediated
by `$hostTools`, no unshimmed process/network primitive exists, PATH resolution
precedes install-dir fallback; (2) fake coverage — every (tool,verb) the
launcher emits is in the fake's dispatch, unknown verbs exit 3; (3) seed
consistency — runner seeds every v1 role from the real policy.json, incident
state matches the Q-2609 fixture shape (t42 paneless, silent keep mutates no
state); (4) structural pins — defect structure confirmed present on this base
(`terminal.park` absent everywhere, 15s throw-only wait), preflight refusal
present, brace balance, README completeness.

## Scope

`tests/test_q2673_harness_static.py` + `.artifacts/Q-2673/` only. No production
edits, no live app/panes, no resets, no browser, no full suite, no integration.
