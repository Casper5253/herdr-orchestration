import copy
import json

import pytest

from hx.seat_feed import extract_seat_feed


AT = "2026-12-20T08:00:00+00:00"


def identity(provider="claude", session="s1", team="dev", seat="dev-sol1", role="sol1"):
    return {
        "provider": provider,
        "session_id": session,
        "team": team,
        "seat": seat,
        "role": role,
        "terminal_generation": {"address": "w1:p2", "pid": 123, "created_ms": 456},
    }


def source_record(payload, provider="claude", session="s1", sequence=1, *, team="dev",
                  seat="dev-sol1", role="sol1", path="synthetic-source", locator=None,
                  terminal=None):
    return {
        "provider": provider,
        "session_id": session,
        "team": team,
        "seat": seat,
        "role": role,
        "sequence": sequence,
        "source": {"path": path, "locator": locator or f"line:{sequence}"},
        "terminal_generation": terminal or {"address": "w1:p2", "pid": 123, "created_ms": 456},
        "event": payload,
    }


def claude_text(text, timestamp=AT, blocks=None):
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "message": {"content": blocks if blocks is not None else [{"type": "text", "text": text}]},
    }


def codex_message(text, timestamp=AT):
    return {
        "type": "response_item",
        "timestamp": timestamp,
        "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]},
    }


def opencode_part(text, sequence=1, part_type="text", role="assistant", timestamp=AT):
    del timestamp  # OpenCode row time is epoch milliseconds in the durable schema.
    return {
        "message": {
            "id": f"m{sequence}",
            "session_id": "s1",
            "data": {"role": role},
        },
        "part": {
            "rowid": sequence,
            "message_id": f"m{sequence}",
            "session_id": "s1",
            "time_created": 1766246400000 + sequence,
            "data": {"id": f"p{sequence}", "type": part_type, "text": text},
        },
    }


def devin_step(text=None, timestamp=AT, tool_calls=None, source="agent"):
    step = {"source": source, "timestamp": timestamp}
    if text is not None:
        step["message"] = text
    if tool_calls is not None:
        step["tool_calls"] = tool_calls
    return step


def outbox_record(message_id="out-1", state="delivered", sender="dev-sol1", sender_key="dev__sol1",
                  body="STATUS: done", text=None, created=AT):
    return {
        "id": message_id,
        "sender": sender,
        "sender_key": sender_key,
        "target": "dev-lead",
        "body": body,
        "text": (body if body.startswith("[team") else f"[team from {sender}] {body}") if text is None else text,
        "created_at": created,
        "updated_at": created,
        "history": [{"state": "held", "at": created}],
        "state": state,
        "delivered": state == "delivered",
        "delivered_at": created if state == "delivered" else None,
        "session_id": "destination-session-not-sender",
    }


def test_claude_mixed_events_emit_only_visible_assistant_text():
    rows_in = [
        source_record({"type": "user", "timestamp": AT, "message": {"content": "brief"}}),
        source_record(claude_text("I finished the safe report."), sequence=2),
        source_record(claude_text("mixed", blocks=[
            {"type": "text", "text": "mixed"},
            {"type": "tool_use", "id": "tool", "name": "Bash", "input": {"command": "pytest"}},
        ]), sequence=3),
        source_record({"type": "assistant", "timestamp": AT, "message": {"content": [
            {"type": "thinking", "thinking": "hidden"},
        ]}}, sequence=4),
    ]
    result = extract_seat_feed(rows_in, [identity()])
    assert [row["text"] for row in result["rows"]] == ["I finished the safe report."]
    row = result["rows"][0]
    assert row["kind"] == "assistant_text"
    assert row["provider"] == "claude"
    assert row["team"] == "dev"
    assert row["seat"] == "dev-sol1"
    assert row["role"] == "sol1"
    assert row["session_id"] == "s1"
    assert row["sender_session_binding"] == "exact"
    assert row["completeness"] == "complete"
    assert row["provenance"]["channel"] == "direct_transcript"
    assert row["event_id"].startswith("claude:dev:s1:")
    assert any(item["code"] == "mixed_or_nonvisible_content" for item in result["diagnostics"])


