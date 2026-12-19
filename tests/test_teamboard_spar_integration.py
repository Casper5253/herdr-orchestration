from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parent.parent
LIVE_SPARS = Path(r"C:/Users/caspe/Documents/Projects/.spars/2026-12-19")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))

import opinions
import serve as serve_mod

REVIEW = "spars-test"
OPTIONS = [
    {"key": "a", "label": "Choose A", "detail": "What A starts."},
    {"key": "b", "label": "Choose B", "detail": "What B starts."},
    {"key": "c", "label": "Choose C", "detail": "What C starts."},
    {"key": "other", "label": "Something else", "detail": "Name another answer."},
]


def get_spars():
    import spars

    return spars


def empty_board() -> dict:
    return {"generated_at": "2026-12-19T12:00:00+00:00", "workers": [], "headless_runs": [], "history": []}


def esc(value: str) -> str:
    return html.escape(value, quote=False)


def product_page(question: str, options: list[dict], title: str = "Synthetic product") -> str:
    cards = "".join(
        f"<div class='option' data-key='{esc(o['key'])}'><span class='key'>{esc(o['key'])}</span>"
        f"<b>{esc(o['label'])}</b><span>{esc(o['detail'])}</span></div>"
        for o in options
    )
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>"
        f"{esc(title)}</title><style>.option{{margin:8px}} </style></head><body><main>"
        f"<p class=\"eyebrow\">19 December 2026 · test spar</p><h1>{esc(title)}</h1>"
        f"<p class=\"question\">{esc(question)}</p>"
        "<section class=\"need\"><h2>What I need from you</h2><p>Choose one option.</p></section>"
        f"<h2>Options</h2><div class=\"options\">{cards}</div>"
        "<div class=\"foot\">Prepared from project notes only.</div></main></body></html>\n"
    )


def setup_page(question: str, options: list[dict], title: str = "Synthetic setup") -> str:
    letters = "ABCD"
    rows = "".join(
        f"<li data-key=\"{esc(o['key'])}\"><span class=\"letter\">{letters[i]}</span>"
        f"<strong>{esc(o['label'])}</strong><p>{esc(o['detail'])}</p></li>"
        for i, o in enumerate(options)
    )
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>"
        f"{esc(title)}</title><style>.answers li{{padding:8px}}</style></head><body><main>"
        f"<h2 class=\"question\">{esc(question)}</h2><ol class=\"answers\">{rows}</ol>"
        "<p class=\"hint\">Make your choice on the Jotarium card.</p></main></body></html>\n"
    )


def card(file: str, topic: str, question: str, options: list[dict] | None = None) -> dict:
    return {"file": file, "topic": topic, "question": question, "options": options or OPTIONS}


