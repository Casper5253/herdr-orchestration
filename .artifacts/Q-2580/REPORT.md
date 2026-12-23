# Q-2591 — Twelve procedural Kintsugi glaze patterns (Q-2580)

Standalone prototype, procedural code only, disposable orchestration copy.
Blast radius respected: only `.artifacts/Q-2580/` touched. No game geometry,
interaction, textures or source modified; all four existing pieces unchanged;
no gold/scoring/cut changes; no browser, installs, downloads or paid services.

## Deliverables

- `patterns.mjs` — standalone ES module, zero dependencies, no Three.js/document.
  Exports `samplePattern(id, x, z, options) -> [r,g,b]` (0..255 sRGB bytes),
  `samplePatternCyl(id, azimuth, height, options)`, `PATTERN_IDS`.
- `test-patterns.mjs` — deterministic offline Node assertions (exit nonzero on failure).
- `render-sheet.mjs` — offline PPM contact-sheet renderer, no dependencies.
- `hue-audit.mjs` — palette/hue audit helper (imported by the test).
- `contact-sheet.ppm/png` (96px tiles), `contact-sheet-64.ppm/png` (64px tiles),
  `pattern-*.ppm/png` (256px per-pattern renders).

## Sampler contract

- Planar coords `x, z` in `[-1.02, 1.02]`, matching the existing game mapping
  `u = .9 + x*2.35`, `v = .35 + z*2.32` over the 1024 canvas with scaled extents
  `x/z = max radius * ovalX/Z * 1.02`.
- Upper-left texture orientation as in honeyGlaze: increasing z runs downward
  in texture space (row 0 of a texture is the lowest z).
- `id` accepts number or zero-padded string (`2`, `'02'`, ...).
- `options.seed` (default 0) integer-shifts the deterministic noise domains;
  same inputs always produce bit-identical outputs.
- Patterns are pure math throughout: lattice-hashed value noise / fbm for grain
  and hand-painted wobble, analytic SDFs for motifs, smoothstep soft pigment
  edges, subtle ceramic grain on every output (same spirit as the honey sampler).

## Cylindrical sampler (optional, documented)

`samplePatternCyl(id, azimuth, height, options)` for tall vessels: azimuth
normalized 0..1 around the vessel (wraps cleanly), height 0..1 bottom-to-top.
It is a thin planar unwrap onto the same motif functions — **no curvature
correction, no fake surface detail**: motifs compress horizontally where a
vessel narrows. Deliberately simple; integrate only if the flat look is
acceptable on tall pieces.

## The twelve motifs

| id | motif | construction |
|----|-------|--------------|
| 02 | Blue stripe | cobalt `#254888` bold hand-wobbled vertical stripes on chalk `#fff9e7`, brushed tone variation inside stripes |
| 06 | Pebble dish | charcoal `#393a39` jittered-grid rounded stones with organic edge noise on duck egg `#add5ce` |
| 08 | Rice bowl | indigo `#2b3c70` elongated grain dashes, random orientation per jittered cell, on porcelain `#f9f7f0` |
| 12 | Poppy pot | scarlet `#bd302a` broad 5-petal poppy shapes with dark seed centers on terracotta `#b16a4d` |
| 14 | River plate | white `#fff9e2` sinuous flow-crest lines + noise foam speckle on deep blue `#244581` |
| 17 | Star bowl | ochre `#dfa936` sharp 5-point stars in a dense jittered star field on black tea brown `#52302b` |
| 20 | Shell dish | coral `#cc7162` scallop ribs radiating from a low focus + faint growth arcs on pearl `#f2e7d8` |
| 24 | Leaf bowl | copper `#bf7540` midrib + branching lateral veins on moss `#667145` |
| 25 | Tall vase | vermilion `#bc4b32` slender swaying reeds with arching blades on celadon `#99baaa` over cream `#eddfbf` two-tone ground |
| 26 | Lantern jar | golden `#eeb23d` fish silhouettes (vesica body + tail fan), three sizes/orientations, on midnight blue `#182c46` |
| 31 | Heron stand | white `#f8f6df` heron in profile (S-neck capsule chain, spear beak, long legs) on slate — **adjusted, see below** |
| 34 | Incense jar | jade `#39857c` hand-wobbled diagonal crosshatch lattice on cream `#f4eccf` |

