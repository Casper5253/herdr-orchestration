# C4

**Measured root cause.** The lead confirmation writes the incremented guard and later removes its pending baseline.

**Proposed change.** Give each pending recovery a stable identity. Publish its consumption and increment in the same guard update. Under the lock clear only a matching pending operation. Retry must finish cleanup without another charge.

**Acceptance.** The existing red test `test_c4_one_compaction_charges_one_guard_count` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
