# Q-2831 · Shard attachments and ribbon mug

## Files (the five permitted, at fixture-relative paths)
- `vase.js` — the attachment mechanism: strap sweep, turn sweep, per-vertex uv, outline contribution
- `pieces.js` — hardware reservation removed (one way, not two)
- `test-piece-kit.mjs` — hardware enum line removed; attach assertions added
- `PIECE.md` — step 5 now documents `attach`
- `pieces/ribbon-mug.js` — the first user, route ribbon-mug order 80
- `mug-assembled.png`, `mug-shard-2.png`, `mug-shards-apart.png`, `mug-390.png`

## Gate correction (round 2)
The first sweep extended both spine ends a fixed 1.5 mm along the end
tangents. The authored roots already sit inside the wall, so the extension
punched the caps through the 4 mm wall — red tips inside the cup. Now
sweepStrap takes an optional wall callback (inner/outer radius at height,
inverted from the profile by sampling) and picks the deepest extension —
1.5 mm down to 0 in steps — whose complete end rings clear the inner wall.
The cross-section also tapers slightly over the first and last stations,
the way a pulled clay strap narrows into its roots, which seats the cap
vertices that the vertical width spread pushes toward the narrowing base.
The kit now tests the actual emitted cap vertices — every vertex of both
end rings — against the inner and outer wall at each vertex's own height,
not just the input path endpoints. Verified visually: the interior face of
shard 2 is plain buttermilk with no red anywhere, and the assembled view
shows no red tip at the upper root. Loop, roots on shard 2, golden table,
older-piece geometry, outline and the negative test all unchanged.

## Gate correction (round 3)
Three fixes in the same scope, handle seating preserved:
- `turn` accepts the documented bare array — emitTurn iterated `turn.turn`
  while emitAttach passes `entry.turn`, so every valid turn threw
  "turn.turn is not iterable". The gate's exact case
  `attach:[{shard:2,turn:[[.009,.04],[.009,.05]]}]` now builds.
- Cap winding reversed where needed and flat cap normals on every cap
  vertex, strap and turn: previously ring vertices kept their sweep normals
  and the cross product of the emitted triangles opposed the cap normal.
  Verified numerically from the emitted mesh: 0 of 32 strap cap triangles
  and 0 of 64 turn cap triangles negative.
- The kit now reads cap seating from the emitted mesh positions plus the
  shard offset — never a second sweep — resolving the emission layout
  (sides then two caps, ring 16) from the triangle counts; checks exterior
  winding for both types against an ascending turn profile; measures the
  supplied width/thickness against the generated sweep to 1 mm at a middle
  station through the emission layout; and the invalid-input throws use the
  actual piece name (`ribbon-mug piece attach shard 99`), resolved from
  `route`/`name` on object rows.
Kit 0, rows 0, touch 390x844 0, touch 844x390 0; negative control, golden
table, sides, mug shape and older-piece digests unchanged (all five
buildable pieces byte-identical to pristine). Re-rendered assembled view is
pixel-identical to the round-2 pictures (max pixel diff 0) — caps hide
inside the wall — so the four pictures are preserved unchanged.

## How it works
`attach` sits beside `row` and `paint` in the piece file. `strap` sweeps one
closed rounded band (superellipse cross-section, 15 × 4 mm) along a
Catmull-Rom curve through the path in the vertical plane at `angle`; both
ends extend ~1.5 mm past the first and last points, sinking into the wall so
no gap shows, and are capped so the shard stays a closed solid. Triangles
emit into the shard() part BEFORE petal()/basecap(), so they land in the
glaze group split at clayStart. Every vertex carries its own uv — the paint
projection of the `colour` point — supported by a one-line priority in
triangle(); vertices without one are untouched. The strap silhouette joins
the shard outline strided, so fit.outlines covers the loop without touching
other files. `turn` lathes a profile round the axis, capped both ends, for
the snow lid that comes next. One mesh per shard as today; seams, lines,
gold, fit rules, scoring and the game files are unchanged.

## Test exits (npm ci with the supplied lockfile)
- `PIECE_ROW=ribbon-mug node test-piece-kit.mjs` — exit 0, including:
  PASS "ribbon-mug attachment on shard 2 adds glaze and stays in bounds"
- `node test-piece-rows.mjs` — exit 0 for ALL rows (ribbon-mug: 7 closed pieces, 12 seams — the capped strap keeps shard 2 watertight with positive volume)
- `PIECE_ROW=ribbon-mug SIZE=390x844 node test-finish-touch-vase-lines.mjs` — exit 0
- `PIECE_ROW=ribbon-mug SIZE=844x390 node test-finish-touch-vase-lines.mjs` — exit 0

## Proof of the negative control
The kit builds the same piece as a bare row object — the route lookup would
re-resolve attach, so the control goes direct — and asserts shard 2's glaze
triangle count grows only with the part (wall 3192 vs 5220 triangles) while
every other shard is byte-identical in count. The outward-normal check scans
only the strap vertices (they emit first in the glaze group) against the
dense spine centres. Bounds of the strap match the path span within 1 mm
plus section tolerance; both path ends measure inside the wall thickness at
their height (the profile parameter is not linear in height — inverted by
sampling). Invalid shard 99 throws "custom piece attach shard 99 does not
exist"; a two-point path throws the piece name too. All asserted in the kit.

## Proof of unchanged hashes
The four golden pieces bowl/vase/honey-dip/plum: digests captured from the
modified fixture are byte-identical to digests from a pristine extraction of
the same fixture commit, for every piece that builds in seat mode
(vase, plum, honey-dip, bread-plate, pear-saucer — diff-verified, hash for
hash). vase/plum/honey-dip mesh (index 0) and fit+scores (index 2) match the
golden table exactly as they do in the pristine fixture. Two pre-existing
fixture limitations, present before any edit and identical in the pristine
extraction: bowl cannot build at all in seat mode (public/Bowl_Shards.fbx is
not among the supplied files) and golden index 1 can never reproduce in seat
mode because the digest mixes in asset('pits.jpg'), which the fixture does
not supply — the goldens were captured at 382da14 with real game assets.
Neither is caused by or affected by this change; geometry and scoring are
digest-identical to pristine everywhere they can be measured.

## The sentence (step 4)
Stranger look at the 390 picture: "a cream mug with red stripes, little dark
dots, and a red handle." A mug with a handle — matches the sheet: vivid loop,
two unequal raspberry bands edged in honey, four dark button dots.

## The piece
Buttermilk #F9E5BB outside, plain buttermilk inside (separate faces).
Raspberry #B53B50 bands edged in honey #D78A30, wide upper and narrow lower,
edges wandering in integer cycles of u so the wrap is continuous. Four dark
buttons below the lower band. Strap path in metres from the sheet
millimetres, angle π/2 centring both roots on shard 2 at +x (shard 2 spans
azimuth 60–120° by construction with six strips); colour point inside the
upper band so the loop takes the raspberry. Full standalone row, no overlay.

## What still bothers me
- The strap is flat-coloured: one paint point means no honey edging or brush
  variation on the loop, per the spec's single-colour rule.
- The superellipse section is a rounded rectangle; a real pulled strap is
  slightly thicker mid-width. Close at 390.
- Outline sampling is strided rather than a true silhouette — bounds are
  correct, at some cost in extra samples.
- The interior face duplicates the ground but not the bands; the band paint
  stops at the wall, so the lip cross-section shows buttermilk — visible only
  in the shards-apart view and plausible as a dipped glaze line.

## Cleanup
Loopback preview server killed, browser closed. Scratch preserved in
.artifacts/Q-2831, nothing deleted. No integration performed or needed.