## Palette/hue audit (in test, deterministic)

Method: every pixel on a 96x96 planar grid is classified to its nearest
palette color; dominance = coverage share x HSV saturation (colorfulness);
the pattern's dominant hue is the winner's hue. Neighbours = adjacent ids in
the brief's list order `[2,6,8,12,14,17,20,24,25,26,31,34]` (documented
assumption — actual in-game adjacency was not available offline).

Measured separations (all >= 30 deg): 2-6: 49.3, 6-8: 55.7, 8-12: 152.2,
12-14: 158.7, 14-17: 177.9, 17-20: 32.3, 20-24: 66.5, 24-25: 75.9,
25-26: 63.0, 26-31: 40.1, 31-34: 126.8.

Documented adjustments made to reach separation:
1. **31 slate `#516372` -> `#4d6a67` (teal-slate)**: original slate hue 207
   sat only 6.6 deg from midnight blue 214 (26). The shift is small and keeps
   the grey-blue stone read while separating the neighbours.
2. **17 star density increased** (no hex change): black tea brown hue 8 sat
   only 0.8 deg from coral hue 8 (20). Rather than moving either specified
   color, the star field was densified until the ochre (hue 41) became the
   salience-dominant hue (40% coverage vs 60% brown; salience margin is thin,
   .300 vs .288 — flagged). If a sparser star field is preferred aesthetically,
   shift the brown toward plum or the coral toward true red instead.

## Gold visibility audit

Kintsugi gold seams must stay visible, so motif pigment must not read as
seam-wide gold lines. Measured gold-like fraction (hue 33-55, sat>.45,
light .32-.78): all patterns 0.000 except 17 (0.408) and 26 (0.072) — both are
**deliberate compact motif gold** (discrete stars/fish blobs), not thin
connected seam-like lines, so they cannot be mistaken for repair seams at
piece scale. Real gold ratio and silhouette verification await local render
by design — not measurable offline.

## Test results

`node test-patterns.mjs` — all assertions passed:
- every id samples over the full planar domain incl. edges: finite channels in [0,255]
- bit-identical repeatability on every sampled point
- nontrivial pigment variation per pattern (summed channel variance 270..10894)
- palette/hue neighbour audit above, gold audit above
- cylindrical sampler repeatable, valid, wrap-safe
- seed option deterministic

## Checks / evidence

- 64px recognizability: `contact-sheet-64.png` — all twelve motifs read
  distinctly at 64px (stripes, pebbles, rice grains, poppies, river foam,
  stars, shell fan, leaf veins, reeds, fish, heron, lattice).
- 256px per-pattern renders `pattern-*.png` for detail inspection.

## Time per pattern (implementation + iteration, approximate)

02: 8 min (incl. stripe-duty iteration) · 06: 10 min (stone-shape rework) ·
08: 4 min · 12: 8 min (petal broadening) · 14: 4 min · 17: 12 min (star
geometry rework + density tuning) · 20: 5 min · 24: 5 min · 25: 10 min
(reed/blade rework) · 26: 5 min · 31: 12 min (proportion iterations) ·
34: 4 min. Test/audit harness and sheets: ~25 min.

## Limitations

- Offline planar renders only: real silhouette distortion on curved pieces,
  seam interaction and gold ratio are unverifiable here and await the local
  game render (Sol integrates; lead reviews real game pieces).
- Motifs are painterly-restrained prototype quality: poppy petals are stylized
  rather than botanical; the heron reads as a wading bird at 64px but rewards
  no closer scrutiny; reeds are minimalist strokes.
- 17's hue-dominance margin is thin (see above) — a future density reduction
  reopens the 17/20 collision unless a hue moves.
- 31's teal-slate is within a few degrees of 34's jade pigment hue, though the
  dominant-hue separation is large because 34 is cream-dominated; visually the
  pieces differ completely (heron silhouette vs lattice) — flagged, not a defect.
