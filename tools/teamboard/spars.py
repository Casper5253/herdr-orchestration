"""Serve registered static spar pages with the shared opinion client."""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import opinions

CLIENT_PATH = "/spar-client.js"
CLIENT_FILE = Path(__file__).with_name("spar-client.js")
CARD_FILES = ("cards.json", "cards-setup.json", "cards-ideas.json")
DEFAULT_REVIEW_ID = "spars-2026-12-19"
DEFAULT_TITLE = "Spar pages"
MAX_PAGE_BYTES = 2_097_152
_PAGE_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html$")
_CARD_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class SparError(opinions.OpinionError):
    status = 503
    code = "spar_invalid"


class SparStaleError(SparError):
    status = 409
    code = "spar_page_stale"


class SparNotFoundError(SparError):
    status = 404
    code = "spar_not_found"


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, set[str]]] = []
        self.questions: list[str] = []
        self.options: list[dict[str, str]] = []
        self._question_depth: int | None = None
        self._question_parts: list[str] | None = None
        self._option: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set(str(attr_map.get("class") or "").split())
        void = tag in _VOID_TAGS

        if self._option is not None:
            if not void:
                self._option["depth"] += 1
                if self._option["capture"] is None:
                    if tag in ("b", "strong"):
                        self._option["capture"] = "label"
                        self._option["capture_depth"] = self._option["depth"]
                    elif tag == "p":
                        self._option["capture"] = "detail"
                        self._option["capture_depth"] = self._option["depth"]
                    elif tag == "span" and not ({"key", "letter"} & classes):
                        self._option["capture"] = "detail"
                        self._option["capture_depth"] = self._option["depth"]
            if not void:
                self.stack.append((tag, classes))
            return

        if self._question_depth is not None:
            if not void:
                self._question_depth += 1
                self.stack.append((tag, classes))
            return

        is_option = False
        if "data-key" in attr_map:
            if tag == "div" and "option" in classes:
                is_option = True
            elif tag == "li" and any("answers" in parent_classes for _, parent_classes in self.stack):
                is_option = True
        if is_option:
            self._option = {
                "key": str(attr_map.get("data-key") or ""),
                "depth": 0 if void else 1,
                "label": [],
                "detail": [],
                "capture": None,
                "capture_depth": None,
            }
            if not void:
                self.stack.append((tag, classes))
            return

        if "question" in classes:
            self._question_depth = 0 if void else 1
            self._question_parts = []
        if not void:
            self.stack.append((tag, classes))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._question_depth is not None or self._option is not None:
            if tag in ("br",):
                return

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID_TAGS:
            return
        if self._option is not None:
            if self._option["capture_depth"] == self._option["depth"]:
                self._option["capture"] = None
                self._option["capture_depth"] = None
            self._option["depth"] -= 1
            if self.stack:
                self.stack.pop()
            if self._option["depth"] <= 0:
                self.options.append(
                    {
                        "key": self._option["key"],
                        "label": " ".join("".join(self._option["label"]).split()),
                        "detail": " ".join("".join(self._option["detail"]).split()),
                    }
                )
                self._option = None
            return
        if self._question_depth is not None:
            self._question_depth -= 1
            if self.stack:
                self.stack.pop()
            if self._question_depth <= 0:
                self.questions.append(" ".join("".join(self._question_parts or []).split()))
                self._question_depth = None
                self._question_parts = None
            return
        if self.stack:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self._option is not None:
            capture = self._option["capture"]
            if capture in ("label", "detail"):
                self._option[capture].append(data)
            return
        if self._question_depth is not None and self._question_parts is not None:
            self._question_parts.append(data)


def parse_page_document(text: str) -> dict[str, Any]:
    if not isinstance(text, str):
        raise SparError("Spar page must be text.")
    parser = _PageParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception as exc:
        raise SparError("Spar page could not be parsed.") from exc
    if len(parser.questions) != 1 or not parser.questions[0]:
        raise SparError("Spar page must contain exactly one question.")
    if not parser.options:
        raise SparError("Spar page must contain options.")
    return {"question": parser.questions[0], "options": parser.options}


