import copy
import json
from collections import Counter

import pytest

from hx.seat_feed import extract_seat_feed

T0 = "2026-12-20T08:00:00+00:00"
TERM = {"address": "w:1", "pid": 101, "created_ms": 500}


def ident(provider="claude", session="s-one", team="dev", seat="dev-sol1", role="sol1"):
    return {
        "provider": provider,
        "session_id": session,
        "team": team,
        "seat": seat,
        "role": role,
        "terminal_generation": dict(TERM),
    }


def direct(event, provider="claude", sequence=1, **overrides):
    row = {
        "provider": provider,
        "session_id": "s-one",
        "team": "dev",
        "seat": "dev-sol1",
        "role": "sol1",
        "sequence": sequence,
        "terminal_generation": dict(TERM),
        "source": {"path": "synthetic/provider-stream", "locator": f"ordinal:{sequence}"},
        "event": event,
    }
    row.update(overrides)
    return row


def claude(text="Claude visible answer.", when=T0, blocks=None):
    return {
        "type": "assistant",
        "timestamp": when,
        "message": {"role": "assistant", "content": blocks or [{"type": "text", "text": text}]},
    }


def codex(text="Codex visible answer.", when=T0):
    return {
        "type": "response_item",
        "timestamp": when,
        "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]},
    }


def opencode(text="OpenCode visible answer.", number=1, role="assistant", kind="text"):
    data = {"id": f"part-{number}", "type": kind, "text": text}
    return {
        "message": {"id": f"msg-{number}", "session_id": "s-one", "data": json.dumps({"role": role})},
        "part": {
            "rowid": number,
            "message_id": f"msg-{number}",
            "session_id": "s-one",
            "time_created": 1766246400000 + number,
            "data": json.dumps(data),
        },
    }


def devin(text="Local Devin visible answer.", when=T0, **extra):
    row = {"source": "agent", "timestamp": when, "message": text, "tool_calls": [], "observation": {"results": []}}
    row.update(extra)
    return row


def outbox(message_id="m-out", state="delivered", sender="dev-sol1", key="dev__sol1", body="STATUS: synthetic"):
    outgoing = body if body.startswith("[team") else f"[team from {sender}] {body}"
    history = [{"state": "held", "at": T0}]
    if state == "accepted":
        history.append({"state": "accepted", "at": T0})
    elif state == "swept":
        history.extend([{"state": "accepted", "at": T0}, {"state": "submitted", "at": T0}, {"state": "acknowledged", "at": T0}])
    elif state == "delivered":
        history.append({"state": "submitted", "at": T0})
    return {
        "id": message_id,
        "sender": sender,
        "sender_key": key,
        "target": "dev-lead",
        "body": body,
        "text": outgoing,
        "created_at": T0,
        "updated_at": T0,
        "history": history,
        "state": state,
        "delivered": state == "delivered",
        "delivered_at": T0 if state == "delivered" else None,
        "session_id": "destination-session",
    }


def test_claude_whitelist_includes_plain_text_and_excludes_user_tool_and_reasoning():
    mixed_tool = claude(blocks=[
        {"type": "text", "text": "partial"},
        {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "pytest"}},
    ])
    result = extract_seat_feed([
        direct({"type": "user", "timestamp": T0, "message": {"content": "brief"}}),
        direct(claude(), sequence=2),
        direct(mixed_tool, sequence=3),
        direct(claude(blocks=[{"type": "thinking", "thinking": "hidden"}]), sequence=4),
    ], [ident()])
    assert [row["text"] for row in result["rows"]] == ["Claude visible answer."]
    row = result["rows"][0]
    assert row["kind"] == "assistant_text"
    assert row["provenance"] == {"channel": "direct_transcript", "schema": "claude_assistant_text"}
    assert row["sender_session_binding"] == "exact"
    assert row["completeness"] == "complete"
    assert any(item["code"] == "mixed_content" for item in result["diagnostics"])


