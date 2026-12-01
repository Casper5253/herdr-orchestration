from engine import Case

def model(n, mutant=False):
    def moves(s):
        lines, step = s
        if step < 0:
            for i in range(n):
                yield f"lock for evidence {i}", (lines,i)
        else:
            yield "exit before replace", (lines,-1)
            append = step not in lines or (mutant and len(lines) < 2*n)
            yield "merge by stable id and publish", (lines + ((step,) if append else ()), -1)
    return Case(f"harvest/{n} IDs/mutant={mutant}", ((),-1), moves,
                {"H1":lambda s:len(s[0])==len(set(s[0]))})
