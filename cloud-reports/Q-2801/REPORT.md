# Q-2801 — Bo's river plate

Brief commit 46ee5e03500819a7e2977dc8e9f9b2d688134e36. Base `11fd0ac9a5be06f801e24f624759b08a23bfcf4a` (transport); fixture files extracted verbatim from the brief at accepted chill-game `382da14c1c24834d6bd3619533d6f48ba9ac3a6c` into `.artifacts/Q-2801/fixture` (BOM in vase.js preserved, npm ci with the supplied lockfile, scripts/audit/funding disabled).

## Deliverables

- `pieces/river-plate.js` — the game module, exact PIECE.md contract: single default export, `route:'river-plate'`, `order:60`, no hardware, `flowers:false`. Pure data + paint functions, no imports, exactly the pear-saucer shape. `paint.size` 512; the same function serves inside and outside so they share one image; `projection({x,z})` maps metres to `[.5+x*1000/span, .5+z*1000/span]`, span 240 mm.
- `test-river-plate.mjs` — adapted from test-vase.mjs, checks/thresholds unchanged; `test-vase.mjs` itself untouched and still green.
- `preview.html` — the reproducible loopback preview (needs the fixture's node_modules and a symlink or copy of the piece as `piece-river-plate.js` beside it; served with `python3 -m http.server` from the fixture dir).
- `plate-assembled.png`, `plate-top.png`, `plate-exploded.png` (780×780, soft key light from the left), `plate-small.png` (390×390 tray-fit check).

## Sheet application

Row overlays the Astra sheet verbatim on `PIECE_ROWS.vase` — the sheet omits `wall`, `slots`, `angles` and `cuts`, which the vase overlay supplies, exactly as the sheet instructs. The overlay lives in the fixture adapter (test + preview), never in the game module. Fracture `{}` truthy — flowing monotone-cubic profile. Rim wave freq 6 (six lobes), ovalX 1.13 / ovalZ .82.

Measured: rim 225 × 163 mm (x half 112.4, z half 81.5), rim height 27 mm above the base plane — a long six-lobed oval serving plate. Base disc: the sheet's 45 × 33 mm oval foot is what the baseCut geometry produces at the heel turn; centre shard is the oval disc.

## Glaze

Paint in millimetre plan space, one shared face function:

- Banks: indigo #254964 at the lip fading to celadon #86B9AD toward the river (smoothstep over elliptical radius 58→96 mm), with long brush strokes following the bank flow plus cooler/warmer patch variation — never flat.
- River: chalk #F8F1DB channel 24 mm wide bending from the left rear edge region to the right front edge, edges uneven (±2 mm brush wander, width breathing ±2 mm), its own paler wash texture.
- Gull: one broad charcoal silhouette, ~54 mm wing sweep, over the far (rear) bank at (-26,-44) mm — visibly inside a single shard in the exploded view, clear of every join.
- The river is left blank of banks pigment so the gold seams cross it like late light (gold is the metal machinery's own channel).

## Fixture projection (real glaze, no stand-in)

The preview bakes `paint.inside(row,512)` into a DataTexture and samples it through the exact composition of the fixture's baked uv `(0.9+x*2.35, 0.35+z*2.32)` inverted into the piece's projection — i.e. the paint is projected on the real surface, the same pixels the game kit would produce. A v-flip correction and mipmapping/anisotropy are texture-setup details in the adapter. Clay seam banks render in the clay channel.

## Tests

- `node test-vase.mjs` — exit 0 (unchanged).
- `node test-river-plate.mjs` — exit 0: "River plate: 7 closed solids, 12 two-sided gold joints, 3 views, clear guides, bounded pour targets". All topology/normals/UV/outline/paired-bank/pour-target/finite-geometry/gold-coating/guide-separation checks and thresholds preserved verbatim; only the piece construction (row overlay) and the label/terminal strings adapted.

PIECE.md's own checks (`test-piece-kit.mjs`, `test-piece-rows.mjs`) are **not available** — they are not among the nine supplied fixture files; stated as a limitation, the two fixture tests above ran instead.

## Pictures and verification

780×780 soft-light-from-the-left renders verified visually on this cloud VM (headless chrome, swiftshader; benign performance warnings only): assembled at the game's angle — river, gull, lobes, indigo rim all read; top — full design; exploded — all seven shards in frame, nothing clipped, river clues on multiple shards, gull inside one shard clear of joins, centre disc present. 390×390 `plate-small.png` — tray fit confirmed: piece fills the frame without clipping, river/gull/bank fade legible at shelf size.

## Commands and cleanup

Server: `python3 -m http.server 8274 --bind 127.0.0.1` in the fixture dir, killed after captures. Renders: `google-chrome --headless=new --use-angle=swiftshader-webgl --screenshot ...` per mode. Browser closed; server down. Fixture, node_modules, symlink and caches stay in `.artifacts/Q-2801` (gitignored, uncommitted) per instructions; scratch preserved, nothing deleted.

## Product faults fixed within the brief (2 rounds)

1. Missing `wall` in the sheet row produced NaN geometry — correct resolution: the sheet is an overlay on `vase` (wall inherited); fixed in the adapter, not by editing the sheet values into the game module.
2. v-axis flip put the gull on the near bank; gull read as a thin crescent — reshaped broader and moved rear clear of the join; exploded view initially clipped outer shards — camera/ring corrected.

## Known limitations

- Fine checkerboard shading artifact in the darker indigo at grazing angles: smooth-shading interpolation over the plate's coarse triangular tessellation (width 14 × length 18), not a paint defect — texture probe confirmed smooth pixel data. Cosmetic, inherent to the mesh density the sheet specifies.
- "Each break starts on a slope between a crest and a hollow": breaks follow the inherited vase `cuts` parameters; per-crest alignment was not separately tunable without deviating from the sheet overlay — noted for the lead.
- Brush reach at 390px is legible but the gull is small; the wide-arc silhouette reads as a bird in flight at 780px.