def test_codex_whitelist_excludes_user_calls_outputs_reasoning_and_counts_duplicate_once():
    payload = codex()
    rows = [
        direct({"type": "session_meta", "timestamp": T0, "payload": {"id": "s-one"}}, provider="codex"),
        direct({"type": "event_msg", "timestamp": T0, "payload": {"type": "user_message", "message": "brief"}}, provider="codex", sequence=2),
        direct({"type": "response_item", "timestamp": T0, "payload": {"type": "function_call", "arguments": "{}"}}, provider="codex", sequence=3),
        direct({"type": "response_item", "timestamp": T0, "payload": {"type": "function_call_output", "output": "secret output"}}, provider="codex", sequence=4),
        direct({"type": "response_item", "timestamp": T0, "payload": {"type": "reasoning", "summary": "hidden"}}, provider="codex", sequence=5),
        direct(payload, provider="codex", sequence=6),
        direct(copy.deepcopy(payload), provider="codex", sequence=6),
    ]
    result = extract_seat_feed(rows, [ident(provider="codex")])
    assert [row["text"] for row in result["rows"]] == ["Codex visible answer."]
    assert result["duplicates"] == 1


def test_opencode_json_rows_use_native_ids_and_exclude_user_tool_patch():
    rows = [
        direct(opencode("user text", role="user"), provider="opencode"),
        direct(opencode("tool payload", number=2, kind="tool"), provider="opencode", sequence=2),
        direct(opencode("patch payload", number=3, kind="patch"), provider="opencode", sequence=3),
        direct(opencode(number=4), provider="opencode", sequence=4),
    ]
    result = extract_seat_feed(rows, [ident(provider="opencode")])
    assert [row["text"] for row in result["rows"]] == ["OpenCode visible answer."]
    assert result["rows"][0]["event_id"] == "opencode:dev:s-one:native:msg-4:part-4"


def test_local_devin_whitelist_excludes_tool_observation_and_user_steps():
    result = extract_seat_feed([
        direct(devin(), provider="devin"),
        direct(devin("not visible", tool_calls=[{"tool_call_id": "x"}]), provider="devin", sequence=2),
        direct(devin("not visible", observation={"results": [{"content": "output"}]}), provider="devin", sequence=3),
        direct({"source": "user", "timestamp": T0, "message": "brief"}, provider="devin", sequence=4),
    ], [ident(provider="devin")])
    assert [row["text"] for row in result["rows"]] == ["Local Devin visible answer."]
    assert any(item["code"] == "mixed_content" for item in result["diagnostics"])


def test_valid_plain_sentence_is_not_blanket_omitted():
    sentence = "The implementation is complete and ready for review."
    result = extract_seat_feed([direct(claude(sentence))], [ident()])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["text"] == sentence
    assert result["rows"][0]["warnings"] == []


