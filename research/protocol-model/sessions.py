from engine import Case

def model(n):
    def moves(s):
        assigned, closed, holder = s
        for i in range(n):
            if closed & (1 << i):
                continue
            if holder == -1 and not assigned & (1 << i):
                yield f"assign build in project {i}", (assigned | (1 << i), closed, i)
            yield f"close build in project {i}", (assigned & ~(1 << i), closed | (1 << i), -1)
    return Case(f"shared seat/{n} projects same local id", (0,0,-1), moves,
                {"S1": lambda s: s[0] == (0 if s[2] < 0 else 1 << s[2])})
