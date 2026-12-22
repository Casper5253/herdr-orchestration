# Q-2530 fenrir-alter alpha correction (items 1-3)

Scope: orchestration `.artifacts/Q-2529` shared motion/player and Q-2530 Pod2 C proof. No sprite edits, no live, no product changes, no browser run.

## Changes
- `.artifacts/Q-2529/src/motion.js` and `.artifacts/Q-2529/lava/src/motion.js`: `prepare` now keeps every nonzero pixel without rejecting alpha != 255; alpha 0 is still skipped; raw 32-bit RGBA stays unchanged in `cells`; `renderPet` inverse check stays exact 32-bit equality.
- `.artifacts/Q-2529/check.mjs`: review and phone-pose pixel checks compare the pre-composited `petData` RGBA buffer (at `X-50,Y-base`) instead of final alpha-composited `screen` pixels; records `partial` count too. Rebuilt `index.html` via `node src/build.mjs` (main and lava) so embedded motion matches.
- `.artifacts/Q-2529/alpha-test.mjs`: synthetic alpha 0 / partial 1..254 / opaque 255 exact RGBA round-trip test for `prepare` and `renderPet`.

## Proof
- `node alpha-test.mjs` -> `alpha 0/partial/255 exact RGBA round-trip pass: 4 nonzero pixels`.
- `node src/build.mjs` (Q-2529) -> `Verified 18 pets, 3069 distinct transforms`.
- `node src/build.mjs` (Q-2529/lava) -> `Verified 3 pets, 504 distinct transforms`.
- `node .artifacts/Q-2530/pod2/C/proof/native_check.mjs` -> `Verified 68 native-pixel records` (including `fenrir-alter`: hash `f9a06eb78e7342672dbefe25578f05244dba259e86855c0f58501d3ca030929c`, 140 poses, contactPixels/sourcePixels 6216, base 97, stage 3).
- `node .artifacts/Q-2530/pod2/C/proof/motion_strips.mjs` -> `Generated 68 offline preview strips`; `strips-index.json` now total 68 / full_family_total 68 with `fenpup/fenrir-alter.png` strip SHA `1fdfba7cc93f580d5cefe251cbec400cb44b8accbfbce8987d74590dcbc344b9`; output `pixels.json` total 68.

## Q-2522 product player
Found the same check on remote branches `origin/cloud/q2537-entrance-correction` and `origin/cloud/q2536-entrance-focused` at `src/web/features/entrance/entrance.ts:90` (`if (color >>> 24 !== 255) throw ...`) and test `entrance.test.ts:65`. No product files were touched in todo-rpg. Coordinate exact isolated candidate with Sol1 before changing the game player.

## Limits
No browser run for Q-2529/Q-2530 in this correction; native/offline proof only. Full C now has 68/68 native records and 68 offline strips; independent visual/browser gate remains separate.
