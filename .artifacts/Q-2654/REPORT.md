# Q-2654 — Controlled parameter comparison, high-complexity fracture layouts

Base: exact Q-2650 result `489ff25ddd2ffe7f2d27319f2bfddbdc3af9c1aa`. All earlier
artifacts byte-identical; work only in `.artifacts/Q-2654/`. Low-complexity layouts
(ids 02/06/08/12) byte-identical — verified piece-for-piece against the Q-2650 module.

- param module sha256: `cb97c95dec230bd3eb083fb10172e575c5162e8fead26c81f26499fda091f566`
- reproducible artifacts: `shards-param.mjs` (parameterized generator), `param-search.mjs`
  (grid harness), `param-grid.json` (full raw grid measurements), `measure-final.mjs`,
  `final-rows.json`, `contact-sheet.svg`

## Controlled experiment design

Same repinned Q-2650 seeds for every cell — only parameters vary. Grid (finite
budget, documented): impact radius distribution {central 0.30+0.30u, default
0.42+0.33u, rim 0.55+0.30u} x fan coefficient {1.2, 1.7, 2.3} x junction spacing
{0.04, 0.055, 0.08} = 27 combos x 8 emphasis ids (14,17,20,24,25,26,31,34) = 216
measured generations. All constraints enforced identically in every cell: distinct
impacts, actual forks/terminations, distinct counts, strict progression, ratio >= 3,
topology suite — infeasible combos simply fail generation and are recorded as such.

## Measured feasibility (honest, finite scan — no universal claim)

- ids 14–26: 27/27 combos feasible. id31: 22/27. id34: 20/27 — every infeasible
  cell at ids 31/34 is junction spacing 0.08: spacing junctions that far apart
  exhausts arc length at 13–15 cracks in a unit disk. js 0.08 is feasible only up
  to ~10–12 cracks at these seeds.
- Aggregate across the grid: fan 1.7 best mean ratio (442 vs 566/537 for 1.2/2.3);
  js 0.08 best mean ratio/smallArea (410/0.0055) but at the feasibility cost above;
  central impacts do not help on average (mean ratio 549 vs 455 default) though they
  help specific ids.

## Measured before → after, all twelve (`final-rows.json`)

Only ids with a strictly-better safe combo (width within 10 %, corner >= 12.5) were
repinned; everything else identical. Unchanged rows omitted noise — they are exactly
the Q-2650 numbers.

| id | width | corner° | ratio | smallest area | params changed |
|----|-------|---------|-------|---------------|----------------|
| 14 | 0.051 → **0.061** | 20.1 → 16.9 | 104 → **77** | 0.0145 → **0.0232** | central rImpact, fan 1.2, js 0.04 |
| 24 | 0.031 → **0.040** | 23.0 → 23.9 | 200 → **137** | 0.0068 → **0.0094** | rim rImpact, fan 1.2, js 0.08 |
| 26 | 0.035 → 0.035 | 16.8 → **20.7** | 205 → **173** | 0.0070 → **0.0083** | fan 1.2, js 0.04 |
| others | identical | identical | identical | identical | — (default params already best-safe in this grid) |

Zero width regressions anywhere; corner safety preserved everywhere (min 13.0°).

## Independent validation — all passed (`measure-final.mjs`)

Bit-exact determinism, coverage of π, 1500-sample non-overlap, winding, 100 % crack
seams exactly 2-piece-shared at zero tolerance, real forks/terminations, ratio >= 3,
distinct impacts/count pairs, strict 3 → 14 progression — on the final pinned module,
run against the exact committed content.

## Honest limits and tradeoffs

- **The Q-2650 seed scan already captured most of the available gain**: for 5 of 8
  emphasis ids the default-parameter baseline remained the best-safe cell in this
  27-point grid. Parameter moves alone cannot dissolve high-complexity tiny shards —
  but this is a finite-scan observation (27 combos x fixed seeds), not a proof of
  impossibility; the seed x parameter interaction space is unexplored and is the
  documented next step.
- **js 0.08 tension**: it produces the best aggregate ratios but is infeasible at
  the highest complexities — exactly the packing limit flagged in Q-2648, now
  measured rather than asserted.
- **id24 cost**: the rim-impact pin regenerates at salt 402 (~1–2 s) vs 26 before —
  acceptable one-time cost, documented.
- fan 1.2 narrows the primary fan: visually slightly more parallel primaries on
  ids 14/24/26 (see contact sheet) — an aesthetic tradeoff for OC2/art to judge,
  flagged explicitly.

## Contact sheet

`contact-sheet.svg` — per id: parameter-tuned (top) vs Q-2650 (bottom). Visible on
ids 14/24/26: fewer micro-shards near junctions, chunkier smallest pieces.

## Interface

Unchanged drop-in: `breakLayout(id)`; optional third `params` argument exposes the
controlled parameters for any future scan. Pin by module hash.
