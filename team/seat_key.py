"""Press the three routine keys a team seat needs, without a permission question.

    python -I seat_key.py keep-model <seat>   answer "Switch to ...?" with "Keep current model"
    python -I seat_key.py submit <seat>       press Enter on a team message that sits unsent
    python -I seat_key.py compact <seat>      type /compact in an idle seat with an empty composer

It reads the screen before every Enter and refuses the lead's seat, permission
questions and any text that is not a team message. Raw `hc keys` still asks.
"""
import json
import re
import subprocess
import sys
import time

TEAM = "dev"
PERMISSION = re.compile(
    r"Would you like to|requires approval|Yes, proceed|Press enter to confirm|Permission required"
    r"|Allow (once|always)|Do you want to|Approve|Reject", re.I)
PLACEHOLDER = re.compile(
    r"^(Ask Codex to do anything|Ask Devin to|Guide Devin|Find and fix a bug in|Explain this codebase|$)")
MARKS = {"codex": "›", "devin": "❭"}


class Refused(Exception):
    pass


def tail(screen, lines=16):
    return "\n".join([l for l in screen.splitlines() if l.strip()][-lines:])


def composer(screen, kind):
    """Text after the last prompt mark, or None when no composer is visible."""
    lines = screen.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        text = lines[i].strip()
        if text.startswith(MARKS[kind]):
            return text[1:].strip()
    return None


def model_choice(screen):
    """'switch', 'keep' or None: the option under the cursor of the model question."""
    end = tail(screen)
    if not re.search(r"Switch to \S+ for lower credit usage\?", end):
        return None
    if re.search(r"^\s*›\s*2\. Keep current model\s*$", end, re.M):
        return "keep"
    if re.search(r"^\s*›\s*1\. Switch to", end, re.M):
        return "switch"
    return "other"


def check_submit(screen, kind):
    if PERMISSION.search(tail(screen)) or model_choice(screen):
        raise Refused("a question is open on that screen; the lead answers it")
    text = composer(screen, kind)
    if text is None:
        raise Refused("no composer visible")
    if not re.match(r"(<hc from=|\[team )", text):
        raise Refused("no unsent team message in the composer")


def check_compact(screen, kind, status, typed=False):
    if status not in ("idle", "done"):
        raise Refused(f"seat is {status}; compact it at the end of its turn")
    if PERMISSION.search(tail(screen)) or model_choice(screen):
        raise Refused("a question is open on that screen")
    text = composer(screen, kind)
    if typed:
        if text != "/compact":
            raise Refused("the composer does not hold exactly /compact; nothing sent")
    elif text is None or not PLACEHOLDER.match(text):
        raise Refused("the composer is not empty")


def hc(*args):
    run = subprocess.run(["hc", *args], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=20)
    if run.returncode:
        raise Refused(f"hc {args[0]} failed: {run.stderr.strip()[:200]}")
    return run.stdout


def state(terminal):
    """`hc get` gives {"app", "state"}, `hc ls` the bare word."""
    status = terminal.get("status")
    return status.get("state") if isinstance(status, dict) else status


def find(seat, terminals):
    hits = [t for t in terminals
            if (t.get("labels") or {}).get("team") == TEAM
            and seat in (t.get("address"), t.get("name"), (t.get("labels") or {}).get("role"))]
    if len(hits) != 1:
        raise Refused(f"{len(hits)} live seats match {seat}")
    role = hits[0]["labels"].get("role")
    if role == "lead":
        raise Refused("never the lead's seat")
    kind = hits[0].get("agent")
    if kind not in MARKS:
        raise Refused(f"{kind} seats use hx compact and hx say")
    return hits[0]["address"], role, kind


def live(seat):
    """`hc ls` leaves the labels out, so read them for the terminals that could match."""
    hits = [t for t in json.loads(hc("ls"))["terminals"]
            if seat in (t.get("address"), t.get("name")) or t.get("name") == f"{TEAM}-{seat}"]
    return [{**t, "labels": json.loads(hc("get", t["address"])).get("labels")} for t in hits]


def main(argv):
    if len(argv) != 2 or argv[0] not in ("keep-model", "submit", "compact"):
        print(__doc__)
        return 2
    verb, seat = argv
    try:
        t, role, kind = find(seat, live(seat))
        read = lambda: hc("read", t)
        screen = read()
        if verb == "keep-model":
            choice = model_choice(screen)
            if choice == "switch":
                hc("keys", t, "down")
                time.sleep(0.6)
                choice = model_choice(read())
            if choice != "keep":
                raise Refused("the model question is not open with Keep current model selected")
            hc("keys", t, "enter")
            time.sleep(1)
            ok = model_choice(read()) is None
        elif verb == "submit":
            check_submit(screen, kind)
            hc("keys", t, "enter")
            time.sleep(1.5)
            try:
                check_submit(read(), kind)
                ok = False
            except Refused:
                ok = True
        else:
            status = lambda: state(json.loads(hc("get", t)))
            check_compact(screen, kind, status())
            hc("keys", t, "/")
            time.sleep(1)
            hc("keys", t, *"compact")
            time.sleep(0.8)
            check_compact(read(), kind, status(), typed=True)
            hc("keys", t, "enter")
            time.sleep(1.5)
            if composer(read(), kind) == "/compact":
                check_compact(read(), kind, status(), typed=True)
                hc("keys", t, "enter")
                time.sleep(1.5)
            ok = composer(read(), kind) != "/compact"
    except Refused as why:
        print(f"refused {verb} {seat}: {why}")
        return 1
    print(f"{verb} {role} ({t}): {'done' if ok else 'pressed, but the screen did not change; read it'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main(sys.argv[1:]))
