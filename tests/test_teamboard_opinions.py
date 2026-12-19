from __future__ import annotations

import json
import os
import sys
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))

import opinions
import serve as serve_mod


def option(key: str, label: str, detail: str) -> dict:
    return {"key": key, "label": label, "detail": detail}


def page(
    page_id: str = "page-a",
    question: str = "Which path should we take?",
    title: str = "A choice",
    options: list[dict] | None = None,
    claims: list[dict] | None = None,
) -> dict:
    return {
        "page_id": page_id,
        "title": title,
        "question": question,
        "claims": claims
        if claims is not None
        else [
            {"claim": "A argued claim.", "evidence": "A short citation."},
            {"claim": "Another claim.", "evidence": ""},
        ],
        "options": options
        if options is not None
        else [
            option("a", "Option A", "Consequence of A."),
            option("b", "Option B", "Consequence of B."),
            option("other", "Something else", "Describe another answer."),
        ],
    }


def manifest(review_id: str = "review-a", pages: list[dict] | None = None) -> dict:
    return {
        "schema": opinions.MANIFEST_SCHEMA,
        "review_id": review_id,
        "title": "Review title",
        "pages": pages if pages is not None else [page()],
    }


def empty_board() -> dict:
    return {
        "generated_at": "2026-12-19T12:00:00+00:00",
        "workers": [],
        "headless_runs": [],
        "history": [],
    }


@contextmanager
def running_server(store: opinions.OpinionStore | None = None, collect_fn=None):
    handler = serve_mod.make_handler(collect_fn or empty_board, opinion_store=store)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        return response.status, dict(response.getheaders()), data.decode("utf-8", errors="replace")
    finally:
        conn.close()