def _validate_file_name(value: Any, field: str) -> str:
    if not isinstance(value, str) or ".." in value or not _PAGE_FILE_RE.fullmatch(value):
        raise SparError(f"{field} is invalid.")
    return value


def _validate_options(raw: Any, field: str) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise SparError(f"{field} must be a non-empty list.")
    options: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise SparError(f"{field}[{index}] must be an object.")
        key = item.get("key")
        if not isinstance(key, str) or not opinions._ID_RE.fullmatch(key):
            raise SparError(f"{field}[{index}].key is invalid.")
        if key in seen:
            raise SparError(f"{field}[{index}].key is duplicated.")
        seen.add(key)
        label = item.get("label")
        detail = item.get("detail")
        if not isinstance(label, str) or not label.strip() or not isinstance(detail, str) or not detail.strip():
            raise SparError(f"{field}[{index}] needs a label and detail.")
        options.append({"key": key, "label": label, "detail": detail})
    if options[-1]["key"] != "other":
        raise SparError(f"{field} must end with the other option.")
    return options


def _validate_card(raw: Any, source: str, index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise SparError(f"{source}[{index}] must be an object.")
    file_value = _validate_file_name(raw.get("file"), f"{source}[{index}].file")
    topic = raw.get("topic")
    question = raw.get("question")
    if not isinstance(topic, str) or not topic.strip() or not isinstance(question, str) or not question.strip():
        raise SparError(f"{source}[{index}] needs a topic and question.")
    options = _validate_options(raw.get("options"), f"{source}[{index}].options")
    return {"file": file_value, "topic": topic, "question": question, "options": options}


def _safe_read(root: Path, name: str, *, missing_error: type[opinions.OpinionError] = SparError) -> bytes:
    candidate = root / name
    if candidate.is_symlink():
        raise opinions.ForbiddenError("Path escapes the spar root.")
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise SparError("Spar storage is unavailable.") from exc
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise opinions.ForbiddenError("Path escapes the spar root.") from exc
    if not candidate.exists():
        raise missing_error("Spar page not found.")
    if not candidate.is_file():
        raise SparError("Spar page is not a file.")
    try:
        return candidate.read_bytes()
    except OSError as exc:
        raise SparError("Spar storage is unavailable.") from exc


def build_manifest(
    spar_root: str | Path,
    review_id: str = DEFAULT_REVIEW_ID,
    *,
    card_files: Sequence[str] = CARD_FILES,
    title: str = DEFAULT_TITLE,
) -> dict[str, Any]:
    opinions.validate_review_id(review_id)
    root = Path(spar_root).expanduser().resolve()
    if not root.is_dir():
        raise SparError("Spar root is unavailable.")
    pages: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    seen_pages: set[str] = set()
    for card_file in card_files:
        if not isinstance(card_file, str) or ".." in card_file or not _CARD_FILE_RE.fullmatch(card_file):
            raise SparError("card manifest is invalid.")
        try:
            raw_cards = json.loads(_safe_read(root, card_file).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SparError(f"{card_file} is invalid JSON.") from exc
        if not isinstance(raw_cards, list):
            raise SparError(f"{card_file} must contain a list.")
        for index, raw_card in enumerate(raw_cards):
            card = _validate_card(raw_card, card_file, index)
            file_name = card["file"]
            if file_name in seen_files:
                raise SparError(f"Duplicate spar file: {file_name}.")
            seen_files.add(file_name)
            page_id = Path(file_name).stem
            opinions.validate_review_id(page_id)
            if page_id in seen_pages:
                raise SparError(f"Duplicate spar page id: {page_id}.")
            seen_pages.add(page_id)
            raw_page = _safe_read(root, file_name, missing_error=SparNotFoundError)
            if len(raw_page) > MAX_PAGE_BYTES:
                raise SparError("Spar page is too large.")
            try:
                page_text = raw_page.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SparError("Spar page must be UTF-8.") from exc
            parsed = parse_page_document(page_text)
            if parsed["question"] != card["question"]:
                raise SparError(f"{file_name} question does not match its card.")
            if parsed["options"] != card["options"]:
                raise SparError(f"{file_name} options do not match its card.")
            pages.append(
                {
                    "page_id": page_id,
                    "title": card["topic"],
                    "question": parsed["question"],
                    "claims": [],
                    "options": parsed["options"],
                    "file": file_name,
                    "content_sha256": hashlib.sha256(raw_page).hexdigest(),
                }
            )
    if not pages:
        raise SparError("No spar pages were found.")
    return opinions.normalize_manifest(
        {
            "schema": opinions.MANIFEST_SCHEMA,
            "review_id": review_id,
            "title": title,
            "pages": pages,
        }
    )


def write_manifest(
    spar_root: str | Path,
    opinions_root: str | Path,
    review_id: str = DEFAULT_REVIEW_ID,
    *,
    card_files: Sequence[str] = CARD_FILES,
    title: str = DEFAULT_TITLE,
) -> dict[str, Any]:
    manifest = build_manifest(spar_root, review_id, card_files=card_files, title=title)
    return opinions.OpinionStore(opinions_root).write_manifest(manifest)


def read_registered_page(spar_root: str | Path, page: Mapping[str, Any]) -> bytes:
    root = Path(spar_root).expanduser().resolve()
    if not root.is_dir():
        raise SparError("Spar root is unavailable.")
    file_name = _validate_file_name(page.get("file"), "page.file")
    expected = page.get("content_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise SparError("Spar page content hash is invalid.")
    data = _safe_read(root, file_name, missing_error=SparError)
    if len(data) > MAX_PAGE_BYTES:
        raise SparError("Spar page is too large.")
    if hashlib.sha256(data).hexdigest() != expected:
        raise SparStaleError("Spar page content changed; rebuild the manifest.")
    return data


def page_state(
    review_id: str,
    page: Mapping[str, Any],
    picks: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    saved_page: str | None = None,
) -> dict[str, Any]:
    option_keys = [option["key"] for option in page["options"]]
    record = (picks or {}).get(page["page_id"])
    current = None
    if isinstance(record, Mapping) and record.get("revision") == page["revision"] and record.get("pick") in option_keys:
        current = record
    stale = record is not None and current is None
    persisted = current is not None
    return {
        "review_id": review_id,
        "page_id": page["page_id"],
        "revision": page["revision"],
        "option_keys": option_keys,
        "persisted": persisted,
        "saved": bool(persisted and saved_page == page["page_id"]),
        "stale": stale,
        "pick": current.get("pick") if current else None,
        "other_text": current.get("other_text", "") if current else "",
        "saved_at": current.get("saved_at", "") if current else "",
    }


def render_page(page_html: str, state: Mapping[str, Any]) -> str:
    if "spar-opinion-state" in page_html:
        raise SparError("Spar page already contains injected state.")
    payload = html.escape(json.dumps(state, ensure_ascii=False, separators=(",", ":")), quote=False)
    injection = (
        f'<template id="spar-opinion-state">{payload}</template>\n'
        f'<script src="{CLIENT_PATH}" defer></script>\n'
    )
    matches = list(re.finditer(r"</body\s*>", page_html, re.I))
    if not matches:
        return page_html + injection
    index = matches[-1].start()
    return page_html[:index] + injection + page_html[index:]


def client_source() -> bytes:
    try:
        return CLIENT_FILE.read_bytes()
    except OSError as exc:
        raise SparError("Shared spar script is unavailable.") from exc


parse_page = parse_page_document