def test_codex_mixed_events_exclude_tools_users_reasoning_and_dedupe_exact_rows():
    payload = codex_message("Codex final answer.")
    rows_in = [
        source_record({"type": "session_meta", "timestamp": AT, "payload": {"id": "s1"}}, provider="codex"),
        source_record({"type": "response_item", "timestamp": AT, "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "brief"}]}}, provider="codex", sequence=2),
        source_record({"type": "response_item", "timestamp": AT, "payload": {"type": "function_call", "name": "shell", "arguments": "{}"}}, provider="codex", sequence=3),
        source_record({"type": "response_item", "timestamp": AT, "payload": {"type": "reasoning", "summary": "hidden"}}, provider="codex", sequence=4),
        source_record(payload, provider="codex", sequence=5),
        source_record(copy.deepcopy(payload), provider="codex", sequence=5),
    ]
    result = extract_seat_feed(rows_in, [identity(provider="codex")])
    assert [row["text"] for row in result["rows"]] == ["Codex final answer."]
    assert result["duplicates"] == 1
    assert result["rows"][0]["provider"] == "codex"


def test_opencode_text_parts_use_native_ids_and_exclude_user_tool_patch_parts():
    rows_in = [
        source_record(opencode_part("user brief", role="user"), provider="opencode", seat="dev-deep1", role="deep1"),
        source_record(opencode_part("tool output", sequence=2, part_type="tool"), provider="opencode", sequence=2, seat="dev-deep1", role="deep1"),
        source_record(opencode_part("patch", sequence=3, part_type="patch"), provider="opencode", sequence=3, seat="dev-deep1", role="deep1"),
        source_record(opencode_part("OpenCode visible sentence.", sequence=4), provider="opencode", sequence=4, seat="dev-deep1", role="deep1"),
    ]
    result = extract_seat_feed(rows_in, [identity(provider="opencode", seat="dev-deep1", role="deep1")],
                               )
    assert [row["text"] for row in result["rows"]] == ["OpenCode visible sentence."]
    assert result["rows"][0]["event_id"] == "opencode:dev:s1:2:m4:2:p4"


def test_local_devin_emits_only_no_tool_agent_message_steps():
    rows_in = [
        source_record(devin_step("Local Devin final sentence."), provider="devin"),
        source_record(devin_step("mixed", tool_calls=[{"tool_call_id": "tool"}]), provider="devin", sequence=2),
        source_record(devin_step("observation", source="tool"), provider="devin", sequence=3),
        source_record(devin_step(source="user"), provider="devin", sequence=4),
    ]
    result = extract_seat_feed(rows_in, [identity(provider="devin")])
    assert [row["text"] for row in result["rows"]] == ["Local Devin final sentence."]
    assert any(item["code"] == "mixed_or_nonvisible_content" for item in result["diagnostics"])


def test_fenced_code_is_removed_without_raw_code_and_marks_partial():
    text = "Before code.\n```python\nprint('synthetic')\n```\nAfter code."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert "print(" not in row["text"]
    assert "```" not in row["text"]
    assert "Before code." in row["text"]
    assert "After code." in row["text"]
    assert row["completeness"] == "partial"
    assert "code_removed" in row["warnings"]


@pytest.mark.parametrize("hostile", [
    "Here is a token: api_key= synthetic-not-real",
    "-----BEGIN SYNTHETIC PRIVATE KEY-----\nnot-a-real-key\n-----END SYNTHETIC PRIVATE KEY-----",
    "The file is /home/alice/private/synthetic.txt",
    "<tool_call>{\"command\": \"echo synthetic\"}</tool_call>",
    "diff --git a/x b/x\n@@ -1 +1 @@\n-old\n+new",
])
def test_secret_private_and_tool_like_prose_fails_closed(hostile):
    result = extract_seat_feed([source_record(claude_text(hostile))], [identity()])
    assert result["rows"] == []
    assert result["diagnostics"]
    assert all(hostile not in str(item) for item in result["diagnostics"])


def test_recognizable_command_lines_are_removed_but_surrounding_prose_is_partial():
    text = "I checked the result.\npytest -q tests/test_example.py\nThe failure is explained."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert "pytest -q" not in row["text"]
    assert "I checked the result." in row["text"]
    assert "The failure is explained." in row["text"]
    assert row["completeness"] == "partial"


def test_wrong_team_session_seat_provider_and_terminal_metadata_are_rejected():
    good = identity()
    mismatches = [
        source_record(claude_text("wrong team"), team="other"),
        source_record(claude_text("wrong session"), session="other-session", sequence=2),
        source_record(claude_text("wrong seat"), seat="dev-sol2", sequence=3),
        source_record(claude_text("wrong provider"), provider="codex", sequence=4),
        source_record(claude_text("wrong terminal"), sequence=5,
                      terminal={"address": "w1:p2", "pid": 123, "created_ms": 999}),
    ]
    result = extract_seat_feed(mismatches, [good])
    assert result["rows"] == []
    assert len([item for item in result["diagnostics"] if item["code"] == "identity_mismatch"]) == 5


def test_replacement_sessions_never_join_identical_text():
    first = identity(session="s1")
    second = identity(session="s2")
    rows_in = [
        source_record(claude_text("same words"), session="s1"),
        source_record(claude_text("same words"), session="s2"),
    ]
    result = extract_seat_feed(rows_in, [first, second])
    assert len(result["rows"]) == 2
    assert {row["session_id"] for row in result["rows"]} == {"s1", "s2"}
    assert len({row["event_id"] for row in result["rows"]}) == 2


def test_late_events_sort_deterministically_and_exact_duplicates_count_once():
    early = claude_text("early", timestamp="2026-12-20T08:01:00+00:00")
    late = claude_text("late", timestamp="2026-12-20T08:03:00+00:00")
    rows_in = [
        source_record(late, sequence=3),
        source_record(early, sequence=1),
        source_record(copy.deepcopy(early), sequence=1),
    ]
    result = extract_seat_feed(rows_in, [identity()])
    assert [row["text"] for row in result["rows"]] == ["early", "late"]
    assert result["duplicates"] == 1


def test_same_locator_different_text_conflicts_without_silent_replacement():
    first = source_record(claude_text("original"), sequence=1)
    rewritten = source_record(claude_text("rewritten"), sequence=1)
    result = extract_seat_feed([first, rewritten], [identity()])
    assert result["rows"] == []
    assert any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])
    assert "rewritten" not in str(result)


