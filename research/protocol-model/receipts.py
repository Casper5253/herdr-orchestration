from itertools import product
from engine import Case

def model(mutant=False):
    def moves(s):
        staged, saved, accepted = s
        if accepted:
            return
        if staged is None:
            for item in product((0,1), repeat=3):
                yield f"finish check {item}", (item,saved,False)
        else:
            yield "exit before publication", (None,saved,False)
            yield "publish receipt", (None,staged,False)
        if saved and (saved[0]==0 or mutant) and saved[1:]==(0,0):
            yield "verify requested tree and command", (staged,saved,True)
    return Case(f"receipt/two trees, commands, exits/mutant={mutant}", (None,None,False), moves,
                {"V1":lambda s:not s[2] or s[1]==(0,0,0)})