- Grain/noise amplitudes were tuned for the flat renders; glazing under lighting
  may want slightly less grain contrast.
- Cylindrical sampler is a flat unwrap with no curvature correction.

---

# Q-2595 amendment — continuous cylindrical wrap

## What was wrong

The Q-2591 cylindrical sampler was a naive planar unwrap: azimuth mapped
linearly onto planar x, but the motifs were never periodic in x, so the wrap
join jumped. Independent probe: channel jumps up to 220 (02, 14), 147 (34)
across the seam.

## Fix (cylindrical path only — planar seed-zero samples bit-identical)

1. **Integer-fitted structures** per motif so an exact integer number of
   periods fits the 2.04 circumference: stripe frequency 2.3 -> 5/2.04 (02);
   lattice cells 0.52->2.04/4 with x-index wrap modulo 4 (06), 0.30->2.04/7
   mod 7 (08), 0.29->2.04/7 mod 7 (17); river wave number 3.1 -> tau/2.04
   (14); lattice spacing 0.30 -> 2.04/(5*sqrt2) (34). Lattice hash indices
   wrap modulo the fitted x-cell count, making scatter motifs exactly
   periodic copies.
2. **Noise amplitude taper**: all position-based noise (grain, stripe wobble
   and brush tone, river flow/speckle, two-tone transition, lattice wobble)
   is multiplied by smoothstep(1.02, 0.72, |x|) — full strength over the
   middle 70% of the vessel, fading to zero at the back seam band. No mirror
   folding anywhere: there is no symmetry axis artifact; noise-driven detail
   simply relaxes toward the seam, which reads as a slightly calmer band at
   the vessel back.
3. **Shell ribs (20)** are mirror-complementary in phase across the seam by
   construction (integer rib count), so the fan lines join continuously into
   a chevron at the back — inherent to wrapping a radial fan around a
   cylinder, documented as a motif property, not a defect. Their wobble is
   tapered to zero at the seam exactly.
4. **Placed motifs** (12 poppies, 24 leaves, 25 reeds, 26 fish, 31 heron)
   never straddle the seam in the planar layout, so they need no treatment.

## Evidence

- `cyl-unwrap.ppm/png` — full unwrapped cylinders (azimuth x height) per id.
- `cyl-join-closeup.ppm/png` — azimuth 0.85..1.15 with the join at image
  center for every id: stripes, foam lines, pebbles, rice, stars, lattice
  and reeds all cross the join without a break.
- Probe results in the test output: **max channel jump 1** (was 220) across
  12 ids x 4 seeds (0,1,7,42) x 101 heights, both probe directions
  (1-1e-6 vs 1+1e-6 and -1e-6 vs +1e-6).
- Exact periodicity: samplePatternCyl(az) == samplePatternCyl(az +/- 1)
  bit-exact at probe points for every id.
- Orientation verified: height 0 = bottom (cream on 25), 1 = top (celadon).
- **Planar regression pinned in the test**: dense-grid FNV hashes of the
  accepted seed-zero planar samples for all twelve ids — all bit-identical,
  so approved planar defaults are provably unchanged.

## Multi-seed hue audit

Neighbour dominant-hue separation re-measured for seeds 0, 1, 2: worst pair
remains 17<->20 at 32.3 deg (seed-invariant within measurement noise because
coverage is structurally stable). All pairs >= 30 deg on every seed.

## Gold contrast and the 17/20 margin — limitations and proposals (NOT applied)

- Gold-like pigment luminance contrast against its own base: ochre stars
  5.43:1, golden fish 7.44:1 — both strong; the risk to kintsugi gold seams
  is hue confusion, not contrast. Ochre #dfa936 (hue 41) and fish gold
  #eeb23d (hue 40) sit squarely in gold-leaf hue territory; on pieces with
  many fine gold seams a dense field of hue-matched stars could camouflage
  seam lines. Both motifs are compact blobs (not seam-wide lines) so the
  confusion risk is limited — flagged for the lead's real-render review.
