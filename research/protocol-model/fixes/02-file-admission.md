# T1

**Measured root cause.** Ledger._save publishes the authoritative ledger before leases; add_task reads the older partition on admission.

**Proposed change.** Derive the project's canonical claim set from the locked ledger before every admission, file change and reopen. Preserve released tombstones and distinct verified worktrees. Repair the cache from the committed result.

**Acceptance.** The existing red test `test_t1_conflicting_file_admission_after_interrupted_publication` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
