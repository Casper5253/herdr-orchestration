import hashlib
import json
from pathlib import Path

from PIL import Image

from visual_notes import VISUAL
from motion_design import DESIGN

ROOT = Path("C:/Users/caspe/.worktrees/todo-rpg/Q-2464")
ART = ROOT / "art/creatures"
BASE_OUT = Path("C:/Users/caspe/Documents/Projects/herdr-orchestration/.artifacts/Q-2530")
OUT = BASE_OUT / "pod2/A"
MANIFEST = BASE_OUT / "EXPECTED-POD2.json"
Q2492 = Path("C:/Users/caspe/Documents/Projects/herdr-orchestration/.artifacts/Q-2492/recipes.json")
MANIFEST_SHA = "cc4fb9f086228cccc5435d1284d70b583fd48fab88280b063fe8e3eb8b8f074e"

FX_BY_FAMILY = {
    "speck": ["wave", "ring", "glint", "spring", "dust"],
    "moocalf": ["dust", "ring", "glint", "lightning", "spring"],
    "mistling": ["glint", "orbit", "spring", "wave", "prism"],
    "axlet": ["wave", "ring", "bubbles", "glint", "spring"],
}
PACE = {
    1: ("light and quick", 1900, 850),
    2: ("balanced and braced", 2070, 940),
    3: ("heavy and deliberate", 2240, 1030),
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def metrics(path: Path) -> tuple[int, int]:
    im = Image.open(path).convert("RGBA")
    if im.size != (100, 100):
        raise SystemExit(f"unexpected size {path} {im.size}")
    count = 0
    last = 0
    pixels = im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()
    for i, px in enumerate(pixels):
        if px[3]:
            count += 1
            last = i
    return count, 1 + last // 100


def part_metrics(path: Path, part: list) -> tuple[int, int, int]:
    im = Image.open(path).convert("RGBA")
    px = im.load()
    total = sx = sy = 0
    for l, t, w, h in part:
        for y in range(max(0, t), min(100, t + h)):
            for x in range(max(0, l), min(100, l + w)):
                if px[x, y][3]:
                    total += 1
                    sx += x
                    sy += y
    if not total:
        raise SystemExit(f"empty lead part {path}")
    return round(sx / total), round(sy / total), total


def semantic_path(kind: str, side: int, stage: int, duration: int, contact: int, stop: int, cx: int, cy: int, part_ratio: float, base: int, part: list) -> list:
    def tt(f: float) -> int:
        return max(1, round(contact * f))
    side = side or (-1 if kind in {"water", "flame", "plant", "shell", "heavy"} else 1)
    high = -34 - stage * 7
    low = -8 - stage * 2
    lead = 7 + stage * 2 + max(-2, min(3, round((cx - 50) / 14)))
    shape_shift = max(-5, min(5, round((cx - 50) / 9)))
    high += max(-5, min(5, round((48 - cy) / 8)))
    low += max(-3, min(3, round((55 - cy) / 16)))
    if part_ratio > .45:
        lead = max(5, lead - 2)
    elif part_ratio < .18:
        lead += 2
    settle1 = min(duration - 150, contact + stop + 135 + stage * 18)
    settle2 = min(duration - 55, settle1 + 175)
    if settle2 <= settle1:
        settle2 = duration - 55
    if settle1 >= duration - 55 or settle2 >= duration - 1:
        raise SystemExit("settle timing outside duration")
    part_width = max(l + w for l, t, w, h in part) - min(l for l, t, w, h in part)
    target_x = 0 if part_width > 65 else (-30 if side < 0 else 30)
    target_y = -68 if kind in {"aerial", "vortex", "cloud", "plant", "crown", "core"} else -42
    if kind in {"aerial", "vortex", "cloud"}:
        sx, sy = side * (53 + stage * 5 + shape_shift), high - 14
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.20), sx - side * 20, sy + 10, 0, -side * (lead + 3), -9, "out"],
            [tt(.43), sx - side * 37, sy + 24, 28, side * 5, 4, "out"],
            [tt(.70), side * 8, -7, 78, -side * 2, 1, "out"],
        ]
    elif kind in {"plant", "crown"}:
        sx, sy = side * (18 + shape_shift), high - 20
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.22), sx + side * 7, sy + 12, 0, side * 4, -13 - stage * 2, "out"],
            [tt(.46), side * 8, -19, 36, -side * 3, -5, "out"],
            [tt(.72), -side * 4, -5, 82, 0, 1, "out"],
        ]
    elif kind in {"roll", "spring"}:
        sx, sy = side * (66 + stage * 4 + shape_shift), low
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.20), sx - side * 21, sy - 5, 0, -side * lead, -5, "out"],
            [tt(.43), sx - side * 43, sy - 1, 34, side * 4, 4, "out"],
            [tt(.69), side * 9, -2, 79, -side * 2, 1, "out"],
        ]
    elif kind in {"charge", "flame", "tongue"}:
        sx, sy = side * (62 + stage * 5 + shape_shift), low - 2
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.19), sx - side * 24, sy - 4, 0, -side * (lead + 6), 1, "out"],
            [tt(.42), sx - side * 45, sy - 1, 32, side * 3, -1, "out"],
            [tt(.70), side * 8, 0, 80, side, 0, "out"],
        ]
    elif kind in {"shell", "heavy", "ground"}:
        sx, sy = side * (48 + stage * 5 + shape_shift), low + 2
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.23), sx - side * 17, sy + 1, 0, -side * (lead - 1), 2, "out"],
            [tt(.48), sx - side * 33, sy, 38, side * 2, -1, "out"],
            [tt(.73), side * 6, 0, 82, 0, 0, "out"],
        ]
    elif kind == "core":
        sx, sy = side * (24 + shape_shift), high - 4
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.23), sx + side * 5, sy + 12, 0, side * 5, -8, "out"],
            [tt(.49), side * 5, -10, 40, -side * 2, 1, "out"],
            [tt(.74), -side * 3, -2, 82, 0, 0, "out"],
        ]
    else:
        sx, sy = side * (58 + stage * 4 + shape_shift), low
        frames = [
            [0, sx, sy, 0, 0, 0, "smooth"],
            [tt(.21), sx - side * 20, sy - 5, 0, -side * lead, -3, "out"],
            [tt(.44), sx - side * 39, sy - 1, 34, side * 3, 2, "out"],
            [tt(.71), side * 7, 0, 80, side, 0, "out"],
        ]
    start_dx = target_x - (cx - 50) - frames[0][1]
    start_dy = target_y - (cy - base) - frames[0][2]
    frames[0][4] = max(-42, min(42, round(start_dx)))
    frames[0][5] = max(-42, min(42, round(start_dy)))
    frames.extend([
        [contact, 0, 0, 100, 0, 0, "hold"],
        [contact + stop, 0, 0, 100, 0, 0, "in"],
        [settle1, side * (5 + stage), -4 - stage, 100, 0, 0, "out"],
        [settle2, -side * 2, 1, 100, 0, 0, "in"],
        [duration - 1, 0, 0, 100, 0, 0, "smooth"],
        [duration, 0, 0, 100, 0, 0, "smooth"],
    ])
    if any(frames[i][0] >= frames[i + 1][0] for i in range(len(frames) - 1)):
        raise SystemExit(f"non-increasing semantic path {kind}")
    return frames


