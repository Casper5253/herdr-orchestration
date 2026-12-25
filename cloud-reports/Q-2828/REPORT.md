# Q-2828 · Box teapot body (gate correction: continuous wrap join)

## Files
- `pieces/box-teapot.js` — the only file added to the fixture. Full standalone row: strips, wall, cuts, slots, angles, ovalX, ovalZ all explicit; no overlay from another row anywhere. Route `box-teapot`, order 140.
- `teapot-assembled.png` — assembled at the game's angle, 780×780
- `teapot-top.png` — from above, 780×780
- `teapot-shards-apart.png` — all five shards apart, clay seam banks visible, 780×780
- `teapot-390.png` — shelf size, 390×390

## Test results (re-run after the wrap correction) (npm ci with the supplied lockfile, run from the fixture)
- `PIECE_ROW=box-teapot node test-piece-kit.mjs` — exit 0
- `PIECE_ROW=box-teapot node test-piece-rows.mjs` — exit 0 (5 closed pieces, 8 seams — four quarters and the foot)
- `PIECE_ROW=box-teapot SIZE=390x844 node test-finish-touch-vase-lines.mjs` — exit 0
- `PIECE_ROW=box-teapot SIZE=844x390 node test-finish-touch-vase-lines.mjs` — exit 0

Only the piece file was added to the fixture.

## The paint
Size 1024, wrap: true, texture seam on the back. Cream #F7E5CB body with slow
broad brush variation only — every noise term slower than one wave per 8
texels, nothing crossing into plaid or grid. Gate correction: all paint is
now periodic in u — every sine on the angle uses integer cycles, so band
edges, tones and ground join continuously where u wraps; the first version
scaled u into millimetres with non-integer frequencies and the top view
showed a sharp step in the persimmon band. Verified in the refreshed top
picture: the band is a continuous ring all the way around. The stale
shared-face header comment is corrected — inside and outside are separate
faces. Persimmon #B44736 lip band and
teal #317474 foot band, each brushed on with a slowly wandering uneven edge —
never mechanical. The fracture seams run the full height, so the gold crosses
both colours on every quarter. The interior is plain cream: the first version
shared one face inside and out, which banded the inside of the pot — visible
in the shards-apart view — so inside and outside are now separate faces in
one stacked image.

Fault rounds: the teal foot band first hid entirely on the underside curve —
the profile flares from the foot, compressing the lower 14 mm into a few
pixels at the game's angle; the band now reaches 21 mm so it reads as a band.

## The sentence (step 4)
Stranger look at the 390 picture: "a squat round cream pot with a wide
red-orange band around the top and a dark teal band around the bottom." That
is what the sheet says — squat handleless pot, cream body, persimmon and teal
bands, both reading at shelf size.

## The shape
Sheet stops verbatim: squat belly widest at two thirds, narrowing to the rim.
Round profile (ovalX = ovalZ = 1, smoothShading). Five shards exactly as the
sheet: slots and angles verbatim, four quarters and the foot. Gold
{width: 1.2, lip: 0, foot: 1}. Spout, cap, cups and set interactions excluded
per the single-row instruction.

## What still bothers me
- The teal band reads thinner at 390 than the persimmon because the foot
  curve foreshortens it; true millimetre parity would overpaint the belly.
- The underside of the foot is cream (it classifies as an inside face);
  a teal wrap under the foot would be closer to kiln practice.
- The band edges wander ±2 mm; a stranger might read them as slightly wobbly
  rather than hand-brushed.

## Cleanup
Loopback preview server killed, browser closed. Scratch preserved in
.artifacts/Q-2828, nothing deleted. No integration performed or needed.