def test_fenced_and_unfenced_code_are_removed_with_partial_warning():
    text = "Before.\n```python\nprint('synthetic')\n```\nAfter.\ndef synthetic():\n    return True\nStill prose."
    result = extract_seat_feed([direct(claude(text))], [ident()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert "print(" not in row["text"] and "def synthetic" not in row["text"] and "return True" not in row["text"]
    assert "Before." in row["text"] and "After." in row["text"] and "Still prose." in row["text"]
    assert row["completeness"] == "partial"
    assert "code_removed" in row["warnings"]


@pytest.mark.parametrize("hostile", [
    "api_key=synthetic-value-that-is-not-real",
    "-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----",
    "look at /home/alice/private/file.txt",
    "<tool_call>{\"command\":\"echo synthetic\"}</tool_call>",
    "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b",
    "`print('synthetic')\ncontinued`",
])
def test_hostile_secret_private_tool_patch_and_ambiguous_text_fails_closed(hostile):
    result = extract_seat_feed([direct(claude(hostile))], [ident()])
    assert result["rows"] == []
    assert result["diagnostics"]
    assert hostile not in str(result)


def test_identity_mismatch_wrong_team_session_seat_provider_terminal_rejected():
    rows = [
        direct(claude(), team="other"),
        direct(claude(), session_id="other", sequence=2),
        direct(claude(), seat="dev-sol2", sequence=3),
        direct(claude(), provider="codex", sequence=4),
        direct(claude(), sequence=5, terminal_generation={"address": "w:1", "pid": 101, "created_ms": 999}),
    ]
    result = extract_seat_feed(rows, [ident()])
    assert result["rows"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["identity_mismatch"] * 5


def test_replacement_sessions_same_text_are_distinct_streams():
    one = ident(session="s-one")
    two = ident(session="s-two")
    result = extract_seat_feed([
        direct(claude("same")),
        direct(claude("same"), session_id="s-two"),
    ], [one, two])
    assert len(result["rows"]) == 2
    assert {row["session_id"] for row in result["rows"]} == {"s-one", "s-two"}
    assert len({row["event_id"] for row in result["rows"]}) == 2


def test_late_rows_sort_by_time_and_exact_duplicates_count_once():
    early = claude("early", when="2026-12-20T08:01:00+00:00")
    late = claude("late", when="2026-12-20T08:03:00+00:00")
    result = extract_seat_feed([
        direct(late, sequence=3),
        direct(early, sequence=1),
        direct(copy.deepcopy(early), sequence=1),
    ], [ident()])
    assert [row["text"] for row in result["rows"]] == ["early", "late"]
    assert result["duplicates"] == 1


def test_same_locator_different_content_conflicts_without_replacement():
    first = direct(claude("before"))
    rewritten = direct(claude("after"))
    result = extract_seat_feed([first, rewritten], [ident()])
    assert result["rows"] == []
    assert any(item["code"] == "source_conflict" for item in result["diagnostics"])
    assert "after" not in str(result)


def test_corrupt_unknown_and_contradictory_events_are_diagnostics():
    bad_codex = {"type": "session_meta", "timestamp": T0, "payload": {"id": "other"}}
    result = extract_seat_feed([
        direct({"type": "unknown"}),
        direct({"type": "assistant", "timestamp": "bad", "message": {"content": []}}, sequence=2),
        direct({"type": "assistant", "timestamp": T0, "message": {"content": "bad"}}, sequence=3),
        direct(bad_codex, provider="codex", sequence=4, session_id="s-codex"),
        {"provider": "claude"},
    ], [ident(), ident(provider="codex", session="s-codex")])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 5
    assert {item["code"] for item in result["diagnostics"]} >= {"unexpected_type", "invalid_timestamp", "malformed_event", "contradictory_metadata"}


def test_outbox_delivered_statement_uses_logical_provenance_not_destination_session():
    result = extract_seat_feed([], [ident()], outbox_records=[outbox()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert row["kind"] == "delivery_statement"
    assert row["text"] == "[team from dev-sol1] STATUS: synthetic"
    assert row["session_id"] is None
    assert row["terminal_generation"] is None
    assert row["sender_session_binding"] == "unproven"
    assert row["provenance"]["channel"] == "hx_say_outbox"
    assert row["provenance"]["delivery"] == "delivered"
    assert row["provenance"]["destination_session_id"] == "destination-session"


def test_outbox_accepted_and_swept_reports_are_distinct_but_pending_is_excluded():
    accepted = outbox("acc", state="accepted", body="[team report from dev-sol1] STATUS: accepted")
    swept = outbox("swp", state="swept", body="[team report from dev-sol1] STATUS: swept")
    pending = outbox("pen", state="pending")
    result = extract_seat_feed([], [ident()], outbox_records=[accepted, swept, pending])
    assert [row["provenance"]["delivery"] for row in result["rows"]] == ["accepted_report", "swept_report"]


def test_outbox_schema_identity_state_text_history_and_corruption_are_validated():
    wrong_key = outbox("bad-key", key="dev__wrong")
    wrong_text = outbox("bad-text", body="one")
    wrong_text["text"] = "two"
    wrong_state = outbox("bad-state", state="uncertain")
    bad_history = outbox("bad-history")
    bad_history["history"] = []
    unverified = outbox("bad-sender")
    unverified["unverified_sender"] = "unverified"
    result = extract_seat_feed([], [ident()], outbox_records=[wrong_key, wrong_text, wrong_state, bad_history, unverified])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 5


def test_outbox_replacement_sessions_and_terminal_conflict_behavior():
    first = ident(session="s-one")
    second = ident(session="s-two")
    second["terminal_generation"] = {"address": "w:1", "pid": 102, "created_ms": 999}
    result = extract_seat_feed([], [first, second], outbox_records=[outbox()])
    assert len(result["rows"]) == 1

    accepted = outbox("transition", state="accepted", body="[team report from dev-sol1] STATUS: progress")
    delivered = copy.deepcopy(accepted)
    delivered.update({"state": "delivered", "delivered": True, "delivered_at": T0})
    delivered["history"].append({"state": "submitted", "at": T0})
    merged = extract_seat_feed([], [ident()], outbox_records=[accepted, delivered])
    assert len(merged["rows"]) == 1
    assert merged["rows"][0]["provenance"]["delivery"] == "delivered"

    swept = copy.deepcopy(accepted)
    swept["state"] = "swept"
    swept["history"].extend([{"state": "submitted", "at": T0}, {"state": "acknowledged", "at": T0}])
    conflict = extract_seat_feed([], [ident()], outbox_records=[delivered, swept])
    assert conflict["rows"] == []
    assert any(item["code"] == "source_conflict" for item in conflict["diagnostics"])


def test_q2236_contradictory_terminal_variants_at_one_locator_are_permutation_invariant():
    import itertools

    accepted = outbox("transition", state="accepted", body="[team report from dev-sol1] STATUS: progress")
    delivered = copy.deepcopy(accepted)
    delivered.update({"state": "delivered", "delivered": True, "delivered_at": T0})
    delivered["history"].append({"state": "submitted", "at": T0})
    swept = copy.deepcopy(accepted)
    swept["state"] = "swept"
    swept["history"].extend([{"state": "submitted", "at": T0}, {"state": "acknowledged", "at": T0}])

    expected = None
    for permutation in itertools.permutations((accepted, delivered, swept)):
        result = extract_seat_feed([], [ident()], outbox_records=[copy.deepcopy(row) for row in permutation])
        assert result["rows"] == []
        assert result["coverage"] == []
        assert result["duplicates"] == 0
        assert len(result["diagnostics"]) == 2
        assert [item["code"] for item in result["diagnostics"]] == ["source_conflict"] * 2
        locator_reports = [item for item in result["diagnostics"] if "source" in item]
        assert len(locator_reports) == 1
        assert locator_reports[0]["source"] == {"path": "hx-outbox", "locator": "dev__sol1:transition"}
        if expected is None:
            expected = result
        else:
            assert result == expected


def test_q2236_positive_accepted_terminal_progressions_remain():
    accepted = outbox("positive-transition", state="accepted", body="[team report from dev-sol1] STATUS: progress")
    delivered = copy.deepcopy(accepted)
    delivered.update({"state": "delivered", "delivered": True, "delivered_at": T0})
    delivered["history"].append({"state": "submitted", "at": T0})
    swept = copy.deepcopy(accepted)
    swept["state"] = "swept"
    swept["history"].extend([{"state": "submitted", "at": T0}, {"state": "acknowledged", "at": T0}])

    for terminal, expected in ((delivered, "delivered"), (swept, "swept_report")):
        result = extract_seat_feed([], [ident()], outbox_records=[copy.deepcopy(accepted), copy.deepcopy(terminal)])
        assert len(result["rows"]) == 1
        assert result["rows"][0]["provenance"]["delivery"] == expected
        assert result["diagnostics"] == []
        assert result["duplicates"] == 0


def test_same_outbox_id_in_different_sender_directories_is_distinct():
    second_ident = ident(session="s-two", seat="dev-sol2", role="sol2")
    first = outbox("same")
    second = outbox("same", sender="dev-sol2", key="dev__sol2", body="STATUS: other")
    result = extract_seat_feed([], [ident(), second_ident], outbox_records=[first, second])
    assert len(result["rows"]) == 2
    assert len({row["event_id"] for row in result["rows"]}) == 2


def test_devin_cloud_direct_is_unknown_but_outbox_statement_remains():
    cloud_ident = ident(provider="devin-cloud", seat="dev-cloud1", role="cloud1")
    record = direct({"stdout": "possible prose"}, provider="devin-cloud", seat="dev-cloud1", role="cloud1")
    statement = outbox(sender="dev-cloud1", key="dev__cloud1")
    result = extract_seat_feed([record], [cloud_ident], outbox_records=[statement])
    assert [row["kind"] for row in result["rows"]] == ["delivery_statement"]
    assert result["coverage"] == [{"provider": "devin-cloud", "state": "unknown", "reason": "no durable typed local prose source"}]
    assert any(item["code"] == "cloud_visibility_unknown" for item in result["diagnostics"])


def test_replay_input_order_is_deterministic():
    rows = [
        direct(claude("one", when="2026-12-20T08:01:00+00:00"), sequence=1),
        direct(claude("two", when="2026-12-20T08:02:00+00:00"), sequence=2),
    ]
    forward = extract_seat_feed(rows, [ident()], outbox_records=[outbox()])
    reverse = extract_seat_feed(list(reversed(rows)), [ident()], outbox_records=[outbox()])
    assert forward["rows"] == reverse["rows"]
    assert forward["diagnostics"] == reverse["diagnostics"]


def test_malformed_identity_fails_fast():
    with pytest.raises(ValueError):
        extract_seat_feed([], [{"provider": "claude", "session_id": "s-one"}])


def test_opencode_malformed_native_part_id_is_rejected_not_replaced_by_rowid():
    payload = opencode()
    payload["part"]["data"] = json.dumps({"id": "bad id", "type": "text", "text": "visible"})
    result = extract_seat_feed([direct(payload, provider="opencode")], [ident(provider="opencode")])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "malformed_event"


def test_local_devin_malformed_tool_and_observation_shapes_are_diagnostics():
    bad_calls = devin("visible")
    bad_calls["tool_calls"] = {"not": "a list"}
    bad_observation = devin("visible")
    bad_observation["observation"] = "not an object"
    result = extract_seat_feed([
        direct(bad_calls, provider="devin"),
        direct(bad_observation, provider="devin", sequence=2),
    ], [ident(provider="devin")])
    assert result["rows"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["malformed_event"] * 2


def test_outbox_state_without_corresponding_history_is_contradictory():
    record = outbox("missing-history")
    record["history"] = [{"state": "held", "at": T0}]
    result = extract_seat_feed([], [ident()], outbox_records=[record])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "contradictory_outbox_state"


def test_opencode_nested_data_session_contradiction_is_rejected():
    payload = opencode()
    part_data = json.loads(payload["part"]["data"])
    part_data["session_id"] = "other"
    payload["part"]["data"] = json.dumps(part_data)
    result = extract_seat_feed([direct(payload, provider="opencode")], [ident(provider="opencode")])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "contradictory_metadata"


def test_same_locator_whitespace_rewrite_conflicts_even_when_visible_text_matches():
    first = direct(claude("visible "))
    rewritten = direct(claude("visible"))
    result = extract_seat_feed([first, rewritten], [ident()])
    assert result["rows"] == []
    assert any(item["code"] == "source_conflict" for item in result["diagnostics"])


def test_opencode_native_duplicate_counts_once_across_replay_positions():
    payload = opencode(number=7)
    first = direct(payload, provider="opencode", sequence=2)
    replay = direct(copy.deepcopy(payload), provider="opencode", sequence=8)
    result = extract_seat_feed([first, replay], [ident(provider="opencode")])
    assert len(result["rows"]) == 1
    assert result["duplicates"] == 1


def test_oversize_text_is_bounded_omitted_and_not_echoed():
    result = extract_seat_feed([direct(claude("x" * 70000))], [ident()])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "oversize_content"
    assert "x" * 1000 not in str(result)


def test_outbox_delivered_flag_must_be_exact_boolean_consistent_with_state():
    missing = outbox("missing-flag", state="accepted", body="[team report from dev-sol1] STATUS: x")
    missing["delivered"] = None
    truthy = outbox("truthy-flag", state="accepted", body="[team report from dev-sol1] STATUS: x")
    truthy["delivered"] = 1
    result = extract_seat_feed([], [ident()], outbox_records=[missing, truthy])
    assert result["rows"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["contradictory_outbox_state"] * 2


def test_outbox_non_delivered_state_must_not_have_delivery_timestamp():
    record = outbox("bad-delivery-time", state="accepted", body="[team report from dev-sol1] STATUS: x")
    record["delivered_at"] = T0
    result = extract_seat_feed([], [ident()], outbox_records=[record])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "contradictory_outbox_state"


def test_iso_schema_providers_reject_epoch_numeric_timestamps():
    numeric_claude = claude()
    numeric_claude["timestamp"] = 1766246400000
    numeric_devin = devin()
    numeric_devin["timestamp"] = 1766246400000
    result = extract_seat_feed([
        direct(numeric_claude),
        direct(numeric_devin, provider="devin", sequence=2),
    ], [ident(), ident(provider="devin")])
    assert result["rows"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["invalid_timestamp"] * 2



def test_q2222_unhashable_discriminators_and_boundary_timestamp_do_not_abort_adjacent_rows():
    bad_claude = {"type": [], "timestamp": T0, "message": {"role": "assistant", "content": []}}
    bad_codex = codex()
    bad_codex["payload"]["type"] = {}
    bad_opencode = opencode(number=9)
    bad_opencode_data = json.loads(bad_opencode["part"]["data"])
    bad_opencode_data["type"] = []
    bad_opencode["part"]["data"] = json.dumps(bad_opencode_data)
    bad_devin = devin()
    bad_devin["source"] = {}
    boundary = claude("bad clock", when="0001-01-01T00:00:00+01:00")
    bad_outbox = outbox("bad-state", state="accepted", body="[team report from dev-sol1] STATUS: x")
    bad_outbox["state"] = {}

    result = extract_seat_feed([
        direct(claude("healthy adjacent prose")),
        direct(bad_claude, sequence=2),
        direct(bad_codex, provider="codex", sequence=3),
        direct(bad_opencode, provider="opencode", sequence=4),
        direct(bad_devin, provider="devin", sequence=5),
        direct(boundary, sequence=6),
    ], [ident(), ident(provider="codex"), ident(provider="opencode"), ident(provider="devin")])
    outbox_result = extract_seat_feed([], [ident()], outbox_records=[bad_outbox])

    assert [row["text"] for row in result["rows"]] == ["healthy adjacent prose"]
    counts = Counter(item["code"] for item in result["diagnostics"])
    assert counts["malformed_event"] == 4
    assert counts["invalid_timestamp"] == 1
    assert [item["code"] for item in outbox_result["diagnostics"]] == ["malformed_outbox"]


def test_q2222_opencode_layered_identity_and_native_message_ids_are_corroborated():
    def rejected(mutate):
        payload = opencode(number=11)
        mutate(payload)
        result = extract_seat_feed([direct(payload, provider="opencode")], [ident(provider="opencode")])
        assert result["rows"] == []
        assert result["diagnostics"][0]["code"] == "contradictory_metadata"

    def nested_message_id(payload):
        data = json.loads(payload["part"]["data"])
        data["messageID"] = "other-message"
        payload["part"]["data"] = json.dumps(data)

    def nested_message_id_camel(payload):
        data = json.loads(payload["part"]["data"])
        data["messageId"] = "other-message"
        payload["part"]["data"] = json.dumps(data)

    def message_data_id(payload):
        payload["message"]["data"] = json.dumps({"role": "assistant", "id": "other-message"})

    def event_team(payload):
        payload["team"] = "other"

    def message_seat(payload):
        payload["message"]["seat"] = "other-seat"

    def part_provider(payload):
        payload["part"]["provider"] = "codex"

    def identity_role(payload):
        payload.update({"team": "dev", "seat": "dev-sol1", "provider": "opencode", "role": "other"})

    for mutate in (nested_message_id, nested_message_id_camel, message_data_id,
                   event_team, message_seat, part_provider, identity_role):
        rejected(mutate)

    valid = opencode(number=12)
    valid_data = json.loads(valid["part"]["data"])
    valid_data["messageID"] = "msg-12"
    valid["part"]["data"] = json.dumps(valid_data)
    valid["message"]["data"] = json.dumps({"role": "assistant", "id": "msg-12"})
    positive = extract_seat_feed([direct(valid, provider="opencode")], [ident(provider="opencode")])
    assert len(positive["rows"]) == 1
    assert positive["diagnostics"] == []


def test_q2222_native_replay_representative_is_permutation_stable():
    payload = opencode(number=21)
    first = direct(payload, provider="opencode", sequence=2)
    replay = direct(copy.deepcopy(payload), provider="opencode", sequence=8)
    forward = extract_seat_feed([first, replay], [ident(provider="opencode")])
    reverse = extract_seat_feed([replay, first], [ident(provider="opencode")])
    assert len(forward["rows"]) == len(reverse["rows"]) == 1
    assert forward["rows"] == reverse["rows"]
    assert forward["duplicates"] == reverse["duplicates"] == 1


def test_q2222_same_immutable_locator_with_changed_sequence_is_rewrite_conflict():
    payload = opencode(number=22)
    first = direct(payload, provider="opencode", sequence=2)
    rewritten = direct(copy.deepcopy(payload), provider="opencode", sequence=8)
    rewritten["source"] = copy.deepcopy(first["source"])
    result = extract_seat_feed([first, rewritten], [ident(provider="opencode")])
    assert result["rows"] == []
    assert any(item["code"] == "source_conflict" for item in result["diagnostics"])


def test_q2222_hostile_source_labels_are_rejected_without_echo():
    hostile_values = [
        "api_key=abc123secret",
        "ordinal:1\nnext-line",
        "ordinal:1\x7fcontrol",
    ]
    for index, hostile in enumerate(hostile_values, 1):
        record = direct(claude(), sequence=index, source={"path": "synthetic/provider-stream", "locator": hostile})
        result = extract_seat_feed([record], [ident()])
        assert result["rows"] == []
        assert result["diagnostics"][0]["code"] == "malformed_event"
        assert hostile not in str(result)


def test_q2222_outbox_history_follows_durable_writer_transitions():
    accepted = outbox("positive-accepted", state="accepted", body="[team report from dev-sol1] STATUS: kept")
    swept = outbox("positive-swept", state="swept", body="[team report from dev-sol1] STATUS: swept")
    delivered = outbox("positive-delivered")
    delivered["history"].append({"state": "acknowledged", "at": T0})
    positive = extract_seat_feed([], [ident()], outbox_records=[accepted, swept, delivered])
    assert len(positive["rows"]) == 3
    assert positive["diagnostics"] == []

    bad_accepted = outbox("bad-accepted", state="accepted", body="[team report from dev-sol1] STATUS: x")
    bad_accepted["history"].append({"state": "cancelled", "at": T0})
    bad_delivered = outbox("bad-delivered")
    bad_delivered["history"].append({"state": "cancelled", "at": T0})
    bad_order = outbox("bad-order", state="swept", body="[team report from dev-sol1] STATUS: x")
    bad_order["history"] = [
        {"state": "held", "at": T0},
        {"state": "submitted", "at": T0},
        {"state": "accepted", "at": T0},
    ]
    negative = extract_seat_feed([], [ident()], outbox_records=[bad_accepted, bad_delivered, bad_order])
    assert negative["rows"] == []
    assert [item["code"] for item in negative["diagnostics"]] == ["contradictory_outbox_state"] * 3


def test_q2222_unhashable_history_state_is_diagnostic_not_abort():
    bad = outbox("bad-history-type")
    bad["history"] = [{"state": [], "at": T0}]
    good = outbox("healthy-history")
    result = extract_seat_feed([], [ident()], outbox_records=[bad, good])
    assert [row["event_id"] for row in result["rows"]] == ["hxsay:dev:dev__sol1:healthy-history"]
    assert result["diagnostics"][0]["code"] == "malformed_outbox"


def test_q2222_locator_rewrite_is_detected_even_after_canonical_replay_representative_changes():
    import itertools

    payload = opencode(number=23)
    first = direct(payload, provider="opencode", sequence=8)
    replay = direct(copy.deepcopy(payload), provider="opencode", sequence=2)
    rewrite = direct(copy.deepcopy(payload), provider="opencode", sequence=1)
    rewrite["source"] = copy.deepcopy(first["source"])
    for permutation in itertools.permutations((first, replay, rewrite)):
        result = extract_seat_feed([copy.deepcopy(row) for row in permutation], [ident(provider="opencode")])
        assert result["rows"] == []
        assert any(item["code"] == "source_conflict" for item in result["diagnostics"])


def test_q2222_successful_outbox_history_has_no_post_terminal_regression_or_duplicate_submission():
    accepted_regressed = outbox("accepted-regressed", state="accepted", body="[team report from dev-sol1] STATUS: x")
    accepted_regressed["history"].append({"state": "uncertain", "at": T0})
    delivered_regressed = outbox("delivered-regressed")
    delivered_regressed["history"].append({"state": "uncertain", "at": T0})
    delivered_duplicate = outbox("delivered-duplicate")
    delivered_duplicate["history"].extend([{"state": "acknowledged", "at": T0}, {"state": "submitted", "at": T0}])
    result = extract_seat_feed([], [ident()], outbox_records=[accepted_regressed, delivered_regressed, delivered_duplicate])
    assert result["rows"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["contradictory_outbox_state"] * 3


def test_q2222_native_replay_representative_prefers_earliest_sequence_not_locator_spelling():
    payload = opencode(number=24)
    early = direct(payload, provider="opencode", sequence=2)
    early["source"] = {"path": "synthetic/provider-stream", "locator": "z-row"}
    late = direct(copy.deepcopy(payload), provider="opencode", sequence=8)
    late["source"] = {"path": "synthetic/provider-stream", "locator": "a-row"}
    for rows in ((early, late), (late, early)):
        result = extract_seat_feed([copy.deepcopy(row) for row in rows], [ident(provider="opencode")])
        assert len(result["rows"]) == 1
        assert result["rows"][0]["sequence"] == 2
        assert result["rows"][0]["source"] == early["source"]


def test_q2224_replay_alias_locator_collision_is_permutation_invariant_and_marks_all_events():
    import itertools

    first = direct(opencode(number=21), provider="opencode", sequence=2)
    alias = direct(copy.deepcopy(opencode(number=21)), provider="opencode", sequence=8)
    other = direct(opencode(number=22), provider="opencode", sequence=8)
    other["source"] = copy.deepcopy(alias["source"])

    positive = extract_seat_feed([copy.deepcopy(first), copy.deepcopy(alias)], [ident(provider="opencode")])
    assert len(positive["rows"]) == 1
    assert positive["duplicates"] == 1
    assert positive["diagnostics"] == []

    expected = None
    for permutation in itertools.permutations((first, alias, other)):
        result = extract_seat_feed([copy.deepcopy(row) for row in permutation], [ident(provider="opencode")])
        assert result["rows"] == []
        assert result["duplicates"] == 1
        assert [item["code"] for item in result["diagnostics"]] == ["source_conflict"]
        assert result["diagnostics"][0]["source"] == alias["source"]
        if expected is None:
            expected = result
        else:
            assert result == expected


def test_q2224_acknowledgement_never_precedes_submission_and_writer_positive_sequence_passes():
    positive = outbox("writer-positive")
    positive["history"] = [
        {"state": "held", "at": T0},
        {"state": "queued-busy", "at": T0},
        {"state": "uncertain", "at": T0},
        {"state": "submitted", "at": T0},
        {"state": "acknowledged", "at": T0},
    ]
    swept = outbox("writer-swept", state="swept", body="[team report from dev-sol1] STATUS: swept")
    positive_result = extract_seat_feed([], [ident()], outbox_records=[positive, swept])
    assert len(positive_result["rows"]) == 2
    assert positive_result["diagnostics"] == []

    early = outbox("ack-before-submit")
    early["history"] = [
        {"state": "held", "at": T0},
        {"state": "acknowledged", "at": T0},
        {"state": "submitted", "at": T0},
    ]
    both = outbox("ack-before-and-after")
    both["history"] = [
        {"state": "held", "at": T0},
        {"state": "acknowledged", "at": T0},
        {"state": "submitted", "at": T0},
        {"state": "acknowledged", "at": T0},
    ]
    negative = extract_seat_feed([], [ident()], outbox_records=[early, both])
    assert negative["rows"] == []
    assert [item["code"] for item in negative["diagnostics"]] == ["contradictory_outbox_state"] * 2

    malformed = outbox("malformed-history-entry")
    malformed["history"] = [{"state": "held"}]
    malformed_result = extract_seat_feed([], [ident()], outbox_records=[malformed])
    assert malformed_result["rows"] == []
    assert malformed_result["diagnostics"][0]["code"] == "malformed_outbox"


def test_q2224_nested_session_alias_and_owner_role_envelopes_are_validated():
    contradictory = opencode(number=31)
    data = json.loads(contradictory["part"]["data"])
    data["sessionID"] = "other-session"
    contradictory["part"]["data"] = json.dumps(data)
    rejected = extract_seat_feed([direct(contradictory, provider="opencode")], [ident(provider="opencode")])
    assert rejected["rows"] == []
    assert rejected["diagnostics"][0]["code"] == "contradictory_metadata"

    matching = opencode(number=32)
    matching_data = json.loads(matching["part"]["data"])
    matching_data["sessionID"] = "s-one"
    matching_data["role"] = "assistant"
    matching["part"]["data"] = json.dumps(matching_data)
    accepted = extract_seat_feed([direct(matching, provider="opencode")], [ident(provider="opencode")])
    assert len(accepted["rows"]) == 1
    assert accepted["diagnostics"] == []

    owner_envelope = opencode(number=33)
    owner_data = json.loads(owner_envelope["part"]["data"])
    owner_data.update({"team": "dev", "seat": "dev-sol1", "provider": "opencode", "role": "assistant"})
    owner_envelope["part"]["data"] = json.dumps(owner_data)
    owner_rejected = extract_seat_feed([direct(owner_envelope, provider="opencode")], [ident(provider="opencode")])
    assert owner_rejected["rows"] == []
    assert owner_rejected["diagnostics"][0]["code"] == "contradictory_metadata"

    owner_positive = opencode(number=34)
    owner_positive_data = json.loads(owner_positive["part"]["data"])
    owner_positive_data.update({"team": "dev", "seat": "dev-sol1", "provider": "opencode", "role": "sol1"})
    owner_positive["part"]["data"] = json.dumps(owner_positive_data)
    owner_accepted = extract_seat_feed([direct(owner_positive, provider="opencode")], [ident(provider="opencode")])
    assert len(owner_accepted["rows"]) == 1
    assert owner_accepted["diagnostics"] == []
