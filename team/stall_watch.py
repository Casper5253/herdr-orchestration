"""Lead-side stall watch for team v1 (creator, 19 Dec: "everyone stopped working
mere minutes after I left ... This must be fixed consistently, quickly").

What went wrong on 18 Dec: two agent messages sat unsent in Codex composers
(paste burst: Enter landed as a newline), the seats they were meant to wake
stayed idle, every other seat waited on them, and nothing woke the lead for
about 2.5 hours.

The lead runs this in the background (Claude Code `run_in_background`). It:
  A. submits an agent message stuck in an idle Codex composer (text starting
     with `<hc from=` or `[team`, never anything the creator typed), the same
     as the lead did by hand 17 times on 18 Dec;
  B. exits, which wakes the lead, as soon as a worker seat has been idle
     on the same turn for IDLE_MIN minutes, naming those seats;
  C. exits after HEARTBEAT_MIN minutes anyway, so the lead wakes at least
     once an hour;
  D. tells the owning pod lead the moment a cloud worker ends a turn
     (dev-cloud1 -> sol1, dev-cloud2 -> sol2). Cloud Devins cannot run hx say,
     so on 18 Dec Cloud 2's finished report sat on its own screen for hours
     (creator, 19 Dec: "how do we make sure the pod leads pick up on the cloud
     workers actions and messages. this is their responsibility").
  E. uses the activated hx runtime to compact ready workers including Astra.
     The peer runs --peer-lead in the foreground of a sustained shell in its
     own terminal. Yield the tool call and retain the session for the entire
     watch. Never detach Python from a shell that is going to exit. Both
     modes start in the team project. --once is observational in both modes.
     Runtime activation restarts only the context code between passes. The
     launcher, its parent, the peer lock and the heartbeat remain in place.
  F. tells the owning Sol when a local builder has stood still for TELL_MIN
     minutes, with the next line of its queue, and wakes the lead only when it
     still stands still after LEAD_MIN (22 Dec: four builders were not in the
     list at all, and a Devin ends a turn as "done", which nothing looked at).
Each exit prints one JSON line. The lead re-tasks idle seats and relaunches.
A seat already reported on the same turn is only reported again after
REPEAT_MIN minutes, so relaunching does not loop.
"""
import argparse
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STATE = Path(os.environ.get("USERPROFILE", "~")) / ".herdr-team" / "state"
LOG = STATE / "stall-watch.jsonl"
SEEN = STATE / "stall-watch-reported.json"
PID = STATE / "stall-watch.pid"
# "<hc>" = an hc system notice (for example "<hc>t8s dev-cloud2 exited</hc>"),
# never creator-typed; left unsent it blocks every later hx say (19 Dec, Q-2053).
AGENT_PREFIXES = ("<hc from=", "[team", "<hc>", "[hx] stall: dev-", "[hx] escalation: dev-")
SKIP_NAMES = ("dev-muse",)
POINTER = Path.home() / ".hx-runtime" / "current"
_loaded_root = None


def _activated_module(*, restart=False):
    """Only the sole context runner can restart, after its previous pass returns."""
    global _loaded_root
    if not POINTER.is_file():
        return None
    lines = POINTER.read_text(encoding="utf-8").splitlines()
    if not lines or len(lines) > 2 or not lines[0]:
        return None
    root = Path(lines[0])
    if not root.is_absolute() or not (root / "hx" / "context_watch.py").is_file():
        return None  # pre-activation and rollback
    if not (root / "hx" / "__init__.py").is_file():
        return None
    root = root.resolve()
    if "hx" in sys.modules:
        cached = Path(sys.modules["hx"].__file__).resolve().parents[1]
        if cached != root:
            if not restart or cached != _loaded_root:
                return None  # refuse mid-pass switches and unowned imports
            # hx uses absolute imports. Replace the entire package together
            # so a new controller cannot reuse the previous host or policy.
            for name in tuple(sys.modules):
                if name == "hx" or name.startswith("hx."):
                    del sys.modules[name]
            sys.path[:] = [p for p in sys.path if p != str(cached)]
            importlib.invalidate_caches()
    if not sys.path or sys.path[0] != str(root):
        sys.path.insert(0, str(root))
    sys.dont_write_bytecode = True
    _loaded_root = root
    from hx import context_watch
    return context_watch


def _activated_pass():
    module = _activated_module()
    return module.watch_pass if module else None


def _compatible(module):
    return all(callable(getattr(module, name, None)) for name in ("run_peer", "watch_pass"))


_regular_error = None
_regular_module = None


