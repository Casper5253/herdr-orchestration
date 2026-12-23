# Q-2707 — paired placement evidence verifier hardening

Base: exact `ecfc43afecb1a3b042e15a52d1afb23fbdda1fc8` (cloud/q2692-placement-proof-pair).
Scope: `.artifacts/Q-2692/verify_proof_pair.py` (guards only), `tests/test_q2707_verifier_guards.py` (new), this report. No product edits, no Windows replay, no live reset, no server, no browser.

## The three defect classes — red before, green after

Red run: **10 failed, 2 passed** on the new suite against the unpatched verifier.
Green run: **30 passed** (12 new guard tests + all 18 Q-2692 tests unchanged).

1. **CLI `--facts` value counted as positional.** The old parser filtered `--`-prefixed
   tokens out of positionals but left the flag's VALUE in, so
   `verify_proof_pair.py inc con --facts sheet` saw three positionals and printed usage
   (exit 2) for a valid invocation. Fixed with a real scanner: `--facts` consumes its
   value; missing value, duplicate `--facts`, and any unknown `--` flag are usage
   errors (exit 2); exactly two positionals required.
2. **`launcher_exit` missing/malformed could pass despite claims of valid exit
   evidence.** The old consistency check `rec is not None and ...` silently skipped
   when the field was absent, and Python's bool-is-int made `false` a valid "exit
   code". Now, whenever facts claim valid exit evidence: `launcher_exit` must be a
   plain integer (bool rejected), facts `exit_code` must be a plain integer (bool
   rejected), and they must agree — anything else is evidence-invalid (exit 2).
3. **Malformed log rows could raise instead of returning evidence-invalid.** A
   non-dict row crashed `row.get(...)`; non-list or non-string argv could produce
   nonsense joins. Every row is now validated up front — object with string `tool`
   and list-of-strings `argv` — and malformed rows are evidence-invalid (exit 2)
   with the row index in the message. Invalid rows are excluded from behavioral
   matching rather than crashing it.

## Preserved contract

Verdict semantics unchanged: 0 = valid pair, 2 = absent/invalid/tampered evidence
(nothing proven), 3 = valid evidence recording observed failure. The honest-negative
paths (nonzero control exit, unexpected incident verdict) still exit 3, verified by
the unchanged Q-2692 tests. Everything the verifier could not prove before, it still
cannot prove: that any Windows run happened, that the machine was the builder's, that
the fake models the real app, or that pinned facts are true — the Q-2692 report's
caveats stand verbatim.

## Validation

Locked Python 3.11.18 venv per brief; `tests/test_q2707_verifier_guards.py` +
`tests/test_q2692_verify_pair.py` → **30 passed**. Linux cannot exercise PowerShell;
this task changes the portable Python verifier only, no Windows execution implied.
