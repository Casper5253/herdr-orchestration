"""Server-rendered opinion sheets and atomic pick storage for teamboard.

A review manifest lives at ``<root>/<review_id>/manifest.json``. Picks live at
``<root>/<review_id>/picks.json`` as one current record per page id.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MANIFEST_SCHEMA = "spar-opinion-manifest-v1"
PICKS_SCHEMA = "spar-opinion-v1"
RECORD_SCHEMA = PICKS_SCHEMA
MAX_MANIFEST_BYTES = 1_048_576
MAX_PICKS_BYTES = 1_048_576
MAX_BODY_BYTES = 16_384
MAX_OTHER_TEXT = 2_000
MAX_TITLE = 300
MAX_QUESTION = 2_000
MAX_CLAIM = 2_000
MAX_EVIDENCE = 2_000
MAX_LABEL = 500
MAX_DETAIL = 2_000
MAX_OPTION_COUNT = 20
MAX_CLAIM_COUNT = 20
MAX_PAGE_COUNT = 50

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SPAR_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.html$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ROOT_LOCKS: dict[str, threading.Lock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()


class OpinionError(Exception):
    status = 400
    code = "invalid"

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code


class InvalidIdError(OpinionError):
    status = 400
    code = "invalid_id"


class ManifestNotFoundError(OpinionError):
    status = 404
    code = "manifest_not_found"


class ManifestError(OpinionError):
    status = 503
    code = "manifest_invalid"


class StorageError(OpinionError):
    status = 503
    code = "storage_unavailable"


class InvalidSubmissionError(OpinionError):
    status = 400
    code = "invalid_submission"


class StaleRevisionError(OpinionError):
    status = 409
    code = "stale_revision"


class ForbiddenError(OpinionError):
    status = 403
    code = "forbidden"


def _validate_id(value: Any, what: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise InvalidIdError(f"Invalid {what}.")
    return value


validate_id = _validate_id


def validate_review_id(value: Any) -> str:
    review_id = _validate_id(value, "review_id")
    if (review_id != review_id.lower() or review_id.endswith(".")
            or re.fullmatch(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", review_id.split(".", 1)[0])):
        raise InvalidIdError("Invalid review_id.")
    return review_id


def _require_text(
    value: Any,
    field: str,
    *,
    allow_empty: bool = False,
    max_len: int,
    error_type: type[OpinionError] = ManifestError,
) -> str:
    if not isinstance(value, str):
        raise error_type(f"{field} must be text.")
    if not allow_empty and not value.strip():
        raise error_type(f"{field} must not be empty.")
    if len(value) > max_len:
        raise error_type(f"{field} is too long.")
    if any((ord(ch) < 32 and ch not in "\n\t\r") or ord(ch) == 127 for ch in value):
        raise error_type(f"{field} contains invalid characters.")
    return value


def _normalize_claims(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ManifestError("claims must be a list.")
    if len(raw) > MAX_CLAIM_COUNT:
        raise ManifestError("Too many claims.")
    claims: list[dict[str, str]] = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            claim_value: Any = item
            evidence_value: Any = ""
        elif isinstance(item, Mapping):
            claim_value = item.get("claim", item.get("text"))
            evidence_value = item.get("evidence", item.get("small_print", ""))
            if evidence_value is None:
                evidence_value = ""
        else:
            raise ManifestError(f"claims[{index}] must be an object or text.")
        claim = _require_text(claim_value, f"claims[{index}].claim", max_len=MAX_CLAIM)
        evidence = _require_text(evidence_value, f"claims[{index}].evidence", allow_empty=True, max_len=MAX_EVIDENCE)
        claims.append({"claim": claim, "evidence": evidence})
    return claims


def _normalize_options(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise ManifestError("options must be a non-empty list.")
    if len(raw) > MAX_OPTION_COUNT:
        raise ManifestError("Too many options.")
    options: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ManifestError(f"options[{index}] must be an object.")
        key = item.get("key")
        if not isinstance(key, str) or not _ID_RE.fullmatch(key):
            raise ManifestError(f"options[{index}].key is invalid.")
        if key in seen:
            raise ManifestError(f"Duplicate option key: {key}.")
        seen.add(key)
        label = _require_text(item.get("label"), f"options[{index}].label", max_len=MAX_LABEL)
        detail_value = item.get("detail", item.get("consequence"))
        detail = _require_text(detail_value, f"options[{index}].detail", max_len=MAX_DETAIL)
        options.append({"key": key, "label": label, "detail": detail})
    if "other" not in seen:
        raise ManifestError("options must include key 'other'.")
    return options


def page_revision(review_id: str, page: Mapping[str, Any]) -> str:
    payload = {
        "review_id": review_id,
        "page_id": page["page_id"],
        "title": page.get("title", ""),
        "question": page["question"],
        "claims": [
            {"claim": claim["claim"], "evidence": claim.get("evidence", "")}
            for claim in page.get("claims", [])
        ],
        "options": [
            {"key": option["key"], "label": option["label"], "detail": option["detail"]}
            for option in page.get("options", [])
        ],
    }
    for optional in ("file", "content_sha256"):
        if optional in page:
            payload[optional] = page[optional]
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def normalize_manifest(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ManifestError("Manifest must be an object.")
    schema = raw.get("schema", MANIFEST_SCHEMA)
    if schema != MANIFEST_SCHEMA:
        raise ManifestError("Unsupported manifest schema.")
    review_id = validate_review_id(raw.get("review_id"))
    review_title_value = raw.get("title", "")
    if review_title_value is None:
        review_title_value = ""
    review_title = _require_text(review_title_value, "title", allow_empty=True, max_len=MAX_TITLE)
    pages_raw = raw.get("pages")
    if pages_raw is None and "questions" in raw:
        pages_raw = raw.get("questions")
    if not isinstance(pages_raw, list) or not pages_raw:
        raise ManifestError("pages must be a non-empty list.")
    if len(pages_raw) > MAX_PAGE_COUNT:
        raise ManifestError("Too many pages in manifest.")
    pages: list[dict[str, Any]] = []
    seen_pages: set[str] = set()
    for index, item in enumerate(pages_raw):
        if not isinstance(item, Mapping):
            raise ManifestError(f"pages[{index}] must be an object.")
        page_id = item.get("page_id")
        if not isinstance(page_id, str) or not _ID_RE.fullmatch(page_id):
            raise ManifestError(f"pages[{index}].page_id is invalid.")
        if page_id in seen_pages:
            raise ManifestError(f"Duplicate page_id: {page_id}.")
        seen_pages.add(page_id)
        question_value = item.get("question")
        title_value = item.get("title", "")
        if question_value is None and title_value:
            question_value = title_value
        if title_value is None:
            title_value = ""
        question = _require_text(question_value, f"pages[{index}].question", max_len=MAX_QUESTION)
        if title_value == "":
            title_value = question
        page_title = _require_text(title_value, f"pages[{index}].title", allow_empty=True, max_len=MAX_TITLE)
        claims = _normalize_claims(item.get("claims"))
        options = _normalize_options(item.get("options"))
        page_core = {
            "page_id": page_id,
            "title": page_title,
            "question": question,
            "claims": claims,
            "options": options,
        }
        file_value = item.get("file")
        hash_value = item.get("content_sha256")
        if file_value is not None or hash_value is not None:
            if (
                not isinstance(file_value, str)
                or ".." in file_value
                or not _SPAR_FILE_RE.fullmatch(file_value)
            ):
                raise ManifestError(f"pages[{index}].file is invalid.")
            if not isinstance(hash_value, str) or not _SHA256_RE.fullmatch(hash_value):
                raise ManifestError(f"pages[{index}].content_sha256 is invalid.")
            page_core["file"] = file_value
            page_core["content_sha256"] = hash_value
        pages.append({**page_core, "revision": page_revision(review_id, page_core)})
    return {
        "schema": MANIFEST_SCHEMA,
        "review_id": review_id,
        "title": review_title,
        "pages": pages,
    }


def normalize_other_text(value: Any) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise InvalidSubmissionError("Other text must be text.")
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_OTHER_TEXT:
        raise InvalidSubmissionError("Other text is too long.")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127 for ch in text):
        raise InvalidSubmissionError("Other text contains invalid characters.")
    return text


def _root_lock(root: Path) -> threading.Lock:
    key = os.path.normcase(str(root))
    with _ROOT_LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _ROOT_LOCKS[key] = lock
        return lock


def _checked_path(root: Path, *parts: str) -> Path:
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ForbiddenError("Path escapes the opinion store.")
    try:
        resolved = current.resolve(strict=False)
    except OSError as exc:
        raise StorageError("Opinion storage is unavailable.") from exc
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ForbiddenError("Path escapes the opinion store.") from exc
    return current


def _atomic_write_json(path: Path, payload: Any, root: Path, max_bytes: int) -> None:
    relative = path.relative_to(root)
    parent = path.parent
    temp_path: Path | None = None
    try:
        _checked_path(root, *relative.parts)
        parent.mkdir(parents=True, exist_ok=True)
        _checked_path(root, *relative.parts)
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        if len(text.encode("utf-8")) > max_bytes:
            raise StorageError("Opinion storage size limit exceeded.")
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(parent),
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
    except OpinionError:
        raise
    except Exception as exc:
        raise StorageError("Opinion storage is unavailable.") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


class OpinionStore:
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).expanduser().resolve()
        self._lock = _root_lock(self.root)

    def review_dir(self, review_id: str) -> Path:
        validate_review_id(review_id)
        return _checked_path(self.root, review_id)

    def manifest_path(self, review_id: str) -> Path:
        validate_review_id(review_id)
        return _checked_path(self.root, review_id, "manifest.json")

    def picks_path(self, review_id: str) -> Path:
        validate_review_id(review_id)
        return _checked_path(self.root, review_id, "picks.json")

    def _ensure_review_dir(self, review_id: str) -> Path:
        path = self.review_dir(review_id)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if path.exists() and not path.is_dir():
                raise StorageError("Opinion storage is unavailable.")
            path.mkdir(parents=True, exist_ok=True)
        except OpinionError:
            raise
        except OSError as exc:
            raise StorageError("Opinion storage is unavailable.") from exc
        return _checked_path(self.root, review_id)

    def write_manifest(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        normalized = normalize_manifest(manifest)
        review_id = normalized["review_id"]
        with self._lock:
            path = self.manifest_path(review_id)
            self._ensure_review_dir(review_id)
            _atomic_write_json(path, normalized, self.root, MAX_MANIFEST_BYTES)
        return normalized

    def load_manifest(self, review_id: str) -> dict[str, Any]:
        path = self.manifest_path(review_id)
        if not path.exists():
            raise ManifestNotFoundError("Opinion review not found.")
        if not path.is_file():
            raise ManifestError("Opinion manifest is invalid.")
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise StorageError("Opinion storage is unavailable.") from exc
        if len(raw_bytes) > MAX_MANIFEST_BYTES:
            raise ManifestError("Opinion manifest is too large.")
        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ManifestError("Opinion manifest is invalid.") from exc
        try:
            normalized = normalize_manifest(raw)
        except InvalidIdError as exc:
            raise ManifestError("Opinion manifest has an invalid review_id.") from exc
        if normalized["review_id"] != review_id:
            raise ManifestError("Opinion manifest does not match this review.")
        return normalized

    def load_picks(self, review_id: str) -> dict[str, dict[str, Any]]:
        path = self.picks_path(review_id)
        if not path.exists():
            return {}
        if not path.is_file():
            raise StorageError("Opinion picks storage is unavailable.")
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise StorageError("Opinion picks storage is unavailable.") from exc
        if len(raw_bytes) > MAX_PICKS_BYTES:
            raise StorageError("Opinion picks storage is unavailable.")
        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StorageError("Opinion picks storage is unavailable.") from exc
        if not isinstance(raw, Mapping):
            raise StorageError("Opinion picks storage is unavailable.")
        picks: dict[str, dict[str, Any]] = {}
        for page_id, record in raw.items():
            if not isinstance(page_id, str) or not _ID_RE.fullmatch(page_id) or not isinstance(record, Mapping):
                raise StorageError("Opinion picks storage is unavailable.")
            if record.get("schema") != RECORD_SCHEMA:
                raise StorageError("Opinion picks storage is unavailable.")
            if record.get("review_id") != review_id or record.get("page_id") != page_id:
                raise StorageError("Opinion picks storage is unavailable.")
            revision = record.get("revision")
            pick = record.get("pick")
            other_text = record.get("other_text")
            saved_at = record.get("saved_at")
            if (
                not isinstance(revision, str)
                or not revision
                or not isinstance(pick, str)
                or not _ID_RE.fullmatch(pick)
                or not isinstance(other_text, str)
                or len(other_text) > MAX_OTHER_TEXT
                or not isinstance(saved_at, str)
                or not saved_at
            ):
                raise StorageError("Opinion picks storage is unavailable.")
            picks[page_id] = {
                "schema": RECORD_SCHEMA,
                "review_id": review_id,
                "page_id": page_id,
                "revision": revision,
                "pick": pick,
                "other_text": other_text,
                "saved_at": saved_at,
            }
        return picks

    def get_pick(self, review_id: str, page_id: str) -> dict[str, Any] | None:
        _validate_id(page_id, "page_id")
        return self.load_picks(review_id).get(page_id)

    def save_pick(
        self,
        review_id: str,
        page_id: str,
        revision: str,
        pick: str,
        other_text: str = "",
        *,
        spar_root: str | Path | None = None,
    ) -> dict[str, Any]:
        validate_review_id(review_id)
        _validate_id(page_id, "page_id")
        if not isinstance(revision, str) or not revision:
            raise InvalidSubmissionError("Missing question revision.")
        if not isinstance(pick, str) or not pick:
            raise InvalidSubmissionError("Pick one option.")
        text = normalize_other_text(other_text)
        with self._lock:
            manifest = self.load_manifest(review_id)
            page = next((item for item in manifest["pages"] if item["page_id"] == page_id), None)
            if page is None:
                raise InvalidSubmissionError("Unknown question.")
            if revision != page["revision"]:
                raise StaleRevisionError("This question changed. Repick to save a current answer.")
            option_keys = {item["key"] for item in page["options"]}
            if pick not in option_keys:
                raise InvalidSubmissionError("Pick one of this question's options.")
            if pick == "other" and not text:
                raise InvalidSubmissionError("Describe your other answer before saving.")
            picks = self.load_picks(review_id)
            record = {
                "schema": RECORD_SCHEMA,
                "review_id": review_id,
                "page_id": page_id,
                "revision": page["revision"],
                "pick": pick,
                "other_text": text,
                "saved_at": datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            }
            if "file" in page or "content_sha256" in page:
                from tools.teamboard import spars

                if spar_root is None:
                    raise spars.SparError("Spar root is unavailable.")
                spars.read_registered_page(spar_root, page)
            picks[page_id] = record
            self._ensure_review_dir(review_id)
            _atomic_write_json(self.picks_path(review_id), picks, self.root, MAX_PICKS_BYTES)
            return record


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


_SHEET_STYLE = """
*{box-sizing:border-box}
body{margin:0;padding:28px 24px 48px;background:#f4f1e9;color:#1b2530;font:16px/1.55 "Segoe UI Variable","Segoe UI",system-ui,sans-serif}
main{max-width:900px;margin:0 auto}
h1{font-size:26px;line-height:1.2;margin:0 0 6px}
.sub{color:#655f55;font-size:13px;margin:0 0 24px}
.banner{padding:10px 14px;border-radius:8px;margin:0 0 18px;border:1px solid #ded8cb;background:#fbf9f4}
.banner.success{background:#eaf5ee;border-color:#b8dfc5;color:#14532d}
.banner.error{background:#fdf1df;border-color:#f0c68a;color:#7c2d12}
.question{background:#fbf9f4;border:1px solid #ded8cb;border-radius:12px;padding:20px 22px;margin:0 0 20px}
.question h2{font-size:20px;line-height:1.3;margin:0 0 8px}
.question-text{font-size:16px;margin:0 0 14px}
.claims{margin:0 0 16px;padding:12px 14px;background:#f7f3eb;border-left:3px solid #c9c1b2;border-radius:4px}
.claims h3{font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:#655f55;margin:0 0 6px}
.claims ol{margin:0;padding-left:22px}
.claims li{margin:0 0 8px}
.claims small{display:block;color:#655f55;font-size:12.5px;margin-top:2px}
fieldset{border:0;padding:0;margin:0 0 14px;min-width:0}
legend{font-weight:650;margin:0 0 8px}
.option{display:block;border:1px solid #ded8cb;border-radius:8px;padding:10px 12px;margin:0 0 8px;background:#fff;cursor:pointer}
.option input{margin-right:8px}
.option-label{font-weight:650}
.option-detail{display:block;color:#4b5563;font-size:13.5px;margin-top:2px}
textarea{display:block;width:100%;max-width:100%;margin:6px 0 14px;padding:9px 10px;border:1px solid #c9c1b2;border-radius:7px;font:inherit;background:#fff;color:#1b2530}
button{font:inherit;font-weight:650;padding:9px 22px;border:1px solid #1b2530;border-radius:7px;background:#1b2530;color:#fff;cursor:pointer}
.status{margin:12px 0 0;font-size:13.5px;color:#14532d}
.warning{margin:12px 0 0;padding:10px 12px;border-radius:7px;background:#fdf1df;border:1px solid #f0c68a;color:#7c2d12;font-size:13.5px}
.error-page{background:#fbf9f4;border:1px solid #ded8cb;border-radius:12px;padding:22px}
"""


def render_sheet(
    manifest: Mapping[str, Any],
    picks: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    saved_page: str | None = None,
    error: str | None = None,
) -> str:
    normalized = normalize_manifest(manifest)
    review_id = normalized["review_id"]
    pick_map = picks or {}
    title = normalized["title"] or normalized["review_id"]
    parts: list[str] = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Opinion sheet — {_escape(title)}</title>",
        f"<style>{_SHEET_STYLE}</style>",
        "</head><body><main>",
        f"<h1>{_escape(title)}</h1>",
        f'<p class="sub">Review {_escape(review_id)}</p>',
    ]
    if error:
        message = error if error.lower().startswith("not saved") else f"Not saved: {error}"
        parts.append(f'<div class="banner error" role="alert">{_escape(message)}</div>')

    for page in normalized["pages"]:
        page_id = page["page_id"]
        page_title = page["title"] or page_id
        parts.append(f'<section class="question" id="question-{_escape(page_id)}">')
        parts.append(f"<h2>{_escape(page_title)}</h2>")
        if page["question"] != page_title:
            parts.append(f'<p class="question-text">{_escape(page["question"])}</p>')
        if page["claims"]:
            parts.append('<div class="claims"><h3>Claims</h3><ol>')
            for claim in page["claims"]:
                evidence = (
                    f"<small>{_escape(claim['evidence'])}</small>"
                    if claim.get("evidence")
                    else ""
                )
                parts.append(f"<li>{_escape(claim['claim'])}{evidence}</li>")
            parts.append("</ol></div>")
        record = pick_map.get(page_id)
        current = record if isinstance(record, Mapping) and record.get("revision") == page["revision"] else None
        stale = record is not None and current is None
        if current and current.get("pick") not in {option["key"] for option in page["options"]}:
            current = None
            stale = True
        if current and saved_page == page_id and not error:
            parts.append('<div class="banner success" role="status">Saved.</div>')
        action = f"/opinions/{_escape(review_id)}"
        parts.append(f'<form method="post" action="{action}">')
        parts.append(f'<input type="hidden" name="review_id" value="{_escape(review_id)}">')
        parts.append(f'<input type="hidden" name="page_id" value="{_escape(page_id)}">')
        parts.append(f'<input type="hidden" name="revision" value="{_escape(page["revision"])}">')
        parts.append('<fieldset><legend>Pick one</legend>')
        selected_pick = current.get("pick") if current else None
        for index, option in enumerate(page["options"]):
            checked = " checked" if selected_pick == option["key"] else ""
            input_id = f"pick-{page_id}-{index}"
            parts.append(
                f'<label class="option" for="{_escape(input_id)}">'
                f'<input type="radio" id="{_escape(input_id)}" name="pick" value="{_escape(option["key"])}" required{checked}>'
                f'<span class="option-label">{_escape(option["label"])}</span>'
                f'<span class="option-detail">{_escape(option["detail"])}</span>'
                "</label>"
            )
        parts.append("</fieldset>")
        textarea_id = f"other-{page_id}"
        other_value = current.get("other_text", "") if current else ""
        parts.append(f'<label for="{_escape(textarea_id)}">Other text (optional)</label>')
        parts.append(
            f'<textarea id="{_escape(textarea_id)}" name="other_text" maxlength="{MAX_OTHER_TEXT}" rows="3">'
            f"{_escape(other_value)}</textarea>"
        )
        parts.append('<button type="submit">Save</button>')
        parts.append("</form>")
        if current:
            chosen_label = next(
                (option["label"] for option in page["options"] if option["key"] == current.get("pick")),
                current.get("pick", ""),
            )
            parts.append(
                f'<p class="status">Saved: {_escape(chosen_label)} at {_escape(current.get("saved_at", ""))}</p>'
            )
        elif stale:
            parts.append(
                '<p class="warning" role="status">This question changed since your earlier pick. Repick to save a current answer.</p>'
            )
        parts.append("</section>")
    parts.append("</main></body></html>")
    return "\n".join(parts)


def render_error_page(title: str, message: str, *, status: int | None = None) -> str:
    status_line = f'<p class="sub">HTTP {status}</p>' if status else ""
    return "\n".join(
        [
            "<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width,initial-scale=1">',
            f"<title>{_escape(title)}</title>",
            f"<style>{_SHEET_STYLE}</style>",
            "</head><body><main>",
            f'<div class="error-page"><h1>{_escape(title)}</h1>{status_line}<p>{_escape(message)}</p></div>',
            "</main></body></html>",
        ]
    )
