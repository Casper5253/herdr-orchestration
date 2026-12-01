import json
import compaction, delivery, harvest, locks, receipts, runtime_pin, sessions, slots, tasks
from engine import explore

def main():
    cases = [m for n in (1,2,3) for m in (locks.model(n),locks.model(n,True),tasks.ownership(n),tasks.ownership(n,True))]
    cases += [tasks.closure(),tasks.closure(True),sessions.model(1),sessions.model(2),compaction.lead(),compaction.lead(True),
              compaction.worker(1),compaction.worker(2),delivery.model(),harvest.model(1),harvest.model(2),runtime_pin.model(),receipts.model()]
    cases += [slots.model(n,p) for n in (2,3) for p in (0,1,2)]
    for spec in cases:
        print(json.dumps(explore(spec)))
    for spec, target in [(tasks.closure(True,True),"T2"),(delivery.model("lose"),"B1"),(delivery.model("replay"),"B2"),
                        (compaction.worker(2,"overlap"),"C1"),(compaction.worker(2,"busy"),"C2"),
                        (slots.model(3,0,True),"D1"),(harvest.model(2,True),"H1"),(runtime_pin.model(True),"R1"),(receipts.model(True),"V1")]:
        row = explore(spec)
        print(json.dumps({"mutation_target":target,**row}))
        assert target in row["shortest"], f"surviving mutation for {target}"
    for broken in (False,True):
        row = runtime_pin.eventual_pin(broken)
        print(json.dumps(row))
        assert bool(row["trapped"]) == broken
if __name__=="__main__":
    main()