def compact_ready(ready):
    """Keep regular heartbeat duties running if context work goes inactive."""
    global _regular_error, _regular_module

    def inactive(reason, **detail):
        global _regular_error
        if reason != _regular_error:
            log(dict(type="context-inactive", mode="regular", reason=reason, **detail))
            _regular_error = reason

    def verify(_owner):
        if _activated_module() is not _regular_module:
            inactive("runtime-changed")
            raise RuntimeError("runtime-changed")

    try:
        module = _activated_module(restart=True)
        if not module:
            return inactive("runtime-changed" if _regular_module else "runtime-unavailable")
        if not _compatible(module):
            return inactive("runtime-incompatible")
        if _regular_module is not None and module is not _regular_module:
            log(dict(type="context-restarted", mode="regular"))
            _regular_error = None
        _regular_module = module
        module.watch_pass(ready, log, verify=verify)
        if _regular_error and _activated_module() is module:
            log(dict(type="context-active", mode="regular"))
            _regular_error = None
    except Exception as exc:
        if _regular_error != "runtime-changed":
            inactive("runtime-error", error=type(exc).__name__)


def foreground_peer(a):
    def report(event):
        log(event)
        print(json.dumps(event), flush=True)

    def ready():
        return {t["address"]: t["turn"] for t in terminals()
                if t.get("address") and t["address"] != a.lead
                and t.get("name") not in SKIP_NAMES
                and t.get("status") in ("idle", "done") and type(t.get("turn")) is int}

    def restart():
        nonlocal module
        fresh = _activated_module(restart=True)
        if fresh is module or not _compatible(fresh):
            return None
        module = fresh
        return getattr(module, "_peer_session", None)

    try:
        module = _activated_module()
        if _compatible(module):
            # A pre-restart release still owns its original peer interface.
            options = {"restart": restart} if hasattr(module, "_peer_session") else {}
            return module.run_peer(ready, report, lock_path=STATE / "peer-watch",
                                   runtime_current=lambda: _activated_module() is module,
                                   interval=a.interval, heartbeat_min=a.heartbeat_min, **options)
        report(dict(type="context-inactive", mode="peer",
                    reason="runtime-incompatible" if module else "runtime-unavailable"))
    except Exception as exc:
        report(dict(type="context-inactive", mode="peer", reason="watch-error",
                    error=type(exc).__name__))
    return 1


