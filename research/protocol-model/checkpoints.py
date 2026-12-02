"""Ordinary checkpoint publication and same-file completion/harvest interleaving."""
from engine import Case


def first_publication(retry=True):
    def moves(state):
        phase, reference, contents = state
        if phase == "ready" and not contents and (retry or not reference):
            yield "commit checkpoint reference", ("writing", True, contents)
        if phase == "writing":
            yield "exit before publishing bytes", ("ready", reference, contents)
            yield "publish checkpoint bytes", ("ready", reference, True)
    return Case(f"first checkpoint/retry={retry}", ("ready", False, False), moves,
                {"P1": lambda s: s[0] != "ready" or not s[1] or s[2]},
                {"P2": lambda s: s[1] and s[2]})


def preserve_step(shared_lock=True):
    def moves(state):
        close, step, saved, captured = state
        if close == "ready" and (step != "locked" or not shared_lock):
            yield "completion locks and reads checkpoint", ("locked", step, saved, saved)
        if close == "locked":
            yield "completion exits before replace", ("ready", step, saved, False)
            yield "completion publishes captured Steps", ("done", step, captured, False)
        if step == "ready" and (close != "locked" or not shared_lock):
            yield "harvest locks checkpoint", (close, "locked", saved, captured)
        if step == "locked":
            yield "harvest exits before replace", (close, "ready", saved, captured)
            yield "harvest publishes step and returns", (close, "ack", True, captured)
    return Case(f"checkpoint shared lock={shared_lock}", ("ready","ready",False,False), moves,
                {"H2": lambda s: s[1] != "ack" or s[2]})
