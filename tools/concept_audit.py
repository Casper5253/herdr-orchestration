"""Score a repo against the machine-checkable concept cards.

Stdlib only. Run isolated so nothing leaks into the scan:

    python -I tools/concept_audit.py --out .hx/audit/2026-12-05/concepts-self <repo>...

The domain is a registry of Check records over a RepoView. A file-scoped check
iterates the view; a repo-scoped check aggregates across files. Adding a check
means adding one Check entry to REGISTRY.

Each check returns either a list[Finding] or (total_count, top_findings) when it
caps the report. The harness sets count from the return value, sorts the
findings deterministically and keeps the first five as examples, so the scan is
independent of file order.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import html
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence

SKIP_DIRS = {
    "node_modules",
    ".git",
    ".hx",
    "dist",
    "build",
    ".venv",
    "venv",
    "__pycache__",
    ".artifacts",
    "coverage",
    "vendor",
    "vendored",
    "third_party",
    "third-party",
    "Pods",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".turbo",
    ".cache",
    ".parcel-cache",
    ".output",
    "out",
    ".pytest_cache",
    ".pytest-temp",
    ".pytest-tmp",
    "pytest-temp",
    "pytest-tmp",
    ".mypy_cache",
    ".ruff_cache",
    "data",
    "runs",
    "outputs",
    "output",
    "review",
    "handoff",
    "site-live",
}

SKIP_PREFIXES = (
    "archive",
    "old-worktrees",
    "worktrees",
    "legacy",
    "extern",
    "vendor",
    "third_party",
    ".audit",
    ".local-evidence",
    "node_modules",
    "dist",
    "build",
    ".artifacts",
)

MINIFIABLE_KINDS = {"css", "scss", "js", "mjs", "cjs"}

TEXT_EXTS = {
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".html",
    ".htm",
    ".vue",
    ".svelte",
    ".json",
    ".toml",
    ".yml",
    ".yaml",
    ".sh",
    ".ps1",
}

EXT_KIND = {
    ".py": "py",
    ".js": "js",
    ".jsx": "jsx",
    ".mjs": "js",
    ".cjs": "js",
    ".ts": "ts",
    ".tsx": "tsx",
    ".css": "css",
    ".scss": "scss",
    ".sass": "scss",
    ".less": "css",
    ".html": "html",
    ".htm": "html",
    ".vue": "vue",
    ".svelte": "svelte",
    ".json": "json",
    ".toml": "toml",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".sh": "sh",
    ".ps1": "ps1",
}

TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)(?:/|$)"
    r"|(?:^|/)(?:test_.*\.py|.*_test\.py|conftest\.py)"
    r"|(?:^|/).*\.(?:test|spec)\.(?:js|jsx|ts|tsx|mjs|cjs)$",
    re.IGNORECASE,
)

MAX_FILE_BYTES = 2_000_000
MAX_LINE_CHARS = 500


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------


@dataclass
class Finding:
    file: str
    line: int
    detail: str
    sort_key: tuple = ()


@dataclass
class FileInfo:
    path: Path
    rel: str
    text: str
    kind: str
    is_test: bool
    ast_tree: object = None
    ast_done: bool = False
    masked: str = ""
    mask_done: bool = False
    js_spans: object = None


@dataclass
class RepoView:
    name: str
    root: Path
    files: list[FileInfo]
    lines_by_kind: dict[str, int]


@dataclass
class Check:
    id: str
    concept: str
    description: str
    run: Callable[[RepoView], list[Finding] | tuple[int, list[Finding]]]
    signal: str = "score"


# --------------------------------------------------------------------------
# Small utilities
# --------------------------------------------------------------------------


class LineIndex:
    def __init__(self, text: str) -> None:
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)

    def lineno(self, pos: int) -> int:
        return bisect.bisect_right(self.starts, pos)


def _is_minified(text: str) -> bool:
    lines = text.splitlines()
    if not lines:
        return False
    longest = max(len(line) for line in lines)
    if longest < 1000 or longest < 0.8 * len(text):
        return False
    return not any(line[:1].isspace() for line in lines if line.strip())


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    text = raw.decode("utf-8", errors="replace")
    if _kind(path) in MINIFIABLE_KINDS and _is_minified(text):
        return None
    return text


def _kind(path: Path) -> str:
    return EXT_KIND.get(path.suffix.lower(), "other")


def _is_test_path(rel: str) -> bool:
    return bool(TEST_PATH_RE.search(rel))


_CONFIG_JSON_RE = re.compile(
    r"(?:^|/)(?:package\.json|package-lock\.json|tsconfig(?:\.[\w.-]+)?\.json|jsconfig\.json"
    r"|jest\.config\.json|vitest\.config\.json|vercel\.json|now\.json|composer\.json"
    r"|manifest\.json|app\.json|angular\.json|[\w.-]+\.config\.json)$",
    re.IGNORECASE,
)


def _skip_dir_name(name: str) -> bool:
    low = name.lower()
    return low in SKIP_DIRS or low.startswith(SKIP_PREFIXES)


def _is_git_root(root: Path) -> bool:
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if res.returncode != 0:
        return False
    try:
        return os.path.normcase(os.path.realpath(res.stdout.strip())) == os.path.normcase(os.path.realpath(root))
    except OSError:
        return False


def _git_ls_files(root: Path) -> list[str]:
    try:
        res = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0:
        return []
    return [x.decode("utf-8", "surrogateescape") for x in res.stdout.split(b"\x00") if x]


def _skipped_prefix(parts: list[str]) -> str | None:
    for i, seg in enumerate(parts[:-1]):
        low = seg.lower()
        if _skip_dir_name(seg):
            return "/".join(parts[: i + 1])
        if low in {"raw", "downloads", "download"} and i > 0 and parts[i - 1].lower() == "data":
            return "/".join(parts[: i + 1])
        if low == "tools" and i > 0 and parts[i - 1].lower() == "work":
            return "/".join(parts[: i + 1])
    return None


def _nested_repo_prefix(root: Path, parts: list[str], cache: dict[str, bool]) -> str | None:
    for i in range(1, len(parts)):
        prefix = "/".join(parts[:i])
        if prefix not in cache:
            cache[prefix] = (root / prefix / ".git").exists()
        if cache[prefix]:
            return prefix
    return None


def _collect_git_paths(root: Path) -> tuple[list[Path], int]:
    paths: list[Path] = []
    skipped: set[str] = set()
    nested_cache: dict[str, bool] = {}
    for rel in _git_ls_files(root):
        parts = rel.split("/")
        prefix = _skipped_prefix(parts)
        if prefix:
            skipped.add(prefix)
            continue
        nested = _nested_repo_prefix(root, parts, nested_cache)
        if nested:
            skipped.add(nested)
            continue
        name = parts[-1]
        suffix = os.path.splitext(name)[1].lower()
        if suffix not in TEXT_EXTS:
            continue
        if suffix == ".json" and not _CONFIG_JSON_RE.search(rel):
            continue
        if _LOCKFILE_RE.search(name):
            continue
        if rel.startswith("tests/fixtures/concept_audit/"):
            continue
        paths.append(root / rel)
    return paths, len(skipped)


def _collect_disk_paths(root: Path) -> tuple[list[Path], int]:
    paths: list[Path] = []
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(root):
        keep: list[str] = []
        for name in sorted(dirnames):
            full = Path(dirpath) / name
            if _skip_dir_name(name):
                skipped += 1
                continue
            if name.lower() in {"raw", "downloads", "download"} and Path(dirpath).name.lower() == "data":
                skipped += 1
                continue
            if name.lower() == "tools" and Path(dirpath).name.lower() == "work":
                skipped += 1
                continue
            try:
                if (full / ".git").exists():
                    skipped += 1
                    continue
            except OSError:
                pass
            keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            path = Path(dirpath) / name
            suffix = path.suffix.lower()
            if suffix not in TEXT_EXTS:
                continue
            if suffix == ".json" and not _CONFIG_JSON_RE.search(path.as_posix()):
                continue
            if _LOCKFILE_RE.search(path.name):
                continue
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                rel = path.as_posix()
            if rel.startswith("tests/fixtures/concept_audit/"):
                continue
            paths.append(path)
    return paths, skipped


def _collect_paths_report(root: Path) -> tuple[list[Path], int]:
    if _is_git_root(root):
        return _collect_git_paths(root)
    return _collect_disk_paths(root)


def _collect_paths(root: Path) -> list[Path]:
    return _collect_paths_report(root)[0]


def _load_view(name: str, root: Path, paths: Sequence[Path]) -> RepoView:
    files: list[FileInfo] = []
    lines_by_kind: dict[str, int] = {}
    for path in paths:
        text = _read_text(path)
        if text is None:
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = path.as_posix()
        kind = _kind(path)
        files.append(FileInfo(path=path, rel=rel, text=text, kind=kind, is_test=_is_test_path(rel)))
        lines_by_kind[kind] = lines_by_kind.get(kind, 0) + text.count("\n") + 1
    lines_by_kind["total"] = sum(v for k, v in lines_by_kind.items() if k != "total")
    return RepoView(name=name, root=root, files=files, lines_by_kind=lines_by_kind)


def _files(view: RepoView, kinds: Iterable[str]) -> Iterable[FileInfo]:
    wanted = set(kinds)
    return (f for f in view.files if f.kind in wanted)


def _masked_text(info: FileInfo) -> str:
    if not info.mask_done:
        info.mask_done = True
        if info.kind == "py":
            info.masked = _mask_python(info.text)
        elif info.kind in {"js", "ts", "jsx", "tsx", "mjs", "cjs", "vue", "svelte"}:
            info.masked, info.js_spans = _scan_js(info.text)
        else:
            info.masked = info.text
    return info.masked


def _ast_of(info: FileInfo) -> ast.AST | None:
    if not info.ast_done:
        info.ast_done = True
        if info.kind == "py":
            try:
                info.ast_tree = ast.parse(info.text)
            except SyntaxError:
                info.ast_tree = None
    return info.ast_tree  # type: ignore[return-value]


def _css_segments(info: FileInfo) -> list[tuple[int, str]]:
    """Return (line_offset, css_text) segments for a file."""
    if info.kind in {"css", "scss"}:
        return [(1, info.text)]
    if info.kind not in {"html", "htm", "vue", "svelte"}:
        return []
    segments: list[tuple[int, str]] = []
    for match in re.finditer(r"<style\b[^>]*>(.*?)</style\s*>", info.text, re.IGNORECASE | re.DOTALL):
        start = match.start(1)
        offset = LineIndex(info.text).lineno(start)
        segments.append((offset, match.group(1)))
    return segments


# --------------------------------------------------------------------------
# Colour maths
# --------------------------------------------------------------------------

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b")
_RGB_RE = re.compile(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)\s*(?:,\s*([0-9.]+)\s*)?\)")
_HSL_RE = re.compile(r"hsla?\(\s*([0-9.]+)(?:deg)?\s*,\s*([0-9.]+)%\s*,\s*([0-9.]+)%\s*(?:,\s*([0-9.]+)\s*)?\)")


def _hex_to_rgb(value: str) -> tuple[int, int, int, float] | None:
    h = value.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) == 4:
        h = "".join(ch * 2 for ch in h)
    if len(h) == 8:
        alpha = int(h[6:8], 16) / 255
        h = h[:6]
    else:
        alpha = 1.0
    if len(h) != 6:
        return None
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha
    except ValueError:
        return None


def _rgb_to_hsl(r: int, g: int, b: int) -> tuple[float, float, float]:
    rn, gn, bn = r / 255, g / 255, b / 255
    hi, lo = max(rn, gn, bn), min(rn, gn, bn)
    lightness = (hi + lo) / 2
    if hi == lo:
        return 0.0, 0.0, round(lightness * 100, 1)
    delta = hi - lo
    sat = delta / (2 - hi - lo) if lightness > 0.5 else delta / (hi + lo)
    if hi == rn:
        hue = ((gn - bn) / delta) % 6
    elif hi == gn:
        hue = (bn - rn) / delta + 2
    else:
        hue = (rn - gn) / delta + 4
    return round(hue * 60, 1), round(sat * 100, 1), round(lightness * 100, 1)


def _parse_colour(value: str) -> tuple[int, int, int, float] | None:
    value = value.strip().lower()
    if value.startswith("#"):
        return _hex_to_rgb(value)
    m = _RGB_RE.fullmatch(value)
    if m:
        alpha = 1.0 if m.group(4) is None else float(m.group(4))
        return int(float(m.group(1))), int(float(m.group(2))), int(float(m.group(3))), alpha
    return None


def _luminance(rgb: tuple[int, int, int, float]) -> float:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b, _ = rgb
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast(a: tuple[int, int, int, float], b: tuple[int, int, int, float]) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _normalise_colour(value: str) -> tuple[str, tuple[int, int, int, float]] | None:
    value = value.strip().lower()
    if value.startswith("#"):
        rgb = _hex_to_rgb(value)
        if not rgb:
            return None
        if rgb[3] < 0.99:
            return None
        return "#%02x%02x%02x" % rgb[:3], rgb
    m = _RGB_RE.fullmatch(value)
    if m:
        alpha = 1.0 if m.group(4) is None else float(m.group(4))
        if alpha < 0.99:
            return None
        rgb = (int(float(m.group(1))), int(float(m.group(2))), int(float(m.group(3))), 1.0)
        return "#%02x%02x%02x" % rgb[:3], rgb
    return None


# --------------------------------------------------------------------------
# JS comment / brace helpers
# --------------------------------------------------------------------------


def _scan_js(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """Mask strings/comments and collect comment spans in one pass."""
    chars = list(text)
    spans: list[tuple[int, int, str]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'`":
            quote = ch
            chars[i] = " "
            i += 1
            while i < n:
                if text[i] == "\\":
                    if text[i] != "\n":
                        chars[i] = " "
                    if i + 1 < n and text[i + 1] != "\n":
                        chars[i + 1] = " "
                    i += 2
                    continue
                if text[i] == quote:
                    chars[i] = " "
                    i += 1
                    break
                if text[i] != "\n":
                    chars[i] = " "
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            end = text.find("\n", i)
            end = n if end == -1 else end
            spans.append((i, end, "line"))
            while i < end:
                chars[i] = " "
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            spans.append((i, end, "block"))
            while i < end:
                if text[i] != "\n":
                    chars[i] = " "
                i += 1
            continue
        i += 1
    return "".join(chars), spans


def _js_spans_of(info: FileInfo) -> list[tuple[int, int, str]]:
    _masked_text(info)
    return info.js_spans or []  # type: ignore[return-value]


def _mask_python(text: str) -> str:
    chars = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            while i < n and text[i] != "\n":
                chars[i] = " "
                i += 1
            continue
        if ch in "\"'":
            quote = text[i : i + 3]
            triple = quote in {"'''", '"""'}
            for j in range(i, min(n, i + (3 if triple else 1))):
                chars[j] = " "
            i += 3 if triple else 1
            while i < n:
                if text[i] == "\\":
                    chars[i] = " "
                    if i + 1 < n and text[i + 1] != "\n":
                        chars[i + 1] = " "
                    i += 2
                    continue
                if triple and text.startswith(quote, i):
                    for j in range(i, min(n, i + 3)):
                        chars[j] = " "
                    i += 3
                    break
                if not triple and text[i] == ch:
                    chars[i] = " "
                    i += 1
                    break
                if text[i] != "\n":
                    chars[i] = " "
                i += 1
            continue
        i += 1
    return "".join(chars)


