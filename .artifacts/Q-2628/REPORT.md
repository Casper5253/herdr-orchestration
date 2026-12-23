# Q-2628 — Twelve seeded ceramic break layouts (prototype, offline)

Deliverable: `breaks.mjs` — a standalone pure ES module generating believable seeded
ceramic break layouts as planar normalized-disk geometry. No dependency on the game,
Three.js or any browser/install/download. Everything on this page was produced offline.

## Module API

- `breakLayout(id, seed?)` → deterministic layout for one of the twelve ids
  (02, 06, 08, 12, 14, 17, 20, 24, 25, 26, 31, 34 — generated in that order):
  - `pieces`: CCW-wound polygons (rim arcs pre-subdivided) tiling the unit disk
  - `cracks`: polylines with `kind` (primary|fork), `parent`, `endType` (rim|termination), `hit`
  - `seams`: shared seam graph — `nodes` + `edges` with `kind` (crack|rim), every crack edge
    bordered by exactly two pieces, every junction an exact shared node
  - `impact`: off-centre impact point; `seed`, `salt`, `stats`
- Helpers: `signedArea`, `centroid`, `perimeter`, `chainLen`, `BREAK_IDS`.
  Same input always yields byte-identical geometry (mulberry32 PRNG, fixed salt-retry sequence).

## Generation model

Cracks emanate from an off-centre impact point (often near the rim) as a fan of
primaries reaching the rim. Forks branch off existing cracks at exact on-crack points.
Aimed forks are constructed as bowed, wobbling paths that physically cannot cross an
existing fracture: any crossing truncates them there (a crack stops at the first
fracture it meets). A post-hoc exact pass (`resolveCrossings`) replays that rule over
the final polylines independent of the approximate runtime detection, so the planar
arrangement input always has valid non-crossing topology. Faces are extracted by
consistent half-edge walking (next-clockwise successor at each vertex). Validation
rejects layouts that violate the physical or brief constraints and regenerates with
the next deterministic salt.

## Measured table (all twelve, exact seeds)

| id | pieces | cracks | forks | terms | max/min area ratio | coverage err | impact r,theta | seed | salt |
|----|--------|--------|-------|-------|------|--------------|----------------|------|------|
| 02 | 3 | 3 | 1 | 1 | 9.3 | -7.1e-4 | 0.68,-5deg | 1262 | 0 |
| 06 | 4 | 4 | 2 | 2 | 52.7 | -6.3e-4 | 0.52,22deg | 1803 | 4 |
| 08 | 5 | 5 | 3 | 3 | 189.7 | -7.1e-4 | 0.56,68deg | 2082 | 2 |
| 12 | 6 | 6 | 4 | 4 | 231.4 | -6.3e-4 | 0.71,93deg | 2623 | 2 |
| 14 | 7 | 7 | 5 | 5 | 745.5 | -6.3e-4 | 0.47,115deg | 2902 | 7 |
| 17 | 8 | 8 | 6 | 6 | 406.5 | -6.3e-4 | 0.48,151deg | 3312 | 10 |
| 20 | 9 | 9 | 7 | 6 | 724.3 | -6.3e-4 | 0.60,185deg | 3722 | 32 |
| 24 | 10 | 10 | 8 | 7 | 859.5 | -6.3e-4 | 0.52,207deg | 4263 | 25 |
| 25 | 11 | 11 | 9 | 8 | 499.2 | -0.0006 | 0.62,249deg | 4411 | 17 |
| 26 | 12 | 12 | 10 | 10 | 1053.8 | -6.3e-4 | 0.55,265deg | 4559 | 54 |
| 31 | 13 | 13 | 11 | 11 | 970.5 | -6.3e-4 | 0.68,310deg | 5231 | 5 |
| 34 | 14 | 14 | 12 | 11 | 761.7 | -6.3e-4 | 0.76,332deg | 5641 | 763 |

Full exact regeneration of all twelve: ~5 s single-threaded on this VM
(mostly retry search for the densest layouts).

## Tests — `node test-breaks.mjs` → all assertions passed

Quantitative coverage per the brief, for every layout and across the twelve:

- area coverage: piece areas sum to π within 2 % (measured error ≈ 6e-4, the
  polygonal approximation of the rim arcs, documented)
- non-overlap: 400 stratified disk samples per layout each inside at most one piece
- valid boundary: every polygon ≥3 distinct vertices, no zero-length edges, no
  self-intersections, all vertices inside or on the disk
- shared edges: >95 % (in practice ~100 %) of crack seam midpoints lie on the
  boundary of exactly two pieces — the seam graph is consistent
- real branch connectivity: every fork origin lies exactly on its parent polyline
- real termination connectivity: ≥1 termination at another (non-parent) crack per layout
- size ratio: largest/smallest piece area ≥ 3 per layout (measured 9.3–1053)
- distinctness: no two layouts share an impact point (pairwise > 0.05 apart),
  seeds distinct, and exact crack/fork count enforcement makes every
  crack/fork count pair distinct by construction
- complexity progression: cracks/forks exactly 3+idx / 1+idx (strictly monotone);
  small-piece and piece counts rise overall (3→14 pieces first→twelfth)
- no centre wheel: no piece with circularity 4πA/P² > 0.9 centred within r < 0.2 —
  a shard rounder than a circle-ish blob at the wheel centre never survives validation
- winding consistent: all pieces positive signed area (CCW)
- determinism: regenerated layouts byte-identical

## Visual contact sheet

`contact-sheet.svg` — generated offline from pure geometry by `render-sheet.mjs`;
all twelve layouts with pieces shaded, crack polylines, impact points marked.

## Known limitations / notes for adopters (OC2)

- Pieces are planar unit-disk polygons; mapping onto real vessel row meshes is a
  later step as briefed (arc-length parameterization is direct since seams are polylines).
- Coverage error ~6e-4 is the polygonal rim-arc chord approximation — shrink by
  subdividing rim arcs finer if a consumer needs tighter closure.
- At high complexity (ids 26–34) small crumb pieces near junctions are intentional
  (real ceramic fragments unevenly); the validation only rejects numeric-artifact
  slivers below 0.0005 π.
- Forks at steep angles to their parent are physical but the prototype does not
  model crack width, branching stress whitening or thickness — visual shading/gold
  repair remains separately gated as briefed.
- Impact radius range 0.42–0.77: off-centre always, often near rim; exact
  per-layout impact points are distinct and seed-pinned (see table).

Blast radius: `.artifacts/Q-2628/` only. No game files, no installs, no browser,
no downloads. Invariants untouched.