def write_synthetic_site(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    files = {
        "cards.json": [card("product-1-product.html", "Synthetic product", "Which product option?")],
        "cards-setup.json": [card("setup-1-setup.html", "Synthetic setup", "Which setup option?")],
        "cards-ideas.json": [card("idea-1-idea.html", "Synthetic idea", "Which idea option?")],
    }
    for name, cards in files.items():
        (root / name).write_text(json.dumps(cards, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "product-1-product.html").write_text(product_page("Which product option?", OPTIONS), encoding="utf-8")
    (root / "setup-1-setup.html").write_text(setup_page("Which setup option?", OPTIONS), encoding="utf-8")
    (root / "idea-1-idea.html").write_text(product_page("Which idea option?", OPTIONS, "Synthetic idea"), encoding="utf-8")


def build_and_store(spar_root: Path, opinions_root: Path, review_id: str = REVIEW):
    spars = get_spars()
    manifest = spars.build_manifest(spar_root, review_id=review_id)
    store = opinions.OpinionStore(opinions_root)
    written = store.write_manifest(manifest)
    return spars, store, written


@contextmanager
def scratch_board(store: opinions.OpinionStore | None = None, spar_root: Path | None = None):
    handler = serve_mod.make_handler(empty_board, opinion_store=store, spar_root=spar_root)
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
    return {
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": f"http://127.0.0.1:{port}" if origin is None else origin,
    }


def post_pick(
    port: int,
    review_id: str,
    page_id: str,
    revision: str,
    pick: str,
    other_text: str = "",
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    fields = [
        ("review_id", review_id),
        ("page_id", page_id),
        ("revision", revision),
        ("pick", pick),
        ("other_text", other_text),
    ]
    body = urlencode(fields).encode("utf-8")
    return request(
        port,
        "POST",
        f"/opinions/{review_id}",
        body=body,
        headers=form_headers(port) if headers is None else headers,
    )


def extract_state(body: str) -> dict:
    match = re.search(r'<template id="spar-opinion-state">(.*?)</template>', body, re.S)
    assert match, "missing injected state"
    return json.loads(html.unescape(match.group(1)))


def assert_no_cors(headers: dict[str, str]) -> None:
    lowered = {key.lower(): value for key, value in headers.items()}
    assert "access-control-allow-origin" not in lowered
    assert "access-control-allow-credentials" not in lowered


def test_real_card_pages_build_manifest_and_all_21_entries_map_uniquely(tmp_path: Path) -> None:
    if not LIVE_SPARS.is_dir():
        pytest.skip("live spar folder unavailable")
    spars = get_spars()
    root = tmp_path / "spar-root"
    root.mkdir()
    expected_files: list[str] = []
    for name in ("cards.json", "cards-setup.json", "cards-ideas.json"):
        cards = json.loads((LIVE_SPARS / name).read_text(encoding="utf-8"))
        expected_files.extend(item["file"] for item in cards)
        shutil.copy2(LIVE_SPARS / name, root / name)
    for file_name in expected_files:
        shutil.copy2(LIVE_SPARS / file_name, root / file_name)

    manifest = spars.build_manifest(root, review_id=REVIEW)
    pages = manifest["pages"]
    assert [page["file"] for page in pages] == expected_files
    assert len(pages) == 21
    assert len({page["page_id"] for page in pages}) == 21
    assert len({page["file"] for page in pages}) == 21
    assert {"product-1-kintsugi", "setup-1-team-structure", "idea-1-online-jotarium"} <= {p["page_id"] for p in pages}
    for page in pages:
        assert re.fullmatch(r"[0-9a-f]{64}", page["content_sha256"])
        assert len(page["revision"]) == 64
        assert len(page["options"]) == 4 and page["options"][-1]["key"] == "other"
        assert page["question"]
    rebuilt = spars.build_manifest(root, review_id=REVIEW)
    assert [p["revision"] for p in rebuilt["pages"]] == [p["revision"] for p in pages]


def test_page_validation_rejects_wrong_question_labels_details_and_keys(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    changed = product_page("Which product option?", OPTIONS)
    (root / "idea-1-idea.html").write_text(changed.replace("Which idea option?", "Wrong question?"), encoding="utf-8")
    with pytest.raises(opinions.OpinionError):
        spars.build_manifest(root, review_id=REVIEW)

    (root / "idea-1-idea.html").write_text(changed.replace("Choose B", "Changed label"), encoding="utf-8")
    with pytest.raises(opinions.OpinionError):
        spars.build_manifest(root, review_id=REVIEW)

    (root / "idea-1-idea.html").write_text(changed.replace("What B starts.", "Changed detail"), encoding="utf-8")
    with pytest.raises(opinions.OpinionError):
        spars.build_manifest(root, review_id=REVIEW)

    (root / "idea-1-idea.html").write_text(changed.replace("data-key='b'", "data-key='renamed'"), encoding="utf-8")
    with pytest.raises(opinions.OpinionError):
        spars.build_manifest(root, review_id=REVIEW)


def test_one_real_idea_page_verbatim_copy_is_served_with_injected_controls_and_shared_script(tmp_path: Path) -> None:
    if not LIVE_SPARS.is_dir():
        pytest.skip("live spar folder unavailable")
    spars = get_spars()
    root = tmp_path / "spar-root"
    root.mkdir()
    original = (LIVE_SPARS / "idea-1-online-jotarium.html").read_bytes()
    (root / "idea-1-online-jotarium.html").write_bytes(original)
    idea_cards = json.loads((LIVE_SPARS / "cards-ideas.json").read_text(encoding="utf-8"))
    (root / "cards-ideas.json").write_text(
        json.dumps([item for item in idea_cards if item["file"] == "idea-1-online-jotarium.html"], indent=2),
        encoding="utf-8",
    )
    manifest = spars.build_manifest(root, review_id=REVIEW, card_files=("cards-ideas.json",))
    assert len(manifest["pages"]) == 1
    store = opinions.OpinionStore(tmp_path / "opinions")
    store.write_manifest(manifest)
    with scratch_board(store, root) as port:
        status, headers, body = request(port, "GET", f"/spar/{REVIEW}/idea-1-online-jotarium")
    assert status == 200
    assert "text/html" in headers["Content-Type"]
    assert_no_cors(headers)
    state = extract_state(body)
    assert state["review_id"] == REVIEW
    assert state["page_id"] == "idea-1-online-jotarium"
    assert state["pick"] is None and state["persisted"] is False and state["saved"] is False
    assert "recommended" not in body.lower()
    assert '<script src="/spar-client.js" defer></script>' in body
    assert body.count('<script src="/spar-client.js" defer></script>') == 1
    stripped = re.sub(
        r'<template id="spar-opinion-state">.*?</template>\n<script src="/spar-client\.js" defer></script>\n',
        "",
        body,
        flags=re.S,
    )
    assert stripped.encode("utf-8") == original
    assert "What I need from you" in body
    assert "Make your choice on the Jotarium card" not in body or "Make your choice" in body


def test_selection_save_reload_change_other_text_and_agent_readable_json(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / "opinions")
    page = next(p for p in manifest["pages"] if p["page_id"] == "idea-1-idea")
    with scratch_board(store, root) as port:
        status, _, first = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea")
        assert status == 200
        initial = extract_state(first)
        assert initial["persisted"] is False and initial["pick"] is None and initial["saved"] is False
        assert "Saved." not in first

        status, headers, _ = post_pick(port, REVIEW, "idea-1-idea", page["revision"], "a")
        assert status == 303
        assert headers["Location"] == f"/opinions/{REVIEW}?saved=idea-1-idea"
        picks_path = store.root / REVIEW / "picks.json"
        picks = json.loads(picks_path.read_text(encoding="utf-8"))
        assert list(picks) == ["idea-1-idea"]
        assert picks["idea-1-idea"]["pick"] == "a"
        assert picks["idea-1-idea"]["revision"] == page["revision"]
        assert picks["idea-1-idea"]["other_text"] == ""

        status, _, reloaded = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 200
        state = extract_state(reloaded)
        assert state["pick"] == "a" and state["persisted"] is True and state["saved"] is True
        assert state["other_text"] == ""

        assert post_pick(port, REVIEW, "idea-1-idea", page["revision"], "b", "  changed note  ")[0] == 303
        picks = json.loads(picks_path.read_text(encoding="utf-8"))
        assert list(picks) == ["idea-1-idea"]
        assert picks["idea-1-idea"]["pick"] == "b"
        assert picks["idea-1-idea"]["other_text"] == "changed note"
        status, _, changed = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea")
        assert status == 200
        state = extract_state(changed)
        assert state["pick"] == "b" and state["other_text"] == "changed note" and state["persisted"] is True

        assert post_pick(port, REVIEW, "idea-1-idea", page["revision"], "other", "  <script>alert(1)</script>  ")[0] == 303
        picks = json.loads(picks_path.read_text(encoding="utf-8"))
        assert picks["idea-1-idea"]["pick"] == "other"
        assert picks["idea-1-idea"]["other_text"] == "<script>alert(1)</script>"
        status, _, other_page = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 200
        state = extract_state(other_page)
        assert state["pick"] == "other" and state["other_text"] == "<script>alert(1)</script>" and state["saved"] is True
        assert "<script>alert(1)</script>" not in other_page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in other_page

        status_blank, _, blank_body = post_pick(port, REVIEW, "idea-1-idea", page["revision"], "other", "   ")
        assert status_blank == 400
        assert "Not saved" in blank_body
        assert json.loads(picks_path.read_text(encoding="utf-8"))["idea-1-idea"]["pick"] == "other"


def test_saved_feedback_requires_current_persisted_record_and_stale_pick_asks_repick(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / "opinions")
    page = next(p for p in manifest["pages"] if p["page_id"] == "idea-1-idea")
    picks_path = store.root / REVIEW / "picks.json"
    with scratch_board(store, root) as port:
        status, _, unsaved = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 200
        state = extract_state(unsaved)
        assert state["saved"] is False and state["persisted"] is False
        assert "Saved." not in unsaved

        assert post_pick(port, REVIEW, "idea-1-idea", page["revision"], "a")[0] == 303
        status, _, saved = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 200
        assert extract_state(saved)["saved"] is True

        changed_cards = json.loads((root / "cards-ideas.json").read_text(encoding="utf-8"))
        changed_cards[0]["question"] = "Which changed idea option?"
        (root / "cards-ideas.json").write_text(json.dumps(changed_cards), encoding="utf-8")
        (root / "idea-1-idea.html").write_text(product_page("Which changed idea option?", OPTIONS), encoding="utf-8")
        new_manifest = spars.build_manifest(root, review_id=REVIEW)
        store.write_manifest(new_manifest)
        new_page = next(p for p in new_manifest["pages"] if p["page_id"] == "idea-1-idea")
        assert new_page["revision"] != page["revision"]
        before = picks_path.read_text(encoding="utf-8")

        status, _, stale = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 200
        state = extract_state(stale)
        assert state["stale"] is True and state["persisted"] is False and state["saved"] is False
        assert state["pick"] is None
        assert "Saved." not in stale

        status, _, refused = post_pick(port, REVIEW, "idea-1-idea", page["revision"], "b")
        assert status == 409
        assert "Not saved" in refused and "repick" in refused.lower()
        assert picks_path.read_text(encoding="utf-8") == before

        assert post_pick(port, REVIEW, "idea-1-idea", new_page["revision"], "b")[0] == 303
        picks = json.loads(picks_path.read_text(encoding="utf-8"))
        assert picks["idea-1-idea"]["revision"] == new_page["revision"]
        assert picks["idea-1-idea"]["pick"] == "b"


def test_content_hash_mismatch_symlink_paths_and_unknown_reviews_are_refused(tmp_path: Path, monkeypatch) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / "opinions")
    page = next(p for p in manifest["pages"] if p["page_id"] == "idea-1-idea")
    (root / "evil.html").write_text("<html><body>SECRET-EVIL</body></html>", encoding="utf-8")
    (root / "idea-1-idea.html").write_text(
        product_page("Which idea option?", OPTIONS, "Synthetic idea").replace("</main>", "<p>CHANGED-CONTENT</p></main>"),
        encoding="utf-8",
    )
    with scratch_board(store, root) as port:
        status, headers, body = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea")
        assert status in (409, 503)
        assert "CHANGED-CONTENT" not in body
        assert_no_cors(headers)
        status_evil, _, evil = request(port, "GET", f"/spar/{REVIEW}/evil")
        assert status_evil in (400, 404)
        assert "SECRET-EVIL" not in evil
        status_trav, _, _ = request(port, "GET", f"/spar/{REVIEW}/..%2Fevil")
        assert status_trav in (400, 404)
        status_nested, _, _ = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea/manifest.json")
        assert status_nested in (400, 404)
        status_unknown, _, _ = request(port, "GET", "/spar/unknown/idea-1-idea")
        assert status_unknown in (400, 404)
        picks_before = store.picks_path(REVIEW).exists()
        status_post, _, _ = post_pick(port, "unknown", "idea-1-idea", page["revision"], "a")
        assert status_post in (400, 404)
        assert store.picks_path(REVIEW).exists() == picks_before
        assert not (store.root / "unknown").exists()

    real_is_symlink = Path.is_symlink

    def fake_symlink(self: Path) -> bool:
        if self.name == "idea-1-idea.html" and self.parent == root.resolve():
            return True
        return real_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_symlink)
    with pytest.raises(opinions.OpinionError):
        spars.read_registered_page(root, page)


def test_host_origin_cors_and_shared_script_contract(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / "opinions")
    page = next(p for p in manifest["pages"] if p["page_id"] == "idea-1-idea")
    script_bytes = (ROOT / "tools" / "teamboard" / "spar-client.js").read_bytes()
    with scratch_board(store, root) as port:
        status_js, headers_js, script = request(port, "GET", "/spar-client.js")
        assert status_js == 200
        assert "javascript" in headers_js["Content-Type"]
        assert script.encode("utf-8") == script_bytes
        assert_no_cors(headers_js)
        assert request(port, "GET", "/spar-client.js")[2].encode("utf-8") == script_bytes

        for page_id in ("product-1-product", "setup-1-setup", "idea-1-idea"):
            status_page, headers_page, body = request(port, "GET", f"/spar/{REVIEW}/{page_id}")
            assert status_page == 200
            assert_no_cors(headers_page)
            csp = headers_page.get("Content-Security-Policy", "")
            assert "script-src 'self'" in csp and "connect-src 'self'" in csp
            assert 'src="http' not in body.lower()
            assert "localStorage" not in body
            assert "recommended" not in body.lower()
            assert body.count("/spar-client.js") == 1
            assert extract_state(body)["page_id"] == page_id

        for headers in [
            {"Origin": "null"},
            {"Origin": "http://127.0.0.1:1"},
            {"Origin": "https://example.com"},
            {"Host": f"localhost:{port}"},
            {"Host": f"127.0.0.1:{port + 1}"},
        ]:
            status_bad, headers_bad, _ = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea", headers=headers)
            assert status_bad == 403
            assert_no_cors(headers_bad)
            status_script, headers_script, _ = request(port, "GET", "/spar-client.js", headers=headers)
            assert status_script == 403
            assert_no_cors(headers_script)

        status_ok_origin, _, _ = request(
            port,
            "GET",
            f"/spar/{REVIEW}/idea-1-idea",
            headers={"Origin": f"http://127.0.0.1:{port}"},
        )
        assert status_ok_origin == 200

        for bad_headers in [
            {"Content-Type": "application/x-www-form-urlencoded"},
            form_headers(port, origin="null"),
            form_headers(port, origin="https://example.com"),
            {**form_headers(port), "Host": f"localhost:{port}"},
        ]:
            status_post, headers_post, post_body = post_pick(
                port, REVIEW, "idea-1-idea", page["revision"], "a", headers=bad_headers
            )
            assert status_post == 403
            assert "Saved." not in post_body
            assert_no_cors(headers_post)
        assert not store.picks_path(REVIEW).exists()
        assert "localStorage" not in script
        assert "recommended" not in script.lower()
        assert "/opinions/" in script
        assert "fetch(" in script


def test_unavailable_store_write_failure_and_saved_feedback_never_lie(tmp_path: Path, monkeypatch) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / "opinions")
    page = next(p for p in manifest["pages"] if p["page_id"] == "idea-1-idea")
    malformed_root = tmp_path / "malformed-opinions"
    (malformed_root / REVIEW).mkdir(parents=True)
    (malformed_root / REVIEW / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (malformed_root / REVIEW / "picks.json").write_text("{broken", encoding="utf-8")
    bad_store = opinions.OpinionStore(malformed_root)
    with scratch_board(bad_store, root) as port:
        status, headers, body = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea?saved=idea-1-idea")
        assert status == 503
        assert "unavailable" in body.lower()
        assert "Saved." not in body
        assert_no_cors(headers)
        assert (malformed_root / REVIEW / "picks.json").read_text(encoding="utf-8") == "{broken"

    with scratch_board(store, root) as port:
        assert post_pick(port, REVIEW, "idea-1-idea", page["revision"], "a")[0] == 303
        picks_path = store.root / REVIEW / "picks.json"
        before = picks_path.read_text(encoding="utf-8")
        real_replace = os.replace
        with monkeypatch.context() as patch:
            def fail_replace(source, destination):
                raise OSError("disk full")

            patch.setattr(opinions.os, "replace", fail_replace)
            status, _, body = post_pick(port, REVIEW, "idea-1-idea", page["revision"], "b")
        monkeypatch.setattr(opinions.os, "replace", real_replace)
        assert status == 503
        assert "Not saved" in body and "unavailable" in body.lower()
        assert picks_path.read_text(encoding="utf-8") == before
        status_reload, _, reloaded = request(port, "GET", f"/spar/{REVIEW}/idea-1-idea")
        assert status_reload == 200
        assert extract_state(reloaded)["pick"] == "a"
        assert not list((store.root / REVIEW).glob("*.tmp"))


def test_cross_review_same_page_isolated_and_tampered_review_field_refused(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    spars_a, store, manifest_a = build_and_store(root, tmp_path / "opinions", review_id="review-a")
    raw_b = dict(manifest_a)
    raw_b["review_id"] = "review-b"
    manifest_b = store.write_manifest(raw_b)
    page_a = next(p for p in manifest_a["pages"] if p["page_id"] == "idea-1-idea")
    page_b = next(p for p in manifest_b["pages"] if p["page_id"] == "idea-1-idea")
    with scratch_board(store, root) as port:
        assert post_pick(port, "review-a", "idea-1-idea", page_a["revision"], "a")[0] == 303
        assert not (store.root / "review-b" / "picks.json").exists()
        status_b, _, body_b = request(port, "GET", "/spar/review-b/idea-1-idea")
        assert status_b == 200
        assert extract_state(body_b)["persisted"] is False
        assert post_pick(port, "review-b", "idea-1-idea", page_b["revision"], "b")[0] == 303
        picks_a = json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))
        picks_b = json.loads((store.root / "review-b" / "picks.json").read_text(encoding="utf-8"))
        assert picks_a["idea-1-idea"]["pick"] == "a"
        assert picks_b["idea-1-idea"]["pick"] == "b"
        assert post_pick(port, "review-a", "idea-1-idea", page_a["revision"], "c")[0] == 303
        assert json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))["idea-1-idea"]["pick"] == "c"
        body_tamper = urlencode(
            [
                ("review_id", "review-b"),
                ("page_id", "idea-1-idea"),
                ("revision", page_a["revision"]),
                ("pick", "a"),
                ("other_text", ""),
            ]
        ).encode("utf-8")
        status_cross, _, cross = request(
            port,
            "POST",
            "/opinions/review-a",
            body=body_tamper,
            headers=form_headers(port),
        )
        assert status_cross == 400
        assert "Not saved" in cross
        assert json.loads((store.root / "review-b" / "picks.json").read_text(encoding="utf-8"))["idea-1-idea"]["pick"] == "b"
        assert json.loads((store.root / "review-a" / "picks.json").read_text(encoding="utf-8"))["idea-1-idea"]["pick"] == "c"


