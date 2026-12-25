# Q-2836 — Maple teapot

Brief commit `79de9e8` (branch `cloud/brief-q2836`). Base: checkout HEAD `cd40165` (Q-2828 round 4 tip); the commit on this branch adds only `cloud-reports/Q-2836/`. Fixture: 57 files extracted intact from lead/joined `fd213745` into `.artifacts/Q-2836/piece-fixture`; `npm ci` with the supplied lockfile. Only `pieces/maple-teapot.js` was added — no fixture file touched.

## Commands and exits (fixture cwd, only the piece file added)

| command | exit |
|---|---|
| `PIECE_ROW=maple-teapot node test-piece-kit.mjs` | **1** — see limitation L1 |
| `PIECE_ROW=maple-teapot node test-piece-rows.mjs` | 0 — `maple-teapot closed pieces 9 seams 16 slots 9` |
| `PIECE_ROW=maple-teapot SIZE=390x844 node test-finish-touch-vase-lines.mjs` | 0 |
| `PIECE_ROW=maple-teapot SIZE=844x390 node test-finish-touch-vase-lines.mjs` | 0 |

## The piece

Full standalone row — sheet stops/slots/angles verbatim, strips/width/length/wall/cuts/ovalX/ovalZ explicit in-file, nonzero cuts like river-plate, no overlay anywhere. Nine shards: eight shoulder splits plus the released base (rows test counts 9 closed pieces, 16 seams). Cap and overlay instructions skipped per the brief.

Paint: size 1024, wrap around the wall with the texture seam on the back, inside/outside as separate faces, all noise slower than 8 texels per wave, integer-cycle angular sines. Ash cream `#EEDCBD` ground. One five-point maple leaf in vermilion `#AC3629` centred across the front cut — the exploded picture shows the two leaf halves splitting onto their two shards, so the gold join along the cut completes the leaf as a single midrib. Every lobe and vein is one curved tapering brush stroke (quadratic spine, width swelling then lifting to a point). The dark red side veins stop 2 mm short of the join (an explicit angular-mm gate in `veins()`).

Attachments, both using the adopted tube emitter with paths starting inside the pot so they leave the belly at a slant (PIECE.md step 5 / box-teapot pattern):

- **Spout** at 67.5° wholly on shard 2 through the sheet's three points (49,30,11) (70,43,9) (83,74) mm, extended inside the pot to (30,26). Hollow, open glazed mouth, climbing sweep.
- **Side grip** at 157.5° wholly on shard 4, 53 mm long, tapered Ø24 → Ø17. Left thumb-worn unpainted — both attachments take plain cream colour points off the leaf.

## Verification (measured from the emitted mesh, shard offsets applied)

- Bare-body comparison: glaze triangles grow on exactly shard 2 and shard 4 (1100 → 6476 each); every other shard byte-identical count; outlines grow on exactly those two shards (72 → 296 points each).
- Tube quality, both attachments: **0 inverted, 0 degenerate of 5376 triangles each; 0 triangles protruding into the pot cavity** (inner-wall test with 0.3 mm margin). Mouth/root diameters are exact by construction — the taper evaluates to `radius[1]` at f=1 and `radius[0]` at the root.
- Seam clearance: both centrelines sit 22.5° from their shard boundaries, the maximum possible; the exploded view confirms each attachment carried whole with its shard.
- Open glazed rim visible in the top view; interior plain cream.
- Joins: rows test — 9 closed pieces, 16 seams, all triangles non-collapsed, positive volume, every edge shared by exactly two triangles.
- Stranger sentence on the 390 picture: "a round cream teapot with a red maple leaf on the side, a curved spout and a handle sticking out" — potter-plausible sencha pot; leaf, spout and grip all read at shelf size.

## Limitations

- **L1 — kit negative control cannot pass any two-shard attachment piece (fixture limitation, proven impossible, not a fault in the piece).** `test-piece-kit.mjs` builds the bare control `{...row}` once per entry with *all* attachments stripped, then asserts every other shard matches the bare build. With the spout on shard 2 and the grip on shard 4, the spout entry's equality check fails on shard 4 (`maple-teapot only shard 2 grows`) and vice versa — satisfying one entry's growth check necessarily violates the other's equality check. Every existing fixture piece carries exactly one attachment, so the contradiction never fires. Everything else in the kit passes up to that assertion; rows and both touch tests pass. Suggested fixture repair: build the control per entry with only that entry removed, or compare per-entry deltas. Reported rather than worked around — no test gaming.
- **L2 — taper hits the sheet endpoints exactly but not the middle radius.** The emitter tapers `radius[1]+(radius[0]-radius[1])·(1-f)^1.7`: the spout passes through Ø22 → Ø12 exactly at root and mouth, but at the middle control point (70,43) it measures ≈ 15–16 mm outer diameter where the sheet's middle radius implies Ø18. The middle sheet radius cannot be exact for any endpoints-exact power taper; scope not extended, reported per the brief.
- **L3 — emitter floating-point edge.** `(1-f)^1.7` goes NaN when the per-direction wall-exit fraction telescopes to `f = 1+2⁻⁵²` at the last station. The grip path root was chosen at x=39.5 mm (within my free choice of interior root) so all 56 ring directions telescope exactly — verified zero NaN anywhere in the build. Fragile-but-deterministic; a one-line clamp in the emitter would remove the class.
- **L4 — grip tip is an open bore.** The tube emitter has no closed-tip mode; the grip mouth reads as a small hollow rim at the end (visible in the top view). Real kyusu grips are often hollow, so this is potter-plausible, but it is a bore, not a solid clay end.
- Leaf reads slightly spiky at small sizes before it reads specifically *maple*; veins are subtle at 390 px.

## Cleanup

Loopback server killed, browser closed. Scratch preserved in `.artifacts/Q-2836` — nothing deleted. No merge, no main, no foreign refs.
