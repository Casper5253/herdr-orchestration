"""Local, allowlisted evidence IO. No free text is written to event records."""
from pathlib import Path
from collections import Counter
import hashlib
import json
import os
import re

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SCRATCH = ROOT / "scratch"
HOME = Path.home()
PROJECTS = HOME / "Documents/Projects"
VAULT = HOME / "Documents/Notes/FDE Knowledge"
END = "2026-11-30T16:00:00"
HOLD = "2026-11-16T16:00:00"
MAX_LINE = 2 * 1024 * 1024
BAD_NAME = re.compile(r"(?i)(?:^\.env|auth|credential|token|password|cookie|private.key|api.key|secret|\.pem$|\.pfx$)")
# Apply to physical source lines before parsing. Handle JSON escapes too.
SECRET = re.compile(rb"""(?ix)
    authorization|set-cookie|(?:\bcookie\b.{0,8}[:=])|bearer\s+[a-z0-9._+/=-]{5,}
    |(?:password|passwd|api[_-]?key|access[_-]?key|client[_-]?secret|(?:access|refresh|id)[_-]?token|[a-z0-9]+_token|secret[_-]?key|session[_-]?token|private[_ -]?key|credential)\b
    |\b(?:gh[pousr]_[a-z0-9]{12,}|github_pat_|sk-[a-z0-9_-]{10,}|xox[baprs]-|akia[a-z0-9]{12,}|as ia[a-z0-9]{12,}|eyj[a-z0-9_-]{8,}\.)
    |https?://[^\s/"@]{1,100}:[^\s/"@]+@|-----begin.{0,32}key-----
    |(?:\btoken\b|\bsecret\b)[\s"'\\]{0,8}[:=][\s"'\\]{0,8}[a-z0-9_+./=-]{4,}
""")

def safe(p):
    try:
        rel = p.absolute().relative_to(HOME)
        if any(BAD_NAME.search(part) for part in rel.parts):
            return False
        return p.resolve() == p.absolute()
    except (ValueError, OSError):
        return False

def lines(p, counts, limit=None):
    if not safe(p):
        counts["path_excluded"] += 1
        return
    try:
        with p.open("rb") as f:
            size = p.stat().st_size if limit is None else limit
            index = 0
            while size > 0:
                raw = f.readline(min(MAX_LINE + 1, size))
                if not raw:
                    break
                size -= len(raw)
                index += 1
                if len(raw) > MAX_LINE:
                    while size and raw and not raw.endswith(b"\n"):
                        raw = f.readline(min(MAX_LINE, size))
                        size -= len(raw)
                    counts["oversized"] += 1
                    continue
                if SECRET.search(raw):
                    counts["sensitive"] += 1
                    continue
                yield index, raw
    except OSError:
        counts["unreadable"] += 1

def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

def relative(p):
    return p.relative_to(HOME).as_posix()

def key(*parts):
    return hashlib.sha256("|".join(map(str,parts)).encode()).hexdigest()[:18]

def transcript_files():
    for agent, root, pattern in (
        ("claude", HOME/".claude/projects", "*/*.jsonl"),
        ("codex", HOME/".codex/sessions", "*/*/*/rollout-*.jsonl"),
    ):
        for p in sorted(root.glob(pattern)):
            if safe(p):
                yield agent, p

def repos():
    for p in sorted(PROJECTS.iterdir()):
        if not safe(p) or not p.is_dir() or p.name.startswith("."):
            continue
        if (p/".git").exists():
            yield p
        elif p.name.lower().endswith("worktrees") or p.name in ("Exploration","tools"):
            for sub in sorted(p.iterdir()):
                if safe(sub) and (sub/".git").exists():
                    yield sub

def source_files():
    yield from transcript_files()
    for repo in repos():
        hx = repo/".hx"
        for sub in ("runs","reports","checkpoints","outbox","briefs","receipts"):
            folder=hx/sub
            if not safe(folder) or not folder.is_dir():
                continue
            for p in sorted(folder.iterdir()):
                if safe(p) and p.is_file() and p.suffix.lower() in (".json",".jsonl",".md",".txt"):
                    yield "hx-"+sub,p
        for name in ("ledger.json","routing.jsonl","context-boundaries.jsonl","stalls.log"):
            p=hx/name
            if safe(p) and p.is_file():
                yield "hx-state",p
    for group, root, mask in (
        ("feedback",HOME/".claude/projects/C--Users-caspe/memory","*.md"),
        ("vault-history",VAULT/"0-Sessions","**/*.md"),
        ("vault-current",VAULT/"1-Projects","**/*.md"),
        ("rule",HOME/".agents/skills","*/SKILL.md"),
    ):
        for p in sorted(root.glob(mask)):
            if safe(p):
                yield group,p
    for p in (HOME/".claude/CLAUDE.md",HOME/".agents/pstack/TEAM.md",HOME/".claude/skills/kickoff/SKILL.md",HOME/".claude/skills/hx-router/SKILL.md"):
        if p.is_file() and safe(p):
            yield "rule",p
    for name in ("docs/ARCHITECTURE.md","docs/FINDINGS.md","bench/RESULTS.md"):
        p=ROOT.parents[1]/name
        if p.is_file() and safe(p):
            yield "design",p