def test_corrupt_unknown_and_contradictory_rows_are_diagnostics_not_crashes():
    rows_in = [
        source_record({"type": "mystery", "timestamp": AT}),
        source_record({"type": "assistant", "timestamp": "not-a-time", "message": {"content": [{"type": "text", "text": "bad"}]}}, sequence=2),
        source_record({"type": "assistant", "timestamp": AT, "message": {"content": "not-blocks"}}, sequence=3),
        {"provider": "claude"},
    ]
    result = extract_seat_feed(rows_in, [identity()])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 4
    assert {item["code"] for item in result["diagnostics"]} >= {"unexpected_event_type", "invalid_timestamp", "malformed_event"}


def test_outbox_delivered_statement_has_logical_provenance_not_destination_session():
    result = extract_seat_feed([], [identity()], outbox_records=[outbox_record()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert row["kind"] == "delivery_statement"
    assert row["text"] == "[team from dev-sol1] STATUS: done"
    assert row["sender_session_binding"] == "unproven"
    assert row["session_id"] is None
    assert row["provenance"]["channel"] == "hx_say_outbox"
    assert row["provenance"]["delivery"] == "delivered"
    assert row["provenance"]["destination_session_id"] == "destination-session-not-sender"
    assert row["event_id"].startswith("hxsay:dev:dev__sol1:out-1")


def test_outbox_accepted_report_has_distinct_provenance_and_pending_is_excluded():
    report = outbox_record(
        "report-1", state="accepted",
        body="[team report from dev-sol1] STATUS: done",
    )
    pending = outbox_record("pending-1", state="pending")
    result = extract_seat_feed([], [identity()], outbox_records=[report, pending])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["provenance"]["delivery"] == "accepted_report"
    assert result["rows"][0]["text"].startswith("[team report")


def test_outbox_wrong_sender_team_key_state_or_text_mismatch_is_rejected():
    wrong_sender = outbox_record("a", sender="other-sol1")
    wrong_key = outbox_record("b", sender_key="other__sol1")
    wrong_state = outbox_record("c", state="failed")
    mismatch = outbox_record("d", body="one", text="two")
    result = extract_seat_feed([], [identity()], outbox_records=[wrong_sender, wrong_key, wrong_state, mismatch])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 4


def test_devin_cloud_stdout_is_unknown_but_outbox_statement_remains_available():
    stdout = source_record({"stdout": "I started editing.\nAgent error: synthetic"}, provider="devin-cloud", seat="dev-cloud1", role="cloud1")
    result = extract_seat_feed([stdout], [identity(provider="devin-cloud", seat="dev-cloud1", role="cloud1")],
                               outbox_records=[outbox_record(sender="dev-cloud1", sender_key="dev__cloud1")])
    assert [row["kind"] for row in result["rows"]] == ["delivery_statement"]
    assert result["coverage"] == [{
        "channel": "direct_transcript",
        "provider": "devin-cloud",
        "state": "unknown",
        "reason": "no durable typed local prose source",
    }]
    assert any(item["code"] == "cloud_visibility_unknown" for item in result["diagnostics"])


def test_conflicting_same_event_identity_cannot_cross_teams_or_sessions():
    first = identity(team="dev", session="s1")
    second = identity(team="other", session="s1", seat="other-sol1")
    row = source_record(claude_text("same identity"), team="dev")
    foreign = source_record(claude_text("foreign"), team="other", seat="other-sol1", sequence=1)
    result = extract_seat_feed([row, foreign], [first, second])
    assert len(result["rows"]) == 2
    assert any(":dev:" in item["event_id"] for item in result["rows"])
    assert any(":other:" in item["event_id"] for item in result["rows"])
    assert len({item["event_id"] for item in result["rows"]}) == 2


def test_malformed_identity_input_fails_fast():
    with pytest.raises(ValueError):
        extract_seat_feed([], [{"provider": "claude", "session_id": "s1"}])


def test_outbox_exact_duplicate_counts_once_and_exact_outgoing_text_is_used():
    record = outbox_record()
    result = extract_seat_feed([], [identity()], outbox_records=[record, copy.deepcopy(record)])
    assert len(result["rows"]) == 1
    assert result["duplicates"] == 1
    assert result["rows"][0]["text"] == "[team from dev-sol1] STATUS: done"


def test_outbox_accepted_non_report_is_not_a_durable_report_statement():
    ordinary = outbox_record("accepted-ordinary", state="accepted")
    result = extract_seat_feed([], [identity()], outbox_records=[ordinary])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "unconfirmed_outbox_state"


def test_outbox_survives_replacement_sessions_for_same_logical_seat():
    first = identity(session="s1")
    second = identity(session="s2")
    second["terminal_generation"] = {"address": "w1:p2", "pid": 124, "created_ms": 999}
    result = extract_seat_feed([], [first, second], outbox_records=[outbox_record()])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["sender_session_binding"] == "unproven"
    assert result["rows"][0]["terminal_generation"] is None


def test_opencode_same_native_part_id_with_different_text_conflicts():
    first = opencode_part("original", sequence=4)
    rewritten = opencode_part("rewritten", sequence=4)
    rows_in = [
        source_record(first, provider="opencode", sequence=1, seat="dev-deep1", role="deep1"),
        source_record(rewritten, provider="opencode", sequence=1, seat="dev-deep1", role="deep1"),
    ]
    result = extract_seat_feed(rows_in, [identity(provider="opencode", seat="dev-deep1", role="deep1")])
    assert result["rows"] == []
    assert any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_opencode_contradictory_session_metadata_is_rejected():
    payload = opencode_part("visible")
    payload["part"]["session_id"] = "other-session"
    result = extract_seat_feed(
        [source_record(payload, provider="opencode", seat="dev-deep1", role="deep1")],
        [identity(provider="opencode", seat="dev-deep1", role="deep1")],
    )
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "contradictory_metadata"


def test_unfenced_code_lines_are_removed_with_partial_surrounding_prose():
    text = "The implementation is ready.\ndef synthetic_function():\n    return True\nThis sentence remains."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert "def synthetic_function" not in row["text"]
    assert "return True" not in row["text"]
    assert "The implementation is ready." in row["text"]
    assert "This sentence remains." in row["text"]
    assert row["completeness"] == "partial"


def test_devin_payload_session_contradiction_is_rejected():
    payload = devin_step("visible")
    payload["session_id"] = "foreign-session"
    result = extract_seat_feed([source_record(payload, provider="devin")], [identity(provider="devin")])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "contradictory_metadata"


def test_outbox_delivery_progression_is_one_statement_and_not_a_conflict():
    accepted = outbox_record(
        "progress-1", state="accepted",
        body="[team report from dev-sol1] STATUS: progressing",
    )
    delivered = copy.deepcopy(accepted)
    delivered["state"] = "delivered"
    delivered["delivered"] = True
    delivered["delivered_at"] = delivered["updated_at"]
    result = extract_seat_feed([], [identity()], outbox_records=[accepted, delivered])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["provenance"]["delivery"] == "delivered"
    assert not any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])

    reverse = extract_seat_feed([], [identity()], outbox_records=[delivered, accepted])
    assert len(reverse["rows"]) == 1
    assert reverse["rows"][0]["provenance"]["delivery"] == "delivered"


