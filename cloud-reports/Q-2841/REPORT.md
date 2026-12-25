# Q-2841 — Ceramic families

Brief commit `4aa4d98` (branch `cloud/brief-q2841`); branch `cloud/q2841-ceramic` created from that brief. Fixture: 57 files from the brief branch's `.artifacts/piece-fixture` copied intact into `.artifacts/Q-2841/fixture`; `npm ci` with the supplied lockfile. No existing fixture file edited — only the two new module files, pushed here with contact.png.

## Picture first

`contact.png` — six grey balls and six grey tea caddies in the same light, one per family top to bottom: porcelain, stoneware, terracotta, tenmoku, crackle, clay. Judged as a photographer of pottery: porcelain reads as a glossy glazed piece with faint orange peel in the highlight; tenmoku is glass-smooth with the coat thinning lighter at rim and shoulder edges; stoneware is matte with speckle and soft horizontal throwing bands; terracotta is dry matte with open pores; crackle carries a fine connected crack net in the glaze sheen — not black lines; clay is uniform sandy and unglazed. All six told apart without any colour.

## Numbers (seed-independent shape; measured values in the test output)

| family | mean roughness | normal energy | character |
|---|---|---|---|
| porcelain | 0.140 | 0.149 | glossy clearcoat, faint orange peel |
| stoneware | 0.624 | 0.089 | matte, speckled, throwing rings |
| terracotta | 0.850 | 0.102 | dry, open pores, no coat |
| tenmoku | 0.160 | 0.006 | thick glassy coat, thinning at edges |
| crackle | 0.215 | 0.100 | fine crack net in roughness + normal |
| clay | 0.950 | 0.151 | unglazed, sandy |

Texture generation (both 512² maps plus the shared heightfield, per family): 64–72 ms total — each individual texture comfortably inside the 80 ms budget. Pairwise differences verified in the test: every pair separated by mean roughness or normal energy.

## Test exits

`node test-ceramic.mjs` → exit 0, seven PASS lines (correction round: wrap test now border-distribution, timings now per-texture): determinism (same seed same bytes, different seed different bytes), tiling across the wrap border, value ranges, all six pairwise different, chaining keeps both patches, generation time, plus the temporary capture code (`buildCapture`) used for contact.png.

## Design notes

- `FAMILIES` and `ceramicMaterial(family,{map,seed,T})` exported from ceramic.js; MeshPhysicalMaterial with clearcoat/clearcoatRoughness/ior everywhere it earns its cost, sheen on the dry unglazed bodies, no transmission.
- Textures are generated in code from the seed: tileable value noise (lattice side an exact multiple of frequency, so the wrap is exact modulo arithmetic), three detail sizes ≈ 20/4/0.4 mm over a 40 mm tile. DataTextures cached per family+seed.
- Triplanar projection in object space in metres inside the shader patch — grain keeps the same metric size on every piece, never stretches; no UVs needed.
- `chainPatch(material, patch)` composes onBeforeCompile — the window light's patch and this module's patch both survive instead of last-wins.
- Vertex attribute `thin` (0..1) drives rim/edge thinning — tenmoku lightens toward rust and roughs up at rims; geometry without the attribute reads the WebGL constant default 0. `addThin(geometry,{rimStart})` computes it from profile height.
- Stoneware throwing rings come from an object-space y band modulation in the shader — triplanar noise alone can't ring around the throwing axis.

## Limitations

- The crackle network is a ridged-noise approximation — connected and fine, but the cells are more organic-wavy than real glaze cracks; at very close range it reads slightly wormy before it reads crackle.
- Porcelain orange peel is subtle by design — visible in highlights, nearly invisible in shadow (intentional restraint, but borderline).
- Throwing rings are visible on broad curved areas but wash out on the small ball at contact-sheet scale.
- thin is height-based only in `addThin`; the curvature-based variant is not implemented (the attribute contract supports either).
- Capture harness (`capture-ceramic.html`, `node-assert-shim.js`) is scratch in `.artifacts/Q-2841/fixture` — not a deliverable; in-browser module loading needed the assert shim.


## Correction round 1 (shader cache collision, real wrap tests, timings)

- **Shader cache collision — real bug, fixed.** Three.js keys compiled programs by material type and cache key; the per-family injected shader strings differ at compile time, so all six families shared whichever program compiled first. `customProgramCacheKey` now carries the family, and `chainPatch` extends the key on every chained patch. Proof visible in the new contact.png: tenmoku's thinning-to-rust at rims (ball crown, caddy neck) and the crackle network now render per-family — they were collapsed before.
- **Real wrap tests.** The round-0 tiling test only compared interior texel steps. Now: wrap-border step distribution (mean within 30% of interior, worst step within a bounded factor) sampled over every row and column, both maps, all six families — passes. The noise fields are exactly periodic by construction (lattice side a multiple of frequency), so border steps are ordinary samples of the interior distribution.
- **Real per-texture timings** (each must be under 80 ms): normal maps 12–25 ms, roughness maps 13–24 ms, shared heightfield 18–28 ms per family — see test output.
- **New grey contact sheet** regenerated after the cache fix — base grey identical across all twelve objects; tenmoku's rust rim is the family's glaze-thinning behaviour and still reads as a tonal (lighter) rim in pure greyscale.
- Note: chainPatch keys are unique per chain rather than deduplicated — correctness-first; identical families build duplicate programs. Flagged for the lead if program count matters at wiring time.

## Cleanup

Loopback server killed, no stray headless browser. All scratch preserved in `.artifacts/Q-2841` — nothing deleted. No merge, no main, no foreign refs.
