import json
import checkpoints, compaction, delivery, harvest, index_model, locks, receipts, runtime_pin, sessions, slots, tasks
from engine import explore

def main():
    for n in (1, 2, 3):
        expect(locks.model(n), ("K1",) if n > 1 else ())
        expect(locks.model(n, True))
        expect(tasks.ownership(n), ("T1",) if n > 1 else ())
        expect(tasks.ownership(n, True))
    expect(tasks.closure(), ("T2", "T3"), vintage="Dec 1")
    expect(tasks.closure(True))
    expect(sessions.model(1))
    expect(sessions.model(2), ("S1",))
    expect(compaction.lead(), ("C4",), vintage="Dec 1")
    expect(compaction.lead(True))
    expect(compaction.worker(1))
    expect(compaction.worker(2), ("C3",))
    for spec in (delivery.model(), harvest.model(1), harvest.model(2), runtime_pin.model(), receipts.model()):
        expect(spec)
    for contenders in (2, 3):
        for panes in (0, 1, 2):
            expect(slots.model(contenders, panes))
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
    continuation()


def expect(case, failures=(), trapped=(), **labels):
    row = explore(case)
    print(json.dumps({**labels, **row}))
    assert set(row["shortest"]) == set(failures), case.name
    assert {p for p, count in row["states_without_recovery"].items() if count} == set(trapped), case.name


def continuation():
    expect(tasks.current_closure())
    expect(tasks.current_closure(True), ("T3",), mutation_target="T3")
    expect(compaction.lead(True))
    expect(checkpoints.first_publication(), ("P1",))
    expect(checkpoints.first_publication(False), ("P1",), ("P2",), mutation_target="P2")
    expect(checkpoints.preserve_step())
    expect(checkpoints.preserve_step(False), ("H2",), mutation_target="H2")
    for n in (1, 2):
        expect(index_model.model(n))
    expect(index_model.model(2, verify=False), ("I1",), mutation_target="I1")
    expect(index_model.model(2, sync=False), trapped=("I2",), mutation_target="I2")
    expect(runtime_pin.rollback_retry(), ("R2",))
    expect(runtime_pin.rollback_retry(True))
    expect(compaction.worker(1,"extra charge"), ("C3","C-budget"), mutation_target="C-budget")
    for spec, disabled in [
        (delivery.model(), {"mark stale claim uncertain"}),
        (compaction.worker(1), {"appropriate proof and release"}),
        (runtime_pin.model(), {"replace current pointer"}),
    ]:
        expect(spec)
        original = spec.moves
        def restricted(state):
            return ((a, v) for a, v in original(state) if a not in disabled)
        spec.moves = restricted
        expect(spec, trapped=("L1",), mutation_target="L1", disabled=sorted(disabled))
if __name__=="__main__":
    main()
