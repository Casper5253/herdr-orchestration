# Q-2816 — Moon flask

Brief commit 3c1817a59dd1d1ca4b59ba387abeef48d3dbe3ba, branch `cloud/q2816-moon-flask`. Fixture `.artifacts/piece-fixture` copied intact from the brief branch into scratch `.artifacts/Q-2816/piece-fixture` (45 files, BOM preserved); the only addition is `pieces/moon-flask.js`. npm ci with the supplied lockfile.

## Test exits (final piece file)

- `PIECE_ROW=moon-flask node test-piece-kit.mjs` — **exit 0** ("PASS moon-flask built")
- `PIECE_ROW=moon-flask node test-piece-rows.mjs` — **exit 0** (7 closed pieces, 12 seams, 7 slots)
- `PIECE_ROW=moon-flask SIZE=390x844 node test-finish-touch-vase-lines.mjs` — **exit 0**
- `PIECE_ROW=moon-flask SIZE=844x390 node test-finish-touch-vase-lines.mjs` — **exit 0**

## The piece file

Full standalone row in the file — strips 6, wall .0025, cuts, slots, angles, ovalX 1, ovalZ .55, baseCut .1, the sheet stops verbatim, fracture {}, smoothShading — no overlay from any other row anywhere. route `moon-flask`, order 100, no hardware.

Paint: size 1024, one shared face function, `wrap: true` — u runs once around the wall with the image seam placed on the narrow side edge, neither face. Midnight #192C4B ground with slow broad brush variation; full 55 mm parchment #F0DBA8 moon high on the broad face, drawn as one continuous disc curve with a hand-painted soft edge and tonal unevenness; single smoky blue #6E8CA8 cloud pass across its lower third — one curved band stroke, tapering width, dry-brush wisps at the trailing edge; slim parchment crescent on the reverse so the two sides tell apart. Every noise term slower than one wave per 8 texels. Colours mixed in linear light, sRGB-encoded into the texture.

## Fault rounds (2 of at most 3)

1. Moon read as a thin leaf: the flattened section makes the projection angle run ~1.8× faster than the profile angle near the face centre, so the u-radius needed widening; then an onion-point appeared where the 55 mm disc reached the narrowing shoulder — fixed by sitting the moon on the belly with radius compensation widening u above centre, plus one width calibration round.
2. Browser harness: pieces.js/vase.js use Node-style discovery (`process.getBuiltinModule`) — shimmed in the preview page only; the piece file itself carries no imports and needed no change.

## Pictures

Game meshes + the game's own paint path (paintMap → canvas texture, SRGB, RepeatWrapping, roughness .24): `moon-assembled.png` (game angle, quarter-turned at reveal — broad face plus a sliver of side), `moon-top.png` (oval mouth), `moon-exploded.png` (all seven shards in frame, gold seams crossing the moon and cloud), `moon-small.png` (390 wide). Total 185 KB, under the 1 MB limit.

## The stranger sentence

Looking at moon-small.png as a stranger: **"a round dark-blue flask with a short neck and a big pale full moon on its belly, a thin cloud crossing it"** — that is what the sheet says.

## What still bothers me

- The moon is not a perfect circle — slightly wider than tall, because a 55 mm disc cannot lie flat on a belly that curves away in both directions; the angular paint space compensates approximately, not exactly. At phone size it reads as a full moon.
- The cloud sits a touch low, crossing nearer the moon's bottom edge than its exact third.
- The crescent on the reverse is slim and simple; it reads as a crescent but without the brush-tip taper a real stroke would have.
- Top view sits small in frame (whole piece required); the oval mouth reads clearly enough.

## Cleanup

Loopback server (port 8275) killed, browser closed. All scratch remains in `.artifacts/Q-2816` uncommitted; nothing deleted. Only the piece file, four pictures and this report are committed.
