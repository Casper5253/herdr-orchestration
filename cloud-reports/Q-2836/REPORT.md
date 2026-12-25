# Q-2836 — Maple teapot

Brief commit `79de9e8` (branch `cloud/brief-q2836`). Base: checkout HEAD `cd40165` (Q-2828 round 4 tip); the commit on this branch adds only `cloud-reports/Q-2836/`. Fixture: 57 files extracted intact from lead/joined `fd213745` into `.artifacts/Q-2836/piece-fixture`; `npm ci` with the supplied lockfile. Only `pieces/maple-teapot.js` was added — no fixture file touched.

## The piece

Full standalone row — sheet stops/slots/angles verbatim, strips/width/length/wall/cuts/ovalX/ovalZ explicit in-file, nonzero cuts like river-plate, no overlay anywhere. Nine shards: eight shoulder splits plus the released base (rows test counts 9 closed pieces, 16 seams). Cap and overlay instructions skipped per the brief.

Paint: size 1024, wrap around the wall with the texture seam on the back, inside/outside as separate faces, all noise slower than 8 texels per wave, integer-cycle angular sines. Ash cream `#EEDCBD` ground. One five-point maple leaf in vermilion `#AC3629` centred across the front cut — the exploded picture shows the two leaf halves splitting onto their two shards, so the gold join along the cut completes the leaf as a single midrib. Every lobe and vein is one curved tapering brush stroke (quadratic spine, width swelling then lifting to a point). The dark red side veins stop 2 mm short of the join (an explicit angular-mm gate in `veins()`).

Attachments, both using the adopted tube emitter with paths starting inside the pot so they leave the belly at a slant (PIECE.md step 5 / box-teapot pattern):

- **Spout** at 67.5° wholly on shard 2 through the sheet's three points (49,30,11) (70,43,9) (83,74) mm, extended inside the pot to (30,26). Hollow, open glazed mouth, climbing sweep.
- **Side grip** at 157.5° wholly on shard 4, 53 mm long, tapered Ø24 → Ø17. Left thumb-worn unpainted — both attachments take plain cream colour points off the leaf.

\n## Amendment round (lead dd41db57, brief commit b5972b1)

Scope extended to `vase.js` and `test-piece-kit.mjs`; both are delivered alongside the piece file. The tube emitter now takes `solid: true`: no inner surface, the cap rounds over the last few millimetres of the free end (cosine falloff over the final 4 mm of spine arc, closing in a fan at the spine tip), and the root closes with a fan hidden inside the wall. The spout stays hollow. The grip path root moved out to the wall (x 47 mm) per "root starting at the wall", extending the visible grip to 53 mm. The emitter also clamps `max(0,1-f)` in the taper — the round-1 floating-point NaN class is gone entirely (positions unchanged where the value was finite before — byte-identical proof below).

## Commands and exits (fixture cwd)

| command | exit |
|---|---|
| `PIECE_ROW=maple-teapot node test-piece-kit.mjs` | **0** |
| `PIECE_ROW=maple-teapot node test-piece-rows.mjs` | 0 — `maple-teapot closed pieces 9 seams 16 slots 9` |
| `PIECE_ROW=maple-teapot SIZE=390x844 node test-finish-touch-vase-lines.mjs` | 0 |
| `PIECE_ROW=maple-teapot SIZE=844x390 node test-finish-touch-vase-lines.mjs` | 0 |
| `PIECE_ROW=box-teapot node test-piece-kit.mjs` / rows | 0 / 0 |
| `PIECE_ROW=ribbon-mug node test-piece-kit.mjs` / rows | 0 / 0 |
| `PIECE_ROW=snow-lid node test-piece-kit.mjs` / rows | 0 / 0 |

## Kit changes

- Negative control corrected: the bare build now strips only the entry under test (`attach.filter(x=>x!==entry)`) instead of every attachment — the round-1 impossibility for multi-attachment pieces is fixed properly, and single-attachment pieces see identical behaviour.
- Solid regression added: closed mesh (every edge shared by exactly two triangles), zero flipped and zero degenerate triangles, spine-relative root diameter 24 mm and end diameter 17 mm within 1 mm before rounding, no surface inside the pot, outline growth exactly on the tube shard, and inline byte-identity digests for box-teapot, ribbon-mug and snow-lid.

## Verification (measured from the emitted mesh, shard offsets applied)

- Solid grip: 2632 triangles, **0 flipped, 0 degenerate, 0 open edges, 0 inside the pot**; spine-band diameters 24.0 mm at the root, 17.0 mm at fraction 0.95 just before rounding, cap closing over the last mm. Hollow spout unchanged: 5376 triangles, 0 inverted, 0 cavity, mouth exactly Ø12.
- Older pieces byte identical to the pristine brief-branch extraction (`origin/cloud/brief-q2836`): ribbon-mug, snow-lid, box-teapot, heron-stand, vase, honey-dip, bread-plate, pear-saucer — all eight position digests match; plum errors identically in both (pre-existing missing-asset limitation, unchanged).
- Bare-body comparison: glaze and outline grow on exactly shards 2 and 4.
- Stranger sentence on the 390 picture: "a round cream teapot with a red maple leaf on the side, a curved spout and a plain handle sticking out" — both attachments read, grip is solid with a rounded end, potter-plausible.

## Limitations

- Mid-control-point taper deviation stands as reported in round 1 (spout ≈15–16 mm outer where the sheet's middle point implies Ø18; endpoints exact — power-taper constraint of the adopted emitter).
- Leaf still reads slightly spiky before specifically *maple* at shelf size; veins subtle at 390 px.
- The solid grip is uniformly cream — thumb-worn unpainted per the sheet.

## Cleanup

Loopback server killed, no stray headless browser. Scratch preserved in `.artifacts/Q-2836` — nothing deleted. No merge, no main, no foreign refs.

## Round-1 notes (superseded details kept for the record)

