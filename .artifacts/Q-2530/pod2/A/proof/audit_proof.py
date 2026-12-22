import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
BATCH = HERE.parent
FAMILIES = ["speck", "moocalf", "mistling", "axlet"]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    pixels = json.loads((HERE / "pixels.json").read_text())
    strips = json.loads((HERE / "fullstage-strips-index.json").read_text())
    errors = []
    if pixels.get("total") != 68:
        errors.append("pixels total")
    if strips.get("total") != 68:
        errors.append("strips total")
    pixel_rows = {row["id"]: row for row in pixels["records"]}
    strip_rows = {row["id"]: row for family_rows in strips["families"].values() for row in family_rows}
    expected = sorted(pixel_rows)
    if sorted(strip_rows) != expected:
        errors.append("pixel/strip ID coverage mismatch")
    family_hashes = {}
    recipe_rows = {}
    for family in FAMILIES:
        path = BATCH / f"{family}.json"
        family_hashes[family] = sha(path)
        data = json.loads(path.read_text())
        if len(data["recipes"]) != 17:
            errors.append(f"{family} recipe count")
        if len({json.dumps(r["path"], separators=(",", ":")) for r in data["recipes"]}) != 17:
            errors.append(f"{family} duplicate exact paths")
        if len({json.dumps(r["part"], separators=(",", ":")) for r in data["recipes"]}) < 12:
            errors.append(f"{family} lead-part diversity low")
        for recipe in data["recipes"]:
            recipe_rows[recipe["id"]] = recipe
            if recipe["duration"] > 2800:
                errors.append(f"duration {recipe['id']}")
            if recipe["contact"] + recipe["stop"] + 150 > recipe["duration"]:
                errors.append(f"hold timing {recipe['id']}")
            if not recipe["part"]:
                errors.append(f"missing part {recipe['id']}")
    for rid in expected:
        p = pixel_rows[rid]
        srow = strip_rows[rid]
        r = recipe_rows[rid]
        if p["contactPixels"] != p["sourcePixels"]:
            errors.append(f"contact pixels {rid}")
        if p["hash"] != r["sha256"]:
            errors.append(f"source hash linkage {rid}")
        if p["ms"] != r["duration"] or p["contact"] != r["contact"] or p["hold"] != r["stop"]:
            errors.append(f"timing linkage {rid}")
        if srow["duration"] != r["duration"] or srow["contact"] != r["contact"] or srow["hold"] != r["stop"]:
            errors.append(f"strip timing linkage {rid}")
        if srow["part"] != r["part"]:
            errors.append(f"strip part linkage {rid}")
        if srow["leadOffsetPoses"] < 5 or srow["maxLeadTravel"] < 7:
            errors.append(f"lead movement {rid}")
        if sum(srow["effectDiffs"]) < 20:
            errors.append(f"effect compositing {rid}")
        strip_file = HERE / srow["file"]
        if not strip_file.exists() or sha(strip_file) != srow["sha256"]:
            errors.append(f"strip file hash {rid}")
    result = {
        "status": "pass" if not errors else "fail",
        "errors": errors,
        "total": len(expected),
        "families": family_hashes,
        "proof_hashes": {
            "pixels_json": sha(HERE / "pixels.json"),
            "fullstage_strips_index_json": sha(HERE / "fullstage-strips-index.json"),
            "native_check_mjs": sha(HERE / "native_check.mjs"),
            "fullstage_strips_mjs": sha(HERE / "fullstage_strips.mjs"),
            "stage_runtime_mjs": sha(HERE / "stage_runtime.mjs"),
        },
        "metrics": {
            "contact_pixel_records_complete": sum(1 for row in pixels["records"] if row["contactPixels"] == row["sourcePixels"]),
            "max_duration": max(row["duration"] for row in recipe_rows.values()),
            "unique_exact_paths_per_family": {family: len({json.dumps(r["path"], separators=(",", ":")) for r in json.loads((BATCH / f"{family}.json").read_text())["recipes"]}) for family in FAMILIES},
            "lead_travel_min_max": [min(row["maxLeadTravel"] for row in strips["records"]), max(row["maxLeadTravel"] for row in strips["records"])],
            "lead_offset_pose_min_max": [min(row["leadOffsetPoses"] for row in strips["records"]), max(row["leadOffsetPoses"] for row in strips["records"])],
            "effect_diff_total_min_max": [min(sum(row["effectDiffs"]) for row in strips["records"]), max(sum(row["effectDiffs"]) for row in strips["records"])],
        },
    }
    (HERE / "verification.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "errors": errors[:5], "total": result["total"]}, indent=2))
    if errors:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
