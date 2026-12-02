from engine import Case

def model(mutant=""):
    def moves(s):
        pc, record, effects = s
        if pc == "new":
            yield "persist accepted outbox record", ("ready","pending",0)
            if mutant == "lose":
                yield "accept and exit before publication", ("lost","absent",0)
        if pc == "ready" and record == "pending":
            yield "claim exclusively", ("held",record,effects)
            yield "expire or cancel", ("end","terminal",effects)
        if pc == "held":
            yield "unsent refusal or pressure hold", ("ready",record,effects)
            yield "over-pace refusal recorded failed", ("end","failed",effects)
            if effects < 2:
                yield "host accepts", ("after",record,effects+1)
        if pc in ("after","held"):
            yield "exit with exclusive claim", ("orphan",record,effects)
        if pc == "after":
            for outcome in ("delivered","uncertain"):
                yield "publish " + outcome, ("end",outcome,effects)
        if pc == "orphan":
            if mutant == "replay":
                yield "blind stale retry", ("ready","pending",effects)
            else:
                yield "mark stale claim uncertain", ("end","uncertain",effects)
    return Case(f"outbox/one durable record/{mutant}", ("new","absent",0), moves,
                {"B1":lambda s:s[0]=="new" or s[1]!="absent", "B2":lambda s:s[2]<=1},
                {"L1":lambda s:s[0]=="end"})
