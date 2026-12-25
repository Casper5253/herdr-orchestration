# Q-2793 — Bo's rain cup

Base revision: orchestration main `11fd0ac9a5be06f801e24f624759b08a23bfcf4a` (transport only). Source fixtures: slices/threejs at accepted chill-game commit `382da14c1c24834d6bd3619533d6f48ba9ac3a6c` (embedded in brief `8d38399ca4c1d909991b48f7e216805b8acf1152`).

## The piece

`rain-cup.js` exports `rainCup({Glaze,Clay}={}) -> {bowl,seams,fit,row}`, reusing `tallVase` with a custom row object — the vase module contract fully preserved; original vase and game files untouched. The rain cup row:

- **Silhouette**: small cup — narrow foot ring (contact circle r .021–.023), a waist above the foot, round belly, and a flared open lip (r .048 at the rim vs .037 belly) — a recognizably cup-like profile with a usable rim and a stable foot.
- **Decorative detail**: twelve fine vertical flutes down the wall (`flutes:{count:12,depth:.0016,start:.34}`) — rain streaks, suiting the existing fluted pieces (Shell dish row 20 uses the same machinery).
- Same contract numbers as the vase: 6 strips + base cap = **7 closed solids**, **12 paired joints**, **3 views**; gold spec and fracture seed family follow the existing rows.

## Test results (Node v24.22.3, npm ci with supplied lockfile, scripts/audit/funding disabled)

- `node test-vase.mjs` (unchanged vase test) → **exit 0** — `Tall vase: 7 closed solids, 12 two-sided gold joints, 3 views, clear guides, bounded pour targets`
- `node test-rain-cup.mjs` (adapted: imports, piece name, label only) → **exit 0** — `Rain cup: 7 closed solids, 12 two-sided gold joints, 3 views, clear guides, bounded pour targets`

All topology, normals, UVs, outlines, paired banks, pour targets, finite geometry, gold coating and guide separation checks and thresholds unchanged and passing.

## Browser check (own cloud browser, loopback only)

`preview.html` — reproducible: `npm ci --ignore-scripts --no-audit --no-fund` in a copy of the fixture, then `python3 -m http.server 8273 --bind 127.0.0.1` and open `http://127.0.0.1:8273/preview.html?mode=assembled|exploded`. Rendered with headless Chrome (swiftshader WebGL) on this VM:

- `cup-assembled.png` — the assembled cup: flared usable rim, belly, waist and foot ring all readable; interior visible through the open rim.
- `cup-exploded.png` — all seven separated pieces: six petals fanned in a ring plus the base cap centre, clay seam edges (gold-bearing banks) readable along every petal edge.

**Browser errors**: none beyond benign swiftshader performance warnings (`GPU stall due to ReadPixels` — headless screenshot artifact, not a render failure). No console errors; both modes rendered.

**Cleanup**: loopback server stopped (pid killed), headless Chrome exits after each screenshot, no profile or cache committed; fixture, node_modules and generated caches are in `.artifacts/` (gitignored) and out of the commit.

## Limitations

- No story wiring, catalogue changes or deployment — the lead handles adoption.
- The glaze in the preview is a plain blue-grey stand-in; in-game appearance uses the real glaze machinery.
- The cup reads slightly trumpet-like at the lip due to the rim flare; judged acceptable as a small rain cup, but the flare is one line in the row (`stops` last two entries) if the lead wants it tighter.
