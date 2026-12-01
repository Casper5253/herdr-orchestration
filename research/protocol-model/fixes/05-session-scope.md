# S1

**Measured root cause.** A machine-wide reservation names a project-local task ID; release compares that ID alone.

**Proposed change.** Bind held reservations to canonical project identity and task ID. Match both when assigning, releasing and recovering. Resolve ambiguous legacy entries conservatively.

**Acceptance.** The existing red test `test_s1_foreign_project_close_preserves_reserved_seat` must pass against the changed production code. [Test source](../repro/test_invariants.py) · [Observed failure](../scratch/pytest-initial.txt)
