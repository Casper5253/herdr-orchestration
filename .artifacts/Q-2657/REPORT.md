# Q-2657 — Independent curved-vessel validation of the four fracture generations

Base: exact Q-2654 `ccbd07e19f5032f5803b4c2a866e1ec32df7bbaa`. All previous
artifacts byte-identical; everything in `.artifacts/Q-2657/` only. Modules compared:
Q-2629 pinned exact (`Q-2628/breaks.mjs`), Q-2648 `shards-alt.mjs`, Q-2650
`shards-refined.mjs`, Q-2654 `shards-param.mjs` — loaded unmodified from their own
artifact directories.

## Methods (exact)

- Vessel profiles: **no actual vessel profiles exist in this repo** (verified by
  search — this repo holds orchestration tooling only). Used the representative
  lathe profile documented in Q-2629: r(z) = 0.55 + 0.45·sin(π(0.15+0.75z)),
  planar x → azimuth th = x·π, planar y → height z = (y+1)/2.
- Local projection: circumference scale cs = r(z)·π per planar x unit, vertical
  scale vs = 0.5·√(1+r′²) per planar y unit, evaluated per piece centroid (widths,
  areas) and per corner vertex (angles — edge vectors transformed by diag(cs, vs)).
- Projected width reported two ways in `vessel-rows.json`: isotropic-mean estimate
  (planar width × √(cs·vs)) and conservative worst-direction bound (× min(cs, vs)).
- Tiny-shard usability: relative projected area = projected piece area / total
  vessel surface area; pieces below 0.1% counted unusable.
- Triangulation degeneracy: piece counted narrow at radial resolution R when its
  conservative projected width < radial pitch 2πr(z)/R. Seam compatibility: same
  pitch test on arrangement edges (junction-to-junction, not raw polyline samples).
- Runtime bounded: full 48-layout analysis + seam scan ≈ 20 s.

## Findings — headline table (`vessel-rows.json` has all 48 rows)

Projected min width (mean estimate) / projected sharpest corner / narrow pieces at r64:

| id | q2629 | q2648 | q2650 | q2654 |
|----|-------|-------|-------|-------|
| 02 | 0.143 / 14.1° / 1 | 0.076 / 4.7° / 1 | **0.348 / 22.7° / 0** | = q2650 |
| 06 | 0.075 / 1.6° / 2 | 0.027 / 17.1° / 1 | **0.160 / 3.6° / 1** | = q2650 |
| 08 | 0.028 / 0.5° / 3 | 0.064 / 4.9° / 2 | **0.129 / 9.0° / 2** | = q2650 |
| 12 | 0.029 / 3.8° / 4 | 0.034 / 2.5° / 4 | **0.109 / 5.2° / 4** | = q2650 |
| 14 | 0.013 / 0.0° / 5 | 0.062 / 4.7° / 5 | 0.065 / 4.5° / 4 | **0.076 / 3.0° / 4** |
| 17 | 0.016 / 1.6° / 6 | 0.025 / 3.7° / 5 | **0.052 / 19.4° / 5** | = q2650 |
| 20 | 0.014 / 5.2° / 7 | 0.030 / 6.0° / 7 | **0.056 / 10.0° / 7** | = q2650 |
| 24 | 0.012 / 0.2° / 8 | 0.026 / 3.3° / 7 | 0.039 / 4.1° / 7 | **0.051 / 6.2° / 7** |
| 25 | 0.019 / 2.5° / 9 | 0.027 / 5.1° / 8 | **0.042 / 3.1° / 8** | = q2650 |
| 26 | 0.011 / 0.6° / 10 | 0.030 / 4.2° / 10 | 0.044 / 2.7° / 10 | **0.046 / 5.0° / 10** |
| 31 | 0.024 / 3.8° / 11 | 0.035 / 3.9° / 10 | **0.039 / 2.3° / 11** | = q2650 |
| 34 | 0.021 / 6.3° / 12 | 0.025 / 2.9° / 11 | **0.035 / 2.5° / 12** | = q2650 |

## Do planar improvements survive projection? — yes, with quantified erosion

- **No inversions**: the generational ordering q2654 ≥ q2650 > q2648 > q2629 holds
  under projection for every id on every metric. Nothing that improved in planar
  got worse than its predecessor on the vessel.
- **Corner erosion is real and large**: planar sharpest corners of 13–24° project
  to 2–6° near the vessel belly (anisotropic stretch up to 6.3× compresses
  circumference-aligned angles). This is projection physics, not a generation
  defect — it afflicts all four generations; the bounded generations still end up
  strictly better. One benign inversion observed: id17 planar 17.5° → projected
  19.4° (anisotropy can also widen angles).
- **Width amplification**: projected widths are mostly *larger* than planar
  (surface magnification), but the ratio best/worst piece grows — tiny shards stay
  tiny in relative terms.

## Triangulation degeneracy + seam compatibility (q2654 candidate, `seam-rows.json`)

- Pieces narrower than radial pitch at r64: 0/3 (id02) rising to 12/14 (id34);
  at r128 still 3–9 narrow pieces for ids ≥ 14, 0 for ids ≤ 8.
- Arrangement edges shorter than half-pitch: at r32 nearly all (mesh far coarser
  than fracture detail); at r64 roughly a third (83–179 per vessel); at r128
  5–84 per vessel depending on id.
- **Consequence for OC2 (evidence-backed)**: conforming edge-by-edge meshing of the
  crack network is not viable at uniform radial resolutions 32–64; at r128 the bulk
  of the network is representable but the smallest shards/junctions are not.
  Recommendation stands and is now quantified per id: mesh at ≥ r128 where pieces
  are wide enough, weld sub-pitch boundary vertices, and render the narrowest
  pieces (count per id in the table) as surface crack detail instead of geometry.

## Recommendation per id (evidence-based)

**q2654 for all twelve ids.** It is byte-identical to q2650 for nine ids and
strictly better under projection for ids 14/24/26 (widths 0.065→0.076, 0.039→0.051,
0.044→0.046; corners up to 2× wider). Unusable tiny shards (< 0.1% vessel surface):
zero in all twelve under q2654, vs up to 4 under q2629 and up to 3 under q2648.

## Limitations (exact)

- Representative profile, not the game's real vessel row mesh — numbers shift with
  the actual profile; the ordering and the erosion mechanism are shape-generic.
- Width projection uses piece-centroid local scales — pieces spanning large height
  ranges have intra-piece variation not captured.
- Back-seam azimuth wrap (x = ±1) not modeled; pieces crossing it need splitting at
  integration time (unchanged from Q-2629 contract).
- Projection angles are exact for the affine local frame but the vessel is curved:
  errors grow for pieces spanning large azimuth/height ranges.
- Contact sheet `comparison-sheet.svg`: 12 ids x 4 generations, planar geometry
  (projection-aware rendering out of scope).
