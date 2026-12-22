# Q-2530 pod 2 batch A — visual-line corrections

Corrector: dev-devin2 (author of the original batch-A data, correcting only the four independent-review flags requested by sol2)  
Date: 2026-12-22  
Review input: `review-opencode2.md`  
Method: opened the exact native PNG for each flagged form with the Devin `read` image-view tool, then inspected a nearest-neighbor enlarged temporary copy only for readability. No new art, product edit, browser action, or creator acceptance.

## Corrections

### `moocalf-goofy`

Exact sprite opened: `C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/moocalf/goofy.png`

Independent-review flag: the old line described one dragon-costume head and red hooves, but the pixels show two cream dragon-dance heads/faces and blue hoof/foot tips.

Correction in `visual_notes.py` and regenerated `moocalf.json`:

- `made_of`: now sea-green dragon-dance costume cloth with cream costume faces.
- `carries`: now red costume horns, blue hooves, scalloped teal scales, two cream dragon-dance heads, and a curled dragon tail.
- `leads_with`: now the paired dragon-costume heads.
- `distinctive`: now names one upright and one lowered cream dragon face, red accents, blue feet, and curved tail.
- `effect_reason`: now has the paired heads bob in opposite phases while the curled tail whips.

Reason: the upright right face and lowered left face are both visible cream costume faces with red horn/nose accents; the visible feet are dark blue, not red. The motion reason stays tied to the visible paired-head costume and curled tail rather than the incorrect single head.

### `hornheft-prismatic`

Exact sprite opened: `C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/hornheft/prismatic.png`

Independent-review flag: the old line said floating puffs instead of solid hooves, but the pixels visibly end in dark-blue solid hoof/foot points.

Correction in `visual_notes.py` and regenerated `moocalf.json`:

- `carries`: now spiral horns, curling cloud tail, fleece puffs, and dark-blue solid hoof tips.
- `distinctive`: now mentions visible dark hooves as well as fleece clouds and vapor tail.
- `effect_reason`: now releases into a landing puff around the solid hooves.

Reason: the lower body terminates in unmistakable dark-blue hoof tips. The cloud/vapor material remains correct, but the hoof detail must not deny the solid feet shown in the sprite.

### `mistling-umbral`

Exact sprite opened: `C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/mistling/umbral.png`

Independent-review flag: the old line described dark indigo wing edges and pale eyes, but the pixels show bright orange-gold wing edges and large amber-orange eyes with a warm cream face.

Correction in `visual_notes.py` and regenerated `mistling.json`:

- `made_of`: now deep violet down with bright orange-gold wing edges.
- `leads_with`: now the wide dark wings and large amber-orange eyes.
- `distinctive`: now names the warm cream face, oversized amber eyes, orange-edged feathers, and butterfly trails.
- `effect_reason`: now calls the wings dark orange-edged before the magenta wisps escape.

Reason: the feather perimeter is visibly warm orange-gold and the eyes are amber-orange, not pale. The magenta wisps and butterflies remain visible and were retained.

### `gillcrown-ultimate`

Exact sprite opened: `C:/Users/caspe/.worktrees/todo-rpg/Q-2464/art/creatures/gillcrown/ultimate.png`

Independent-review flag: the old line claimed a gray rock/stone perch, but no gray rock is visible.

Correction in `visual_notes.py` and regenerated `axlet.json`:

- `carries`: now the massive spiral vine crown and leaf-frilled limbs; the gray stone perch was removed.
- `distinctive`: now describes a large plant salamander with cream belly, leaf-frilled limbs, and enormous curling vine overhead; the rock perch was removed.
- `effect_reason`: now plants the vine tip beside the salamander rather than beside a rock.

Reason: the visible pixels show the green vine-spiral salamander, cream belly, leaf fronds, and overhead vine, with no gray stone shape. The copied rock detail was removed rather than replaced with an unproven object.

## Regeneration and validation

Ran:

```sh
cd C:/Users/caspe/Documents/Projects/herdr-orchestration/.artifacts/Q-2530/pod2/A
python build_candidates.py
```

Builder result: total 68; 17 recipes per family; maximum durations Speck 2467 ms, Moocalf 2489 ms, Mistling 2500 ms, Axlet 2467 ms. The builder's manifest hash, exact IDs/order, source hashes, unique paths, unique visual lines, and timing checks passed.

Diff check against pre-correction copies:

- `speck.json`: unchanged.
- `moocalf.json`: only the `moocalf-goofy` visual metadata/recipe text and `hornheft-prismatic` visual metadata/recipe text changed.
- `mistling.json`: only the `mistling-umbral` visual metadata/recipe text changed.
- `axlet.json`: only the `gillcrown-ultimate` visual metadata/recipe text changed.

Status remains candidate-data-only; not accepted. Browser/motion/edge/pixel proof for Pod2 is still pending and was not performed in this correction step.
