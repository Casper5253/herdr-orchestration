# Q-2583 — Executable failing replay: 23 Dec `hx reset` 7/7 failure

Target: `origin/main` exact `b019ed1cb16323a372fc4bc4d2fed8f4ede980a7` (task branch
based directly on it). Hypothesis source: Q-2610 fixture/report
(`eccddc1a4d1e3b362c36631714a32f16016fc780`, read via git show — not merged).
Tests: `tests/test_q2583_reset_replay.py` — the ONLY test file added; no product
correction anywhere. Fake host: every `hc` subprocess invocation scripted
(`host.spawn.run` intercepted); the code under test is the REAL reset entry point
(`Controller.reset`), lease reservation/wedge logic, `HcHost.send_slash` staging,
`_staged_command`/`_composer_text` verification, and new-session verification.

## Hypothesis recheck against updated main b019ed1c — all three confirmed present

1. `RESET_COMMANDS` (context.py:46) still lacks codex — confirmed.
2. Transport/verification collapse in `reset` (context.py:1279) — confirmed.
3. New-session-id verification (context.py:1283–1307) vs OpenCode idle session
   retention (docstring context.py:180+) — confirmed.
4. Wedge reservation (context.py:1232–1241) — confirmed. No `reset --all` — CLI
   still single positional agent only (__main__.py:315–319).

## Exact cases — before-state run: `4 failed, 4 passed`, pytest exit status 1

### Replays (FAIL — demonstrating the defects)

| case | test | exact failure |
|------|------|---------------|
| 1 Codex 'not configured' | `test_replay_codex_reset_types_slash_new` | `ValueError: no reset command is configured for codex; send the reset yourself and record it with hx boundary dev-codex --reset-sent` — raised before lease reservation and before any key; manual `/new` enter enter staging exists in `send_slash` but is never reached |
| 2 Devin indistinguishable failure kinds | `test_replay_devin_failure_kinds_are_distinguishable` | transport refusal (keys nonzero exit) and missing composer evidence (keys land, screen unreadable) produce the IDENTICAL error `host did not accept the reset keys (owner dev-lead)` — byte-equal, assertion proves equality; matches incident wording exactly |
| 3 OpenCode idle 'outcome unknown' | `test_replay_opencode_idle_reset_verifies` | keys accepted and composer verifiably cleared, yet `RuntimeError: reset keys went out but no new provider session was observed; outcome unknown` — SYNTHETIC label: scripted pane keeps pre-reset session id per the documented OpenCode behavior; no real provider behavior assumed |
| 4 Devin pane-stable session (structural, NEW finding beyond Q-2610) | `test_replay_devin_without_reported_session_can_never_verify` | when the seat reports no `agent_session`, `_session` falls back to `devin-pane:<address>` — constant across any reset — so even perfectly accepted keys can never satisfy new-session verification: same `outcome unknown`. HYPOTHESIS labeled synthetic: whether real Devin panes report a rotating agent_session is unverified and must be pinned on Windows |

### Pins (PASS — safe behavior / structural facts)

| test | what it pins |
|------|--------------|
| `test_pin_wedge_blocks_reservation_retry` | after an unverified failure the next reset is refused inside the lease BEFORE any key — the wedge is safe-by-design (and is the incident's 7/7 multiplier) |
| `test_pin_reservation_retry_verifies_when_session_changes` | stale-evidence escape works: once the provider session rolls over, the next attempt verifies through the reservation with zero keys sent — the safe retry path |
| `test_pin_busy_refusal_happens_before_keys` | non-idle seat refused before any key — `--all skips busy` semantics trivially safe per-seat; `--all` itself absent |
| `test_pin_reset_all_absent_single_agent_only` | structural fact: no batch reset exists on b019ed1c |

## Distinguishability map (as briefed)

- **stale evidence**: cleared safely by the reservation verified-path (pin 2) — no defect
- **transport failed** vs **verification failed**: indistinguishable today (case 2) — defect
- **identity/busy refusal**: raised before keys with distinct messages — safe (pin 3, plus cloud/lead refusals untouched)
- **unchanged provider session with verified reset evidence**: exactly case 3/4 — the keys-verified-but-unproven state is real and the error collapses it with genuine non-resets — defect
- **reservation retry**: blocked wedge (pin 1) + verified escape (pin 2) both safe

## Reproduction

```
.artifacts/cloud-env/Q-2583/bin/python -m pytest tests/test_q2583_reset_replay.py -q
# 4 failed, 4 passed — exit status 1 (full output: full-run.txt)
```

## Limits

Synthetic replay: all provider behavior scripted; nothing executed against real
panes, no resets performed, no config edits. Real `hc` terminal semantics,
Devin `agent_session` rotation, and OpenCode session-id retention timing must be
pinned on Windows before correction design. Cases 3/4 depend on those pinned facts
and are labeled hypotheses accordingly. Tests only — no product correction, per brief.
