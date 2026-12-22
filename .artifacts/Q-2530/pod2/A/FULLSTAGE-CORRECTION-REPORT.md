# Q-2530 pod 2 batch A — corrected sprite-led full-stage offline proof

Corrector/proof author: dev-devin2. Scope is exactly batch A under `.artifacts/Q-2530/pod2/A`: Speck, Moocalf, Mistling and Axlet, 68 manifest forms total (17 per family; approved normal bases excluded and preserved separately). Source sprites remain read-only in `C:/Users/caspe/.worktrees/todo-rpg/Q-2464`; no product files, native art, saves, browser, git or live systems were touched.

## Result

**Offline candidate proof PASS for 68/68.** This is not creator acceptance, not browser proof, and not independent review. Independent visual review remains required before consolidation or acceptance.

Corrected family files:

| family | recipes | SHA256 |
| --- | ---: | --- |
| `speck.json` | 17 | `155e7b0ad14e2cd0345656e85ead0b700b39f8a1a5e93657604a860aa6cf9ab7` |
| `moocalf.json` | 17 | `e7297202e7acce73fe2de770960a5a69cbcf9e8289f2b2578162c42c9bc35042` |
| `mistling.json` | 17 | `6168588e8224763724a6e3fa72f3f9ccf239281ae8de3fc69cfd62d25302ae54` |
| `axlet.json` | 17 | `e5d324abb54bd527f63cfe32e0d79099632cbf9d01e532d994b99e331b38963c` |

Provenance retained:

- Manifest SHA256 `cc4fb9f086228cccc5435d1284d70b583fd48fab88280b063fe8e3eb8b8f074e`.
- Q-2492 approved-base source SHA256 `e6233307e86be3451845148b4e5e12615aec54f3b1dc1a711787f19832eaf595`.
- Approved base sprite hashes verified during build: Speck `e1e8e33b7773cf40cfbe4a2356f6fcb079a0cfdfcfcbe369500fdec0eaecbeda`, Moocalf `0d315c8a1a80409838ee506311c5675a39e447231e5ac77d1541b73585b6419b`, Mistling `f5c396d96b7685d80f3f138f58f591ee0cd54f248c1da46277d92a47186368ed`, Axlet `aacf1b24b2c799da56fb90b62dd5b88186749b95b9dd5ad9767bb12eeadd16a9`.
- Every manifest source hash still matches the native PNG byte hash in the recipe records.

## What changed

- Added `motion_design.py`: one explicit visible-trait design per all 68 IDs. Each design names a schema-native rectangular `part`, a semantic motion archetype, entrance side and effect pair. No variant-name-only motion is used.
- Reworked `build_candidates.py` so regenerated recipes now use:
  - non-null `part` for every ID;
  - independently moving lead offsets (`dx`/`dy`) rather than the previous all-zero offsets;
  - sprite-derived lead centroids as recipe anchors and effect anchor points;
  - archetype-specific path shapes, with additional variation from measured lead-centroid position and lead-part size rather than row-number path cycling;
  - initial lead positioning that keeps the leading trait visibly on stage while the body is still unrevealed;
  - visual-effect kinds tied to the line/effect reason rather than rotating through family effect lists by row number.
- Regenerated all four family JSON files. Visual lines and approved bases were not rewritten in this correction.

The rectangular `part` masks are schema-native approximations. In large wings, tongues, twin heads, cloud bodies and crowns they necessarily include nearby pixels. The final pose is exact, but an independent reviewer still needs to judge whether the entrance deformation reads well enough visually.

## Offline full-stage strip proof

New proof harness under `proof/`:

- `stage_runtime.mjs` — deterministic fake-canvas runtime that executes the exact Q-2529 `stage.js` backdrop/effect/draw code outside a browser.
- `fullstage_strips.mjs` — renders 68 full-stage 220×156 tiles with composited effects and packs seven sampled frames per ID: start, two reveal/lead-in poses, contact, hold end, after-contact effect pose and final pose.
- `native_check.mjs` — every-millisecond native-pixel scanner using exact `motion.js` inverse pixel checks.
- `audit_proof.py` / `verification.json` — cross-checks coverage, file hashes, source hashes, timing linkage, exact path uniqueness, lead movement, effect compositing evidence, strip file hashes and hold/final completeness.
- `proof/fullstage-strips/<family>/<id>.png` — 68 individual proof strips.
- `proof/*-fullstage-contact.png` — labelled review contact sheets of the final strips. These sheets are scaled only for review; the individual strips are unscaled proof artifacts.
- `proof/*-lead-overlay-contact.png` — rectangular lead-part overlay review sheets.