def test_opencode_sqlite_json_data_strings_are_structured_rows_not_unparsed_text():
    payload = opencode_part("OpenCode database sentence.", sequence=8)
    payload["message"]["data"] = json.dumps(payload["message"]["data"])
    payload["part"]["data"] = json.dumps(payload["part"]["data"])
    result = extract_seat_feed(
        [source_record(payload, provider="opencode", sequence=8, seat="dev-deep1", role="deep1")],
        [identity(provider="opencode", seat="dev-deep1", role="deep1")],
    )
    assert [row["text"] for row in result["rows"]] == ["OpenCode database sentence."]
    assert result["rows"][0]["event_id"] == "opencode:dev:s1:2:m8:2:p8"


def test_same_locator_whitespace_only_rewrite_is_conflict_not_silent_dedupe():
    first = source_record(claude_text("visible "), sequence=1)
    rewritten = source_record(claude_text("visible"), sequence=1)
    result = extract_seat_feed([first, rewritten], [identity()])
    assert result["rows"] == []
    assert any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_unfenced_print_and_patch_markers_do_not_become_prose():
    printed = "I inspected it.\nprint('synthetic')\nThe prose remains."
    result = extract_seat_feed([source_record(claude_text(printed))], [identity()])
    assert len(result["rows"]) == 1
    assert "print(" not in result["rows"][0]["text"]
    assert result["rows"][0]["completeness"] == "partial"

    patch = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new"
    omitted = extract_seat_feed([source_record(claude_text(patch))], [identity()])
    assert omitted["rows"] == []
    assert omitted["diagnostics"][0]["code"] == "ambiguous_mixed_content"


