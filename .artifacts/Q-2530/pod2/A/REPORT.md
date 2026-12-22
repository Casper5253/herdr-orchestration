# Q-2530 pod 2 batch A - data/preparation report

Scope: Speck, Moocalf, Mistling, Axlet. Source read-only: `C:/Users/caspe/.worktrees/todo-rpg/Q-2464` at HEAD `0db11a88`, `art/creatures` and `src/shared/content/species.ts`. Binding manifest `.artifacts/Q-2530/EXPECTED-POD2.json` SHA256 `CC4FB9F086228CCCC5435D1284D70B583FD48FAB88280B063FE8E3EB8B8F074E`.

## Output

- `speck.json` - 17 manifest entries, SHA256 `9d4fad1771aef3be77ba5a4fd033015a3b89af8c78295215e62175a38cb0a4e5`
- `moocalf.json` - 17 manifest entries, SHA256 `cae11b3609a82f0a8dcfd834c1e2e7569c4d628d08c4b05ff0f390179aa6df34`
- `mistling.json` - 17 manifest entries, SHA256 `63c13beca9517375a5f5cd663051324dfa453baef44cfc0723b22c4d94401902`
- `axlet.json` - 17 manifest entries, SHA256 `f8e0a9d252245d05a40b7316f23b9a9ea2366b9856cd7218dc472e61effd4d7d`
- `sources.json` - exact sprite paths, hashes, opaque counts/bases, manifest and Q-2492 hashes.
- `visual_notes.py` - pixel-derived per-form `made_of`, `carries`, `leads_with`, distinct details, and effect reasons.
- `build_candidates.py` - reproducible data builder and static validator.

Total new forms: **68** (4 families x 17; approved base normal excluded). Each family file has the canonical Q-2529-style array under `recipes` plus `visual` metadata keyed by ID. Approved normal base is preserved separately in `approved_base_source` from `.artifacts/Q-2492/recipes.json`.

## Vision and motion preparation

- Opened every actual native 100px PNG for all 68 forms individually with the Devin `read` image-view tool before writing its line.
- No variant-name inference was used. Rainbow/moon/effect language appears only where the pixels visibly contain that shape or color behavior.
- Every form has distinct visual metadata within its family: material, carried/attached features, leading trait, pixel detail, and visible-motion reason.
- Recipes are data-only candidates. Stage pacing is age-specific: stage 1 light/quick, stage 2 balanced/braced, stage 3 heavy/deliberate. Every path is unique within its family. Maximum durations are 2467/2489/2500/2467 ms, all under 2.8 s.
- Static validation in `build_candidates.py` passed on the final run: exact manifest ID order, 17 per family, 68 total, manifest sprite hashes, approved base hashes, native 100px dimensions, opaque counts/bases, unique paths, unique visual lines, and timing bounds.

## Remaining / ambiguity

- No browser slot has been granted: no motion strips, edge captures, playable visual-quality pass, or browser pixel-proof files have been produced. Those remain for the granted slot and separate builder review.
- The motion paths are structural candidates generated from the visible traits; they have not been played in the reusable player yet.
- Some object interpretation is intrinsically ambiguous at 100px, especially the long red ribbon/tongue forms in Axlet and the costume-like Moocalf goofy forms. The lines describe only visible shapes and do not rely on variant names.
- No product edits, new art, external calls, real saves, git writes, browser use, or heavy checks performed.
- Status is **candidate-data-only, not accepted**. No author self-review.