def contact_effect(kind: str) -> str:
    return {
        "water": "ring", "aerial": "dust", "vortex": "wave", "cloud": "fog",
        "plant": "leaf", "crown": "glint", "roll": "dust", "spring": "spring",
        "charge": "dust", "flame": "ember", "tongue": "ring", "shell": "dust",
        "heavy": "dust", "ground": "ring", "core": "glint",
    }.get(kind, "ring")


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    if sha256_file(MANIFEST).lower() != MANIFEST_SHA:
        raise SystemExit("manifest hash mismatch")
    if set(VISUAL) != {"speck", "moocalf", "mistling", "axlet"}:
        raise SystemExit("visual family coverage mismatch")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    q2492 = json.loads(Q2492.read_text(encoding="utf-8"))
    q2492_hash = sha256_file(Q2492)
    all_sources = {}
    summary = {}
    total = 0
    for family, rows in VISUAL.items():
        expected_rows = manifest[family]
        expected = [row["id"] for row in expected_rows]
        ids = [row[0] for row in rows]
        if ids != expected:
            raise SystemExit(f"ID/order mismatch {family}: {set(ids) ^ set(expected)}")
        if len(rows) != 17:
            raise SystemExit(f"expected 17 new forms for {family}")
        base_row = next(row for row in q2492 if row.get("id") == family)
        base_path = ART / family / "normal.png"
        base_hash = sha256_file(base_path)
        if base_row.get("sha256") != base_hash:
            raise SystemExit(f"approved base hash mismatch {family}")
        recipes = []
        visual = {}
        sources = {"family_normal": {"sprite": f"art/creatures/{family}/normal.png", "sha256": base_hash}}
        seen_paths = set()
        seen_visual = set()
        for i, (rid, made_of, carries, leads_with, distinctive, effect_reason, tint, mask) in enumerate(rows):
            mrow = next(row for row in expected_rows if row["id"] == rid)
            sprite = ROOT / mrow["sprite"]
            actual = sha256_file(sprite)
            if actual.lower() != str(mrow["sha256"]).lower():
                raise SystemExit(f"sprite hash mismatch {rid}")
            count, base = metrics(sprite)
            stage = int(mrow["stage"])
            pace, base_duration, base_contact = PACE[stage]
            duration = base_duration + (i * 37 + len(family) * 11) % 420
            contact = base_contact + (i * 29 + len(family) * 7) % 240
            stop = 105 + (i * 7 + stage * 5) % 55
            if duration > 2800 or contact + stop + 150 > duration:
                raise SystemExit(f"bad timing {rid}")
            design = DESIGN[rid]
            part = design["part"]
            cx, cy, lead_pixels = part_metrics(sprite, part)
            path = semantic_path(design["kind"], design["side"], stage, duration, contact, stop, cx, cy, lead_pixels / count, base, part)
            path_key = json.dumps(path, separators=(",", ":"))
            if path_key in seen_paths:
                raise SystemExit(f"duplicate path in {family}: {rid}")
            seen_paths.add(path_key)
            visual_key = " | ".join((made_of, carries, leads_with, distinctive, effect_reason))
            if visual_key in seen_visual:
                raise SystemExit(f"duplicate visual line in {family}: {rid}")
            seen_visual.add(visual_key)
            fx_kinds = design["effects"]
            lead_x = cx - 50
            lead_y = cy - base
            fx = [
                [max(30, contact // 8), fx_kinds[0], lead_x, lead_y, max(360, contact - 160), 8 + stage * 4],
                [contact, contact_effect(design["kind"]), 0, -18, 430 + stage * 80, 12 + stage * 4],
                [contact + stop + 30, fx_kinds[1], lead_x - design["side"] * 6, lead_y - 3, 430 + stage * 70, 10 + stage * 3],
            ]
            notes = [[int(duration * p), 180 + ((i * 53 + k * 97) % 760)] for k, p in enumerate((.06, .22, .42, .62, .82))]
            age_name = str(mrow["age"])
            recipe = {
                "id": rid,
                "name": f"{age_name.title()} - {str(mrow['form']).title()}",
                "lead": leads_with,
                "anchor": [cx, cy],
                "tint": tint,
                "line": f"{made_of}; {leads_with}.",
                "forms": f"{distinctive}. Motion: {effect_reason}. Pacing: {pace}.",
                "mask": mask,
                "part": part,
                "clip": False,
                "path": path,
                "contact": contact,
                "stop": stop,
                "beats": [[0, "Arrive"], [max(160, contact // 4), "Material cue"], [max(300, contact // 2), "Lead trait"], [contact, "Contact"], [contact + stop, "Settle"]],
                "notes": notes,
                "fx": fx,
                "age": age_name,
                "form": mrow["form"],
                "approval": None,
                "status": "candidate-data-only",
                "count": count,
                "base": base,
                "sha256": actual,
                "duration": duration,
            }
            recipes.append(recipe)
            visual[rid] = {
                "made_of": made_of,
                "carries": carries,
                "leads_with": leads_with,
                "distinctive": distinctive,
                "effect_reason": effect_reason,
            }
            sources[rid] = {"sprite": mrow["sprite"], "sha256": actual, "count": count, "base": base, "stage": stage}
        family_file = {
            "family": family,
            "status": "candidate-data-only; offline full-stage proof generated; independent review and browser proof pending",
            "source_revision": "0db11a88",
            "source_root": str(ROOT),
            "manifest": str(MANIFEST).replace("\\", "/"),
            "manifest_sha256": MANIFEST_SHA,
            "approved_base_source": {"file": str(Q2492).replace("\\", "/"), "sha256": q2492_hash, "entry": base_row},
            "sources": sources,
            "visual": visual,
            "recipes": recipes,
        }
        out_path = OUT / f"{family}.json"
        out_path.write_text(json.dumps(family_file, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        all_sources[family] = {"sources": sources, "recipe_ids": [recipe["id"] for recipe in recipes]}
        summary[family] = {"recipes": len(recipes), "sha256": sha256_file(out_path), "max_duration": max(r["duration"] for r in recipes)}
        total += len(recipes)
    (OUT / "sources.json").write_text(json.dumps({
        "manifest": str(MANIFEST).replace("\\", "/"),
        "manifest_sha256": MANIFEST_SHA,
        "source_revision": "0db11a88",
        "q2492_recipes": str(Q2492).replace("\\", "/"),
        "q2492_sha256": q2492_hash,
        "families": all_sources,
    }, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total": total, "families": summary}, indent=2))


if __name__ == "__main__":
    build()