def test_valid_plain_prose_sentence_is_not_blanket_omitted():
    text = "The implementation is complete and ready for review."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["text"] == text
    assert result["rows"][0]["completeness"] == "complete"
    assert result["rows"][0]["warnings"] == []
    assert all(not key.startswith("_") for key in result["rows"][0])


def test_opencode_same_native_part_id_duplicate_counts_once_across_replay_positions():
    payload = opencode_part("replayed", sequence=9)
    first = source_record(payload, provider="opencode", sequence=2, seat="dev-deep1", role="deep1")
    replay = source_record(copy.deepcopy(payload), provider="opencode", sequence=7, seat="dev-deep1", role="deep1")
    result = extract_seat_feed([first, replay], [identity(provider="opencode", seat="dev-deep1", role="deep1")])
    assert len(result["rows"]) == 1
    assert result["duplicates"] == 1
    assert not any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_outbox_unverified_sender_marker_is_not_logical_identity_proof():
    record = outbox_record("unverified-1")
    record["unverified_sender"] = "unverified-dev-sol1"
    result = extract_seat_feed([], [identity()], outbox_records=[record])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "outbox_identity_mismatch"


def test_local_devin_observation_results_are_not_user_visible_prose():
    payload = devin_step("step text")
    payload["observation"] = {"results": [{"content": "synthetic output"}]}
    result = extract_seat_feed([source_record(payload, provider="devin")], [identity(provider="devin")])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "mixed_or_nonvisible_content"


def test_fractional_timestamps_sort_in_true_chronological_order():
    whole = claude_text("whole", timestamp="2026-12-20T08:00:00+00:00")
    fraction = claude_text("fraction", timestamp="2026-12-20T08:00:00.500000+00:00")
    rows_in = [source_record(fraction, sequence=2), source_record(whole, sequence=1)]
    result = extract_seat_feed(rows_in, [identity()])
    assert [row["text"] for row in result["rows"]] == ["whole", "fraction"]
    assert all(row["timestamp"].endswith("000000Z") or ".500000Z" in row["timestamp"] for row in result["rows"])


