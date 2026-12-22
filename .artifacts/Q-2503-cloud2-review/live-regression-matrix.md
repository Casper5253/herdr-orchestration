# Q-2503 live regression matrix — standing rules and cloud admission preservation

Builds on the earlier merge-preservation report (this session's `q2510-merge-preservation.md` on `cloud/q2511-live-evidence-pod2`); cross-checked against prior review commit `d9679f9` context where applicable. Exact live fixtures read from `tests/test_q2510_devin_rules.py` lines 189/455/491/502.

## 1. Fixture-retirement hazard — exact evidence

Four fixtures construct `_auth_member("dev-opencode", role="opencode", kind="opencode", address="t8")` and policy `lead_role: "claude"`. After Q-2503 integration these labels are retired aliases. Critical distinction: the fixtures still PASS post-integration only because the rules logic is string-agnostic — they test a DEAD TOPOLOGY while appearing green. Migration risk: a hasty fixture migration that renames `dev-opencode`→`dev-devin1` could COLLIDE with the existing devin roles in the same fixture (e.g. `dev-devin` target at line 189-191) and accidentally erase the worker/target distinction — coverage silently destroyed while the test still passes. Each migration must keep member count and role distribution isomorphic.

## 2. Named integration scenarios (must all pass post-integration)

| # | Scenario | Preservation requirement |
| --- | --- | --- |
| R1 | devin-rules init launcher | emitted for exactly devin1/devin2/flat-devin topologies; none for sol-orch; byte-shape unchanged |
| R2 | `devin-rules` direct-main dispatch | stays in the direct-main dispatch set; `alias` stays OUT of it |
| R3 | standing-rules propagation fail-closed | error propagates, never regresses to catch-all tolerate |
| R4 | canonical coordinator alias vs existing devin role | `coordinator` is the canonical spelling post-Q-2503; `sol-orch` resolves through it; pre-relabel incidents pend recipient-unverified rather than delivering to stale or wrong identity — and the devin builder roles (devin1/devin2) must NEVER be captured by coordinator resolution |
| R5 | cloud brief admission | say cloud-brief-policy raise inside `_deliver` preserved through the hand-splice region — exact behavior: briefs to cloud workers admitted only through the policy path, never direct |
| R6 | manual rules write denial (fixture at line 189) | nonlead manual write denied — post-integration fixture must use canonical roles but pin IDENTICAL denial semantics |
| R7 | cold-init race (test_q2510_cold_init_race.py) | init-vs-first-use race semantics unchanged; no regression in the rules-file creation ordering |
| R8 | cloud policy (test_say_cloud_policy.py) | admission gates unchanged order and semantics; force semantics unchanged |
| R9 | devin pane denial (test_say_devin.py) | pane-denied line shape preserved — the fixture reads `devin.pane_denied_line` output |

## 3. Canonical-coordinator vs devin-role disambiguation

The sharpest integration risk: coordinator alias resolution must terminate at exactly one canonical identity. Fixture proof required post-integration: roster with sol-orch + devin1 + devin2 where (a) control to `coordinator` resolves to the orchestrator only, (b) work to `devin1` never cross-resolves, (c) retired spellings (opencode/codex/claude/fly as roles) fail closed unknown-member. Unknown pending combined candidate: whether resolution is implemented in role-resolution or aliasing layer — the prior review flagged label-handling divergence (Q-2506 fails closed, safe direction).

## 4. Unknowns pending the combined candidate

1. Whether fixture migration is in-scope for the integration commit or deferred — if deferred, dead-topology fixtures are a known-false-green hazard the integration commit message must name.
2. Whether `devin-rules` init emission order interacts with any Q-2506 relabel step.
3. The exact dispatch-set membership post-integration — must be diffed at the gate, not assumed from this audit.
4. Whether cold-init race fixtures reference any retired label indirectly through policy dicts.

All four are verification steps for the combined gate owner, not blockers to this report.