def form_headers(port: int, *, origin: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    headers["Origin"] = f"http://127.0.0.1:{port}" if origin is None else origin
    return headers


def post_form(
    port: int,
    review_id: str,
    fields: list[tuple[str, str]],
    *,
    path: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    body = urlencode(fields).encode("utf-8")
    return request(
        port,
        "POST",
        path or f"/opinions/{review_id}",
        body=body,
        headers=form_headers(port) if headers is None else headers,
    )


def post_fields(page_id: str, revision: str, pick: str, other_text: str = "", review_id: str | None = None) -> list[tuple[str, str]]:
    fields = [
        ("page_id", page_id),
        ("revision", revision),
        ("pick", pick),
        ("other_text", other_text),
    ]
    if review_id is not None:
        fields.append(("review_id", review_id))
    return fields


def assert_no_cors(headers: dict[str, str]) -> None:
    lowered = {key.lower(): value for key, value in headers.items()}
    assert "access-control-allow-origin" not in lowered
    assert "access-control-allow-credentials" not in lowered


def test_manifest_revision_is_deterministic_and_covers_claims_and_options() -> None:
    one = opinions.normalize_manifest(manifest())
    two = opinions.normalize_manifest(manifest())
    assert one == two
    assert len(one["pages"][0]["revision"]) == 64
    assert one["pages"][0]["revision"] == two["pages"][0]["revision"]

    changed_claim = manifest()
    changed_claim["pages"][0]["claims"][0]["evidence"] = "Different evidence."
    assert opinions.normalize_manifest(changed_claim)["pages"][0]["revision"] != one["pages"][0]["revision"]

    changed_option = manifest()
    changed_option["pages"][0]["options"][0]["detail"] = "Different consequence."
    assert opinions.normalize_manifest(changed_option)["pages"][0]["revision"] != one["pages"][0]["revision"]


def test_sheet_has_multiple_questions_no_selection_no_recommendation_and_escaped_content(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    pages = [
        page(
            "first",
            title="<b>First title</b>",
            question="Question <script>alert(1)</script>?",
            claims=[{"claim": "Claim <i>one</i>", "evidence": "Evidence <u>one</u>"}],
            options=[
                option("a", "Choice <A>", "Detail <A>"),
                option("other", "Something else", "Type another"),
            ],
        ),
        page("second", question="Second question?", options=[option("x", "X", "Do X"), option("other", "Other", "Other detail")]),
    ]
    store.write_manifest(manifest("review-a", pages))
    with running_server(store) as port:
        status, headers, body = request(port, "GET", "/opinions/review-a")
    assert status == 200
    assert "text/html" in headers["Content-Type"]
    assert "First title" in body and "Second question?" in body
    assert body.count("<form") == 2
    assert 'name="pick"' in body and 'name="other_text"' in body
    assert "Option A" not in body
    assert "Choice &lt;A&gt;" in body and "Detail &lt;A&gt;" in body
    assert "Question &lt;script&gt;alert(1)&lt;/script&gt;?" in body
    assert "Claim &lt;i&gt;one&lt;/i&gt;" in body and "Evidence &lt;u&gt;one&lt;/u&gt;" in body
    assert "<script>alert(1)</script>" not in body
    assert "<i>one</i>" not in body
    assert "recommended" not in body.lower()
    assert " checked" not in body
    assert "Saved" not in body
    assert_no_cors(headers)


def test_post_saves_agent_readable_json_and_reload_hydrates_checked_pick(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    page_a = written["pages"][0]
    with running_server(store) as port:
        status, headers, body = post_form(
            port,
            "review-a",
            post_fields("page-a", page_a["revision"], "a", "  a short note  "),
        )
        assert status == 303
        assert headers["Location"] == "/opinions/review-a?saved=page-a"
        assert "Saved" not in body
        assert_no_cors(headers)

        picks_file = store.root / "review-a" / "picks.json"
        picks = json.loads(picks_file.read_text(encoding="utf-8"))
        record = picks["page-a"]
        assert record["schema"] == "spar-opinion-v1"
        assert record["review_id"] == "review-a"
        assert record["page_id"] == "page-a"
        assert record["revision"] == page_a["revision"]
        assert record["pick"] == "a"
        assert record["other_text"] == "a short note"
        assert record["saved_at"].endswith("Z")

        status_reload, headers_reload, refresh = request(port, "GET", "/opinions/review-a?saved=page-a")
        assert status_reload == 200
        assert "Saved." in refresh
        assert 'value="a" required checked' in refresh
        assert 'value="b" required checked' not in refresh
        assert "a short note</textarea>" in refresh
        assert_no_cors(headers_reload)

        status_plain, _, plain = request(port, "GET", "/opinions/review-a")
        assert status_plain == 200
        assert 'value="a" required checked' in plain
        assert "Saved." not in plain


def test_other_text_validation_and_script_escaping(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    with running_server(store) as port:
        status_blank, _, body_blank = post_form(port, "review-a", post_fields("page-a", revision, "other", "   "))
        assert status_blank == 400
        assert "Not saved" in body_blank
        assert not (store.root / "review-a" / "picks.json").exists()

        status_long, _, body_long = post_form(port, "review-a", post_fields("page-a", revision, "other", "x" * 2001))
        assert status_long == 400
        assert "Not saved" in body_long
        assert not (store.root / "review-a" / "picks.json").exists()

        status_control, _, body_control = post_form(port, "review-a", post_fields("page-a", revision, "other", "bad\x00text"))
        assert status_control == 400
        assert "Not saved" in body_control

        status_saved, _, _ = post_form(port, "review-a", post_fields("page-a", revision, "other", "<script>alert(1)</script>"))
        assert status_saved == 303
        status_get, _, html = request(port, "GET", "/opinions/review-a")
        assert status_get == 200
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        saved = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))
        assert saved["page-a"]["other_text"] == "<script>alert(1)</script>"


def test_change_pick_replaces_old_record(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    with running_server(store) as port:
        assert post_form(port, "review-a", post_fields("page-a", revision, "a", "first"))[0] == 303
        first = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))["page-a"]
        assert post_form(port, "review-a", post_fields("page-a", revision, "b", ""))[0] == 303
        saved = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))
        assert list(saved) == ["page-a"]
        assert saved["page-a"]["pick"] == "b"
        assert saved["page-a"]["other_text"] == ""
        assert saved["page-a"]["saved_at"] >= first["saved_at"]
        status, _, html = request(port, "GET", "/opinions/review-a")
        assert status == 200
        assert 'value="b" required checked' in html
        assert 'value="a" required checked' not in html


def test_cross_review_same_page_isolation_and_tampering_rejected(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    a = store.write_manifest(manifest("review-a"))
    b = store.write_manifest(manifest("review-b"))
    with running_server(store) as port:
        assert post_form(port, "review-a", post_fields("page-a", a["pages"][0]["revision"], "a"))[0] == 303
        assert not (store.root / "review-b" / "picks.json").exists()
        status_b, _, html_b = request(port, "GET", "/opinions/review-b")
        assert status_b == 200
        assert " checked" not in html_b
        assert post_form(port, "review-b", post_fields("page-a", b["pages"][0]["revision"], "b"))[0] == 303
        picks_a = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))
        picks_b = json.loads((store.root / "review-b" / "picks.json").read_text(encoding="utf-8"))
        assert picks_a["page-a"]["pick"] == "a"
        assert picks_b["page-a"]["pick"] == "b"
        status_tamper, _, tamper_body = post_form(
            port,
            "review-a",
            post_fields("page-a", b["pages"][0]["revision"], "b", review_id="review-b"),
        )
        assert status_tamper == 400
        assert "Not saved" in tamper_body
        assert json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))["page-a"]["pick"] == "a"
        assert json.loads((store.root / "review-b" / "picks.json").read_text(encoding="utf-8"))["page-a"]["pick"] == "b"


