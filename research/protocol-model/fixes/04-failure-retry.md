# T3

**Measured root cause.** set_status increments attempts on each failed request even when the previous durable state was already failed.

**Proposed change.** Increment on entry to failed, or key the failure by an assignment attempt ID. A second genuinely dispatched attempt must still increment the count.

**Acceptance.** The existing red test `test_t3_retry_failed_close_counts_one_attempt` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