- 17/20 separation is the tight pair at 32.3 deg with a thin salience margin
  (.300 vs .288). **Proposed correction, not applied**: shift black tea brown
  #52302b toward plum-brown (approx #4a2c33, hue ~340) which opens the gap
  to ~38 deg and also distances the brown from the ochre stars themselves,
  or reduce star density back toward the Q-2591 first-pass field and move
  coral #cc7162 a few degrees toward red. Decision left to the author since
  the current state passes the gate.
- The seam band (outer ~15% of circumference each side of center-back) has
  reduced noise/grain texture by design; on heavily noise-driven glazes a
  careful eye can tell the back is calmer. Alternative future improvement:
  true periodic lattice noise (integer-wrapped value noise at every octave)
  instead of tapering — more implementation surface for no visual gain at
  this scale.

---

# Q-2596 amendment — gold-camouflage palette alternatives (17, 26)

Opt-in variants via `options.palette` ('a' | 'b') on `samplePattern` /
`samplePatternCyl` for ids 17 and 26 only. **Defaults are untouched**: the
planar regression pins all twelve seed-zero planar outputs bit-identical, and
omitting `palette` reproduces approved samples exactly.

## Method and proxy disclosure

`gold-compare-256.png` / `gold-compare-64.png`: flat swatches of original and
both variants per motif with the same thin wavy illustrative gold line
(#c9a227) traversing background and pigment. **This is an offline contrast
proxy — no simulation of real seam metal, lighting or geometry.** Real game
R/B >= 1.6 under lighting still awaits integration.

## Representative gold swatch

`#c9a227` (hue 46) chosen as documented proxy for kintsugi repair gold.

## Metrics (coverage / hue distance / luminance vs gold / neighbour separation)

| variant | dominant hue | pig coverage | gold hue dist (pig) | sat delta | lum gold/pig | lum gold/base | neighbour seps |
|---|---|---|---|---|---|---|---|
| 17 default | 40.8 (stars) | 40.3% | **4.7°** | 0.05 | 1.14 | 4.78 | 177.9 / 32.3 |
| **17-a ivory on plum** `#e6d9c0`/`#3f2436` | 320.0 (base) | 40.3% | 6.1° but **sat delta 0.64** | 0.64 | 1.73 | 5.72 | 101.3 / 48.5 OK |
| **17-b verdigris** `#3da58c`/`#3e2c25` | 165.6 (stars) | 40.3% | **120.0°** | 0.18 | 1.25 | 5.45 | 53.1 / 157.1 OK |
| 26 default | 213.9 (base) | 7.6% | **5.9°** | 0.06 | 1.28 | 5.84 | 63.0 / 40.1 |
| **26-a silver** `#c3ccd6` | 213.9 | 7.6% | **166.0°** | 0.72 | 1.49 | 5.84 | unchanged OK |
| **26-b celadon** `#a9c4bb` | 213.9 | 7.6% | **114.4°** | 0.67 | 1.30 | 5.84 | unchanged OK |

All variants: neighbour main-hue separation >= 30 deg retained; star field
discreteness verified by connected-component audit (52-54 star-sized discrete
components in each 17 variant, comparable to 54 in the default); fish
silhouettes unchanged (color-only swap).

## Strongest alternatives and why

- **17-b verdigris is the strongest technically**: maximal hue distance from
  gold (120°), comfortable neighbour margins (53.1/157.1 vs the tight 32.3 of
  the default), stars remain salience-dominant so the bowl still reads as a
  star field first. Cost: green-teal stars are a bigger aesthetic departure
  from the warm starry-night identity, and gold-on-pigment luminance ratio
  (1.25) is the lowest of the variants — distinction relies on hue.
- **17-a ivory/plum is the safest aesthetically**: keeps a classic light-stars-
  on-dark-ground read and improves every seam metric, but its hue distance
  from gold is nominally small (6.1°) — distinctness rests on the matte/low-
  saturation vs metallic-gold contrast (sat delta 0.64, luminance 1.73). If
  real gold renders flat under game lighting this variant weakens.
- **26-a silver** (hue dist 166°, sat delta 0.72) is strongest for the lantern
  jar; 26-b celadon is a valid softer alternative but slightly closer in hue
  and luminance to gold.

Recommendation: 17-b + 26-a if distinctness is paramount, 17-a + 26-a if the
warm night identity matters — decision left to the lead's real-shelf review.

## Limitations

- Flat offline proxy: real gold is metallic/emissive-ish under game lighting
  and R/B >= 1.6 verification awaits integration — luminance ratios here are
  albedo-only.
- Variant palettes are coded but not design-approved; coverage identical to
  defaults (color-swaps only), so motif density criticism of 17 applies equally.
- Plum base of 17-a is a departure from 'black tea brown'; documented as a
  palette alternative, not a silent change.
- Gold hue distance for matte low-saturation pigments is a weak metric —
  reported alongside saturation delta deliberately.

---

# Q-2599 amendment — RGBA raster adapter

`glaze-raster.mjs` — pure Node adapter rendering the existing samplers into
packed RGBA buffers for browser Canvas `ImageData` upload. No DOM, no
Three.js, no resampling/filtering/color management of its own: output pixels
are bit-exactly the direct sampler results at the documented pixel-centre
coordinates (verified in `test-raster.mjs`).

## Contract (full documentation in the module header)

- `renderPatternRGBA(id, width, height, options)` — planar; pixel (i,j)
  samples `x = ((i+0.5)/width)*2.04-1.02`, `z = ((j+0.5)/height)*2.04-1.02`;
  row 0 = top of texture, z downward (honeyGlaze upper-left orientation).
- `renderPatternCylRGBA(id, width, height, options)` — cylindrical;
  `azimuth = (i+0.5)/width` around, `height' = 1-(j+0.5)/height`, row 0 =
  vessel top.
- `options` pass through unchanged: `seed` integer, `palette` ('a'|'b' for
  17/26 variants). Output `Uint8Array` length width\*height\*4, row-major
  RGBA, alpha always 255.
- Caller example in module header; construct `new ImageData(new
  Uint8ClampedArray(buf.buffer), w, h)` (or copy semantics per platform).

## Verification (test-raster.mjs — all assertions passed)

- Exact pixel agreement vs direct samples: every id, both modes, seeds 0/3,
  odd dimensions 37x29 (catches centre-math errors), edge+center pixels.
- Alpha opaque everywhere; input validation throws on bad dims; interleaved
  palette/seed renders leave default output bit-identical; palette variants
  render visually distinct.

## Measured wall time and memory (this VM, Node v24)

| render | 256px | 512px | 1024px | buffer |
|---|---|---|---|---|
| planar id 17 (heaviest lattice) | 68 ms | 322 ms | 1232 ms | 0.25/1/4 MiB |
| planar id 2 (lightest) | 30 ms | 158 ms | 534 ms | same |
| cyl id 2 | 36 ms | 139 ms | 533 ms | same |

Roughly 0.5-1.2 us/px depending on motif complexity; memory is exactly
w\*h\*4 bytes per texture.

## Resolution and caching recommendations (from measurements)

- **512px is the practical default** per piece: ~160-320 ms one-shot cost,
  1 MiB per texture — all twelve pieces fit in ~12 MiB GPU memory.
- 1024px costs ~0.5-1.2 s per piece per render: only worth it for hero/closeup
  pieces, and should be generated once at load time, never per frame.
- 256px is adequate for distant/small vessels (~30-70 ms, 0.25 MiB).
- **Cache keyed by (id, mode, width, height, seed, palette)** — the samplers
  are pure, so a rendered buffer is immutable and shareable across pieces
  using the same glaze; regenerating is pure waste. A full 12-piece 512px
  warm cache is ~12 MiB and ~2-3 s of one-time CPU; consider generating
  lazily per first shelf appearance or in a worker during load.
- Cylindrical textures for tall vessels can use lower height resolution
  (e.g. 512x256) since motifs are large-scale; measure on the real shelf.

## Limitations

- No mip generation — downstream texture pipeline should generate mipmaps
  from these base levels as usual.
- Timing measured on this cloud VM; browser/main-thread costs will differ
  modestly but the scaling is linear in pixel count.
- Sampler itself untouched; no defects found requiring a separate proposal.


---

## Q-2602 amendment — raster generation latency

Task: reduce pure Node glaze raster generation latency with strict byte parity;
explore a small fast path or cache; demonstrate before/after on identical inputs.

### What changed (all byte-exact; no visual identity, default or palette change)

1. **Palette constant hoisting** in `patterns.mjs`: per-pixel `hexrgb` parsing and
   per-pixel base/pigment array allocation moved to module-level precomputed
   constants. Pure refactor — values are the identical integers; dense-grid
   regression hashes confirm planar seed-zero output bit-identical.
2. **Exact early reject** in p06/p17 lattice loops: a cell whose closest possible
   approach cannot beat the running best distance skips its trig/noise work.
   Sound because IEEE addition/multiplication by positive constants is monotonic:
   the reject comparison uses a strict lower bound of the very same computed
   quantities, so the skipped result could never differ. Bit-exact by construction
   and confirmed by the unchanged regression hashes.
3. **Parallel fast path** `glaze-raster-parallel.mjs` (+ `glaze-raster-worker.mjs`):
   persistent `worker_threads` pool (`GlazePool`) splitting each image into row
   bands. Every pixel is computed by the *same* imported sampler functions with
   the *same* pixel-centre coordinate expressions as the sequential adapter —
   no math changed, reordered, approximated or cached across pixels, so output
   is bit-identical by construction. The pool amortizes worker startup and JIT
   warmup across renders; intended use is warming a multi-texture cache in one
   batch. Concurrent renders on one pool supported.

### Before/after on identical inputs (this machine, 8 vCPU Xeon, Node v24)

Wall time for rendering **all twelve ids** at seed 0, planar mode, per size
(ms; before = exact Q-2599 committed code benchmarked in the same process):

| size | before sequential | after sequential | after parallel batch | speedup |
|---|---|---|---|---|
| 256px | 550 | 267 | 165 | 3.3x |
| 512px | 1986 | 1223 | 230 | 8.6x |
| 1024px | 7840 | 4056 | 629 | 12.5x |

- Cylindrical 12x512px batch: before 2153 ms, after parallel 301 ms (7.2x).
- Single warm parallel render, worst-case id 6 at 512px: 29 ms (was ~294 ms
  sequential before — 10x); at 1024px: 96 ms.
- Exactness invariance means memory use is unchanged: width*height*4 bytes per
  texture plus one SharedArrayBuffer of the same size per in-flight render.
- Parallel scaling on this VM saturates near 4-6x per single render (8 vCPUs,
  likely 4 physical cores) and improves with batch concurrency because bands
  from different renders interleave across the pool. Sol's hardware will differ;
  `options.threads`/`new GlazePool(n)` controls worker count.

### Verification

- `test-parallel.mjs` — strict full-image byte parity parallel vs sequential:
  every id x both modes x seeds {0,3} x palettes {default,a,b} at odd 67x41 dims
  (uneven row bands), plus 256px parity under concurrent dispatch, interleaved
  concurrent renders, input validation. All passed.
- `test-raster.mjs` — original adapter pixel-level verification still passes.
- `test-patterns.mjs` — full suite passes, including the dense-grid planar
  regression hashes pinned at Q-2591: optimized sampler output is bit-identical
  to the approved originals. No sampler semantics changed; the invariant
  "exact RGBA/defaults and palettes unchanged" holds byte for byte.
- `bench-ab.mjs` reproduces the table above (`bench-orig/` holds the exact
  Q-2599 committed files used as the before-reference).

### Recommendations (updated)

- Use `GlazePool` for cache warming: a full twelve-piece 512px planar cache now
  warms in ~230 ms on this machine (was ~2 s sequential) — no longer a reason to
  drop to 256px except for memory. 1024px hero sets warm in ~0.6-1.9 s depending
  on hardware; still a load-time or workered-background operation, not per-frame.
- Keep the sequential adapter for single one-off thumbnails or non-worker
  environments; both paths are byte-identical, so cache keys never need to
  record which path produced a texture.
- Cache key unchanged: (id, mode, width, height, seed, palette). Browsers: the
  same pooling pattern maps directly onto Web Workers; transfer the buffer
  instead of copying where possible.


---

## Q-2605 amendment — browser off-main-thread adapter

Task: browser-compatible Web Worker raster adapter, no `node:worker_threads`,
no cross-origin isolation dependency, byte parity with exact sequential output.

### Files

- `glaze-raster-core.mjs` — shared core: the single source of pixel-centre
  coordinate math and the row-band render loop (`renderBandInto`), plus
  dimension validation and the canonical cache key. Imports the unchanged
  sampler. No environment-specific APIs; no duplication of coordinate math
  across worker/fallback paths.
- `glaze-web-worker.js` — browser module-worker entry: plain ES module, no
  Node APIs, no SharedArrayBuffer. Receives row-band jobs, renders via the
  shared core, transfers the band ArrayBuffer back zero-copy
  (`postMessage(msg, [buffer])`). Per-job errors post back as messages.
- `glaze-web-pool.mjs` — `GlazeWebPool`: bounded pool (worker count
  min(hardwareConcurrency, 8) by default, `threads` override; `maxQueue`
  backpressure bound, default 64). Assembles final images from transferred
  band buffers with one `TypedArray.set` row-copy per band. Explicit `close()`
  (idempotent; rejects pending/queued, terminates workers; cache entries stay
  usable), worker-error handling (in-flight reject, pool retires to fallback),
  in-page sequential fallback when workers are missing or fail — same shared
  core, same bytes. `getOrRender` cache keyed by
  `(id, mode, width, height, seed, palette)` — canonical string form
  `id|mode|WxH|sSEED|pPALETTE` (`glazeCacheKey`, exported).
- `node-worker-shim.mjs` + `node-shim-backend.mjs` — test-only Worker-compatible
  shim emulating the browser Worker API on node:worker_threads, executing the
  *unmodified* browser worker file including transfer-list semantics.
- `test-web-pool.mjs` — offline proof suite.

### Test results (all passed, offline, pure Node)

1. Byte parity vs the exact sequential adapter: 12 ids x planar+cyl x seeds
   {0,3} x palettes {default,a,b} x sizes 67x41 (uneven bands), 1x1, 3x7, 16x1
   — every byte identical.
2. Concurrency: 10 interleaved renders on 2 workers all bit-identical.
3. Cache: canonical keys, hit returns same object, seed/mode/palette miss.
4. Sequential fallback (no Worker at all): bit-identical for all ids.
5. Close: pending jobs rejected, idempotent, post-close renders reject.
6. Failure: worker error rejects in-flight jobs, pool retires to fallback,
   subsequent renders still byte-exact; per-job render errors (unknown id)
   propagate without killing the pool.
7. Input validation rejects zero/negative/fractional dims; maxQueue
   backpressure rejects floods with 'queue full'.

### Integration notes for Sol

- Browser usage: `new GlazeWebPool()` with no options — the worker URL defaults
  to `new URL('./glaze-web-worker.js', import.meta.url)`, which both plain
  static serving and bundlers (vite/webpack worker detection) handle. The three
  files plus `patterns.mjs` must be served together.
- No cross-origin isolation / COOP-COEP headers needed: no SharedArrayBuffer
  anywhere in this path; bands transfer zero-copy instead. Cost: one row-copy
  per band on assembly (memset-speed, negligible against render time).
- The pool is main-thread non-blocking: rendering never touches the UI thread
  except assembly. On a workerless or locked-down environment everything still
  works, just on the main thread (fallback), byte-identical.
- **Browser evidence still pending**: all verification here is offline in Node
  against the API-compatible shim executing the real worker file. Actual
  browser behavior (module-worker loading, transfer semantics, timing on the
  game shelf) is unverified until Sol integrates — no browser, server or game
  code was touched per the brief.