def test_existing_opinion_sheet_and_board_routes_still_work_with_spar_configuration(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    _, store, _ = build_and_store(root, tmp_path / "opinions")
    with scratch_board(store, root) as port:
        status_health, _, health = request(port, "GET", "/health")
        assert status_health == 200 and json.loads(health) == {"ok": True}
        status_board, _, board = request(port, "GET", "/board.json")
        assert status_board == 200 and json.loads(board) == empty_board()
        status_root, _, root_html = request(port, "GET", "/")
        assert status_root == 200 and "Team board" in root_html
        status_sheet, headers_sheet, sheet = request(port, "GET", f"/opinions/{REVIEW}")
        assert status_sheet == 200
        assert "Which product option?" in sheet and "Which setup option?" in sheet and "Which idea option?" in sheet
        assert "recommended" not in sheet.lower()
        assert_no_cors(headers_sheet)
    with scratch_board(None, None) as port:
        assert request(port, "GET", "/spar-client.js")[0] == 404
        assert request(port, "GET", f"/spar/{REVIEW}/idea-1-idea")[0] == 404
        assert request(port, "GET", "/health")[0] == 200


def test_cli_and_board_launcher_accept_spar_and_opinion_roots(tmp_path: Path, monkeypatch) -> None:
    spar_root = tmp_path / "spar-root"
    opinions_root = tmp_path / "opinions-root"
    captured: dict = {}

    def fake_serve(**kwargs):
        captured.update(kwargs)

    with mock.patch.object(serve_mod, "serve", fake_serve):
        assert serve_mod.main(
            ["--port", "4191", "--spar-root", str(spar_root), "--opinions-root", str(opinions_root)]
        ) == 0
    assert captured["port"] == 4191
    assert Path(captured["spar_root"]) == spar_root
    assert Path(captured["opinions_root"]) == opinions_root

    captured.clear()
    monkeypatch.setenv("HX_SPAR_ROOT", str(spar_root))
    monkeypatch.setenv("HX_OPINIONS_ROOT", str(opinions_root))
    with mock.patch.object(serve_mod, "serve", fake_serve):
        assert serve_mod.main([]) == 0
    assert Path(captured["spar_root"]) == spar_root
    assert Path(captured["opinions_root"]) == opinions_root

    from hx import __main__ as cli
    from hx import board as board_mod

    seen: list[list[str]] = []
    with mock.patch.object(board_mod, "main", side_effect=lambda argv: seen.append(argv) or 0):
        assert cli.main(
            ["board", "--spar-root", str(spar_root), "--opinions-root", str(opinions_root)]
        ) == 0
    assert "--spar-root" in seen[0] and str(spar_root) in seen[0]
    assert "--opinions-root" in seen[0] and str(opinions_root) in seen[0]

    starts: list[list[str]] = []
    results = iter([False, True])
    with mock.patch.object(board_mod.time, "sleep", lambda s: None):
        url, started = board_mod.ensure_server(
            4190,
            start=starts.append,
            probe=lambda u: next(results),
            sleep=lambda s: None,
            spar_root=spar_root,
            opinions_root=opinions_root,
        )
    assert url == "http://127.0.0.1:4190/" and started
    argv = starts[0]
    assert "--spar-root" in argv and str(spar_root) in argv
    assert "--opinions-root" in argv and str(opinions_root) in argv


def test_manifest_file_and_content_hash_are_part_of_revision(tmp_path: Path) -> None:
    spars = get_spars()
    root = tmp_path / "spar-root"
    write_synthetic_site(root)
    first = spars.build_manifest(root, review_id=REVIEW)
    p1 = next(p for p in first["pages"] if p["page_id"] == "idea-1-idea")
    assert p1["file"] == "idea-1-idea.html"
    file_text = (root / "idea-1-idea.html").read_text(encoding="utf-8")
    (root / "idea-1-idea.html").write_text(file_text.replace("Prepared from project notes only.", "Extra footnote."), encoding="utf-8")
    second = spars.build_manifest(root, review_id=REVIEW)
    p2 = next(p for p in second["pages"] if p["page_id"] == "idea-1-idea")
    assert p2["content_sha256"] != p1["content_sha256"]
    assert p2["revision"] != p1["revision"]
    assert p2["question"] == p1["question"] and p2["options"] == p1["options"]

@pytest.mark.parametrize('fault', ['changed', 'missing', 'unreadable', 'unconfigured'])
def test_registered_spar_save_requires_current_source(tmp_path, monkeypatch, fault):
    root = tmp_path / 'spar-root'
    write_synthetic_site(root)
    _, store, manifest = build_and_store(root, tmp_path / 'opinions')
    page = next(p for p in manifest['pages'] if p['page_id'] == 'idea-1-idea')
    source = root / page['file']
    with scratch_board(store, root) as port:
        assert request(port, 'GET', f'/spar/{REVIEW}/idea-1-idea')[0] == 200
        assert post_pick(port, REVIEW, page['page_id'], page['revision'], 'a')[0] == 303
    before = store.picks_path(REVIEW).read_bytes()
    if fault == 'changed':
        source.write_bytes(source.read_bytes() + b'<!-- changed -->')
    elif fault == 'missing':
        source.unlink()
    elif fault == 'unreadable':
        original = Path.read_bytes
        def fail_read(path):
            if path == source:
                raise PermissionError('synthetic unavailable')
            return original(path)
        monkeypatch.setattr(Path, 'read_bytes', fail_read)
    with scratch_board(store, None if fault == 'unconfigured' else root) as port:
        assert request(port, 'GET', f'/spar/{REVIEW}/idea-1-idea')[0] != 200
        assert post_pick(port, REVIEW, page['page_id'], page['revision'], 'b')[0] in (409, 503)
    assert store.picks_path(REVIEW).read_bytes() == before


def test_default_board_start_registers_spars_under_installed_isolation(tmp_path, monkeypatch):
    import subprocess
    from hx import board as board_mod
    home = tmp_path / 'home'
    projects = home / 'Documents' / 'Projects'
    spar_root = projects / '.spars' / '2026-12-19'
    opinions_root = projects / 'herdr-orchestration' / '.hx' / 'spar-opinions'
    write_synthetic_site(spar_root)
    monkeypatch.setattr(Path, 'home', lambda: home)
    monkeypatch.setattr(board_mod, 'serve_script', lambda: ROOT / 'tools' / 'teamboard' / 'serve.py')
    for key in ('HX_SPAR_ROOT', 'HX_SPARS_ROOT', 'HX_OPINIONS_ROOT', 'HX_OPINION_STORE_ROOT'):
        monkeypatch.delenv(key, raising=False)
    starts = []
    code = """
import runpy, sys
ns = runpy.run_path(sys.argv[1])
main = ns['main']
called = []
main.__globals__['serve'] = lambda **kwargs: called.append(kwargs)
assert main(sys.argv[2:]) == 0
assert len(called) == 1
kwargs = called[0]
store = ns['opinions'].OpinionStore(kwargs['opinions_root'])
manifest = store.load_manifest('spars-2026-12-19')
assert {p['page_id'] for p in manifest['pages']} == {'idea-1-idea', 'product-1-product', 'setup-1-setup'}
page = next(p for p in manifest['pages'] if p['page_id'] == 'idea-1-idea')
if store.get_pick('spars-2026-12-19', page['page_id']) is None:
    store.save_pick('spars-2026-12-19', page['page_id'], page['revision'], 'a', spar_root=kwargs['spar_root'])
"""
    def fake_start(argv):
        starts.append(argv)
        assert argv[:3] == ['python', '-I', '-B']
        assert argv[argv.index('--spar-root') + 1] == str(spar_root)
        assert argv[argv.index('--opinions-root') + 1] == str(opinions_root)
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code, *argv[3:]], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    for _ in range(2):
        probes = iter([False, True])
        assert board_mod.ensure_server(4191, start=fake_start, probe=lambda _: next(probes)) == ('http://127.0.0.1:4191/', True)
        pick_file = opinions_root / 'spars-2026-12-19' / 'picks.json'
        if _ == 0:
            saved = pick_file.read_bytes()
        else:
            assert pick_file.read_bytes() == saved
    assert board_mod.ensure_server(4191, start=fake_start, probe=lambda _: True)[1] is False
    assert len(starts) == 2
    assert pick_file.read_bytes() == saved


