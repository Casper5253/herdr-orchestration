from engine import Case

def ownership(n, authoritative=False):
    def moves(state):
        mask, leased, phase = state
        if phase == 0:
            for i in range(n):
                if not (mask & (1 << i)) and not (mask if authoritative else leased):
                    yield f"publish ledger for task {i}", (mask | (1 << i), leased, 1)
        else:
            yield "exit; recover dead owner's locks", (mask, leased, 0)
            if phase == 1:
                yield "publish lease partition", (mask, True, 2)
            if phase == 2:
                yield "sync index and return", (mask, leased, 0)
    return Case(f"file/{n}/authoritative={authoritative}", (0, False, 0), moves,
                {"T1": lambda s: s[0].bit_count() <= 1})

def closure(checked_only=False, mutant=False):
    def moves(s):
        status, checkpoint, attempts = s
        if status == "open":
            yield "publish validated checkpoint", ("staged", not mutant, attempts)
            if not checked_only:
                yield "set status done", ("done", checkpoint, attempts)
                yield "set status failed", ("failed", checkpoint, 1)
        if status == "staged":
            yield "commit completion", ("done", checkpoint, attempts)
            yield "exit before ledger commit", ("open", checkpoint, attempts)
        if status == "failed" and attempts == 1:
            yield "retry after lost reply", ("failed", checkpoint, 2)
    return Case(f"closure/checked={checked_only}/mutant={mutant}", ("open",False,0), moves,
                {"T2": lambda s: s[0] != "done" or s[1], "T3": lambda s: s[2] <= 1})


def current_closure(double_charge=False):
    def moves(s):
        status, checkpoint, attempts = s
        if status == "open":
            yield "publish validated checkpoint", ("staged", True, attempts)
            yield "enter failed", ("failed", checkpoint, 1)
        if status == "staged":
            yield "commit done", ("done", checkpoint, attempts)
            yield "exit before done commit", ("open", checkpoint, attempts)
        if status == "failed":
            yield "retry same failure", ("failed", checkpoint, 2 if double_charge else attempts)
    return Case(f"current status paths/double charge={double_charge}", ("open",False,0), moves,
                {"T2": lambda s: s[0] != "done" or s[1], "T3": lambda s: s[2] <= 1})
