# P1 · A first checkpoint reference can point to a missing file

**Measured.** On an open task with no previous checkpoint, the ordinary writer commits the checkpoint path and advances the task revision. Interrupting the process before the markdown writer publishes leaves a durable reference whose file does not exist. Repeating the ordinary write repairs it. A caller that trusts the reference before the repeat cannot open it. [Real assertion and repair control](../repro/test_publication.py) · [Observed results](../scratch/pytest-current.txt)

**Proposed change.** Give an ordinary checkpoint the same explicit revision contract as completion. Under the checkpoint lock and ledger lock in the established order, prepare the next revision, publish the corresponding checkpoint, then commit its reference. A revision-specific filename preserves an earlier committed checkpoint across interruptions during replacement. Validate by committed revision and file presence. The existing mtime freshness rule needs to account for the changed publication order. A reader may ignore or later reclaim an unreferenced candidate.

**Acceptance.** The first-write P1 assertion passes, P2 still repairs an interrupted write, and a second-write interruption leaves the previous committed revision readable. Steps and authored sections survive both cases. [Production writers](../../../hx/checkpoint.py)
