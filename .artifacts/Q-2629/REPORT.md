# Q-2629 — Independent geometry stress + mapping proof for Q-2628 break layouts

Verification target: Q-2628 candidate commit `23d0da85b04400e55a0f8297a9a4811d824b77a5`
(module `.artifacts/Q-2628/breaks.mjs`). This branch corrects that prototype in one
place (below) — the corrected module is what this report measures.
Module sha256 (corrected): see `independent-verify.mjs` output (`4f953d…` before correction).

## Prototype correction applied (1 change)

Node contraction threshold in `buildArrangement` raised 0.004 → 0.007. Independent
measurement found rim-junction micro-stub crack edges (~0.005 long, <1 % of seams)
that bordered only one piece — degenerate half-edges which would produce invalid mesh
faces when projected onto curved crockery. After the fix, zero non-conforming seams
remain in all twelve layouts (verified strictly, 0 tolerance, below).

## Independent verification — all assertions passed

`independent-verify.mjs` re-implements every geometric primitive from scratch
(nothing shared with the module's own validation):

- coverage: piece area sums to π within tolerance (measured err ≈ 6e-4 — the rim-arc
  chord approximation, unchanged from Q-2628, documented there)
- non-overlap: 2000 golden-angle disk samples per layout, zero points inside two pieces
- **cross-piece edge intersections: zero** (stronger than the Q-2628 suite — every
  edge pair of every pair of pieces tested for proper crossing)
- winding: all pieces positive/CCW
- shared edges: every crack seam midpoint on exactly 2 piece boundaries (post-fix:
  100 % in all twelve); every rim seam borders exactly 1 piece
- real forks (origin exactly on parent polyline) and real terminations (endpoint
  exactly on target crack, non-parent) in every layout
- ratio ≥ 3 everywhere; distinct impacts (pairwise > 0.05), distinct count pairs,
  strictly rising cracks/forks; no round centre wheel (circularity > 0.9 within r < 0.2)

## Stress results — `stress-mapping.mjs` — all assertions passed

- **Rigid/affine robustness**: rotation+scale preserves coverage exactly scaled by s²
  and winding; mild shear (projection analog) degenerates no piece.
- **Seed perturbation**: seed+1 yields valid but geometrically distinct layouts —
  no degenerate seed sensitivity near the shipped seeds.
- **Boundary cases**: rim endpoints all within 1e-6 of the unit circle; no piece
  vertex outside the disk.
- **Oval projection** (affine map 1.35 × 0.82 ellipse): coverage scales exactly by
  the determinant; seam adjacency preserved with **zero** failures post-fix; winding
  preserved — affine maps with positive determinant are exact topology preserves.
- **Vessel-profile projection** (axisymmetric lathe map, belly profile
  r(z) = 0.55 + 0.45 sin(π(0.15+0.75z)), planar x → azimuth, y → height): mapping is
  a pure function of position so shared planar nodes map to identical surface points —
  adjacency is preserved by construction; injectivity holds inside the disk because
  azimuth is monotone in x (the x = ±1 boundary is the vessel back seam).

## Measured twelve rows (corrected module; machine form in `metric-rows.json`)

| id | pieces | cracks | forks | terms | ratio | covErr | impact r,deg | seed | salt |
|----|--------|--------|-------|-------|-------|--------|--------------|------|------|
| 02 | 3 | 3 | 1 | 1 | 9.3 | -6.3e-4 | 0.68,-5 | 1262 | 0 |
| 06 | 4 | 4 | 2 | 2 | 52.7 | -6.3e-4 | 0.52,22 | 1803 | 4 |
| 08 | 5 | 5 | 3 | 3 | 189.7 | -7.1e-4 | 0.56,68 | 2082 | 2 |
| 12 | 6 | 6 | 4 | 4 | 231.4 | -6.3e-4 | 0.71,93 | 2623 | 2 |
| 14 | 7 | 7 | 5 | 5 | 745.5 | -6.3e-4 | 0.47,115 | 2902 | 7 |
| 17 | 8 | 8 | 6 | 6 | 406.5 | -6.3e-4 | 0.48,151 | 3312 | 10 |
| 20 | 9 | 9 | 7 | 6 | 724.6 | -6.3e-4 | 0.60,185 | 3722 | 32 |
| 24 | 10 | 10 | 8 | 7 | 859.5 | -6.3e-4 | 0.52,207 | 4263 | 25 |
| 25 | 11 | 11 | 9 | 8 | 499.2 | -6.3e-4 | 0.62,249 | 4411 | 17 |
| 26 | 12 | 12 | 10 | 10 | 1053.7 | -6.3e-4 | 0.55,265 | 4559 | 54 |
| 31 | 13 | 13 | 11 | 11 | 970.5 | -6.3e-4 | 0.68,310 | 5231 | 5 |
| 34 | 14 | 14 | 12 | 11 | 761.7 | -6.3e-4 | 0.76,332 | 5641 | 763 |

(salts identical to the Q-2628 table where the contraction change did not alter the
accepted layout; geometry regenerated deterministically — full twelve in ~5 s)

## Sliver / curved-mesh risk analysis (`sliver-rows.json`, `stretch-rows.json`)

| id | min piece width | sharpest corner (deg) | acute corners | worst profile stretch |
|----|-----------------|-----------------------|---------------|-----------------------|
| 02 | 0.112 | 30.7 | 0 | 6.27 |
| 06 | 0.058 | 7.2 | 1 | 6.24 |
| 08 | 0.022 | 2.1 | 1 | 6.15 |
| 12 | 0.022 | 15.4 | 0 | 6.22 |
| 14 | 0.010 | 0.2 | 4 | 6.23 |
| 17 | 0.013 | 6.5 | 2 | 6.27 |
| 20 | 0.011 | 13.3 | 1 | 6.27 |
| 24 | 0.0095 | 0.9 | 4 | 6.28 |
| 25 | 0.015 | 14.4 | 1 | 6.28 |
| 26 | 0.0084 | 2.5 | 5 | 6.28 |
| 31 | 0.018 | 1.3 | 2 | 6.28 |
| 34 | 0.016 | 6.5 | 2 | 6.28 |

Reading (units: disk radius = 1):

- High-complexity layouts (ids 14–34) contain thin shards down to ~0.008 width
  (hydraulic width 2A/P) and crack-sharp corners down to 0.2° — physically believable
  ceramic splinters, but on a curved mesh with typical tessellation ~0.01–0.02 in these
  units they can straddle single triangles.
- Profile stretch up to ~6.3× anisotropy at the vessel belly rim amplifies thin pieces
  further in one direction.
- **Concrete migration rule for OC2**: when meshing, weld piece-boundary vertices
  closer than 0.004 (post-projection) or drop boundary edges shorter than that and
  merge the micro-face into its larger neighbour; pieces with hydraulic width below
  the local mesh pitch should be rendered as surface cracks (decal/line) rather than
  volume pieces. With that rule no geometry here produces invalid mesh; without it
  ids 14/24/26 are the risk cases.

## Interface documentation for OC2

```js
import { breakLayout, BREAK_IDS } from './breaks.mjs'
const L = breakLayout(34)           // deterministic; optional second arg overrides seed
L.pieces   // [ [[x,y],…], … ] CCW polygons in the unit disk, rim arcs pre-subdivided ~2°
L.cracks   // [{points, kind:'primary'|'fork', parent, startType, endType:'rim'|'termination', hit}]
L.seams    // {nodes: [[x,y],…], edges: [{a,b,kind:'crack'|'rim'}]} — shared seam graph;
           // every crack edge borders exactly two pieces, rim edges exactly one
L.impact   // {x, y, r, theta} off-centre impact point
L.seed / L.salt / L.stats
```

Hard guarantees (verified independently): coverage of the unit disk exact to the rim
chord approximation (~6e-4, shrink by subdividing rim arcs finer); no overlaps; simple
polygons; consistent winding; fork/termination connectivity exact (point-on-polyline
to 1e-7); deterministic — bit-identical for a given module version.

**Limits**: geometry is planar; consumers must not assume piece count equals crack
count for any layout; crack width/branch whitening/thickness are out of scope; seeds
other than the twelve pinned ones are valid but their metrics are not audited here;
module version changes (like the contraction fix in this branch) regenerate different
deterministic geometry for some ids — pin by module hash, not by seed alone.

Outside check unchanged: real shelf mapping/render in the live game remains OC2's
gate. Original four pieces untouched; blast radius `.artifacts/Q-2629/` plus the
one-line prototype correction in `.artifacts/Q-2628/breaks.mjs`.
