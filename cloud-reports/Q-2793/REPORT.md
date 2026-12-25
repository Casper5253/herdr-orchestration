# Q-2793 — Bo's rain cup (correction round 1)

Base revision: orchestration main `11fd0ac9a5be06f801e24f624759b08a23bfcf4a` (transport only). Source fixtures: slices/threejs at accepted chill-game commit `382da14c1c24834d6bd3619533d6f48ba9ac3a6c` (embedded in brief `08f6bfc7ffbde71b5439fd115c717d0c5c0f2a28`). Supersedes round-1 design `7f211a46` (preserved in branch history). Correction round per Astra sheet `060ed5d6` / director `15fbd3a8`.

## The piece — definitive sheet dimensions

`rain-cup.js` exports `rainCup({Glaze,Clay}={}) -> {bowl,seams,fit,row}`, reusing `tallVase` with a custom row that **overlays the sheet JSON on the vase row** — only sheet keys replaced; strips 6, cuts, slots, angles, wall, oval inherited. Sheet verbatim: `width:10, length:24, baseCut:.1, baseY:-.047, stops:[[0,0,0],[.1,.024,0],[.15,.027,.001],[.21,.032,.006],[.3,.034,.016],[.7,.036,.061],[.95,.0365,.089],[1,.038,.094]], smoothShading:true, fracture:{}, radius:.0027, tolerance:4, gold:{width:1.15,lip:0,foot:1}`.

- **Measurements** (geometry units are metres): mouth diameter 2×.038 = **76 mm**, height .047+.094-(−.047 base offset) = **95 mm** total — the 76×95 mm yunomi target. Base disc at baseCut .1: radius 24 mm = **48 mm** disc, matching the sheet narrative. Nearly parallel walls (belly .036 → rim .038), broad heel (.024–.032 foot spread), level rim.
- **Round rim without corners**: 60 segments around (width 10 × strips 6) + `smoothShading`.
- **Soft shallow flutes**: `flutes:{count:14, depth:.0009, start:.42}` — sub-millimetre depth, fading in from mid-wall below the lip (machinery ramps toward the rim; exact fade-out-at-lip is not expressible in stock flute machinery — documented limitation).
- **Glaze** (`RAIN_CUP_GLAZE` exported for the game): storm blue `#365D73` pooled over mist-toned streak ends `#C4D8D5`, cream `#F2E8C9` lip and rain streaks — three long runs down the front (52°, 100°, 148°; len .60–.68) plus one short (118°; len .34), widths .058–.072 normalized ≈ 4–6 mm at the cup's scale; a thumb-wide dry angular patch opposite the front left free of runs. The two-colour-plus-tip machinery cannot hold three independent hue families; the mapping chosen makes the blue dominant, streaks cream, ends mist — see limitations.

Same contract: **7 closed solids** (6 strips + base cap), **12 paired joints**, **3 views**.

## Test results (Node v24.22.3, npm ci supplied lockfile, scripts/audit/funding disabled)

- `node test-vase.mjs` (unchanged) → **exit 0**
- `node test-rain-cup.mjs` (adapted imports/name/label only) → **exit 0**

All topology, normals, UVs, outlines, paired banks, pour targets, finite geometry, gold coating and guide separation checks unchanged and passing.

## Browser check (loopback only, real game glaze code)

`preview.html` bakes `RAIN_CUP_GLAZE` with the actual `honeyGlazePixels`/`honeyGlazeTransform` from `honey-glaze.js` (382da14, copy included for reproducibility) into the texture the game uses — no stand-in material. Reproduce: `npm ci --ignore-scripts --no-audit --no-fund` in a fixture copy, `python3 -m http.server 8273 --bind 127.0.0.1`, open `preview.html?mode=assembled|top|exploded`.

- `cup-assembled.png` (390×390) — full height plus the interior sliver inside the blue lip: level rim, parallel walls, cream lip, long cream rain streaks down the front, broad heel.
- `cup-top.png` (390×390) — from above: blue lip, tea-white mist centre floor, streak fan and the dry patch spacing readable.
- `cup-exploded.png` (980×650) — all seven separated pieces: six petals ringed around the base disc, clay seam banks readable on every edge, rain streak clues distributed across strips and the disc.

**Browser errors**: none beyond benign headless swiftshader `GPU stall due to ReadPixels` performance notices. **Cleanup**: loopback server killed, headless Chrome self-exits per shot, no profile/caches committed; fixture and node_modules stay in gitignored `.artifacts/`.

## Limitations

- The polar-projected glaze texture necessarily appears on interior walls too, so streaks read inside as well as outside — inherent to the supplied honey mapping, visible in the images.
- Bare-clay-foot in game comes from the clay material channel; the flat glaze map cannot exclude the foot by height.
- Flute fade direction: stock machinery fades flutes in toward the rim, not out below the lip.
- No story wiring, catalogue changes or deployment; lead handles adoption and closure.
