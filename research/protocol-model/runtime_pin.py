from collections import deque
from engine import Case

OLD, TARGET = ("A","B"), ("C","A")

def model(mutant=False):
    def moves(s):
        pc, installed, pair = s
        if pc:
            yield "exit", ("",installed,pair)
        if not pc and pair != TARGET:
            yield "verify reviewed export", ("verified",installed,pair)
        if pc == "verified":
            yield "install verified export", ("installed",True,pair)
        if pc == "installed":
            yield "stage pointer", ("staged",installed,("C","B") if mutant else pair)
        if pc == "staged":
            yield "replace current pointer", ("",installed,TARGET)
    return Case(f"pin/three distinct installs/mutant={mutant}", ("",False,OLD), moves,
                {"R1":lambda s:s[2]==OLD or (s[1] and s[2]==TARGET)}, {"L1":lambda s:s[2]==TARGET})

def eventual_pin(broken=False):
    spec = model()
    seen = {spec.initial}
    queue = deque(seen)
    while queue:
        for _, child in spec.moves(queue.popleft()):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    winning = {s for s in seen if s[2]==TARGET}
    ranks = [len(winning)]
    while True:
        more = set()
        for s in seen-winning:
            out = {v for a,v in spec.moves(s) if a!="exit"}
            if broken and not s[0] and s[1]:
                out.clear()
            if out and out<=winning:
                more.add(s)
        if not more:
            break
        winning.update(more)
        ranks.append(len(winning))
    return dict(property="L2", mutant=broken, states=len(seen), ranks=ranks, trapped=sorted(seen-winning))


def rollback_retry(fixed_target=False):
    def moves(state):
        phase, pair = state
        if phase in ("start", "retry"):
            result = ("B","A") if fixed_target else tuple(reversed(pair))
            yield "publish requested rollback", ("published" if phase == "start" else "returned", result)
        if phase == "published":
            yield "reply arrives", ("returned", pair)
            yield "reply lost, repeat request", ("retry", pair)
    return Case(f"rollback retry/fixed target={fixed_target}", ("start",("A","B")), moves,
                {"R2": lambda s: s[0] != "returned" or s[1][0] == "B"})
