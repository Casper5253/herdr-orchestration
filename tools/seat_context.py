"""Measure what context limits, compactions and clears cost each Codex seat.

Reads Codex session logs only. Usage: seat_context.py [YYYY-MM-DD] [--json]
"""
import json
import re
import statistics as st
import sys
from datetime import date, datetime
from pathlib import Path

ROLE = re.compile(r"dev-(?:sol-orch|sol\d|astra-deep|codex\d?)\b")


def when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read(path):
    calls, compactions, roles = [], [], {}
    last_at = started = model = None
    seen_total = -1
    week = []
    for line in path.open(encoding="utf-8", errors="replace"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = row.get("payload") or {}
        at = row.get("timestamp")
        if not at:
            continue
        started = started or at
        if row.get("type") == "turn_context":
            model = payload.get("model")
        if row.get("type") == "response_item" and payload.get("type") in ("function_call", "custom_tool_call"):
            sent = str(payload.get("arguments") or payload.get("input") or "")
            for name in re.findall(r"\[team (?:report )?from (dev-[a-z0-9-]+)\]", sent):
                if ROLE.fullmatch(name):
                    roles[name] = roles.get(name, 0) + 1
        if row.get("type") == "compacted":
            compactions.append({"at": at, "before": calls[-1]["size"] if calls else None,
                                "wait_s": round((when(at) - when(last_at)).total_seconds()) if last_at else None,
                                "call": len(calls)})
        if payload.get("type") == "token_count" and payload.get("info"):
            info = payload["info"]
            limit = (payload.get("rate_limits") or {}).get("primary") or {}
            if limit.get("window_minutes") == 10080:
                week.append((at, limit["used_percent"], limit.get("resets_at")))
            total = info["total_token_usage"]["total_tokens"]
            if total != seen_total:
                seen_total = total
                use = info["last_token_usage"]
                calls.append({"size": use["total_tokens"], "input": use["input_tokens"],
                              "cached": use["cached_input_tokens"], "output": use["output_tokens"]})
        if row.get("type") != "token_usage_record":
            last_at = at
    if not calls:
        return None
    for item in compactions:
        item["after"] = calls[item["call"]]["size"] if item["call"] < len(calls) else None
    hours = (when(last_at) - when(started)).total_seconds() / 3600
    fresh = sum(c["input"] - c["cached"] for c in calls)
    floors = [c["after"] for c in compactions if c["after"]]
    return {
        "seat": max(roles, key=roles.get) if roles else "?", "session": path.stem[-36:], "model": model,
        "start": started, "hours": round(hours, 2), "calls": len(calls), "compactions": len(compactions),
        "calls_per_compaction": round(len(calls) / (len(compactions) + 1)),
        "first_size": calls[0]["size"], "floor_first": floors[0] if floors else None,
        "floor_last": floors[-1] if floors else None,
        "median_size": int(st.median(c["size"] for c in calls)),
        "compact_wait_min": round(sum(c["wait_s"] or 0 for c in compactions) / 60, 1),
        "compact_wait_max_s": max((c["wait_s"] or 0 for c in compactions), default=0),
        "fresh_input": fresh, "cached_input": sum(c["cached"] for c in calls),
        "output": sum(c["output"] for c in calls), "week": week[:1] + week[-1:],
    }


def main(argv):
    day = next((a for a in argv if not a.startswith("-")), date.today().isoformat())
    folder = Path.home() / ".codex" / "sessions" / Path(*day.split("-"))
    rows = [r for r in map(read, sorted(folder.glob("*.jsonl"))) if r]
    if "--json" in argv:
        print(json.dumps(rows, indent=1))
        return
    for r in rows:
        print(f"{r['seat']:14} {r['hours']:5}h calls {r['calls']:4} compact {r['compactions']:2} "
              f"(each {r['calls_per_compaction']} calls) size start {r['first_size']} floor {r['floor_first']}->{r['floor_last']} "
              f"median {r['median_size']} wait {r['compact_wait_min']}min max {r['compact_wait_max_s']}s "
              f"cached {r['cached_input']/1e6:.1f}M fresh {r['fresh_input']/1e6:.2f}M out {r['output']/1e3:.0f}K")
    week = sorted(tuple(w) for r in rows for w in r["week"])
    calls = sum(r["calls"] for r in rows)
    if week and week[0][2] == week[-1][2]:
        used = week[-1][1] - week[0][1]
        print(f"all: {calls} calls, {used:.0f} points of the week, {used / calls * 1000:.1f} points per 1000 calls")
    elif week:
        print(f"all: {calls} calls, the weekly window reset during the day")


if __name__ == "__main__":
    main(sys.argv[1:])
