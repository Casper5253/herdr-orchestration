# Q-2801 round 2 — river plate paint corrections + rain cup as a piece file

Brief commit 657cb367d7aaab51dc8c8759893b0c5d90097011. Continued on `cloud/q2801-bo-river-plate` from `490c7658b291ecc5852ae76c46da1c30b638e1b4`; accepted cup input from `7154ffecae0f47244a0cad76220b7d1d8c6f69d4`. Both game modules live separately under `cloud-reports/Q-2801/pieces/`; the Q-2793 branch is untouched, its evidence preserved on its own branch.

## 1. Grid diagnosis

The regular grid was **high-frequency paint sines beating against the 512-sample grid** — not mesh shading. Probe evidence: the baked texture showed smooth ±1 pixel deltas along scanlines yet the render checkered at per-pixel period; the fastest terms (`sin(x*.9…)`, `sin(z*1.7…)`, chalk wash `sin(x*1.1…)`) sit at 2–7 mm wavelengths, i.e. 4–15 texels at size 512, and alias into regular moiré under minification. Fix per the instruction: `paint.size` 1024 and **every noise term is now slower than one wave per 8 texels** (texel .234 mm; fastest remaining term .47 rad/mm ≈ wave per 13 texels). The top view shows no repeating pattern.

## 2. River edge

Was a staircase of high-frequency width/wander wiggles. Now: three slow bends in the centre line, width breathing slowly, a soft exactly-1 mm smoothstep transition, and two dry-brush breaks — slow patches where the chalk thins as if the brush lifted. No zigzag.

## 3. Gull

Repainted as a bird from above and behind: small oval body, short tail fan, two long wings each in two segments — arm reaching forward-out to a clear elbow, forearm sweeping back to a tapering pointed tip. ~54 mm tip to tip, still inside one shard (visible in the exploded view, never touching a join). At 390 px the silhouette reads as a bird.

## 4. Preview framing

Cameras raised/widened — plate whole in frame in every view, nothing cut at the right.

## 5. Rain cup as pieces/rain-cup.js

Exact PIECE.md format, order 70, same contract shape as river-plate.js: one default export, no imports. The angle/height/side paint is laid out in one image — outside wall on the left half of u, inside on the right half, v = height fraction; `projection({x,y,z}, inside)` uses the y argument the contract supplies, so the cylindrical wall paints without the flat x/z smear. Colours replicate the accepted round-2 pipeline exactly: linear-space mixing of the same constants, then sRGB-encoded bytes. `cup-piece.png` uses the same view and lighting as the accepted round-2 evidence; `preview-cup.html` rewrites per-vertex uvs through the piece projection with the same inside/outside normal classification. Faults fixed in conversion: initial byte paint double-scaled hex channels (everything clamped white), then a linear/sRGB mismatch made the cup near-black — resolved to the accepted light grey-blue.

## Tests

- `node test-vase.mjs` — exit 0 (unchanged check).
- `node test-river-plate.mjs` — exit 0.
- `node test-rain-cup.mjs` — exit 0 (adapted to the piece-file row overlay; original checks/thresholds verbatim): "Rain cup: 7 closed solids, 12 two-sided gold joints, 3 views, clear guides, bounded pour targets".

Kit checks (`test-piece-kit.mjs`, `test-piece-rows.mjs`) remain unavailable — not among the nine supplied fixture files; same limitation as round 1.

## Pictures

Plate, 780×780 soft light from the left: `plate-assembled.png` (game angle), `plate-top.png`, `plate-exploded.png` (all seven shards in frame, nothing clipped, gull inside one shard), `plate-small.png` (390×390). Cup: `cup-piece.png` 780×780, same view and lighting as the accepted round-2 evidence.

## What still bothers me

- The gull is stylised — a broad dark chevron of a bird. It says "bird" at 390 px, but a real gull's wing would carry more chord curvature; the elbow is sharp where a brush would soften it.
- The river's dry-brush breaks are subtle to the point of invisibility at 390 px.
- Cup: the dry patch edge is still slightly blotchy where brush noise crosses it, and cream streaks kink slightly where they cross shard seams — a texture-layout artefact, not geometry.
- Bank indigo is quite dark at the rim in grazing light; the fade reads better from above than from the game angle.

## Cleanup and notes

Loopback server killed, browser closed. Scratch, symlinks and fixture stay in `.artifacts/Q-2801` uncommitted; nothing deleted. Proof scripts (`preview*.html`, `test-*.mjs`) live outside the game modules, which carry no imports. No game integration, no merge.
