from engine import Case

def model(n, compare=False):
    def moves(state):
        owner, callers = state
        for i, pc in enumerate(callers):
            def step(next_pc, next_owner=owner):
                return next_owner, callers[:i] + (next_pc,) + callers[i + 1:]
            if pc == "try" and owner == -2:
                yield f"{i} observes dead owner", step("stale")
            if pc == "try" and owner == -1:
                yield f"{i} exclusively creates lock and enters", step("inside", i)
            if pc == "stale":
                yield f"{i} resolves stale observation", step("try", owner if compare and owner != -2 else -1)
            if pc == "inside":
                yield f"{i} releases", step("done", -1)
    return Case(f"lock/{n}/generation-control={compare}", (-2, ("try",) * n), moves,
                {"K1": lambda s: s[1].count("inside") <= 1})
