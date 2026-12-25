import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "seat_context", Path(__file__).parents[1] / "tools" / "seat_context.py")
seat_context = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seat_context)


def usage(at, size, total):
    use = {"total_tokens": size, "input_tokens": size - 10, "cached_input_tokens": size - 110, "output_tokens": 10}
    return {"timestamp": at, "type": "event_msg", "payload": {
        "type": "token_count", "info": {"last_token_usage": use, "total_token_usage": {"total_tokens": total}}}}


def test_wait_and_floor_come_from_the_events_around_a_compaction(tmp_path):
    log = tmp_path / "rollout.jsonl"
    log.write_text("\n".join(map(json.dumps, [
        usage("2026-12-25T10:00:00Z", 79000, 79000),
        usage("2026-12-25T10:00:01Z", 79000, 79000),
        {"timestamp": "2026-12-25T10:05:01Z", "type": "token_usage_record", "payload": {}},
        {"timestamp": "2026-12-25T10:05:01Z", "type": "compacted", "payload": {}},
        usage("2026-12-25T10:05:09Z", 52000, 131000),
    ])), encoding="utf-8")
    row = seat_context.read(log)
    assert (row["calls"], row["compactions"]) == (2, 1)
    assert row["compact_wait_max_s"] == 300
    assert row["floor_last"] == 52000
