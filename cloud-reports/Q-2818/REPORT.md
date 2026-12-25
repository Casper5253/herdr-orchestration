# Q-2818 · Orchid pot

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

## The paint
Size 1024, wrap: true, texture seam on the back so the design centres on the
front (angle 0 maps to u .5). Blue-white #E2EEEB ground with slow broad brush
variation only — every noise term slower than one wave per 8 texels, nothing
crossing into plaid or grid. Three broad mulberry #993D68 blooms with chalk
#FFF1D1 throats, each bloom five petals fanning from the throat, one curve per
stroke. Bottle green #235C51 leaves: one too thick, the other thinning and
ending in a little blob. Each bloom's short brown stalk curves inward toward
the front seam at a different height. The design is computed in millimetre
space so the uv aspect ratio (330 mm around vs 91 mm tall) does not squash the
brushwork — the first attempt drawn directly in uv read as thin spikes.

## The sentence (step 4)
Stranger look at the 390 picture: "a pale flowerpot with a thick rim, three
dark pink flowers with cream centres joined by thin curving stems, and broad
green brush leaves rising from low on the pot." That is what the sheet says —
a thick overhanging collar, a spray of pink flowers nearly as tall as the
tapered pot, imperfect bottle-green leaves, stalks aimed inward.

## The shape
Sheet stops verbatim: thick overhanging collar, tapered body, 52 mm base where
the taper changes, closed base (visible in the top view), round profile
(ovalX = ovalZ = 1, smoothShading). Seven shards; the fracture slots ride from
the projecting collar down toward the base as the sheet describes. Gold
{width: 1.2, lip: 0, foot: 1} exactly as the sheet.

## What still bothers me
- The little blob at the thin leaf's tip sits close behind the right bloom and
  only peeks out; moving the leaf further right pushed it off the front face.
- The blooms are stylised five-petal flowers; a real orchid's irregular
  labellum is only hinted at by the smaller lower petal. At 390 px they read
  as "pink flowers", not specifically orchids.
- The stalks are uniformly thin; a brush would taper them more at the seam end.
- The shards-apart ring is wide, so individual flowers read small there,
  though every shard is fully in frame.

## Cleanup
Loopback preview server killed, browser closed. Scratch preserved in
.artifacts/Q-2818, nothing deleted. No integration performed or needed.