def test_default_board_registration_does_not_override_explicit_or_environment_roots(tmp_path, monkeypatch):
    from hx import board as board_mod
    home = tmp_path / 'home'
    default = home / 'Documents' / 'Projects' / '.spars' / '2026-12-19'
    write_synthetic_site(default)
    monkeypatch.setattr(Path, 'home', lambda: home)
    for key in ('HX_SPAR_ROOT', 'HX_SPARS_ROOT', 'HX_OPINIONS_ROOT', 'HX_OPINION_STORE_ROOT'):
        monkeypatch.delenv(key, raising=False)
    explicit_spar = tmp_path / 'custom-spar'
    explicit_opinions = tmp_path / 'custom-opinions'
    starts = []
    probes = iter([False, True])
    board_mod.ensure_server(4191, start=starts.append, probe=lambda _: next(probes),
                            spar_root=explicit_spar, opinions_root=explicit_opinions)
    assert '--register-spars' not in starts[-1]
    assert starts[-1][-4:] == ['--spar-root', str(explicit_spar), '--opinions-root', str(explicit_opinions)]
    monkeypatch.setenv('HX_SPARS_ROOT', str(explicit_spar))
    monkeypatch.setenv('HX_OPINION_STORE_ROOT', str(explicit_opinions))
    probes = iter([False, True])
    board_mod.ensure_server(4191, start=starts.append, probe=lambda _: next(probes))
    assert '--register-spars' not in starts[-1]
    assert '--spar-root' not in starts[-1] and '--opinions-root' not in starts[-1]
    assert not (home / 'Documents' / 'Projects' / 'herdr-orchestration' / '.hx').exists()
