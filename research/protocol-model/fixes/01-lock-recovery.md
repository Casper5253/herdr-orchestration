# K1

**Measured root cause.** Two waiters classify the same pathname as dead before either removes it.

**Proposed change.** Use a kernel-owned lock on a stable file. Keep owner diagnostics separate. A second user-space read before unlink leaves another race.

**Acceptance.** The existing red test `test_k1_dead_owner_recovery_preserves_mutual_exclusion` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
