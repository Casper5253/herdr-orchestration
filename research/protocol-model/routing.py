def advance(state, event):
    if event == "decision":
        return "routed" if state == "unseen" else None
    if event == "outcome" and state in ("routed", "reported"):
        return "reported"
    return None
