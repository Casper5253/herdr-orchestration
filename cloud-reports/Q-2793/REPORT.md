# Q-2793 — Bo's rain cup, round 2 of 3

Brief commit 3270fa12c7098be6842b9aac45e222bd74a852d0. Continue branch `cloud/q2793-bo-rain-cup` from 0f8449a. Shape, dimensions and the seven shards are unchanged; round 2 replaces rim, inside paint and outside paint only.

## Rim

No flutes at all on the cup row (the `flutes` key is deleted outright — count 0). 96 angular segments (width 16 columns per strip × 6 strips) with smoothShading and a level rim profile; no corner visible from side or above in `cup-assembled.png` / `cup-top.png`.

## Inside

Tea white #F3EBD9 over the whole interior with a soft storm-blue pool at the bottom (`ss(.22,.02,h)` fade, no streaks). The white sliver inside the lip reads in both assembled and top views.

## Outside paint

`rainPaint(angle, height, side)` in rain-cup.js — its own function taking angle, height and side, never the flat x/z map. Vertex colours are applied per vertex from angle/height/inside-outside classification (inside = inward-facing or upward-facing normal), so nothing smears at the lip.

- Mist #C4D8D5 ground with brush noise (multi-frequency, small colour differences — never a flat fill).
- Storm blue #365D73 pooling from the rim down with an uneven edge (`edge=.66+.05 sin 3a +.025 sin 7a`), darkest at the rim, gone at two thirds.
- Three long runs (2°, 95°, 168°) and one short (130°) thin cream runs, 2–4 mm wide, each ending in a small bead, wandering 1–2 mm like water on a window (sin wander 1.6/0.9 mm amplitudes at wall radius).
- Reads light grey blue overall at phone size — cream and mist lift the pooled storm.

## Dry patch

Oval 18×26 mm at one third height on the front (45°), bare warm clay #c49a6e with a soft edge (smoothstep blend over oval factor 1→1.2). Rain runs skip the patch (`oval<1.2 continue`) — no streak crosses it.

## Foot ring

Bare clay 4 mm at the base with a softly noisy edge.

## Pictures

780×780 each, soft key light from the left: `cup-assembled.png` (side at the game's angle), `cup-top.png` (from above), `cup-exploded.png` (all seven shards in full view, nothing clipped).

## Tests

Locked venv, unchanged vase test exit 0; adapted rain-cup test exit 0 — all topology/normals/UV/outline/pour/gold checks unchanged. Fixture and lockfile unchanged; real browser render on the cloud VM (headless swiftshader, benign warnings only).

## Known limits for round 3

- Cream runs read subtly at 780 px; the bead is present but modest.
- The dry patch edge is soft but slightly blotchy where brush noise crosses it.
- Interior blue pool is gentle; could deepen without streaking.
