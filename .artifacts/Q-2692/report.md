# Q-2692 — portable paired placement evidence verifier

Base exact `edb18279295ce63abb93c02d6e6124faf9d9d709` (history preserved). Brief
`6177304fb96641b124c91cc244b5b8560ab66114`. Deliverable: read-only CLI
`.artifacts/Q-2692/verify_proof_pair.py` + `tests/test_q2692_verify_pair.py`.
No product edits, no Windows/live actions, no server/browser, no Windows pass claimed.

## What the verifier is

A portable stdlib-Python CLI gating the two Windows evidence proofs when the
builder supplies them: `python verify_proof_pair.py INCIDENT CONTROL
[--facts windows-facts.json]` where each argument is a proof file or the
directory containing it. Read-only proven by test (evidence bytes identical
before/after). Exit codes carry the brief's core distinction:

- **0** — evidence passes every gate
- **2** — evidence ABSENT/INVALID/TAMPERED: nothing proven either way
- **3** — evidence valid but records an OBSERVED FAILURE (honest negative)

## Gates (format derived from the actual harness proof shape)

presence, scenario identity, **recompute** (the canonical
`.artifacts/Q-2683/harness/classify_proof.py` verdict is recomputed from
`proof.facts` and must match the recorded classification — editing either side
is detected), exit evidence per scenario (zero control / nonzero incident,
valid in both, consistent with `launcher_exit`), required verdicts
(`clean-control` + `expected-incident-reproduction`), within-proof and
cross-run launcher hash equality, same launcher path across the pair,
command-log completeness and behavioral shape (focus→keep sequence for t42,
ls polling present, fact/log consistency for `reached_incident`), optional
pinned-facts sheet shape check.

## What the current artifacts CANNOT prove — explicit

1. That any Windows run ever happened: proofs are self-reported JSON; the
   verifier judges consistency, not provenance. The trust root remains the
   builder running the harness under observation or a signed attestation —
   neither exists in the artifacts today.
2. That the machine was the intended builder: no machine identity is bound
   into proofs; the facts sheet's `machine` key is a claim, not a proof.
3. That the fake host faithfully models real herdr-app semantics: the fake's
   focus-anchored keep model is a hypothesis until keep/park/focus facts are
   pinned on the real machine (Q-2609 step 1); the verifier can only shape-
   check that such a sheet was supplied, never its truth.
4. Positive incident reproduction proves the harness+launcher interaction as
   modeled — real-app confirmation still requires the pinned facts to match
   the model.
5. The runner's PowerShell fact collection is still not execution-tested
   anywhere; a runner bug producing consistent-but-wrong facts would pass
   every gate here.

## Tests — 18 passed in locked venv

Positive pair (with/without facts sheet), CLI entrypoint, read-only proof;
missing file, corrupt JSON, tampered classification, tampered facts,
within-proof and cross-run hash mismatch, launcher path mismatch, empty log,
fact/log inconsistency, facts-sheet shape violations — all exit 2; control
nonzero-exit honest failure and incident unexpected-verdict — exit 3 with
zero EVIDENCE-INVALID lines; exit-code field inconsistency — exit 2;
documented-inability pin. All fixtures synthetic, constructed in tmp dirs.