def test_unknown_speaker_roles_are_diagnostics_not_silent_zero_evidence():
    codex = codex_message("visible")
    codex["payload"]["role"] = "system"
    opencode = opencode_part("visible")
    opencode["message"]["data"]["role"] = "system"
    result = extract_seat_feed([
        source_record(codex, provider="codex"),
        source_record(opencode, provider="opencode", sequence=2, seat="dev-deep1", role="deep1"),
    ], [identity(provider="codex"), identity(provider="opencode", seat="dev-deep1", role="deep1")])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 2
    assert all(item["code"] == "malformed_event" for item in result["diagnostics"])


def test_private_or_escaping_source_labels_are_not_propagated():
    private = source_record(claude_text("visible"), path="/home/alice/private/transcript.jsonl")
    escaping = source_record(claude_text("visible"), path="../outside", sequence=2)
    result = extract_seat_feed([private, escaping], [identity()])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 2
    assert all(item["code"] == "private_like_source" for item in result["diagnostics"])
    assert "/home/alice" not in str(result)
    assert "../outside" not in str(result)


def test_oversize_prose_is_bounded_and_omitted_without_echoing_content():
    payload = claude_text("x" * 70000)
    result = extract_seat_feed([source_record(payload)], [identity()])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "oversize_content"
    assert "x" * 1000 not in str(result)


def test_capitalized_prose_mentioning_git_is_not_mistaken_for_a_command():
    text = "Git is ready for the reviewer, and the report is complete."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["text"] == text


def test_codex_empty_annotations_are_inert_schema_metadata():
    payload = codex_message("Codex answer with whitelisted empty annotations.")
    payload["payload"]["content"][0]["annotations"] = []
    result = extract_seat_feed([source_record(payload, provider="codex")], [identity(provider="codex")])
    assert [row["text"] for row in result["rows"]] == ["Codex answer with whitelisted empty annotations."]


def test_codex_unexpected_content_metadata_fails_closed():
    payload = codex_message("metadata-carrying text")
    payload["payload"]["content"][0]["annotations"] = [{"type": "synthetic-citation"}]
    result = extract_seat_feed([source_record(payload, provider="codex")], [identity(provider="codex")])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "mixed_or_nonvisible_content"


def test_same_locator_with_changed_sequence_is_source_generation_conflict():
    first = source_record(claude_text("same"), sequence=1, locator="line:stable")
    rewritten = source_record(claude_text("same"), sequence=2, locator="line:stable")
    result = extract_seat_feed([first, rewritten], [identity()])
    assert result["rows"] == []
    assert any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_outbox_swept_report_has_distinct_durable_provenance():
    swept = outbox_record(
        "swept-1", state="swept",
        body="[team report from dev-sol1] STATUS: swept report",
    )
    result = extract_seat_feed([], [identity()], outbox_records=[swept])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["provenance"]["delivery"] == "swept_report"
    assert result["rows"][0]["sender_session_binding"] == "unproven"


def test_corrupt_outbox_state_and_timestamp_metadata_fail_closed():
    missing_updated = outbox_record("corrupt-1")
    missing_updated.pop("updated_at")
    missing_delivered_at = outbox_record("corrupt-2")
    missing_delivered_at["delivered_at"] = None
    contradictory = outbox_record("corrupt-3", state="accepted", body="[team report from dev-sol1] STATUS: x")
    contradictory["delivered"] = True
    result = extract_seat_feed([], [identity()], outbox_records=[missing_updated, missing_delivered_at, contradictory])
    assert result["rows"] == []
    assert len(result["diagnostics"]) == 3
    assert {item["code"] for item in result["diagnostics"]} == {"malformed_outbox_record", "contradictory_outbox_state"}


