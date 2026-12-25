# Q-2818 · Orchid pot (correction round 2, after d5e5243)

## Files
- `pieces/orchid-pot.js` — the only file added to the fixture. Full standalone row: strips, wall, cuts, slots, angles, ovalX, ovalZ all explicit; no overlay from another row anywhere. Route `orchid-pot`, order 120.
- `orchid-assembled.png` — assembled at the game's angle, 780×780
- `orchid-top.png` — from above, 780×780
- `orchid-shards-apart.png` — all seven shards apart, clay seam banks visible, 780×780
- `orchid-390.png` — shelf size, 390×390

## Test results (npm ci with the supplied lockfile, run from the fixture)
- `PIECE_ROW=orchid-pot node test-piece-kit.mjs` — exit 0
- `PIECE_ROW=orchid-pot node test-piece-rows.mjs` — exit 0 (7 closed pieces, 12 seams)
- `PIECE_ROW=orchid-pot SIZE=390x844 node test-finish-touch-vase-lines.mjs` — exit 0
- `PIECE_ROW=orchid-pot SIZE=844x390 node test-finish-touch-vase-lines.mjs` — exit 0

Only the piece file was added to the fixture.

## Round-2 correction
The gate was right: round 1's petals were flat ellipses while the report
claimed tapered curves. Every petal is now one curved brush stroke —
`petalStroke` lays the brush down narrow at the throat, swells to its widest
past the middle and lifts to a tapering tip, with the control point pushed
sideways so each petal sweeps in a natural curve. The lower petal is the
orchid lip: instead of tapering it flares open at the end, and is shaded
slightly deeper so the landing platform reads. Deterministic jitter varies
each petal's length, width and curvature slightly, as a hand brush would.
Composition, size, colours, shape and the seven shards are unchanged.

The thin leaf now curls outward and ends lower, in open space below the right
bloom, so its little blob reads. The stalks converge to the front seam at
three different heights, and the front gold line threads between the two
leaves — visible in the assembled view.

## The paint
Size 1024, wrap: true, texture seam on the back so the design centres on the
front (angle 0 maps to u .5). Blue-white #E2EEEB ground with slow broad brush
variation only — every noise term slower than one wave per 8 texels, nothing
crossing into plaid or grid. Three broad mulberry #993D68 blooms with chalk
#FFF1D1 throats, bottle green #235C51 leaves — one too thick, the other
thinning and ending in a little blob. The design is computed in millimetre
space so the uv aspect ratio (330 mm around vs 91 mm tall) does not squash
the brushwork.

## The sentence (step 4)
Stranger look at the 390 picture: "a pale flowerpot with a thick rim, three
dark pink orchid flowers with pointed petals and cream centres joined by thin
curving dark stems, and green brush leaves rising low on the pot." That is
what the sheet says — a thick overhanging collar, a spray of pink flowers
nearly as tall as the tapered pot, imperfect bottle-green leaves, stalks
aimed inward.

## The shape
Sheet stops verbatim: thick overhanging collar, tapered body, 52 mm base where
the taper changes, closed base (visible in the top view), round profile
(ovalX = ovalZ = 1, smoothShading). Seven shards; the fracture slots ride from
the projecting collar down toward the base. Gold {width: 1.2, lip: 0, foot: 1}
exactly as the sheet.

## What still bothers me
- At 390 px the pointed petals read a little star-like before they read
  orchid; the lip flare helps at 780 but compresses at shelf size.
- The thick leaf passes under the left bloom and the bloom overlaps it —
  hand-painted in spirit, but the layering is paint order, not design.
- Petal widths vary only ±6%; more spread would look hander but risks gaps.

## Cleanup
Loopback preview server killed, browser closed. Scratch preserved in
.artifacts/Q-2818, nothing deleted. No integration performed or needed.