def test_stale_revision_is_refused_and_old_saved_version_asks_repick(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    first = store.write_manifest(manifest("review-a"))
    old_revision = first["pages"][0]["revision"]
    with running_server(store) as port:
        assert post_form(port, "review-a", post_fields("page-a", old_revision, "a"))[0] == 303
        picks_file = store.root / "review-a" / "picks.json"
        before = picks_file.read_text(encoding="utf-8")

        changed = manifest("review-a")
        changed["pages"][0]["question"] = "Which new path should we take?"
        changed["pages"][0]["options"][0]["detail"] = "A changed consequence."
        second = store.write_manifest(changed)
        new_revision = second["pages"][0]["revision"]
        assert new_revision != old_revision

        status_get, _, html = request(port, "GET", "/opinions/review-a")
        assert status_get == 200
        assert "repick" in html.lower()
        assert " checked" not in html
        assert "Saved." not in html
        assert "Which new path" in html

        status_post, _, refused = post_form(port, "review-a", post_fields("page-a", old_revision, "b"))
        assert status_post == 409
        assert "repick" in refused.lower()
        assert "Not saved" in refused
        assert picks_file.read_text(encoding="utf-8") == before

        status_new, _, _ = post_form(port, "review-a", post_fields("page-a", new_revision, "b"))
        assert status_new == 303
        saved = json.loads(picks_file.read_text(encoding="utf-8"))
        assert saved["page-a"]["revision"] == new_revision
        assert saved["page-a"]["pick"] == "b"


def test_atomic_write_failure_leaves_existing_picks_and_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    picks_file = store.root / "review-a" / "picks.json"
    with running_server(store) as port:
        assert post_form(port, "review-a", post_fields("page-a", revision, "a"))[0] == 303
        before = picks_file.read_text(encoding="utf-8")
        real_replace = os.replace

        def fail_replace(source, destination):
            raise OSError("disk full")

        monkeypatch.setattr(opinions.os, "replace", fail_replace)
        try:
            status, _, body = post_form(port, "review-a", post_fields("page-a", revision, "b"))
        finally:
            monkeypatch.setattr(opinions.os, "replace", real_replace)
        assert status == 503
        assert "Not saved" in body
        assert "unavailable" in body.lower() or "disk full" in body
        assert picks_file.read_text(encoding="utf-8") == before
        assert not list(picks_file.parent.glob("*.tmp"))
        assert not list(picks_file.parent.glob(".*.tmp"))


def test_malformed_picks_store_is_visible_and_never_claims_saved(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    picks_file = store.root / "review-a" / "picks.json"
    picks_file.write_text("{broken", encoding="utf-8")
    with running_server(store) as port:
        status_get, headers, html = request(port, "GET", "/opinions/review-a")
        assert status_get == 503
        assert "unavailable" in html.lower()
        assert "Saved." not in html
        assert_no_cors(headers)
        status_post, _, body = post_form(port, "review-a", post_fields("page-a", revision, "a"))
        assert status_post == 503
        assert "Not saved" in body
        assert picks_file.read_text(encoding="utf-8") == "{broken"


def test_origin_host_content_type_limits_and_form_field_safety(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    picks_file = store.root / "review-a" / "picks.json"
    with running_server(store) as port:
        fields = post_fields("page-a", revision, "a")
        status, headers, body = post_form(port, "review-a", fields, headers={**form_headers(port), "Origin": "null"})
        assert status == 403
        assert "Saved" not in body
        assert_no_cors(headers)

        for bad_headers in [
            {"Content-Type": "application/x-www-form-urlencoded"},
            {**form_headers(port), "Origin": "http://127.0.0.1:1"},
            {**form_headers(port), "Origin": f"http://localhost:{port}"},
            {**form_headers(port), "Origin": "https://example.com"},
            {**form_headers(port), "Host": f"localhost:{port}"},
            {**form_headers(port), "Host": f"127.0.0.1:{port + 1}"},
        ]:
            status_bad, headers_bad, _ = post_form(port, "review-a", fields, headers=bad_headers)
            assert status_bad == 403
            assert_no_cors(headers_bad)

        status_json, _, _ = post_form(
            port,
            "review-a",
            fields,
            headers={**form_headers(port), "Content-Type": "application/json"},
        )
        assert status_json == 415

        status_unknown, _, body_unknown = post_form(port, "review-a", [*fields, ("extra", "x")])
        assert status_unknown == 400
        assert "Not saved" in body_unknown

        status_duplicate, _, body_duplicate = post_form(port, "review-a", [*fields, ("pick", "b")])
        assert status_duplicate == 400
        assert "Not saved" in body_duplicate

        status_bad_pick, _, _ = post_form(port, "review-a", post_fields("page-a", revision, "missing"))
        assert status_bad_pick == 400

        status_missing, _, _ = post_form(port, "review-a", [("page_id", "page-a"), ("pick", "a")])
        assert status_missing == 400

        status_big, _, _ = post_form(
            port,
            "review-a",
            [("page_id", "page-a"), ("revision", revision), ("pick", "a"), ("other_text", "x" * 17000)],
        )
        assert status_big == 413
        assert not picks_file.exists()

        status_get_null, _, _ = request(port, "GET", "/opinions/review-a", headers={"Origin": "null"})
        assert status_get_null == 403
        status_get_valid_origin, _, _ = request(
            port,
            "GET",
            "/opinions/review-a",
            headers={"Origin": f"http://127.0.0.1:{port}"},
        )
        assert status_get_valid_origin == 200
        status_charset, _, _ = post_form(
            port,
            "review-a",
            fields,
            headers={**form_headers(port), "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        )
        assert status_charset == 303


@pytest.mark.parametrize("bad_path", [
    "/opinions/..%2Fsecret",
    "/opinions/%2e%2e%2fsecret",
    "/opinions/review-a/manifest.json",
    "/opinions/",
    "/opinions",
])
def test_invalid_opinion_paths_are_not_served(tmp_path: Path, bad_path: str) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    store.write_manifest(manifest("review-a"))
    with running_server(store) as port:
        status, headers, _ = request(port, "GET", bad_path)
    assert status in (400, 404)
    assert_no_cors(headers)


def test_store_rejects_bad_ids_traversal_and_symlink_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    for bad in ["../escape", "a/b", "a\\b", ".", "..", "", "a b"]:
        with pytest.raises(opinions.InvalidIdError):
            store.load_manifest(bad)
        bad_manifest = manifest(bad)
        with pytest.raises(opinions.OpinionError):
            store.write_manifest(bad_manifest)

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "manifest.json").write_text(json.dumps(manifest("evil")), encoding="utf-8")
    link = store.root / "evil"
    store.root.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        real_resolve = Path.resolve

        def fake_resolve(self: Path, *args, **kwargs):
            if self == link or link in self.parents:
                return outside / self.name if self != link else outside
            return real_resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", fake_resolve)
    with pytest.raises(opinions.OpinionError):
        store.load_manifest("evil")
    with pytest.raises(opinions.OpinionError):
        store.load_picks("evil")


def test_concurrent_saves_keep_valid_json(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    written = store.write_manifest(manifest("review-a"))
    revision = written["pages"][0]["revision"]
    with running_server(store) as port:
        results: list[int] = []
        barrier = threading.Barrier(4)

        def worker(pick: str) -> None:
            barrier.wait()
            status, _, _ = post_form(
                port,
                "review-a",
                post_fields("page-a", revision, pick, "a detail" if pick == "other" else ""),
            )
            results.append(status)

        threads = [threading.Thread(target=worker, args=(pick,)) for pick in ["a", "b", "other", "a"]]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
    assert results == [303, 303, 303, 303]
    picks = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))
    assert list(picks) == ["page-a"]
    assert picks["page-a"]["pick"] in {"a", "b", "other"}
    assert not list((store.root / "review-a").glob("*.tmp"))


def test_existing_board_routes_and_default_handler_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    calls = 0

    def collect() -> dict:
        nonlocal calls
        calls += 1
        return empty_board()

    with running_server(None, collect_fn=collect) as port:
        status_root, headers_root, root_html = request(port, "GET", "/")
        assert status_root == 200
        assert "Team board" in root_html and "Agents" in root_html
        assert_no_cors(headers_root)
        status_board, _, board_body = request(port, "GET", "/board.json")
        assert status_board == 200
        assert json.loads(board_body) == empty_board()
        status_agent, _, agent_html = request(port, "GET", "/agent/dev-a")
        assert status_agent == 200
        assert "Current task" in agent_html
        status_health, _, health_body = request(port, "GET", "/health")
        assert status_health == 200
        assert json.loads(health_body) == {"ok": True}
        status_missing, _, _ = request(port, "GET", "/missing")
        assert status_missing == 404
        status_opinion, headers_opinion, _ = request(port, "GET", "/opinions/review-a")
        assert status_opinion == 404
        assert_no_cors(headers_opinion)
    assert calls == 1

    store = opinions.OpinionStore(tmp_path / "opinions")
    store.write_manifest(manifest("review-a"))
    with running_server(store) as port:
        assert request(port, "GET", "/health")[0] == 200
        assert request(port, "GET", "/opinions/review-a")[0] == 200
    assert not (tmp_path / ".hx" / "spar-opinions").exists()


def test_missing_manifest_route_is_404_and_invalid_manifest_is_visible(tmp_path: Path) -> None:
    store = opinions.OpinionStore(tmp_path / "opinions")
    with running_server(store) as port:
        status, _, body = request(port, "GET", "/opinions/does-not-exist")
        assert status == 404
        assert "not found" in body.lower() or "unavailable" in body.lower()
    store.root.mkdir(parents=True, exist_ok=True)
    bad_dir = store.root / "bad"
    bad_dir.mkdir()
    (bad_dir / "manifest.json").write_text(json.dumps({"review_id": "bad", "pages": []}), encoding="utf-8")
    with running_server(store) as port:
        status_bad, headers_bad, body_bad = request(port, "GET", "/opinions/bad")
    assert status_bad == 503
    assert "unavailable" in body_bad.lower() or "manifest" in body_bad.lower()
    assert "Saved." not in body_bad
    assert_no_cors(headers_bad)


def test_saved_query_cannot_claim_save_without_current_persisted_pick(tmp_path):
    store = opinions.OpinionStore(tmp_path / "opinions")
    current = store.write_manifest(manifest("review-a"))["pages"][0]
    with running_server(store) as port:
        status, _, first = request(port, "GET", "/opinions/review-a?saved=page-a")
        assert status == 200 and "Saved." not in first
        assert not store.picks_path("review-a").exists()
        assert post_form(port, "review-a", post_fields("page-a", current["revision"], "a"))[0] == 303
        assert "Saved." in request(port, "GET", "/opinions/review-a?saved=page-a")[2]
        revised = manifest("review-a")
        revised["pages"][0]["question"] = "Changed question?"
        store.write_manifest(revised)
        status, _, stale = request(port, "GET", "/opinions/review-a?saved=page-a")
        assert status == 200 and "Saved." not in stale
        assert "repick" in stale.lower()


@pytest.mark.parametrize("alias", ["Review-A", "review-a.", "con", "aux.txt", "lpt1"])
def test_review_directory_ids_reject_windows_aliases(tmp_path, alias):
    store = opinions.OpinionStore(tmp_path / "opinions")
    original = store.write_manifest(manifest("review-a"))
    store.save_pick("review-a", "page-a", original["pages"][0]["revision"], "a")
    before = store.manifest_path("review-a").read_bytes(), store.picks_path("review-a").read_bytes()
    with pytest.raises(opinions.InvalidIdError):
        store.write_manifest(manifest(alias))
    assert before == (store.manifest_path("review-a").read_bytes(), store.picks_path("review-a").read_bytes())


def test_oversized_manifest_cannot_replace_readable_existing_review(tmp_path):
    store = opinions.OpinionStore(tmp_path / "opinions")
    original = store.write_manifest(manifest("review-a"))
    before = store.manifest_path("review-a").read_bytes()
    oversized = manifest("review-a", [
        page(f"page-{index}", claims=[{"claim": "x" * 2000, "evidence": ""}] * 20,
             options=[option("other", "Other", "Other detail")])
        for index in range(30)
    ])
    with pytest.raises(opinions.OpinionError):
        store.write_manifest(oversized)
    assert store.manifest_path("review-a").read_bytes() == before
    assert store.load_manifest("review-a") == original


def test_oversized_pick_cannot_replace_readable_existing_pick(tmp_path, monkeypatch):
    store = opinions.OpinionStore(tmp_path / "opinions")
    page_a = store.write_manifest(manifest("review-a"))["pages"][0]
    original = store.save_pick("review-a", "page-a", page_a["revision"], "a")
    before = store.picks_path("review-a").read_bytes()
    monkeypatch.setattr(opinions, "MAX_PICKS_BYTES", len(before) + 10)
    with pytest.raises(opinions.OpinionError):
        store.save_pick("review-a", "page-a", page_a["revision"], "other", "é" * 10)
    assert store.picks_path("review-a").read_bytes() == before
    assert store.load_picks("review-a") == {"page-a": original}