Important runtime limitation: the strips execute the exact stage/effect JavaScript, but in a deterministic offline fake canvas rather than a browser canvas. Opaque pixel placement is exact through `motion.js`; alpha compositing of soft effects may differ from Edge by small rounding/blending details. Browser proof remains a separate gate.

## Exact verification performed

Memory before heavy validation was 13.84 GiB free, above the 8 GiB queue floor. Commands run from `.artifacts/Q-2530/pod2/A`:

```text
python build_candidates.py
→ total 68; 17 recipes per family; max durations 2467/2489/2500/2467 ms

node proof/native_check.mjs
→ Verified 68 native-pixel records

node proof/fullstage_strips.mjs
→ Generated 68 full-stage effect-composited strips

python proof/audit_proof.py
→ status pass, errors [], total 68
```

Verification outputs:

- `proof/pixels.json` SHA256 `2ea3e0df4514d561393e4cd9e823f56a93954fcdcb5a821ea0a642710ee48fe5`
- `proof/fullstage-strips-index.json` SHA256 `94e8eb18d760e101404374a4b3bc7e128abbf51b8e96365573a9125ccacbf1c7`
- `proof/verification.json` SHA256 `332bf059ddd05281bb77a0232e353874b4077da27408f9669cbf41022beaaadf`

Audit metrics:

- 68/68 contact-pixel records complete (`contactPixels == sourcePixels`).
- 68/68 final poses complete at zero whole-body and zero lead-part offset.
- Maximum duration 2500 ms; all durations are below 2800 ms.
- Contact range 885–1260 ms; hold range 108–157 ms.
- Every-ms distinct sampled poses: minimum 178, maximum 318, mean 254.3 per ID.
- Exact path uniqueness: 17/17 unique in each family.
- Independent lead-offset poses: minimum 17, maximum 66 per ID.
- Maximum lead travel range 10–84 px. The high end is the initial trait-first entrance separation while the body is still hidden; final lead offset is exactly zero.
- Nonzero effect-compositing pixel differences versus no-FX control: minimum total 26, maximum 5487 across the seven strip frames. Low values are sparse glints/embers or effects partly occluded by the pet, but every row has nonzero composited-effect evidence.
- 68 strip files exist and their hashes match `fullstage-strips-index.json`.

Review contact-sheet hashes:

- `speck-fullstage-contact.png` `7139c2db882adcc00dd3669abb9b2317fe7a21971654b447490c4e9422107dfe`
- `moocalf-fullstage-contact.png` `82a115299af7c31e3334802843c071b0393a884e4d46bba3c55cadbdc04e6ec3`
- `mistling-fullstage-contact.png` `78c27caa281c9ac95b5963a7a76921b04a5441354c8d20fe30bc7a7081568edd`
- `axlet-fullstage-contact.png` `a157ac1dba663b422f2cb6d9c0bb7937a3f5bf8cedea0abb7b85c85c54ac43c1`

## Review judgment and remaining gates

I visually inspected the final family contact sheets. The strips now show recognizable trait-first entrances, visible composited effects in the prismatic/fog/leaf/fire/water cases, stable contact poses and exact final poses. Some early frames still look like rectangular fragments where the schema's rectangle-only `part` mask cuts through a broad face, tongue, shell or body region. I did not hide that limitation and did not mark the batch accepted.

Required before acceptance/consolidation:

1. Independent reviewer inspects the individual final strips and judges visual quality, especially broad rectangular lead masks.
2. Browser/player proof in the real reusable player after a separate exclusive browser-slot grant, including edge cases, skip/reduced-motion and screen-size proof.
3. Product/player compatibility review for the exact `part` semantics and alpha-aware compositing. No product file was changed here.
4. Creator/lead decision; this remains candidate data only.