def hc(*args, timeout=20):
    r = subprocess.run(["hc", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return r.stdout


def log(event):
    event["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")


def terminals():
    data = json.loads(hc("ls", "--json") or "[]")
    items = data if isinstance(data, list) else data.get("terminals", [])
    return [t for t in items if t.get("state") == "live"]


def stuck_composer(screen):
    """Text of an agent message sitting in a Codex composer, else None."""
    lines = screen.splitlines()
    prompt = None
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].lstrip().startswith("›"):
            prompt = i
            break
    if prompt is None:
        return None
    text = lines[prompt].lstrip()[1:].strip()
    if text.startswith(AGENT_PREFIXES):
        return text
    # A long message scrolls the composer ("↑" on its first line), hiding the
    # sender tag; an agent message still ends in "</hc>", which the creator
    # never types (19 Dec: Sol 2's report sat unsent in Astra's composer).
    if text.endswith("↑"):
        block = []
        for line in lines[prompt + 1:]:
            if not line.strip():
                break
            block.append(line.strip())
        # The pane wraps long lines, so the closing tag can split as "</" + "hc>".
        if block and "".join(block).replace(" ", "").endswith("</hc>"):
            return text
    return None


STUCK_SEC = 25
OUTBOX = Path.home() / "Documents/Projects/herdr-orchestration/.hx/outbox"
OPEN_HOURS = 2


def composer_lines(screen):
    lines = screen.splitlines()
    starts = [i for i, l in enumerate(lines) if l.lstrip().startswith("›")]
    return lines[starts[-1]:] if starts else None


def open_texts(target, root=None):
    """The exact texts hx typed for this seat lately and never saw delivered."""
    out = set()
    if root is not None:
        roots = [root]
    else:
        roots = [OUTBOX]
        worktrees = Path.home() / ".worktrees" / "herdr-orchestration"
        if worktrees.is_dir():
            roots.extend(sorted(worktrees.glob("*/.hx/outbox")))
    for base in roots:
        for f in base.glob("*/*.json"):
            try:
                if time.time() - f.stat().st_mtime > OPEN_HOURS * 3600:
                    continue
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if d.get("target") == target and not d.get("delivered") and d.get("text"):
                out.add("".join(d["text"].split()))
    return out


# The scheduled task hx-team-stalls types this without tag or record (29 Dec 12:17: two
# of them blocked t132 and the whole team stood still). Only this fixed wording passes.
# hx handoff_check types this fixed sentence without an outbox record (30 Dec 20:15: it
# blocked the director's composer for over an hour).
HANDOFF_NOTICE = re.compile(r"Idlehand-off[0-9a-f]{32}\([a-z-]+\)fromdev-[a-z0-9-]+todev-[a-z0-9-]+"
                            r"stillhasnoobservednewturnafter60seconds\."
                            r"Inspecttheexistinghand-off\.Theoriginalreportwasnotresent\.")
STALL_NOTICE = re.compile(r"(?:\[hx\]escalation:dev-[a-z0-9-]+stallremainsunresolvedafter\d+m\.)?"
                          r"\[hx\]stall:dev-[a-z0-9-]+hasbeenworkingfor\d+mwithoutascreenchange\.Lastline:"
                          r"←foragents·\?forshortcuts(?:⚠\d+warnings?·f2toview)?")


def only_agent_text(screen, target, root=None):
    """True when the composer is, character for character, messages hx sent to this seat.

    29 Dec, Q-3346: a prefix test sent a human draft along, and a tag test still passed
    a scrolled box. So: no scrolled box, no loose tags, only a literal match with open
    records (white space ignored, the pane wraps). Unsure means no key."""
    lines = screen.splitlines()
    starts = [i for i, l in enumerate(lines) if l.lstrip().startswith("›")]
    if not starts:
        return False
    ends = [i for i, l in enumerate(lines) if i > starts[-1] and re.match(r"\s*GPT-\d", l)]
    if not ends:
        return False
    box = "".join("".join([lines[starts[-1]].lstrip()[1:], *lines[starts[-1] + 1:ends[-1]]]).split())
    if box and not STALL_NOTICE.sub("", box):
        return True
    box = STALL_NOTICE.sub("", box)
    tagged = re.findall(r'(<hcfrom="[^"<>]*"|<hc)>(.*?)</hc>', box)
    if not tagged or re.sub(r'<hc(?:from="[^"<>]*")?>.*?</hc>', "", box):
        return False
    known = open_texts(target, root)
    for opening, part in tagged:
        # "<hc>" is a host system notice, never creator-typed (see AGENT_PREFIXES).
        # Tagged agent text still needs an exact open outbox record.
        if opening == "<hc" or part in known or HANDOFF_NOTICE.fullmatch(part):
            continue
        return False
    return True


def away_from_bottom(screen):
    """Codex is scrolled up when it offers Back to bottom; Enter is not a submit proof there."""
    return "Back to bottom" in (screen or "")


def free_stuck(addr, name, text, since, now, press=None, screen=None, escape=None,
               working=True):
    """Press Enter for an agent message that keeps sitting in a Codex composer.

    29 Dec: hx could not prove its own Enter, wrote "uncertain, do not retry", and
    drain_queue skips that state for good, so reports sat unsent in Sol-orch's box.
    Only text that starts with an agent tag, unchanged for STUCK_SEC, read again
    right before the key. Never retypes, so nothing can arrive twice."""
    press = press or (lambda: hc("keys", addr, "enter"))
    escape = escape or (lambda: hc("keys", addr, "esc"))
    screen = screen or (lambda: hc("read", addr))
    first = since.get(addr)
    if not first or first[0] != text:
        since[addr] = [text, now, 0]
        return False
    if now - first[1] < STUCK_SEC or first[2] >= 4:
        return False
    shot = screen()
    if stuck_composer(shot) != text or not only_agent_text(shot, name):
        since.pop(addr, None)
        return False
    if away_from_bottom(shot):
        if working:  # Escape stops a running turn; wait until the seat is idle
            return False
        escape()
        time.sleep(1)
        shot = screen()
        if away_from_bottom(shot) or stuck_composer(shot) != text or not only_agent_text(shot, name):
            return False
    if composer_lines(screen()) != composer_lines(shot):  # the match takes seconds
        return False
    press()
    first[1], first[2] = now, first[2] + 1
    time.sleep(3)
    gone = stuck_composer(screen()) != text
    log({"type": "freed" if gone else "still-stuck", "seat": name, "address": addr, "try": first[2], "text": text[:90]})
    return gone


CLOUD_OWNER = {"dev-cloud1": "sol1", "dev-cloud2": "sol2"}
LOCAL_OWNER = {"dev-devin1": "sol1", "dev-opencode1": "sol1",
               "dev-devin2": "sol2", "dev-opencode2": "sol2"}
WORKER_NAMES = (*CLOUD_OWNER, *LOCAL_OWNER)
# Deep Astra does own work, so an idle Astra is reported while workers are busy too.
REPORTED_NAMES = (*WORKER_NAMES, "dev-astra-deep")
QUEUES = Path.home() / "Documents/Projects/herdr-orchestration/.hx/queue"
TELL_MIN, LEAD_MIN = 3, 15
QUEUE_HOURS = 4


def next_line(name, queues=None):
    """The builder's own busy line, else its first free line that waits for nothing.

    A queue nobody touched for QUEUE_HOURS is history, not work (26 Dec: 49 alerts
    in one day pointed Sol 1 and Sol 2 at lines from the day before)."""
    path = (queues or QUEUES) / f"{name.removeprefix('dev-')}.md"
    try:
        if time.time() - path.stat().st_mtime > QUEUE_HOURS * 3600:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [x[2:].strip() for x in text.splitlines() if x.startswith("- ")]
    busy = [x for x in lines if x.startswith("[busy")]
    free = [x for x in lines if not x.startswith("[") and "waits for" not in x]
    return (busy + free + [None])[0]


def tell_local_owner(name, addr):
    line = next_line(name)
    if line:  # a brief path makes hx say check it as a new brief and refuse
        line = " ".join(w.rsplit("/", 1)[-1] if ".hx/briefs/" in w else w for w in line.split())
    work = (f"Its next line: {line[:220]} Point it at that one line; its turn ends only with the report of that line."
            if line else "Its queue has no current line. If its last brief is reported, it is free: tell the lead once, or leave it.")
    text = f"{name} ({addr}) has stood still for {TELL_MIN} minutes. {work}".replace("\n", " ")
    try:
        receipt = send_notice(f"still:{name}", LOCAL_OWNER[name], text)
    except Exception as e:  # never let an alert kill the watch
        receipt = f"error {str(e)[:150]}"
    log({"type": "builder-still", "seat": name, "owner": LOCAL_OWNER[name], "receipt": receipt})


def send_notice(topic, owner, msg):
    """Send, and try a held notice again. 23 Dec: three notices met another worker's
    message to the same seat, stayed "delivery in flight" and nobody was told."""
    hx = shutil.which("hx") or shutil.which("hx.cmd") or "hx"
    def run(*args):
        r = subprocess.run([hx, "say", *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=240)
        return (r.stdout or r.stderr).strip()[-160:]
    receipt = run("--topic", topic, owner, msg)
    for _ in range(6):
        held = re.search(r"([0-9a-f]{32}) -> \S+: pending \((?:delivery in flight|receiver moved on|composer not empty)", receipt)
        if not held:
            break
        time.sleep(8)
        receipt = run("--pending", held[1])
    return receipt


def tell_owner(name, addr, turn):
    owner = CLOUD_OWNER.get(name)
    if not owner:
        return
    msg = (f"[team from dev-lead] {name} ({addr}) ended turn {turn} and is idle. "
           f"Its report is on its own screen, it cannot hx say. Read it now with "
           f"hc read {addr}, gate it, and give it the next unit so it is never idle.")
    try:
        receipt = send_notice(f"stall:{name}", owner, msg)
    except Exception as e:  # never let an alert kill the watch
        log({"type": "error", "where": "tell_owner", "error": str(e)[:200]})
        return
    log({"type": "cloud-finished", "seat": name, "turn": turn, "owner": owner, "receipt": receipt})


HUNG_MIN = 20       # minutes a working seat may show the same screen
HUNG_POLL = 60      # seconds between two looks at a working seat


def screen_print(text):
    """The screen without what moves by itself: timers, counters and spinners.

    23 Dec: Cloud 1 "worked" 68 minutes on one hung shell command while only
    its clock and spinner moved, so nobody was woken."""
    rows = [re.sub(r"[\d\W_]+", " ", row).strip() for row in (text or "").splitlines()]
    return "\n".join(r for r in rows if r and not r.startswith(("Tip", "Use ", "Update v")))


def lost_connection(screen):
    """A cloud seat whose prompt died keeps saying Thinking (Cloud 1, 25 Dec, 12 minutes).
    Dead only when nothing but the spinner follows the error."""
    lines = [line.strip() for line in (screen or "").splitlines() if line.strip()]
    at = max((i for i, line in enumerate(lines) if "Agent error:" in line), default=-1)
    if at < 0 or "connection lost" not in " ".join(lines[at:at + 3]):
        return False
    after = " ".join(lines[at + 1:])
    return "Thinking" in after and not re.search(r"[\u2713\u2717\u25cf\u276d] (?!Guide)", after)


def hung_minutes(looks, addr, turn, text, now):
    """Minutes this seat has shown one unchanged screen on one turn."""
    shown = (turn, screen_print(text))
    prev = looks.get(addr)
    if not shown[1] or not prev or prev[0] != shown:
        looks[addr] = (shown, now)
        return 0.0
    return (now - prev[1]) / 60


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lead", default=os.environ.get("HC_TERMINAL_ID", "t5n"))
    ap.add_argument("--interval", type=int, default=20)
    ap.add_argument("--idle-min", type=float, default=5)
    ap.add_argument("--repeat-min", type=float, default=30)
    ap.add_argument("--heartbeat-min", type=float, default=50)
    ap.add_argument("--once", action="store_true", help="one pass, print state, exit")
    ap.add_argument("--peer-lead", action="store_true",
                    help="run attached under the peer for the whole watch, never detach")
    ap.add_argument("--rest", metavar="SEAT", help="let one seat rest, with --why and --minutes")
    ap.add_argument("--why", default="")
    ap.add_argument("--minutes", type=float, default=30)
    a = ap.parse_args()
    if a.rest:
        return give_rest(a.rest, a.why, a.minutes)
    if not a.once:
        STATE.mkdir(parents=True, exist_ok=True)
        if a.peer_lead:
            return foreground_peer(a)
        PID.write_text(str(os.getpid()))
    seen = json.loads(SEEN.read_text()) if not a.peer_lead and SEEN.exists() else {}
    # Keep the heartbeat and owner notices responsive during proof polling.
    # Never queue stale turns or exit halfway through a leased transaction.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return observe(a, seen, pool)


def tell_refused(a):
    """A queued brief that is refused at delivery never reaches the builder; its sender must hear it.
    23 Dec: Sol 1's brief for OpenCode 1 was refused for a reused item and only the log knew."""
    log_path = STATE / "drain-queued.log"
    size = log_path.stat().st_size if log_path.exists() else 0
    start = getattr(a, "drain_read", None)
    a.drain_read = size
    if start is None or size <= start:
        return
    with log_path.open("rb") as f:
        f.seek(start)
        lines = f.read(size - start).decode("utf-8", "replace").splitlines()
    for line in lines:
        hit = re.match(r"([0-9a-f]{32}) from dev-(\S+) -> dev-(\S+): (failed|expired)\b(.*)", line)
        if not hit:
            continue
        mid, sender, target, state, why = hit.groups()
        if sender in LOCAL_OWNER.values() or sender in CLOUD_OWNER.values():
            why = re.sub(r"\S*\.hx[\\/]briefs[\\/]", "", why).strip()[:300]
            receipt = send_notice(f"refused:{mid[:8]}", sender, f"[team from dev-lead] Your queued message {mid[:8]} for {target} was "
                                  f"not delivered: {state} {why}. {target} has not seen it; correct it and send it again.")
            log({"type": "queued-refused", "id": mid, "sender": sender, "target": target, "receipt": receipt})


def drain_queue(a):
    """Bring queued briefs to seats that have gone idle (Q-2653). One round at a time, in the background."""
    if a.once or a.peer_lead:
        return
    running = getattr(a, "drain", None)
    if running is not None and running.poll() is None:
        return
    hx = shutil.which("hx") or shutil.which("hx.cmd")
    if hx:
        with (STATE / "drain-queued.log").open("ab") as out:
            a.drain = subprocess.Popen([hx, "say", "--drain-queued"], cwd=QUEUES.parents[1], stdout=out, stderr=out,
                                       stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


COMPACTING = STATE / "devin-compacting.json"


def pool_warnings():
    """New 80 and 90 percent usage warnings, each once (Q-2827). An older hx has none."""
    hx = shutil.which("hx") or shutil.which("hx.cmd")
    if not hx:
        return []
    try:
        r = subprocess.run([hx, "pace", "--alerts"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=90, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in r.stdout.splitlines() if line.strip()] if r.returncode == 0 else []


def compaction_state(screen):
    """'running', 'done' or None, from the last lines a Devin seat shows after /compact."""
    rows = [r.strip() for r in screen.splitlines() if r.strip()][-14:]
    asked = max((i for i, r in enumerate(rows) if r.endswith("/compact")), default=None)
    if asked is None:
        return None
    after = " ".join(rows[asked + 1:])
    return "running" if "Compacting" in after else "done" if "Context compacted" in after else None


def free_after_compaction(ts):
    """23 Dec, twice: Devin compacts for about 8 minutes, hx stops waiting sooner, and the
    seat stayed locked with its next brief held until the lead unlocked it by hand."""
    try:
        busy = set(json.loads(COMPACTING.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        busy = set()
    before = set(busy)
    for t in ts:
        name, addr = t.get("name") or "", t.get("address")
        if not name.startswith("dev-devin") or t.get("status") not in ("idle", "done"):
            continue
        try:
            state = compaction_state(hc("read", addr))
        except (OSError, subprocess.SubprocessError):
            continue
        if state == "running":
            busy.add(addr)
        elif addr in busy:
            busy.discard(addr)
            if state != "done":
                continue
            hx = shutil.which("hx") or shutil.which("hx.cmd") or "hx"
            r = subprocess.run([hx, "context", "recover", name], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60, cwd=QUEUES.parents[1])
            owner = LOCAL_OWNER.get(name)
            receipt = owner and send_notice(f"compacted:{name}", owner, f"[team from dev-lead] {name} ({addr}) has finished "
                "its compaction and is unlocked. If a brief for it was held, send it now with hx say --pending and its full id.")
            log({"type": "devin-compacted", "seat": name, "recover": r.stdout.strip()[:120], "receipt": receipt})
    if busy != before:
        COMPACTING.write_text(json.dumps(sorted(busy)), encoding="utf-8")


RESTING = STATE / "resting.json"


REST_MAX_MIN = 60    # no rest outlives an hour without a new reason
SLOW_HOUR_MIN = 4    # fewer finished Jotarium items than this in an hour wakes the lead
SLOW = STATE / "slow-hour.json"


def resting(name, turn, now=None):
    """A rest the lead gave with --rest: {"dev-cloud2": {"turn": 78, "at": .., "minutes": 30, "why": ".."}}.

    25 Dec: a rest was a bare turn number and ended only on a new turn. A seat
    without work never gets one, so Astra and both cloud seats sat all day and
    nobody was told. A rest now needs a reason and runs out by itself."""
    try:
        rest = json.loads(RESTING.read_text(encoding="utf-8")).get(name)
        minutes = min(float(rest["minutes"]), REST_MAX_MIN)
        age = ((time.time() if now is None else now) - float(rest["at"])) / 60
        return rest["turn"] == turn and bool(rest["why"].strip()) and 0 <= age < minutes
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def give_rest(name, why, minutes):
    seat = next((t for t in terminals() if t.get("name") == name), None)
    if not seat or not why.strip() or not 0 < minutes <= REST_MAX_MIN:
        print(f"no rest given: needs a live seat, --why and at most {REST_MAX_MIN} minutes")
        return 2
    try:
        rests = json.loads(RESTING.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rests = {}
    rests[name] = {"turn": seat.get("turn"), "at": time.time(), "minutes": minutes, "why": why}
    RESTING.write_text(json.dumps(rests), encoding="utf-8")
    log({"type": "rest", "seat": name, "minutes": minutes, "why": why})
    print(f"{name} rests {minutes:g} minutes: {why}")
    return 0


def jotarium(name, body):
    env = lambda key: os.environ.get(f"JOTARIUM_{key}") or os.environ.get(f"QUESTLOG_{key}")
    request = urllib.request.Request(
        f"{env('URL') or 'http://127.0.0.1:4180'}/api/queries/{name}", json.dumps(body).encode(),
        {"content-type": "application/json", "authorization": f"Bearer {env('TOKEN_CLAUDE') or env('TOKEN')}"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)["data"]


def done_since(since, query=jotarium):
    """Items finished since an ISO time, or None when Jotarium cannot tell."""
    try:
        refs, body = set(), {"since": since, "limit": 50}
        for _ in range(10):
            page = query("recentActivity", body)["entries"]
            refs |= {e["item"]["ref"] for e in page
                     if e["activity"]["command"] == "setStatus" and e.get("item")}
            if len(page) < 50:
                break
            body["before"] = page[-1]["activity"]["createdAt"]
        return sum(query("getItem", {"ref": ref})["item"]["status"] == "done" for ref in refs)
    except Exception as e:  # Jotarium down: never let the count stop the watch
        log({"type": "error", "where": "done_since", "error": type(e).__name__})
        return None


ASKING_SECONDS = 45   # a seat may show a permission question this long


FULL_AFTER = 45_000  # tokens a compaction may leave behind on an 80K limit
CODEX_SESSIONS = Path.home() / ".codex" / "sessions"
SENDER = re.compile(r"\[team (?:report )?from (dev-(?:sol-orch|sol\d|astra-deep))\]")


def log_age(path, now):
    """Seconds since the newest row. Windows leaves the file time of an open log hours behind."""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - 200_000))
        stamps = re.findall(rb'^\{"timestamp":\s*"([^"]+)"', f.read(), re.M)
    if not stamps:
        return float("inf")
    return now - datetime.fromisoformat(stamps[-1].decode().replace("Z", "+00:00")).timestamp()


def last_compaction(path, tail=6_000_000):
    """(time, tokens left) of the newest finished compaction in one Codex session log, or None."""
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - tail))
        lines = f.read().decode("utf-8", "replace").splitlines()
    at = done = None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        body = row.get("payload") or {}
        if row.get("type") == "compacted":
            at = row.get("timestamp")
        elif at and body.get("type") == "token_count" and body.get("info"):
            done, at = (at, body["info"]["last_token_usage"]["total_tokens"]), None
    return done


def seat_of(path):
    """The seat that signed most of the messages this session sent."""
    names = {}
    with path.open("rb") as f:
        for line in f:
            if re.search(rb'"(?:custom_tool|function)_call"', line[:400]):
                for name in SENDER.findall(line.decode("utf-8", "replace")):
                    names[name] = names.get(name, 0) + 1
    return max(names, key=names.get) if names else path.stem[-12:]


def full_seats(seen, now, repeat_min=20, sessions=CODEX_SESSIONS):
    """Codex seats whose compaction leaves too much, so they compact again within minutes.

    25 Dec: the rule "clear above 45K" lived in a note. The director reached 65K and
    compacted all evening until the creator saw it."""
    out, newer = [], set()
    for path in reversed(sorted(sessions.glob("*/*/*/rollout-*.jsonl"))[-60:]):
        if log_age(path, now) > 900:
            continue
        seat = seat_of(path)
        if seat in newer:  # cleared since: a later session has the seat
            continue
        newer.add(seat)
        found = last_compaction(path)
        if not found or found[1] <= FULL_AFTER:
            continue
        key = f"full:{path.stem}"
        if now - seen.get(key, 0) >= repeat_min * 60:
            seen[key] = now
            out.append({"seat": seat, "left_after_compaction": found[1], "at": found[0],
                        "do": "handover file, let the turn end, /clear, point to the file"})
    return out


def asking_seats(ts, since, now, lead):
    """Seats that wait on a permission question. The lead answers those.

    25 Dec: Astra stood still on a delete question and the creator saw it first,
    because the watch only knew idle seats."""
    asking = {t["address"]: t for t in ts if t.get("status") == "blocked" and t.get("address") != lead
              and (t.get("name") or "").startswith("dev-")}
    for addr in [a for a in since if a not in asking]:
        del since[addr]
    out = []
    for addr, t in asking.items():
        first = since.setdefault(addr, now)
        if now - first >= ASKING_SECONDS and not resting(t["name"], t.get("turn")):  # the lead named why, for at most an hour
            out.append({"seat": t["name"], "address": addr, "waiting_s": round(now - first)})
    return out


def slow_hour(now, idle_names, count=done_since):
    """One check an hour of what was finished, kept across restarts of the watch."""
    try:
        last = json.loads(SLOW.read_text(encoding="utf-8"))["at"]
    except (OSError, ValueError, KeyError):
        last = 0
    if now - last < 3600:
        return None
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))
    done = count(since)
    if done is None:
        return None
    SLOW.write_text(json.dumps({"at": now, "done": done}), encoding="utf-8")
    log({"type": "hour", "done": done, "idle": idle_names})
    if done >= SLOW_HOUR_MIN:
        return None
    return {"type": "slow-hour", "done": done, "goal": SLOW_HOUR_MIN, "idle": idle_names}


def observe(a, seen, pool):
    active = None
    idle_since = {}   # address -> (turn, first_seen)
    stuck_since = {}  # address -> [text, since, presses], see free_stuck
    stuck_seen = {}   # diagnostics only, never permission to send keys
    looks = {}        # address -> ((turn, screen), first_seen) of working seats
    next_look = 0.0
    next_pool_check = 0.0
    start = time.time()
    last_status = {}  # address -> (status, turn) on the previous pass
    asking_since = {} # address -> first seen with a permission question
    while True:
        now = time.time()
        try:
            ts = terminals()
        except Exception as e:  # hc hiccup: log and retry
            log({"type": "error", "error": str(e)[:200]})
            time.sleep(a.interval)
            continue
        asking = [] if a.once or a.peer_lead else asking_seats(ts, asking_since, now, a.lead)
        if asking:
            event = {"type": "asking-seats", "seats": asking}
            log(event)
            print(json.dumps(event))
            return 0
        if not a.once and not a.peer_lead and now >= next_pool_check:
            next_pool_check = now + 600
            warnings = pool_warnings()
            if warnings:
                event = {"type": "pool-warning", "warnings": warnings}
                log(event)
                print(json.dumps(event))
                return 0
            try:
                full = full_seats(seen, now)
            except Exception as e:  # never let an alert kill the watch
                full = []
                log({"type": "error", "where": "full_seats", "error": str(e)[:200]})
            if full:
                SEEN.write_text(json.dumps(seen))  # or every relaunch reports it again
                event = {"type": "full-seats", "seats": full}
                log(event)
                print(json.dumps(event))
                return 0
        tell_refused(a)
        drain_queue(a)
        if not a.once and not a.peer_lead:
            try:
                free_after_compaction(ts)
            except Exception as e:  # never let an alert kill the watch
                log({"type": "error", "where": "free_after_compaction", "error": str(e)[:200]})
        idle = []
        hung = []
        ready = {}
        look = now >= next_look and not a.peer_lead and not a.once
        if look:
            next_look = now + HUNG_POLL
        for t in ts:
            addr, name = t.get("address"), t.get("name") or ""
            if not addr or addr == a.lead or name in SKIP_NAMES:
                continue
            status, turn = t.get("status"), t.get("turn")
            settled = status in ("idle", "done") and type(turn) is int
            if settled:
                ready[addr] = turn
            if a.peer_lead or not name:
                continue
            if settled and resting(name, turn):
                if t.get("agent") == "codex" and (text := stuck_composer(hc("read", addr))):
                    free_stuck(addr, name, text, stuck_since, now,
                               working=status not in ("idle", "done"))
                continue
            if status != "working":
                looks.pop(addr, None)
            elif look and name in WORKER_NAMES:
                screen = hc("read", addr)
                mins = hung_minutes(looks, addr, turn, screen, now)
                if mins >= 3 and lost_connection(screen):
                    mins = max(mins, HUNG_MIN)
                key = f"hung:{addr}:{turn}"
                if mins >= HUNG_MIN and now - seen.get(key, 0) >= a.repeat_min * 60:
                    seen[key] = now
                    hung.append({"seat": name, "address": addr, "turn": turn,
                                 "same_screen_min": round(mins, 1)})
            # drain_queue owns recovery via the durable hx outbox. A prefix on
            # screen can suppress a ready alert, never authorize keys.
            if t.get("agent") == "codex" and (settled or status == "working"):
                text = stuck_composer(hc("read", addr))
                if text:
                    ready.pop(addr, None)
                    free_stuck(addr, name, text, stuck_since, now,
                               working=status not in ("idle", "done"))
                else:
                    stuck_since.pop(addr, None)
                stuck_seen[addr] = (turn, text) if text else None
            prev_st = last_status.get(addr)
            last_status[addr] = (status, turn)
            if (status == "idle" and prev_st and not a.once
                    and (prev_st[0] != "idle" or prev_st[1] != turn)):
                tell_owner(name, addr, turn)
            if name in LOCAL_OWNER:
                if settled:
                    since = seen.setdefault(f"since:{addr}:{turn}", now)
                    told, woke = f"told:{addr}:{turn}", f"{addr}:{turn}"
                    if now - since >= TELL_MIN * 60 and told not in seen and not a.once:
                        seen[told] = now
                        SEEN.write_text(json.dumps(seen))
                        tell_local_owner(name, addr)
                    if (now - since >= LEAD_MIN * 60
                            and now - seen.get(woke, 0) >= a.repeat_min * 60):
                        idle.append({"seat": name, "address": addr, "turn": turn,
                                     "idle_min": round((now - since) / 60, 1)})
                continue
            if status != "idle":
                idle_since.pop(addr, None)
                continue
            prev = idle_since.get(addr)
            if not prev or prev[0] != turn:
                idle_since[addr] = (turn, now)
                continue
            mins = (now - prev[1]) / 60
            key = f"{addr}:{turn}"
            if mins >= a.idle_min and now - seen.get(key, 0) >= a.repeat_min * 60:
                idle.append({"seat": name, "address": addr, "turn": turn,
                             "idle_min": round(mins, 1)})
        if a.once:
            print(json.dumps({"type": "once", "idle": idle,
                              "stuck": {k: bool(v) for k, v in stuck_seen.items()}}))
            return 0
        if active is None or active.done():
            active = pool.submit(compact_ready, ready)
        # Leads and Sols waiting while workers run is the 20/20/60 split working:
        # report them only when every worker seat is idle too.
        workers_busy = any(t.get("status") not in ("idle", "done") for t in ts
                           if (t.get("name") or "") in WORKER_NAMES)
        if workers_busy:
            idle = [s for s in idle if s["seat"] in REPORTED_NAMES]
        quiet = [t.get("name") for t in ts if t.get("status") in ("idle", "done")
                 and t.get("name") in REPORTED_NAMES]
        slow = None if a.peer_lead else slow_hour(now, quiet)
        if slow:
            print(json.dumps(slow))
            return 0
        if idle:
            for s in idle:
                seen[f"{s['address']}:{s['turn']}"] = now
            SEEN.write_text(json.dumps(seen))
            event = {"type": "idle-seats", "seats": idle, **({"hung": hung} if hung else {})}
            log(event)
            print(json.dumps(event))
            return 0
        if hung:
            SEEN.write_text(json.dumps(seen))
            event = {"type": "hung-seats", "seats": hung}
            log(event)
            print(json.dumps(event))
            return 0
        if now - start >= a.heartbeat_min * 60:
            print(json.dumps({"type": "heartbeat"}))
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
