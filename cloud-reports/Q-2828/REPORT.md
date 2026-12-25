# Q-2828 · Box teapot body and spout

## Round 3 — the spout (this delivery)
Files: `pieces/box-teapot.js`, `vase.js`, `test-piece-kit.mjs` at
fixture-relative paths, four pictures, this report. Base: the refreshed
56-file fixture from lead/joined 0ed8f14, extracted intact into fresh
scratch .artifacts/Q-2828r2/piece-fixture; npm ci with its lockfile.
All three files started from the refreshed fixture, not the round-2 copies.

### The mechanism: tube
`vase.js` gains one emitter beside strap and turn — the strap and turn
contract is untouched, and the ribbon-mug and snow-lid digests are
byte-identical to a pristine extraction of the same fixture (vase, plum,
honey-dip also identical). `tube:{path, angle, radius:[root,mouth], wall}`
sweeps a hollow tapered tube along a Catmull-Rom curve through `path` in
the vertical plane at `angle`, same mesh, glaze group, per-vertex uv paint
projection and strided outline contribution as the strap. Cross-section is
a true circle per station; radius interpolates the endpoints with an
early-fast taper exponent (spouts slim into the bend, and it keeps the
inside of the bend from shell-folding). Outer surface, inner surface
(reversed), and annulus rims at both ends close the manifold — the rows
test proves every edge exactly twice, 5 closed pieces, 8 seams. The mouth
stays open with a glazed rim; the root rim seats inside the wall: the
spine regenerates from a control path nudged forward along the tube in
0.5 mm steps until every root rim vertex lies between the inner and outer
wall at its own height.

### The piece
Sheet dimensions in the pot's local metres: path radius 44 → 68 mm,
heights 35 → 65 mm above the base, tapering Ø22 → Ø12 outside, wall 1.6 mm.
Angle π/4 — the 45° radial plane passes through the beak, which belongs
wholly to shard 1 (strip 0 spans 0–90°). Two control points shape the
beak: a nearly horizontal root run so the rim seats in the 4 mm wall,
then the rise. The colour point sits on the cream body at 40 mm, so the
spout is cream like the body it grows from. Cap, cups and set interactions
excluded per the brief.

### Tests (all exit 0)
- `PIECE_ROW=box-teapot node test-piece-kit.mjs` — 0. Proves: glaze count
  grows on exactly shard 1 against the bare-body negative control (6892 vs
  1692 triangles, other shards byte-identical in count); root and mouth
  outside diameters match the sheet to 1 mm read from the emitted rim
  vertices; the mouth inner opening matches radius-minus-wall and stays
  visibly open; exterior normals point away from the spine and interior
  normals into the channel at sampled stations, ring centroids
  reconstructed purely from the mesh; no tube vertex crosses the inner
  wall surface anywhere (inside of the pot clean); every root rim vertex
  seats inside the wall at its own height; rim winding agrees with the
  flat rim normals; the outline of exactly shard 1 grows while all others
  keep their length; the join keeps a margin from both seam azimuths.
- `node test-piece-rows.mjs` — 0 for all pieces; box-teapot 5 closed
  pieces, 8 seams.
- `PIECE_ROW=box-teapot SIZE=390x844 node test-finish-touch-vase-lines.mjs` — 0
- `PIECE_ROW=box-teapot SIZE=844x390 node test-finish-touch-vase-lines.mjs` — 0
- Golden table preserved: kit digests for ribbon-mug, snow-lid, vase,
  plum, honey-dip byte-identical to the pristine refreshed fixture.
  Missing-asset disclosure unchanged from earlier rounds: bowl needs the
  absent FBX and golden index 1 mixes pits.jpg in seat mode — identical in
  the pristine fixture, not caused by this change.

### Pictures (189 KB total)
Assembled at the game angle, opening from above, separations, 390 wide.
At 390 the spout reads open and both bands read. The top view shows the
open mouth, inner surface and glazed rim; the separations view shows the
beak whole on its quarter shard.

### Gate correction (round 4)
Independent check found 14 inverted outer triangles at station pairs 14–16 —
shell compression on the inside of the bend. Fixed by reshaping the control
path onto a constant-radius arc (centre (44,57), radius 22 mm, sampled every
~19.5°) so the spine's curvature radius stays larger than the local tube
radius everywhere; the sheet endpoints (44,35) → (68,65) are exact and the
horizontal root tangent — hence the wall seat — is preserved. Verified per
triangle from the actual position and normal attributes: **zero inverted and
zero degenerate triangles across all 5200 tube triangles** (both surfaces and
both rims), and zero tube vertices inside the pot interior. New kit
regression asserts exactly this for every emitted tube triangle — strictly
positive cross·normal and nonzero area — so a fold can never come back
hidden. Diameters, seat, mouth, glaze, outline, old hashes and non-tube
behaviour unchanged: kit 0, rows 0, both touch checks 0, ribbon-mug/snow-lid/
vase/plum/honey-dip digests byte-identical to pristine. Four pictures
refreshed; the beak now sweeps in one smooth curve.

### What still bothers me
- The bore is visual only: the pot wall keeps its inner surface, so no
  hole connects the spout to the interior — the brief's scope excludes
  cutting the wall, and the inside of the pot is verified clean.
- The mouth tangent is near-vertical because the sheet fixes the mouth
  above the rim; a small outward lean would read even more hōhin.
- The spout is flat cream — the single-colour-per-part contract means the
  lip band cannot continue onto it where it crosses 52 mm.

### Cleanup
Loopback server killed, browser closed. Scratch preserved in
.artifacts/Q-2828r2, nothing deleted. No merge, no integration.

---

## Round 2 (superseded evidence, kept for history)
Persimmon/teal band continuity at the wrap seam — see commit de1241c.
