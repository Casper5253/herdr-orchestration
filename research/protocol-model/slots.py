from engine import Case

def model(n, panes, mutant=False):
    def moves(s):
        mask, owner, sampled = s
        if owner < 0:
            for i in range(n):
                if mask & (1 << i):
                    yield f"{i} finishes and releases", (mask & ~(1 << i),-1,False)
                else:
                    yield f"{i} reads fixed pane count then acquires slot table", (mask,i,False)
        else:
            yield "exit; recover lock", (mask,-1,False)
            if not sampled and mask.bit_count() + panes < 2 + int(mutant):
                yield "count active slots with previously sampled panes", (mask,owner,True)
            if sampled:
                yield "publish slot", (mask | (1 << owner),-1,False)
    return Case(f"slots/{n} contenders/{panes} fixed panes/mutant={mutant}", (0,-1,False), moves,
                {"D1":lambda s:s[0].bit_count()+panes<=2})
