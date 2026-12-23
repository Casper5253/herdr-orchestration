# Q-2650 — Seed-repinned refinement of the Q-2648 bounded-shard alternative

Base: exact Q-2648 candidate `7465273122aab7e3ed8f9e4cff6dfc456e53225a`. All
earlier artifacts byte-identical — refinement lives only in `.artifacts/Q-2650/` as
`shards-refined.mjs` (copy of the Q-2648 module with repinned per-id seeds). No
product integration; scratch-only future alternative.

- refined module sha256: `b7e29626d17018d98a6790ea8cd9290117ab179d3a5bb648f7bba806612c39cd`
- exact deterministic seeds: `(1000 + id*131 + REPIN_OFFSETS[id]*7919) >>> 0` with
  offsets `{2:31, 6:9, 8:31, 12:20, 14:24, 17:0, 20:14, 24:21, 25:11, 26:22, 31:7, 34:17}`

## Search procedure and bounds (`seed-search.mjs`)

Per id: scanned 41 candidate seed offsets 0–40 (step multiplier 7919, odd). Every
candidate already satisfies the full bounded validation of Q-2648 (infeasible draws
fail generation outright and are skipped) — so distinct impacts, actual
forks/terminations, complexity progression and ratio ≥ 3 are never compromised by
construction; the scan only optimizes within the feasible space. Objective
lexicographic: maximize minimum hydraulic width 2A/P, tiebreak maximize sharpest
corner, then minimize max/min area ratio. Search cost ~4 min parallel across 12
ids; scan bounds documented as offsets 0–40 — wider scans are cheap if ever needed.

## Measured before/after — all twelve (`final-rows.json`, exact modules)

B = Q-2648 bounded candidate, A = this refinement. Widths/areas in disk units.

| id | width B → A | corner° B → A | acute B → A | ratio B → A | smallest area B → A |
|----|-------------|---------------|-------------|-------------|----------------------|
| 02 | 0.061 → **0.277** | 12.5 → 54.5 | 1 → 0 | 43 → **3.2** | 0.037 → 0.447 |
| 06 | 0.021 → **0.124** | 35.0 → 16.6 | 0 → 0 | 568 → **15.2** | 0.003 → 0.093 |
| 08 | 0.050 → **0.103** | 25.9 → 19.4 | 0 → 0 | 100 → **28.3** | 0.016 → 0.062 |
| 12 | 0.026 → **0.085** | 13.7 → 24.3 | 1 → 0 | 466 → **38.4** | 0.004 → 0.048 |
| 14 | 0.049 → 0.051 | 26.3 → 20.1 | 0 → 0 | 62 → 104 | 0.024 → 0.015 |
| 17 | 0.019 → **0.041** | 15.1 → 17.5 | 0 → 0 | 359 → **120** | 0.004 → 0.013 |
| 20 | 0.023 → **0.044** | 17.4 → 13.5 | 0 → 1 | 496 → **178** | 0.004 → 0.010 |
| 24 | 0.020 → **0.031** | 15.6 → 23.0 | 0 → 0 | 420 → **200** | 0.003 → 0.007 |
| 25 | 0.021 → **0.032** | 28.5 → 16.2 | 0 → 0 | 549 → **268** | 0.003 → 0.006 |
| 26 | 0.023 → **0.035** | 13.0 → 16.8 | 1 → 0 | 570 → **205** | 0.003 → 0.007 |
| 31 | 0.028 → **0.030** | 16.7 → 13.6 | 0 → 1 | 342 → **250** | 0.004 → 0.006 |
| 34 | 0.019 → **0.027** | 12.7 → 13.0 | 1 → 1 | 554 → **331** | 0.003 → 0.005 |

Min width improved in all twelve (1.04×–6×; the mandated recoveries: id02 4.5×,
id06 6×). Extreme ratios collapsed at low/mid complexity (id02 43→3.2, id06 568→15,
id12 466→38). Smallest piece area rose ~2–12× in ten of twelve.

## Independent topology/determinism validation — all passed (`measure-final.mjs`)

Re-implemented primitives; per refined layout: bit-exact determinism, coverage of π,
1500-sample non-overlap zero violations, CCW winding, 100 % of crack seams bordering
exactly two pieces at zero tolerance, real forks + non-parent terminations,
ratio ≥ 3; across the twelve: distinct impacts, distinct count pairs, strictly
rising cracks/forks, pieces 3 → 14 progression preserved.

## Tradeoffs — explicit

- **High-complexity tiny shards persist** (ids 17–34, ratios 104–331): at 8–14
  pieces in a unit disk some pieces are inherently small; the scan reduced their
  severity ~1.7–2× but cannot eliminate them without breaking the required rising
  crack counts — same infeasibility class documented in Q-2648.
- **id14 ratio worsened** 62→104 (width corner essentially unchanged, 0.049→0.051):
  the width-first objective accepts larger ratio when widths tie; flagged for the
  record. Every other ratio improved or stayed comparable.
- **Low-idx corners**: id06 sharpest corner dropped 35→16.6° as a side effect of
  width-first optimization — still far above the 12° bound, documented as benign.
- Regeneration cost up slightly at id34 (salt ~4938, ~4 s); all twelve still < 10 s.
- The scan explores seeds, not geometry parameters: structure of the generator
  (impact radius distribution, fan angles, junction spacing) is untouched — a
  parameter-level search is the documented next step if more is needed.

## Contact sheet

`contact-sheet.svg` — per id: refined (top) vs Q-2648 bounded (bottom). Visible:
low-complexity vessels now break into fewer, chunkier shards; high-complexity
layouts keep progression with noticeably fewer hairline slivers.

## Interface

Unchanged drop-in: `breakLayout(id)` same export shape. Different deterministic
geometry from both prior modules for the same ids — pin by module hash.
