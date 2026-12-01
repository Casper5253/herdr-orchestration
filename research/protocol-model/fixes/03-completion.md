# T2

**Measured root cause.** The generic status writer can commit done without invoking the validated checkpoint writer.

**Proposed change.** If every completed task must carry a checkpoint, funnel both public done paths through a single completion service. Keep authored sections and review guards. If unchecked administrative completion is intentional, give it an explicit state and document it.

**Acceptance.** The existing red test `test_t2_done_task_has_completion_checkpoint` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