_DIRECTIVE_COMMENT_RE = re.compile(
    r"eslint|@ts-|prettier-ignore|istanbul|@flow|sourceMappingURL"
    r"|@vitest-environment|@jest-environment|@jsx|@jsxImportSource|@tsx"
    r"|copyright|license|spdx|v8 ignore|noinspection",
    re.IGNORECASE,
)

_PY_DIRECTIVE_RE = re.compile(
    r"^#!|coding[:=]|#\s*type:|#\s*noqa|#\s*pylint|#\s*pyright|#\s*mypy"
    r"|#\s*fmt:|#\s*isort:|#\s*pragma|#\s*coverage|#\s*no cover|#\s*flake8"
    r"|#\s*ruff:",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------


_GRID_PROP_RE = re.compile(
    r"(?<![\w-])((?:margin|padding|gap|row-gap|column-gap|top|right|bottom|left)(?:-[a-z-]+)?)"
    r"\s*:\s*([^;{}]+)",
    re.IGNORECASE,
)
_PX_RE = re.compile(r"(-?\d*\.?\d+)px", re.IGNORECASE)
_STYLE_ATTR_RE = re.compile(r"(?<![\w-])style\s*=\s*([\"'])(.*?)\1", re.IGNORECASE | re.DOTALL)
_REACT_STYLE_RE = re.compile(
    r"(margin|padding|gap|top|right|bottom|left)(?:Top|Right|Bottom|Left|Horizontal|Vertical)?"
    r"\s*:\s*['\"]?(-?\d*\.?\d+)px['\"]?",
    re.IGNORECASE,
)


def _check_grid8(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in _files(view, {"css", "scss"}):
        for offset, css in _css_segments(info):
            idx = LineIndex(css)
            for m in _GRID_PROP_RE.finditer(css):
                prop = m.group(1).lower()
                for px in _PX_RE.finditer(m.group(2)):
                    value = float(px.group(1))
                    if abs(value) <= 2 or value % 4 == 0:
                        continue
                    line = offset + idx.lineno(m.start()) - 1
                    findings.append(Finding(info.rel, line, f"{prop} {px.group(0)}"))
    for info in _files(view, {"html", "htm", "vue", "svelte", "jsx", "tsx"}):
        idx = LineIndex(info.text)
        for m in _STYLE_ATTR_RE.finditer(info.text):
            body = m.group(2)
            for prop in _GRID_PROP_RE.finditer(body):
                for px in _PX_RE.finditer(prop.group(2)):
                    value = float(px.group(1))
                    if abs(value) <= 2 or value % 4 == 0:
                        continue
                    findings.append(
                        Finding(info.rel, idx.lineno(m.start()), f"{prop.group(1).lower()} {px.group(0)}")
                    )
        for m in _REACT_STYLE_RE.finditer(info.text):
            value = float(m.group(2))
            if abs(value) <= 2 or value % 4 == 0:
                continue
            findings.append(Finding(info.rel, idx.lineno(m.start()), f"{m.group(1).lower()} {m.group(2)}px"))
    return findings


_FONT_RE = re.compile(r"font-size\s*:\s*([^;{}]+)", re.IGNORECASE)
_FONT_JS_RE = re.compile(r"fontSize\s*:\s*['\"]?([0-9.]+(?:px|rem|em))['\"]?", re.IGNORECASE)


def _is_downloaded_rel(rel: str) -> bool:
    parts = [part.lower() for part in rel.split("/")[:-1]]
    return any(part in {"raw", "downloads", "download", "cache"} for part in parts)


def _surface(rel: str) -> str:
    parts = rel.split("/")[:-1]
    if not parts:
        return "."
    return "/".join(parts[:3])


def _normalise_font_size(value: str) -> str | None:
    raw = value.strip().lower()
    if raw in {"0", "0px", "0rem", "0em", "0pt"}:
        return None
    if re.fullmatch(r"-?\d*\.?\d+", raw):
        return None
    m = re.fullmatch(r"(-?\d*\.?\d+)\s*(px|rem|em|pt)", raw)
    if not m:
        return raw
    num, unit = float(m.group(1)), m.group(2)
    if unit == "rem":
        num *= 16
    elif unit == "pt":
        num *= 4 / 3
    return f"{num:g}px"


def _check_typescale(view: RepoView) -> list[Finding]:
    seen: dict[str, dict[str, tuple[str, int]]] = {}

    def add(rel: str, value: str, line: int) -> None:
        if _is_downloaded_rel(rel):
            return
        key = _normalise_font_size(value)
        if key is None:
            return
        seen.setdefault(_surface(rel), {}).setdefault(key, (rel, line))

    for info in _files(view, {"css", "scss"}):
        for offset, css in _css_segments(info):
            idx = LineIndex(css)
            for m in _FONT_RE.finditer(css):
                add(info.rel, m.group(1), offset + idx.lineno(m.start()) - 1)
    for info in _files(view, {"html", "htm", "vue", "svelte", "jsx", "tsx"}):
        idx = LineIndex(info.text)
        for m in _STYLE_ATTR_RE.finditer(info.text):
            body, base = m.group(2), idx.lineno(m.start())
            for fm in _FONT_RE.finditer(body):
                add(info.rel, fm.group(1), base + body.count("\n", 0, fm.start()))
        for fm in _FONT_JS_RE.finditer(info.text):
            add(info.rel, fm.group(1), idx.lineno(fm.start()))
    findings: list[Finding] = []
    for surface, values in seen.items():
        if len(values) <= 6:
            continue
        total = len(values)
        for value, (rel, line) in sorted(values.items()):
            findings.append(
                Finding(rel, line, f"font-size {value} ({total} distinct on {surface})", (surface, value))
            )
    return findings


_RULE_BLOCK_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_DECL_RE = re.compile(r"([a-zA-Z-]+)\s*:\s*([^;]+)")


def _check_contrast(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in _files(view, {"css", "scss"}):
        for offset, css in _css_segments(info):
            idx = LineIndex(css)
            for block in _RULE_BLOCK_RE.finditer(css):
                selector = block.group(1).strip()
                if selector.startswith("@"):
                    continue
                fg = bg = None
                for decl in _DECL_RE.finditer(block.group(2)):
                    key = decl.group(1).lower()
                    value = decl.group(2).strip()
                    if key == "color":
                        fg = value
                    elif key in {"background", "background-color"}:
                        bg = value
                if not fg or not bg:
                    continue
                fg_rgb = _parse_colour(fg)
                bg_rgb = _parse_colour(bg)
                if not fg_rgb or not bg_rgb:
                    continue
                if fg_rgb[3] < 0.99 or bg_rgb[3] < 0.99:
                    continue
                ratio = _contrast(fg_rgb, bg_rgb)
                if ratio < 4.5:
                    line = offset + idx.lineno(block.start()) - 1
                    findings.append(
                        Finding(info.rel, line, f"contrast {ratio:.2f}:1 {fg.strip()} on {bg.strip()}")
                    )
    return findings


_COLOUR_TOKEN_RE = re.compile(
    r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b"
    r"|rgba?\([^)]*\)"
    r"|hsla?\([^)]*\)",
    re.IGNORECASE,
)


def _colour_locations(info: FileInfo) -> Iterable[tuple[str, int]]:
    idx = LineIndex(info.text)
    for segment_offset, css in _css_segments(info):
        seg_idx = LineIndex(css)
        for m in _COLOUR_TOKEN_RE.finditer(css):
            yield m.group(0), segment_offset + seg_idx.lineno(m.start()) - 1
    for m in _STYLE_ATTR_RE.finditer(info.text):
        body, base = m.group(2), idx.lineno(m.start())
        for cm in _COLOUR_TOKEN_RE.finditer(body):
            yield cm.group(0), base + body.count("\n", 0, cm.start())


def _check_accent(view: RepoView) -> list[Finding]:
    counts: dict[str, int] = {}
    first: dict[str, tuple[str, int]] = {}
    for info in view.files:
        for token, line in _colour_locations(info):
            norm = _normalise_colour(token)
            if norm is None:
                continue
            key, rgb = norm
            _, sat, light = _rgb_to_hsl(*rgb[:3])
            if sat <= 40 or not (25 <= light <= 75):
                continue
            counts[key] = counts.get(key, 0) + 1
            first.setdefault(key, (info.rel, line))
    if len(counts) <= 3:
        return []
    findings = []
    for key, count in counts.items():
        rel, line = first[key]
        _, sat, light = _rgb_to_hsl(*_hex_to_rgb(key)[:3])
        findings.append(Finding(rel, line, f"{key} used {count}x (hsl sat {sat}% light {light}%)", (-count, key)))
    return findings


_SLEEP_RE = re.compile(r"(setTimeout\s*\(|(?<![\w.])sleep\s*\(|time\.sleep\s*\(|asyncio\.sleep\s*\()")
_RANDOM_RE = re.compile(r"\brandom\b|Math\.random|jitter|plantUuid", re.IGNORECASE)
_RETRY_RE = re.compile(r"\b(retry|retries|retrying|attempt|backoff)\b", re.IGNORECASE)


def _check_backoff(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in _files(view, {"py", "js", "ts", "jsx", "tsx", "sh", "mjs", "cjs"}):
        lower = info.text.lower()
        if "sleep" not in lower and "settimeout" not in lower:
            continue
        masked = _masked_text(info)
        masked_lines = masked.splitlines()
        idx = LineIndex(info.text)
        for m in _SLEEP_RE.finditer(masked):
            line = idx.lineno(m.start())
            lo, hi = max(0, line - 16), min(len(masked_lines), line + 15)
            window = "\n".join(masked_lines[lo:hi])
            if _RANDOM_RE.search(window) or not _RETRY_RE.search(window):
                continue
            expr = _delay_expression(info.text, m)
            if expr is None:
                continue
            findings.append(Finding(info.rel, line, f'retry delay "{expr}" has no jitter', (info.rel, line)))
    return findings


def _delay_expression(text: str, match: re.Match) -> str | None:
    open_idx = match.end() - 1
    if open_idx < 0 or text[open_idx] != "(":
        open_idx = text.find("(", match.start())
        if open_idx == -1:
            return None
    depth = 0
    end = open_idx
    for i in range(open_idx, min(len(text), open_idx + 400)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                end = i
                break
    body = text[open_idx + 1 : end].strip()
    if not body:
        return None
    if match.group(1).startswith("setTimeout"):
        parts = _split_top_level(body, ",")
        expr = parts[-1].strip() if len(parts) > 1 else ""
    else:
        expr = _split_top_level(body, ",")[0].strip()
    if not expr or len(expr) > 120:
        return None
    return expr


def _split_top_level(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current = []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    parts.append("".join(current))
    return parts


_PASSNOTESTS_RE = re.compile(r"--passWithNoTests|passWithNoTests|--pass-with-no-tests", re.IGNORECASE)
_SKIP_UNCONDITIONAL_RE = re.compile(
    r"(?<![\w\].])xit\s*\(|(?<![\w\].])xdescribe\s*\("
    r"|(?<![\w])\.skip\s*\(|@pytest\.mark\.skip(?!if)|@unittest\.skip(?!If)"
    r"|\bdescribe\.skip\s*\(|\bit\.skip\s*\(|\btest\.skip\s*\(",
)
_PY_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+test_", re.MULTILINE)
_JS_TEST_DEF_RE = re.compile(r"^\s*(?:it|test|describe)(?:\.(?:skip|only|todo|concurrent))?\s*\(", re.MULTILINE)
_ASSERT_RE = re.compile(
    r"\bassert\b|\bexpect\s*\(|\.should\b|toMatchSnapshot|assertRaises|pytest\.raises"
    r"|self\.assert|assertEqual|assertTrue|assertThat|toThrow",
)
_COMMENT_LINE_RE = re.compile(r"^\s*(?:#|//|\*|/\*)")


def _code_only(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not _COMMENT_LINE_RE.match(line))


def _has_test_definition(info: FileInfo) -> bool:
    if info.kind == "py":
        tree = _ast_of(info)
        if tree is None:
            return False
        return any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")
            for node in ast.walk(tree)
        )
    return bool(_JS_TEST_DEF_RE.search(_code_only(info.text)))


def _is_unconditional_skip(text: str, match: re.Match) -> bool:
    token = match.group(0)
    if token.startswith(("@pytest.mark.skipif", "@unittest.skipIf")):
        return False
    if token.startswith(("@pytest.mark.skip", "@unittest.skip")):
        return True
    if token.startswith(("xit", "xdescribe")):
        return True
    open_idx = text.find("(", match.start())
    if open_idx == -1:
        return True
    rest = text[open_idx + 1 :].lstrip()
    if not rest or rest[0] == ")":
        return True
    if rest[0] in "\"'`":
        return True
    return bool(re.match(r"true\b", rest, re.IGNORECASE))


def _check_vacuous(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in view.files:
        idx = LineIndex(info.text)
        lower = info.text.lower()
        if info.kind in {"json", "js", "ts", "jsx", "tsx", "toml", "yaml"} and "passwithnotests" in lower:
            for m in _PASSNOTESTS_RE.finditer(info.text):
                findings.append(Finding(info.rel, idx.lineno(m.start()), "empty test run can still pass"))
        if (
            info.is_test
            and info.kind in {"py", "js", "ts", "jsx", "tsx", "mjs", "cjs"}
            and ("skip" in lower or "xit(" in lower or "xdescribe(" in lower)
            and _has_test_definition(info)
        ):
            for m in _SKIP_UNCONDITIONAL_RE.finditer(info.text):
                if _is_unconditional_skip(info.text, m):
                    findings.append(Finding(info.rel, idx.lineno(m.start()), f"skipped test: {m.group(0).strip()}"))
        if info.is_test and info.kind in {"py", "js", "ts", "jsx", "tsx", "mjs", "cjs"}:
            def_re = _PY_TEST_DEF_RE if info.kind == "py" else _JS_TEST_DEF_RE
            test_line = None
            for line_no, line in enumerate(info.text.splitlines(), start=1):
                if not _COMMENT_LINE_RE.match(line) and def_re.match(line):
                    test_line = line_no
                    break
            if test_line and not _ASSERT_RE.search(_code_only(info.text)):
                findings.append(Finding(info.rel, test_line, "test file has no assertion"))
    return findings


def _check_comments(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in view.files:
        if info.kind == "py":
            if "#" not in info.text:
                continue
            comment_lines, doc_lines, code_lines, first = _python_comment_counts(info)
            label = "python"
        elif info.kind in {"js", "ts", "jsx", "tsx", "mjs", "cjs"}:
            if "//" not in info.text and "/*" not in info.text:
                continue
            comment_lines, doc_lines, code_lines, first = _js_comment_counts(info)
            label = "js/ts"
        elif info.kind in {"css", "scss"}:
            if "/*" not in info.text:
                continue
            comment_lines, doc_lines, code_lines, first = _css_comment_counts(info)
            label = "css"
        else:
            continue
        if comment_lines < 3 or code_lines < 10:
            continue
        share = comment_lines / max(code_lines, 1)
        if share <= 0.2:
            continue
        findings.append(
            Finding(
                info.rel,
                first,
                f"{label}: {comment_lines} comment / {code_lines} code lines = {share * 100:.0f}%"
                + (f", {doc_lines} docstring lines" if doc_lines else ""),
            )
        )
    return findings


def _python_comment_counts(info: FileInfo) -> tuple[int, int, int, int]:
    comment_lines: set[int] = set()
    first = 1
    for line_no, comment in _python_comments(info.text):
        if _PY_DIRECTIVE_RE.search(comment):
            continue
        comment_lines.add(line_no)
        if first == 1:
            first = line_no
    doc_lines: set[int] = set()
    if len(comment_lines) >= 3:
        tree = _ast_of(info)
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    body = getattr(node, "body", [])
                    if (
                        body
                        and isinstance(body[0], ast.Expr)
                        and isinstance(getattr(body[0], "value", None), ast.Constant)
                        and isinstance(body[0].value.value, str)
                    ):
                        doc_lines.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    code_lines = 0
    for i, line in enumerate(info.text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or i in comment_lines or i in doc_lines:
            continue
        code_lines += 1
    return len(comment_lines), len(doc_lines), code_lines, first


def _python_comments(text: str) -> list[tuple[int, str]]:
    """Comment-only lines as (line number, comment text)."""
    found: list[tuple[int, str]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            found.append((line_no, stripped))
    return found


def _js_comment_counts(info: FileInfo) -> tuple[int, int, int, int]:
    idx = LineIndex(info.text)
    lines = info.text.splitlines()
    comment_only: set[int] = set()
    first = 1
    for start, end, kind in _js_spans_of(info):
        body = info.text[start:end]
        if _DIRECTIVE_COMMENT_RE.search(body):
            continue
        start_line = idx.lineno(start)
        end_line = idx.lineno(max(start, end - 1))
        for line_no in range(start_line, end_line + 1):
            content = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
            if kind == "line":
                prefix = content[: start - idx.starts[start_line - 1]] if line_no == start_line else ""
            else:
                prefix = content[: start - idx.starts[start_line - 1]] if line_no == start_line else ""
                if line_no == end_line:
                    suffix = content[end - idx.starts[end_line - 1] :] if end_line - 1 < len(idx.starts) else ""
                    if suffix.strip():
                        continue
            if not prefix.strip():
                comment_only.add(line_no)
                if first == 1:
                    first = line_no
    code_lines = 0
    for i, line in enumerate(lines, start=1):
        if line.strip() and i not in comment_only:
            code_lines += 1
    return len(comment_only), 0, code_lines, first


def _css_comment_counts(info: FileInfo) -> tuple[int, int, int, int]:
    idx = LineIndex(info.text)
    lines = info.text.splitlines()
    comment_only: set[int] = set()
    first = 1
    for m in re.finditer(r"/\*.*?\*/", info.text, re.DOTALL):
        body = m.group(0)
        if _DIRECTIVE_COMMENT_RE.search(body):
            continue
        start_line = idx.lineno(m.start())
        end_line = idx.lineno(max(m.start(), m.end() - 1))
        for line_no in range(start_line, end_line + 1):
            content = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
            if line_no == start_line:
                prefix = content[: m.start() - idx.starts[start_line - 1]]
            else:
                prefix = ""
            if line_no == end_line:
                suffix = content[m.end() - idx.starts[end_line - 1] :]
            else:
                suffix = ""
            if not prefix.strip() and not suffix.strip():
                comment_only.add(line_no)
                if first == 1:
                    first = line_no
    code_lines = 0
    for i, line in enumerate(lines, start=1):
        if line.strip() and i not in comment_only:
            code_lines += 1
    return len(comment_only), 0, code_lines, first


_PY_CONTROL = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Try,
    ast.With,
    ast.AsyncWith,
)
for _name in ("TryStar", "Match"):
    _node = getattr(ast, _name, None)
    if _node is not None:
        _PY_CONTROL = _PY_CONTROL + (_node,)


def _py_function_depth(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    depth = 0
    for stmt in node.body:
        depth = max(depth, _py_stmt_depth(stmt, 0))
    return depth


def _py_stmt_depth(node: ast.AST, enclosing: int) -> int:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        return enclosing
    if isinstance(node, ast.If):
        return _py_if_at(node, enclosing + 1)
    if isinstance(node, _PY_CONTROL):
        depth = enclosing + 1
        best = depth
        for child in ast.iter_child_nodes(node):
            best = max(best, _py_stmt_depth(child, depth))
        return best
    best = enclosing
    for child in ast.iter_child_nodes(node):
        best = max(best, _py_stmt_depth(child, enclosing))
    return best


def _py_if_at(node: ast.If, depth: int) -> int:
    best = depth
    for stmt in node.body:
        best = max(best, _py_stmt_depth(stmt, depth))
    if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
        best = max(best, _py_if_at(node.orelse[0], depth))
    else:
        for stmt in node.orelse:
            best = max(best, _py_stmt_depth(stmt, depth))
    return best


def _check_nesting(view: RepoView) -> list[Finding]:
    normalised: list[tuple[int, str, int, str]] = []
    for info in _files(view, {"py"}):
        if not any(tok in info.text for tok in ("if ", "for ", "while ", "try:", "with ", "match ")):
            continue
        tree = _ast_of(info)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                depth = _py_function_depth(node)
                if depth > 4:
                    normalised.append((depth, info.rel, node.lineno, node.name))
    for info in _files(view, {"js", "ts", "jsx", "tsx", "mjs", "cjs"}):
        if not any(tok in info.text for tok in ("if", "for", "while", "switch", "catch", "function", "=>")):
            continue
        for depth, line, name in _js_function_depths(info.text, _masked_text(info)):
            if depth > 4:
                normalised.append((depth, info.rel, line, name))
    normalised.sort(key=lambda x: (-x[0], x[1], x[2]))
    findings = [
        Finding(rel, line, f"nesting depth {depth}" + (f" in {name}" if name else ""), (-depth, rel, line))
        for depth, rel, line, name in normalised[:10]
    ]
    return (len(normalised), findings)


def _control_depth(stack: Sequence[dict]) -> int:
    return sum(1 for entry in stack if entry["kind"] == "control")


_CONTROL_CALL_TOKENS = {"if", "for", "while", "switch", "catch"}
_CONTROL_BARE_TOKENS = {"try", "else", "do"}


def _js_function_depths(text: str, masked: str) -> list[tuple[int, int, str]]:
    idx = LineIndex(text)
    results: list[tuple[int, int, str]] = []
    stack: list[dict] = []
    pending = False
    pending_name = ""
    token_tail = re.compile(r"([A-Za-z_$][\w$]*)\s*$")
    for i, ch in enumerate(masked):
        if ch == ">" and i > 0 and masked[i - 1] == "=":
            pending = True
            look = masked[max(0, i - 200) : i]
            name_m = re.search(r"(?:const|let|var)\s+(\w+)\s*=\s*[^;]*$", look)
            pending_name = name_m.group(1) if name_m else "arrow"
        elif ch == "{" and pending:
            stack.append(
                {"kind": "func", "base": _control_depth(stack), "max": 0, "name": pending_name, "line": idx.lineno(i)}
            )
            pending = False
        elif (
            ch == "f"
            and masked.startswith("function", i)
            and (i == 0 or not (masked[i - 1].isalnum() or masked[i - 1] in "_$"))
        ):
            name_m = re.match(r"function\s+(\w+)?", masked[i : i + 60])
            pending = True
            pending_name = (name_m.group(1) if name_m and name_m.group(1) else "anonymous")
        elif ch == "{":
            kind = "other"
            j = i - 1
            while j >= 0 and masked[j] in " \t\r\n":
                j -= 1
            if j >= 0 and masked[j] == ")":
                depth = 0
                k = j
                while k >= 0:
                    if masked[k] == ")":
                        depth += 1
                    elif masked[k] == "(":
                        depth -= 1
                        if depth == 0:
                            break
                    k -= 1
                name_m = token_tail.search(masked[max(0, k - 40) : k])
                if name_m and name_m.group(1) in _CONTROL_CALL_TOKENS:
                    kind = "control"
            elif j >= 0:
                name_m = token_tail.search(masked[max(0, j - 40) : j + 1])
                if name_m and name_m.group(1) in _CONTROL_BARE_TOKENS:
                    kind = "control"
            stack.append({"kind": kind, "base": _control_depth(stack)})
            if kind == "control":
                new_depth = _control_depth(stack)
                for entry in stack:
                    if entry["kind"] == "func":
                        entry["max"] = max(entry["max"], new_depth - entry["base"])
        elif ch == "}" and stack:
            entry = stack.pop()
            if entry["kind"] == "func":
                results.append((entry["max"], entry["line"], entry["name"]))
    return results


_STRING_RE = re.compile(r"\"([^\"\n]{12,})\"|'([^'\n]{12,})'")
_URL_RE = re.compile(r"https?://[^\s\"'`<>)\]]+")
_PORT_RE = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(\d{2,5})")
_PORT_DECL_RE = re.compile(r"\bport\s*[:=]\s*[\"']?(\d{2,5})\b", re.IGNORECASE)

_SSOT_DENY = {
    "prefers-reduced-motion",
    "application/json",
    "text/html",
    "text/plain",
    "utf-8",
    "content-type",
    "user-agent",
    "node_modules",
    "cache-control",
    "no-cache",
    "access-control-allow-origin",
}

_SSOT_KINDS = {"py", "js", "ts", "jsx", "tsx", "mjs", "cjs", "css", "scss", "html", "vue", "svelte", "sh", "ps1"}
_GENERATED_PARTS = {
    "scratch",
    "repro",
    "repros",
    "fixtures",
    "__snapshots__",
    "snapshots",
    "generated",
    "runs",
    "bench",
    "archive",
    "archived",
    "worktrees",
    "old-worktrees",
    "legacy",
    "extern",
    "vendor",
    "third_party",
    ".audit",
    ".local-evidence",
    "evidence",
    "review",
}
_LOCKFILE_RE = re.compile(r"(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|poetry\.lock|Cargo\.lock|uv\.lock)$", re.IGNORECASE)


def _is_generated_rel(rel: str) -> bool:
    parts = rel.split("/")
    return any(part in _GENERATED_PARTS for part in parts[:-1])


_IMPORT_LINE_RE = re.compile(r"^\s*(?:import|export)\b|\b(?:require|import)\s*\(")
_MODULE_ID_RE = re.compile(r"^@?[a-z0-9][\w.-]*(?:/[\w.-]+)+$")


def _check_ssot(view: RepoView) -> list[Finding]:
    seen: dict[str, dict[str, int]] = {}
    for info in _files(view, _SSOT_KINDS):
        if _is_generated_rel(info.rel) or _LOCKFILE_RE.search(info.rel):
            continue
        idx = LineIndex(info.text)
        lines = info.text.splitlines()
        for m in _STRING_RE.finditer(info.text):
            value = (m.group(1) or m.group(2) or "").strip()
            if len(value) < 12 or value.lower() in _SSOT_DENY:
                continue
            if value.startswith("-"):
                continue
            if value.startswith("http://") or value.startswith("https://"):
                continue
            if _MODULE_ID_RE.match(value):
                continue
            line_no = idx.lineno(m.start())
            if 0 < line_no <= len(lines):
                line = lines[line_no - 1]
                if len(line) <= 500 and _IMPORT_LINE_RE.search(line):
                    continue
            seen.setdefault(value, {}).setdefault(info.rel, line_no)
        for m in _URL_RE.finditer(info.text):
            value = m.group(0).rstrip(".,;")
            if len(value) < 12:
                continue
            seen.setdefault(value, {}).setdefault(info.rel, idx.lineno(m.start()))
        for m in _PORT_RE.finditer(info.text):
            value = "port:" + m.group(1)
            seen.setdefault(value, {}).setdefault(info.rel, idx.lineno(m.start()))
        for m in _PORT_DECL_RE.finditer(info.text):
            value = "port:" + m.group(1)
            seen.setdefault(value, {}).setdefault(info.rel, idx.lineno(m.start()))
    findings: list[Finding] = []
    for value, files in seen.items():
        if len(files) < 3:
            continue
        rel, line = sorted(files.items())[0]
        shown = value if len(value) <= 80 else value[:77] + "..."
        findings.append(Finding(rel, line, f'"{shown}" in {len(files)} files', (-len(files), value)))
    findings.sort(key=lambda f: f.sort_key or (0, f.detail))
    return (len(findings), findings[:10])


_SNAPSHOT_TEXT_RE = re.compile(r"toMatchSnapshot|toMatchInlineSnapshot|assert_snapshot|snapshot\s*\(")
_PROPERTY_RE = re.compile(r"fast-check|\bfc\.|hypothesis|@given|st\.given")
_RANDOM_INPUT_RE = re.compile(
    r"Math\.random|\brandom\.(?:random|randint|randrange|choice|uniform|Random)\b"
    r"|\bRandom\s*\(|\brng\.\w+\s*\(|\brand\(",
    re.IGNORECASE,
)


def _check_golden_property(view: RepoView) -> list[Finding]:
    tests = [f for f in view.files if f.is_test and not _is_generated_rel(f.rel)]
    if not tests:
        return []
    golden_files = [f for f in tests if re.search(r"snap|golden|approved|expected", f.rel, re.IGNORECASE)]
    golden = len(golden_files) + sum(1 for f in tests if _SNAPSHOT_TEXT_RE.search(f.text))
    property_files = [f for f in tests if _PROPERTY_RE.search(f.text)]
    randomized = [
        f
        for f in tests
        if _RANDOM_INPUT_RE.search(f.text) and re.search(r"\b(for|while|range\s*\()\b", f.text)
    ]
    prop = len(property_files) + len(randomized)
    findings: list[Finding] = []
    anchor = next(
        (f for f in tests if Path(f.rel).name not in {"__init__.py", "conftest.py"}),
        tests[0],
    )
    if golden == 0:
        findings.append(Finding(anchor.rel, 1, "tests present but no snapshot/golden test"))
    if prop == 0:
        findings.append(Finding(anchor.rel, 1, "tests present but no property-based/randomized test"))
    return findings


_LOADING_TEXT_RE = re.compile(
    r">\s*Loading(?:\.\.\.|…)?\s*<"
    r"|[\"']Loading(?:\.\.\.|…)?[\"']"
    r"|(?:aria-label|title|placeholder)\s*=\s*[\"'][^\"']*[Ll]oading",
)
_SPINNER_CLASS_RE = re.compile(r"class(?:Name)?\s*=\s*[\"'][^\"']*\b(spinner|loader)\b", re.IGNORECASE)
_SKELETON_CLASS_RE = re.compile(r"class(?:Name)?\s*=\s*[\"'][^\"']*\b(skeleton|shimmer)\b", re.IGNORECASE)


_NON_UI_PARTS = {
    "art",
    "review",
    "bench",
    "tools",
    "scripts",
    "snapshots",
    "evidence",
    "archive",
    "legacy",
    "extern",
    "vendor",
    "third_party",
}


def _is_ui_surface(rel: str) -> bool:
    parts = [part.lower() for part in rel.split("/")[:-1]]
    return not any(part in _NON_UI_PARTS for part in parts)


def _check_loading(view: RepoView) -> list[Finding]:
    spinner: list[Finding] = []
    skeleton = 0
    for info in _files(view, {"html", "htm", "jsx", "tsx", "vue", "svelte"}):
        if not _is_ui_surface(info.rel):
            continue
        idx = LineIndex(info.text)
        for m in _LOADING_TEXT_RE.finditer(info.text):
            spinner.append(Finding(info.rel, idx.lineno(m.start()), "spinner/Loading text"))
        for m in _SPINNER_CLASS_RE.finditer(info.text):
            spinner.append(Finding(info.rel, idx.lineno(m.start()), f"spinner class {m.group(1)}"))
        skeleton += len(_SKELETON_CLASS_RE.findall(info.text))
    if spinner and skeleton == 0:
        first = spinner[0]
        return [Finding(first.file, first.line, f"{len(spinner)} spinner/Loading markers, 0 skeleton/shimmer")]
    return []


_PY_PARAM_KINDS = (
    ast.arg,
)


def _check_shallow(view: RepoView) -> list[Finding]:
    findings: list[Finding] = []
    for info in _files(view, {"py"}):
        if info.is_test:
            continue
        tree = _ast_of(info)
        if tree is None:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            ok = _shallow_python(node)
            if ok:
                findings.append(Finding(info.rel, node.lineno, f"{node.name} forwards to {ok}"))
    js_re = re.compile(
        r"export\s+(?:default\s+)?(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)\s*\{\s*return\s+(\w+(?:\.\w+)*)\s*\(([^)]*)\)\s*;?\s*\}",
        re.DOTALL,
    )
    js_arrow_re = re.compile(
        r"export\s+const\s+(\w+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>\s*(\w+(?:\.\w+)*)\s*\(([^)]*)\)\s*;?",
    )
    for info in _files(view, {"js", "ts", "jsx", "tsx", "mjs", "cjs"}):
        if info.is_test:
            continue
        idx = LineIndex(info.text)
        for m in js_re.finditer(info.text):
            params = _names(m.group(2))
            args = _names(m.group(4))
            if params and params == args:
                findings.append(Finding(info.rel, idx.lineno(m.start()), f"{m.group(1)} forwards to {m.group(3)}"))
        for m in js_arrow_re.finditer(info.text):
            params = _names(m.group(2))
            args = _names(m.group(4))
            if params and params == args:
                findings.append(Finding(info.rel, idx.lineno(m.start()), f"{m.group(1)} forwards to {m.group(3)}"))
    findings.sort(key=lambda f: (f.file, f.line))
    return (len(findings), findings[:10])


def _shallow_python(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    if len(node.body) != 1:
        return None
    stmt = node.body[0]
    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
        call = stmt.value
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        call = stmt.value
    else:
        return None
    if node.args.vararg or node.args.kwarg:
        return None
    if call.keywords:
        return None
    params = [a.arg for a in node.args.posonlyargs + node.args.args]
    args: list[str] = []
    for a in call.args:
        if isinstance(a, ast.Name):
            args.append(a.id)
        else:
            return None
    if not params or params != args:
        return None
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        parts = []
        while isinstance(func, ast.Attribute):
            parts.append(func.attr)
            func = func.value
        if isinstance(func, ast.Name):
            parts.append(func.id)
            return ".".join(reversed(parts))
    return None


def _names(raw: str) -> list[str]:
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        name = re.split(r"[:=]", part)[0].strip()
        if not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
            return []
        out.append(name)
    return out


# --------------------------------------------------------------------------
# Registry and scan
# --------------------------------------------------------------------------


REGISTRY: list[Check] = [
    Check("grid8", "8-Point Grid", "Margin/padding/gap px values that are not multiples of 4.", _check_grid8),
    Check("typescale", "Type Scale", "Distinct font-size values per repo; more than 6 is a finding.", _check_typescale),
    Check("contrast", "Contrast Ratio", "CSS rules pairing text and background under 4.5:1.", _check_contrast),
    Check("accent", "One Accent Colour", "Distinct saturated colours per repo; more than 3 is a finding.", _check_accent, signal="review"),
    Check("backoff", "Backoff with Jitter", "Retry sleeps with no random jitter term.", _check_backoff),
    Check("vacuous", "Vacuously True", "Empty-run flags, skipped tests, and test files with no assertion.", _check_vacuous),
    Check("comments", "Restraint (comments)", "Comment-heavy files, share of comment to code lines.", _check_comments, signal="review"),
    Check("nesting", "Guard Clause", "Functions whose deepest block nesting is over 4.", _check_nesting),
    Check("ssot", "Single Source of Truth", "Same literal, URL or port in three or more files.", _check_ssot, signal="review"),
    Check("golden_property", "Golden / Property Tests", "Tests without any snapshot, golden or property-based case.", _check_golden_property),
    Check("loading", "Skeleton / Empty State", "Spinner or Loading text with no skeleton equivalent.", _check_loading),
    Check("shallow", "Deep Module", "Exported functions that only forward their arguments.", _check_shallow, signal="review"),
]

_CHECK_BY_ID = {c.id: c for c in REGISTRY}


def _normalise_findings(raw: list[Finding] | tuple[int, list[Finding]]) -> tuple[int, list[Finding]]:
    if isinstance(raw, tuple):
        total, findings = raw
    else:
        total, findings = len(raw), raw
    ordered = sorted(
        findings,
        key=lambda f: (f.sort_key if f.sort_key else (f.file, f.line, f.detail)),
    )
    return total, ordered


def scan_paths(
    name: str,
    root: Path,
    paths: Sequence[Path],
    checks: Sequence[Check] | None = None,
    skipped_dirs: int = 0,
) -> dict:
    view = _load_view(name, root, paths)
    selected = list(checks) if checks else list(REGISTRY)
    results: dict[str, dict] = {}
    for check in selected:
        try:
            total, findings = _normalise_findings(check.run(view))
        except Exception as exc:  # a broken check must not abort the whole audit
            results[check.id] = {"count": 0, "examples": [], "error": f"{type(exc).__name__}: {exc}"}
            continue
        examples = [
            {"file": f.file, "line": f.line, "detail": f.detail}
            for f in findings[:5]
        ]
        results[check.id] = {"count": total, "examples": examples}
    scored_total = sum(results[c.id]["count"] for c in selected if c.signal == "score")
    review_total = sum(results[c.id]["count"] for c in selected if c.signal != "score")
    return {
        "repo": name,
        "files_scanned": len(view.files),
        "lines_by_kind": dict(sorted(view.lines_by_kind.items())),
        "checks": results,
        "skipped_dirs": skipped_dirs,
        "scored_total": scored_total,
        "review_total": review_total,
        "empty": not view.files,
    }


def scan_repo(root: Path, checks: Sequence[Check] | None = None) -> dict:
    root = root.resolve()
    paths, skipped = _collect_paths_report(root)
    return scan_paths(root.name or root.as_posix(), root, paths, checks, skipped_dirs=skipped)


# --------------------------------------------------------------------------
# Report rendering
# --------------------------------------------------------------------------

PAGE_CSS = """
:root { color-scheme: light; }
body {
  margin: 0;
  padding: 24px;
  background: #f5f6f8;
  color: #1f2933;
  font-family: Segoe UI, Arial, sans-serif;
  font-size: 16px;
  line-height: 1.5;
}
h1 {
  margin: 0 0 8px 0;
  font-size: 26px;
  color: #111827;
}
h2 {
  margin: 24px 0 8px 0;
  font-size: 20px;
  color: #111827;
}
p {
  margin: 0 0 16px 0;
}
.meta {
  color: #52606d;
  font-size: 14px;
}
.wrap {
  overflow-x: auto;
  border: 1px solid #d1d5db;
  border-radius: 8px;
  background: #ffffff;
}
table {
  border-collapse: collapse;
  width: 100%;
  font-size: 14px;
}
th, td {
  padding: 8px 12px;
  border-bottom: 1px solid #e5e7eb;
  text-align: left;
  vertical-align: top;
}
thead th {
  position: sticky;
  top: 0;
  background: #e5e7eb;
  color: #111827;
}
th.num, td.num {
  text-align: right;
  white-space: nowrap;
}
td.repo {
  font-weight: 600;
  white-space: nowrap;
}
.badge {
  display: inline-block;
  min-width: 20px;
  padding: 0 4px;
  border-radius: 8px;
  font-weight: 600;
  text-align: center;
}
.zero {
  color: #52606d;
}
.warn {
  background: #fde68a;
  color: #7c2d12;
}
.bad {
  background: #fee2e2;
  color: #991b1b;
}
.example {
  color: #52606d;
  font-size: 14px;
  margin: 4px 0 0 0;
}
.a {
  color: #2563eb;
}
"""


def _cell(result: dict, worst: int) -> str:
    count = result.get("count", 0)
    if count == 0:
        return '<td class="num zero">0</td>'
    cls = "bad" if worst and count >= worst else "warn"
    lines = [f'<span class="badge {cls}">{count}</span>']
    for ex in result.get("examples", [])[:2]:
        loc = html.escape(f'{ex["file"]}:{ex["line"]}')
        detail = html.escape(ex["detail"])
        lines.append(f'<p class="example">{loc} {detail}</p>')
    return '<td class="num">\n' + "\n".join(lines) + "\n</td>"


def render_html(payload: dict) -> str:
    repos = payload["repos"]
    meta = payload.get("checks_meta", [])
    ids = [c["id"] for c in meta]
    scored_ids = [c["id"] for c in meta if c.get("signal", "score") == "score"]
    review_ids = [c["id"] for c in meta if c.get("signal", "score") != "score"]
    totals = {cid: sum(r["checks"].get(cid, {}).get("count", 0) for r in repos) for cid in scored_ids}
    columns = sorted(scored_ids, key=lambda cid: (-totals[cid], cid)) + sorted(
        review_ids, key=lambda cid: (cid)
    )
    worst = max((totals[c] for c in scored_ids), default=0)
    repo_totals = {
        r["repo"]: sum(r["checks"].get(c, {}).get("count", 0) for c in scored_ids) for r in repos
    }
    rows = sorted(repos, key=lambda r: (-repo_totals[r["repo"]], r["repo"]))
    head = "".join(
        f'<th class="num{" review" if cid in review_ids else ""}" '
        f'title="{html.escape(_CHECK_BY_ID[cid].concept + (" (review signal, not in total)" if cid in review_ids else ""))}">'
        f'{html.escape(cid)}</th>'
        for cid in columns
    )
    body_rows = []
    for repo in rows:
        cells = "".join(_cell(repo["checks"].get(cid, {"count": 0}), worst // 3) for cid in columns)
        total = repo_totals[repo["repo"]]
        review_total = sum(repo["checks"].get(c, {}).get("count", 0) for c in review_ids)
        total_cell = f'<td class="num"><strong>{total}</strong>'
        if review_total:
            total_cell += f' <span class="meta">+{review_total} review</span>'
        total_cell += "</td>"
        files_cls = "num warn" if repo.get("empty") else "num"
        body_rows.append(
            f'<tr><td class="repo">{html.escape(repo["repo"])}</td>'
            f'<td class="{files_cls}">{repo["files_scanned"]}</td>{cells}'
            f'{total_cell}</tr>'
        )
    generated = payload["generated_at"]
    legend = " ".join(
        f'<span class="meta">{html.escape(c["id"])}: {html.escape(c["concept"])}</span>'
        for c in meta
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Concept audit scorecard</title>
<style>{PAGE_CSS}</style>
</head>
<body>
<h1>Concept audit scorecard</h1>
<p class="meta">Generated {html.escape(generated)}. One row per repo, one column per check. Worst repos and checks first. Each count links to up to two example locations; the JSON holds up to five.</p>
<div class="wrap">
<table>
<thead><tr><th>repo</th><th class="num">files</th>{head}<th class="num">total</th></tr></thead>
<tbody>
{"".join(body_rows)}
</tbody>
</table>
</div>
<h2>Checks</h2>
<p class="meta">{legend}</p>
</body>
</html>
"""


def build_payload(results: list[dict]) -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repos": results,
        "checks_meta": [
            {"id": c.id, "concept": c.concept, "description": c.description, "signal": c.signal}
            for c in REGISTRY
        ],
    }


def _find_nested_repos(root: Path, max_depth: int = 3) -> list[Path]:
    found: list[Path] = []
    root = root.resolve()

    def walk(path: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(os.scandir(path), key=lambda entry: entry.name.lower())
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            name = entry.name
            if _skip_dir_name(name):
                continue
            if name.lower() in {"raw", "downloads", "download"} and path.name.lower() == "data":
                continue
            if name.lower() == "tools" and path.name.lower() == "work":
                continue
            full = Path(entry.path)
            if (full / ".git").exists():
                found.append(full)
            walk(full, depth + 1)

    walk(root, 1)
    return found


def _expand_jobs(raw_paths: Sequence[str], check_ids: list[str] | None) -> list[tuple[str, str, list[str] | None]]:
    jobs: list[tuple[str, str, list[str] | None]] = []
    for raw in raw_paths:
        root = Path(raw)
        if not root.exists() or not root.is_dir():
            print(f"skip (not a directory): {raw}", file=sys.stderr)
            continue
        resolved = root.resolve()
        own, _ = _collect_paths_report(resolved)
        if own:
            jobs.append((resolved.name, str(resolved), check_ids))
            continue
        nested = _find_nested_repos(resolved)
        if not nested:
            jobs.append((resolved.name, str(resolved), check_ids))
            continue
        if _is_git_root(resolved):
            jobs.append((resolved.name, str(resolved), check_ids))
        for nested_root in nested:
            rel = nested_root.relative_to(resolved).as_posix()
            jobs.append((f"{resolved.name}/{rel}", str(nested_root), check_ids))
    return jobs


def _scan_job(arg: tuple[str, str, list[str] | None]) -> dict:
    name, raw, check_ids = arg
    root = Path(raw).resolve()
    paths, skipped = _collect_paths_report(root)
    selected = [_CHECK_BY_ID[c] for c in check_ids] if check_ids is not None else None
    return scan_paths(name, root, paths, selected, skipped_dirs=skipped)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score repos against concept cards.")
    parser.add_argument("paths", nargs="+", help="repo folders to scan")
    parser.add_argument("--out", required=True, help="output folder for scorecard.json and scorecard.html")
    parser.add_argument("--checks", help="comma separated check ids (default: all)")
    args = parser.parse_args(argv)

    checks = REGISTRY
    if args.checks:
        wanted = [c.strip() for c in args.checks.split(",") if c.strip()]
        unknown = [c for c in wanted if c not in _CHECK_BY_ID]
        if unknown:
            parser.error(f"unknown check(s): {', '.join(unknown)}")
        checks = [_CHECK_BY_ID[c] for c in wanted]

    check_ids = [c.id for c in checks] if args.checks else None
    jobs = _expand_jobs(args.paths, check_ids)

    started = time.perf_counter()
    if len(jobs) > 1:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(_scan_job, jobs))
    else:
        results = [_scan_job(job) for job in jobs]
    elapsed = time.perf_counter() - started

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    payload = build_payload(results)
    (out / "scorecard.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (out / "scorecard.html").write_text(render_html(payload), encoding="utf-8")

    for result in results:
        scored = result.get("scored_total", 0)
        review = result.get("review_total", 0)
        per = ", ".join(f'{k}={v.get("count", 0)}' for k, v in result["checks"].items() if v.get("count", 0))
        label = f'files={result["files_scanned"]} scored={scored}'
        if review:
            label += f" review={review}"
        if result.get("empty"):
            label += " EMPTY"
        print(f'{result["repo"]}: {label}' + (f" ({per})" if per else ""))
    print(f"wall={elapsed:.2f}s out={out.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
