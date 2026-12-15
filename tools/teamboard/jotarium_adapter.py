"""Read-only Jotarium lookup for the team board.

The adapter is the only place that knows the Jotarium read API.  Off mode does
no I/O.  Live mode uses the same local query endpoint and environment token as
the Jotarium MCP server and its CLI client, and only the read queries
`listItems` and `getItem`; it never calls `/api/commands` or reads token files.
Tests use the fixture mode, which serves the same query shapes from JSON.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_URL = "http://127.0.0.1:4180"
TOKEN_ENVS = (
    "JOTARIUM_TOKEN",
    "QUESTLOG_TOKEN_CLAUDE",
    "QUESTLOG_TOKEN_CODEX",
    "QUESTLOG_TOKEN_OPENCODE",
    "QUESTLOG_TOKEN_DEVIN",
)
READ_QUERIES = frozenset({"listItems", "getItem"})
TIMEOUT_SECONDS = 10.0
MAX_PAGES = 200


class JotariumAdapterError(RuntimeError):
    pass


def default_url() -> str:
    raw = os.environ.get("JOTARIUM_URL") or os.environ.get("QUESTLOG_URL") or DEFAULT_URL
    value = raw.rstrip("/")
    if not value.startswith(("http://", "https://")):
        raise JotariumAdapterError("Jotarium URL must start with http:// or https://")
    return value


def token_from_env() -> str:
    for name in TOKEN_ENVS:
        value = os.environ.get(name)
        if value:
            return value
    raise JotariumAdapterError(
        "No Jotarium token in the environment. Set JOTARIUM_TOKEN or a QUESTLOG_TOKEN_* variable."
    )


class HttpQuery:
    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self._token = token

    def __call__(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if name not in READ_QUERIES:
            raise JotariumAdapterError(f"refusing non-read Jotarium query {name}")
        request = urllib.request.Request(
            f"{self.url}/api/queries/{name}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "authorization": f"Bearer {self._token}",
                "content-type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise JotariumAdapterError(f"Jotarium query {name} failed") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise JotariumAdapterError(f"Jotarium query {name} is not reachable") from exc
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise JotariumAdapterError(f"Jotarium query {name} returned invalid JSON") from exc
        if not isinstance(body, dict) or body.get("ok") is not True:
            raise JotariumAdapterError(f"Jotarium query {name} was refused")
        data = body.get("data")
        if not isinstance(data, dict):
            raise JotariumAdapterError(f"Jotarium query {name} returned no data object")
        return data


class FixtureQuery:
    def __init__(self, source: Path | str | dict[str, Any]) -> None:
        if isinstance(source, dict):
            data = source
        else:
            data = json.loads(Path(source).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise JotariumAdapterError("fixture must be a JSON object")
        self.pages = data.get("list_items_pages")
        self.get_items = data.get("get_items")
        if not isinstance(self.pages, list) or not isinstance(self.get_items, dict):
            raise JotariumAdapterError("fixture needs list_items_pages and get_items")
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if name not in READ_QUERIES:
            raise JotariumAdapterError(f"refusing non-read Jotarium query {name}")
        self.calls.append((name, payload))
        if name == "listItems":
            cursor = payload.get("cursor")
            if cursor is None:
                index = 0
            else:
                if not isinstance(cursor, str) or not cursor.startswith("page-"):
                    raise JotariumAdapterError("fixture got an unknown cursor")
                try:
                    index = int(cursor.split("-", 1)[1])
                except ValueError as exc:
                    raise JotariumAdapterError("fixture got a bad cursor") from exc
            if index < 0 or index >= len(self.pages):
                raise JotariumAdapterError("fixture page is out of range")
            page = self.pages[index]
            next_cursor = f"page-{index + 1}" if index + 1 < len(self.pages) else None
            return {"items": page.get("items", []), "nextCursor": next_cursor}
        ref = str(payload.get("ref") or "").upper()
        detail = self.get_items.get(ref)
        if detail is None:
            raise JotariumAdapterError(f"fixture has no item {ref}")
        if not isinstance(detail, dict):
            raise JotariumAdapterError(f"fixture item {ref} is malformed")
        return detail


class JotariumAdapter:
    def __init__(self, query: Callable[[str, dict[str, Any]], dict[str, Any]] | None, mode: str) -> None:
        self._query = query
        self.mode = mode
        self._summaries: dict[str, dict[str, Any]] | None = None
        self._details: dict[str, dict[str, Any]] = {}

    @classmethod
    def off(cls) -> "JotariumAdapter":
        return cls(None, "off")

    @classmethod
    def live(cls, url: str | None = None, token: str | None = None) -> "JotariumAdapter":
        resolved_token = token if token is not None else token_from_env()
        return cls(HttpQuery(url or default_url(), resolved_token), "live")

    @classmethod
    def fixture(cls, source: Path | str | dict[str, Any]) -> "JotariumAdapter":
        return cls(FixtureQuery(source), "fixture")

    def _load_summaries(self) -> dict[str, dict[str, Any]]:
        if self._summaries is not None:
            return self._summaries
        assert self._query is not None
        summaries: dict[str, dict[str, Any]] = {}
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            payload: dict[str, Any] = {"limit": 50}
            if cursor:
                payload["cursor"] = cursor
            data = self._query("listItems", payload)
            items = data.get("items")
            if not isinstance(items, list):
                raise JotariumAdapterError("Jotarium listItems returned a malformed items list")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("ref"), str):
                    summaries[item["ref"].upper()] = item
            next_cursor = data.get("nextCursor")
            if not next_cursor:
                self._summaries = summaries
                return summaries
            if not isinstance(next_cursor, str):
                raise JotariumAdapterError("Jotarium listItems returned an invalid cursor")
            cursor = next_cursor
        raise JotariumAdapterError(f"Jotarium listItems exceeded {MAX_PAGES} pages")

    def _detail(self, ref: str) -> dict[str, Any]:
        if ref in self._details:
            return self._details[ref]
        assert self._query is not None
        data = self._query("getItem", {"ref": ref, "include": ["comments"]})
        if not isinstance(data, dict):
            raise JotariumAdapterError(f"Jotarium getItem {ref} returned no data")
        self._details[ref] = data
        return data

    def card(self, ref: str) -> dict[str, Any] | None:
        if self._query is None:
            return None
        key = ref.strip().upper()
        if not key:
            return None
        summaries = self._load_summaries()
        summary = summaries.get(key)
        if not isinstance(summary, dict):
            return None
        title = summary.get("title") if isinstance(summary.get("title"), str) else None
        path = summary.get("path") if isinstance(summary.get("path"), list) else []
        parent_chain = []
        for entry in path:
            if not isinstance(entry, dict) or not isinstance(entry.get("ref"), str):
                continue
            parent_chain.append({
                "ref": entry["ref"],
                "kind": str(entry.get("kind") or ""),
                "title": str(entry.get("title") or ""),
            })
        return {"ref": key, "title": title, "parent_chain": parent_chain}

    def lookup(self, ref: str) -> dict[str, Any] | None:
        if self._query is None:
            return None
        key = ref.strip().upper()
        if not key:
            return None
        summaries = self._load_summaries()
        summary = summaries.get(key)
        detail = self._detail(key)
        item = detail.get("item") if isinstance(detail.get("item"), dict) else {}
        title = item.get("title") if isinstance(item.get("title"), str) else None
        if not title and isinstance(summary, dict) and isinstance(summary.get("title"), str):
            title = summary["title"]
        path = []
        if isinstance(summary, dict) and isinstance(summary.get("path"), list):
            path = summary["path"]
        elif isinstance(item.get("path"), list):
            path = item["path"]
        parent_chain = []
        for entry in path:
            if not isinstance(entry, dict) or not isinstance(entry.get("ref"), str):
                continue
            parent_chain.append({
                "ref": entry["ref"],
                "kind": str(entry.get("kind") or ""),
                "title": str(entry.get("title") or ""),
            })
        blockers = item.get("blockers") if isinstance(item.get("blockers"), dict) else {}
        open_blocker = blockers.get("open")
        waiting: list[dict[str, Any]] = []
        if isinstance(open_blocker, dict):
            request = open_blocker.get("request")
            request = request if isinstance(request, dict) else {}
            question = (
                request.get("question")
                or request.get("where")
                or request.get("doneWhen")
                or ""
            )
            waiting.append({
                "kind": str(request.get("kind") or "request"),
                "question": str(question),
                "revision": open_blocker.get("revision"),
                "opened_at": open_blocker.get("openedAt"),
            })
        comments: list[dict[str, Any]] = []
        for raw_comment in detail.get("comments") or []:
            if not isinstance(raw_comment, dict) or not isinstance(raw_comment.get("body"), str):
                continue
            comments.append({
                "author": str(raw_comment.get("author") or ""),
                "kind": str(raw_comment.get("kind") or "note"),
                "body": raw_comment["body"],
                "created_at": raw_comment.get("createdAt") or raw_comment.get("created_at"),
            })
        closing = None
        if comments:
            agent_comments = [c for c in comments if c["author"].startswith("agent:")]
            pool = agent_comments or comments
            closing = max(pool, key=lambda c: str(c.get("created_at") or ""))
        completion = item.get("completion") if isinstance(item.get("completion"), dict) else {}
        return {
            "ref": key,
            "title": title,
            "parent_chain": parent_chain,
            "blockers_waiting_on_creator": waiting,
            "status": item.get("status") if isinstance(item.get("status"), str) else None,
            "updated_at": item.get("updatedAt") or item.get("updated_at"),
            "completed_at": completion.get("completedAt") if isinstance(completion, dict) else None,
            "comments": comments,
            "closing_comment": closing,
        }
