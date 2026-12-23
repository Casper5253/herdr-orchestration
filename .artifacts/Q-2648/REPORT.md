# Q-2648 — Bounded shard generation alternative (mesh-safe, future alternative only)

Base: exact Q-2629 result `391cb1b4c7dd56596c92ab12bd99018a1e90bd83`. Q-2628/2629
artifacts preserved byte-identical — the alternative lives only in `.artifacts/Q-2648/`
as `shards-alt.mjs` (a copy of the corrected Q-2628 module plus the boundedness
constraints below). Existing shelf visual gate unaffected; nothing integrated.

- alt module sha256: `42e48ccbf92e06342ef26e83c0aa9247adef32748edc4e7e81bbab25aee83083`
- orig module sha256: `6036e04271b129e7af87e85258c17c0ecc94184be2888b452656e6fafcda1ffe`

## What the alternative adds

Validation-time bounds (rejected layouts regenerate deterministically) plus
generation-side steering:

1. junction spacing ≥ 0.055 arc-length along any one crack (no thin fragments
   between close junctions)
2. fork departure angles within [12°, 168°] off the parent direction; aim targets
   generation-side filtered to ≥ 25.7° feasible so most accepted forks clear it
3. termination meeting angles within [12°, 168°] (no grazing needle junctions)
4. minimum hydraulic width 2A/P ≥ 0.018 per piece (disk units, radius = 1)
5. no interior corner sharper than ~12°
6. fork-origin clearance to non-parent cracks (unchanged, 0.04) and halved
   constructive-path wobble for stabler junction angles

All prior physical constraints unchanged: exact non-crossing topology, true forks,
terminations at another crack, strict count progression, distinct impacts, ratio ≥ 3.

## Measured comparison — all twelve, exact modules (`compare-rows.json`)

Widths are minimum hydraulic width 2A/P in disk units; corners are the sharpest
interior piece corner; projW is planar width derated by worst vessel-profile
stretch (~6.3×) — the curved-crockery mesh relevance figure.

| id | width orig → alt | corner° orig → alt | acute orig → alt | projW orig → alt |
|----|------------------|--------------------|------------------|-------------------|
| 02 | 0.112 → 0.061 | 30.7 → 12.5 | 0 → 1 | 0.018 → 0.010 |
| 06 | 0.058 → 0.021 | 7.2 → 35.0 | 1 → 0 | 0.009 → 0.003 |
| 08 | 0.022 → 0.050 | 2.1 → 25.9 | 1 → 0 | 0.004 → 0.008 |
| 12 | 0.022 → 0.026 | 15.4 → 13.7 | 0 → 1 | 0.004 → 0.004 |
| 14 | 0.010 → **0.049** | 0.2 → **26.3** | 4 → **0** | 0.0016 → **0.0078** |
| 17 | 0.013 → 0.019 | 6.5 → 15.1 | 2 → 0 | 0.002 → 0.003 |
| 20 | 0.011 → 0.023 | 13.3 → 17.4 | 1 → 0 | 0.0018 → 0.0037 |
| 24 | 0.0095 → **0.020** | 0.9 → **15.6** | 4 → **0** | 0.0015 → **0.0031** |
| 25 | 0.015 → 0.021 | 14.4 → 28.5 | 1 → 0 | 0.0024 → 0.0034 |
| 26 | 0.0084 → **0.023** | 2.5 → **13.0** | 5 → **1** | 0.0013 → **0.0036** |
| 31 | 0.018 → 0.028 | 1.3 → 16.7 | 2 → 0 | 0.0029 → 0.0045 |
| 34 | 0.016 → 0.019 | 6.5 → 12.7 | 2 → 1 | 0.0025 → 0.0031 |

Target risk cases: id14 min width 4.9× better with the 0.2° needle gone; id24 2.1×
with the 0.9° corner gone; id26 2.7× with acute corners 5→1. Projected widths in
those ids improve 2–4.9×.

## Independent validation of the alternative — all passed (`compare-validate.mjs`)

Re-implemented primitives; per layout: bit-exact determinism, coverage of π within
tolerance, 1500-sample non-overlap zero violations, CCW winding, **100 % of crack
seams bordering exactly two pieces (zero tolerance)**, real forks/terminations,
ratio ≥ 3; across the twelve: distinct impacts, distinct count pairs, strictly
rising cracks/forks. Pieces 3→14 progression unchanged; all twelve generate in ~2 s.

## Tradeoffs and infeasible constraints — explicit

- **Low-complexity regression**: ids 02/06 measure mildly worse than the original
  draws (width 0.112→0.061; 0.058→0.021) — the bounds barely bind at low density,
  so these are simply different deterministic draws, all still inside the bounded
  envelope. If adoption proceeds, low-idx seeds can be re-pinned at zero cost; not
  done here to keep seeds uniform across the family.
- **Constraint ceiling found**: junction spacing 0.09 and fork angles ≥ 15° are
  mutually infeasible at idx 10–11 (12–14 cracks): acceptance fell to zero in 6000
  salts. Physical cause: at that density most crack-to-crack geometry is inherently
  shallow-angled and junctions crowd. Shipped values (spacing 0.055, angles 12°)
  are the strongest configuration with nonzero acceptance across all twelve —
  measured acceptance cost is small (worst salt 776 of 6000; ~2 s total).
- **Residual needles**: a few corners in the 12–15° range remain by design (bound);
  zero-angle and sub-degree corners are eliminated in all twelve.
- Not feasible without breaking the brief invariants: eliminating ALL acute corners
  (conflicts with required rising crack counts in fixed disk area), and spacing
  junctions beyond ~0.06 at idx ≥ 10 (area packing limit).

## Contact sheet

`contact-sheet.svg` — per vessel id: bounded alternative (top) vs original (bottom),
pieces shaded, cracks, impact markers. Generated offline from pure geometry.

## Adoption interface for OC2 (unchanged from Q-2629 contract)

Same export shape as the Q-2628 module — drop-in alternative: `breakLayout(id)`
returns pieces/cracks/seams/impact/seed/salt/stats. Pin by module hash — the two
modules produce different deterministic geometry for the same ids. The Q-2629
weld/render-as-crack migration guidance still applies but is needed far less:
post-projection worst widths are now ≥ ~0.003 everywhere instead of ~0.0013.
