from engine import Case

def lead(control=False):
    def moves(s):
        phase, count = s
        if phase == 0:
            yield "persist pending baseline", (1,count)
        if phase == 1:
            yield "observe same-session fresh lower sample", (2,count)
        if phase == 2 and count < 2:
            yield "publish guard increment", (3,1 if control else count + 1)
        if phase == 3:
            yield "exit before pending cleanup", (2,count)
            yield "clear pending", (4,count)
    return Case(f"lead/one recovery/two confirmations/control={control}", (0,0), moves,
                {"C4": lambda s: s[1] <= 1})

def worker(limit=2, mutant=""):
    def moves(s):
        phase, delivery, idle, count, sent, bad = s
        yield "terminal changes activity", (phase,delivery,not idle,count,sent,bad)
        if delivery:
            yield "release delivery", (phase,False,idle,count,sent,bad)
        elif phase == "free" or mutant == "overlap":
            yield "admit ordinary delivery", (phase,True,idle,count,sent,bad)
        if phase == "free" and not delivery and idle and count < limit + int(mutant == "extra charge"):
            yield "eligible after cooldown; charge guard", ("guard",False,idle,count+1,sent,bad)
        if phase == "guard":
            yield "publish session reservation", ("reserved",delivery,idle,count,sent,bad)
            yield "exit before reservation", ("free",delivery,idle,count,sent,bad)
        if phase == "reserved":
            yield "validate checkpoint and mark requested", ("requested",delivery,idle,count,sent,bad)
        if phase == "requested" and (idle or mutant == "busy"):
            yield "host accepts on observed sample", ("sent",delivery,idle,count,sent+1,bad or not idle)
        if phase in ("sent","unknown"):
            yield "appropriate proof and release", ("free",delivery,idle,count,sent,bad)
        if phase in ("reserved","requested","sent"):
            yield "interruption, effect unknown", ("unknown",delivery,idle,count,sent,bad)
    return Case(f"worker/budget={limit}/{mutant}", ("free",False,True,0,0,False), moves,
                {"C1":lambda s:s[0] in ("free","guard") or not s[1],
                 "C2":lambda s:not s[5], "C3":lambda s:s[4]<=1, "C-budget":lambda s:s[4]<=limit},
                {"L1":lambda s:s[0]=="free" and not s[1]})