def test_replay_order_permutation_is_deterministic():
    direct = [
        source_record(claude_text("first", timestamp="2026-12-20T08:01:00+00:00"), sequence=1),
        source_record(claude_text("second", timestamp="2026-12-20T08:02:00+00:00"), sequence=2),
        source_record(claude_text("first", timestamp="2026-12-20T08:01:00+00:00"), sequence=1),
    ]
    accepted = outbox_record(
        "progress-permutation", state="accepted",
        body="[team report from dev-sol1] STATUS: progressing",
    )
    delivered = copy.deepcopy(accepted)
    delivered.update({"state": "delivered", "delivered": True, "delivered_at": delivered["updated_at"]})
    outbox = [accepted, delivered]
    forward = extract_seat_feed(direct, [identity()], outbox_records=outbox)
    reverse = extract_seat_feed(list(reversed(direct)), [identity()], outbox_records=list(reversed(outbox)))
    assert forward["rows"] == reverse["rows"]
    assert forward["duplicates"] == reverse["duplicates"] == 1
    assert [row["kind"] for row in forward["rows"]] == ["delivery_statement", "assistant_text", "assistant_text"]


def test_inline_code_spans_are_removed_conservatively_and_tilde_fences_fail_closed():
    inline = "The result is ready. `print('synthetic')` This sentence remains."
    result = extract_seat_feed([source_record(claude_text(inline))], [identity()])
    assert len(result["rows"]) == 1
    assert "print(" not in result["rows"][0]["text"]
    assert "[code omitted]" in result["rows"][0]["text"]
    assert result["rows"][0]["completeness"] == "partial"

    tilde = "Before.\n~~~python\nprint('synthetic')\n~~~\nAfter."
    omitted = extract_seat_feed([source_record(claude_text(tilde))], [identity()])
    assert omitted["rows"] == []
    assert omitted["diagnostics"][0]["code"] == "ambiguous_mixed_content"


def test_prose_words_with_code_keyword_prefixes_are_not_removed():
    text = "important details are complete.\nfunctional behavior is described.\nThis prose remains."
    result = extract_seat_feed([source_record(claude_text(text))], [identity()])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["text"] == text
    assert result["rows"][0]["completeness"] == "complete"


def test_outbox_swept_and_delivered_terminal_states_conflict_instead_of_ranking_one():
    swept = outbox_record(
        "terminal-conflict", state="swept",
        body="[team report from dev-sol1] STATUS: conflicting terminal state",
    )
    delivered = copy.deepcopy(swept)
    delivered.update({"state": "delivered", "delivered": True, "delivered_at": delivered["updated_at"]})
    for ordered in ((swept, delivered), (delivered, swept)):
        result = extract_seat_feed([], [identity()], outbox_records=list(ordered))
        assert result["rows"] == []
        assert any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_same_outbox_id_in_different_sender_directories_is_not_a_locator_conflict():
    first_identity = identity()
    second_identity = identity(session="s2", seat="dev-sol2", role="sol2")
    first = outbox_record("same-id")
    second = outbox_record(
        "same-id", sender="dev-sol2", sender_key="dev__sol2", body="STATUS: other",
    )
    result = extract_seat_feed([], [first_identity, second_identity], outbox_records=[first, second])
    assert len(result["rows"]) == 2
    assert {row["seat"] for row in result["rows"]} == {"dev-sol1", "dev-sol2"}
    assert len({row["event_id"] for row in result["rows"]}) == 2
    assert not any(item["code"] == "conflicting_source_content" for item in result["diagnostics"])


def test_outbox_malformed_history_is_rejected():
    record = outbox_record("bad-history")
    record["history"] = [{"state": "invented", "at": AT}]
    result = extract_seat_feed([], [identity()], outbox_records=[record])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "malformed_outbox_record"


def test_diagnostics_have_deterministic_order_independent_of_input_order():
    unknown = source_record({"type": "mystery", "timestamp": AT}, sequence=5)
    bad_time = source_record({"type": "assistant", "timestamp": "bad", "message": {"content": []}}, sequence=2)
    forward = extract_seat_feed([unknown, bad_time], [identity()])
    reverse = extract_seat_feed([bad_time, unknown], [identity()])
    assert forward["diagnostics"] == reverse["diagnostics"]
    assert len(forward["diagnostics"]) == 2


def test_unmatched_or_multiline_inline_code_fails_closed():
    hostile = "Here is text.\n`print('synthetic')\ncontinued`\nAfter."
    result = extract_seat_feed([source_record(claude_text(hostile))], [identity()])
    assert result["rows"] == []
    assert result["diagnostics"][0]["code"] == "ambiguous_mixed_content"
    assert "print('synthetic')" not in str(result)
