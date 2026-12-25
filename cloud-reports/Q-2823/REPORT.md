# Q-2823 · Outer nesting bowl (gate correction: tapered cabin)

## Files
- `pieces/nesting-bowl.js` — the only file added to the fixture. Full standalone row: strips, wall, cuts, slots, angles, ovalX, ovalZ all explicit; no overlay from another row anywhere. Route `nesting-bowl`, order 130.
- `bowl-assembled.png` — assembled at the game's angle, 780×780
- `bowl-top.png` — from above, 780×780
- `bowl-shards-apart.png` — all five shards apart, clay seam banks visible, 780×780
- `bowl-390.png` — shelf size, 390×390

## Test results (npm ci with the supplied lockfile, run from the fixture)
Re-run after the cabin taper correction:
- `PIECE_ROW=nesting-bowl node test-piece-kit.mjs` — exit 0
- `PIECE_ROW=nesting-bowl node test-piece-rows.mjs` — exit 0 (5 closed pieces, 8 seams — four quarters and the foot)
- `PIECE_ROW=nesting-bowl SIZE=390x844 node test-finish-touch-vase-lines.mjs` — exit 0
- `PIECE_ROW=nesting-bowl SIZE=844x390 node test-finish-touch-vase-lines.mjs` — exit 0

Only the piece file was added to the fixture.

## The paint
Size 1024, wrap: true, texture seam on the back. Inside and outside are
separate faces in one stacked image: harbour blue #365D73 outside, deepening
toward the foot and lightening at the rim; mist #C4D8D5 inside, pooling
softer low in the bowl. Every noise term slower than one wave per 8 texels,
nothing crossing into plaid or grid. The reversal reads clearly in the
shards-apart view: blue shells outside, mist within.

The cream ferry steams along the rim outside, every part one curved brush
stroke: the hull a single swept tapering curve with lifted bow and stern, the
cabin one short stroke amidships tapering subtly toward both ends of its
curved path (gate correction — round 1 used a constant width), the funnel one
thin stroke rising aft and thinning upward. Drawn in millimetre space
(433 mm around at the rim vs 69 mm tall) so the uv aspect does not squash
the brushwork. The ferry stays legible at 390 px.

## The sentence (step 4)
Stranger look at the 390 picture: "a dark blue bowl with a pale grey-green
inside and a little cream boat painted on its side." That is what the sheet
says — harbour blue outside, mist inside, one cream ferry on the rim.

## The shape
Sheet stops verbatim: wide shallow bowl, 138 mm rim, small foot. Round
profile (ovalX = ovalZ = 1, smoothShading). Five shards exactly as the sheet:
slots and angles verbatim, four quarters and the foot. Gold {width: 1.2,
lip: 0, foot: 1}. The inner bowl, pairing and nesting interaction are out of
scope per the single-row instruction.

## What still bothers me
- The ferry reads as a small steamboat; the bow/stern lift is symmetric, so
  its heading shows only in the funnel lean.
- The mist interior is nearly plain — calm per the sheet, but at 390 px it
  reads flat grey-green rather than glazed porcelain.
- The foot shard is small in the ring layout; visible and whole, but modest.

## Cleanup
Loopback preview server killed, browser closed. Scratch preserved in
.artifacts/Q-2823, nothing deleted. No integration performed or needed.
