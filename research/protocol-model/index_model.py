"""Quiescent verified reads and repair after a ledger/index publication gap."""
from engine import Case


def model(n, verify=True, sync=True):
    def moves(state):
        ledger, index, bad = state
        for i, stage in enumerate(ledger):
            bit = 1 << i
            if stage < 2:
                changed = list(ledger)
                changed[i] += 1
                yield f"publish project {i} lifecycle {stage+1}", (tuple(changed), index, bad)
            if sync:
                target = index | bit if stage == 1 else index & ~bit
                yield f"sync partition {i} from ledger", (ledger, target, bad)
            if index & bit:
                returned = stage == 1 if verify else True
                yield f"read indexed task {i}", (ledger, index, bad or (returned and stage != 1))

    def consistent(state):
        ledger, index, _ = state
        return all(bool(index & (1 << i)) == (stage == 1) for i, stage in enumerate(ledger))

    # Freeze the ledger during recovery. A subsequent close cannot count as a repair.
    return Case(f"index/{n}/verify={verify}/sync={sync}", ((0,)*n, 0, False), moves,
                {"I1": lambda s: not s[2]}, {"I2": consistent},
                lambda action: action.startswith("sync partition"))
