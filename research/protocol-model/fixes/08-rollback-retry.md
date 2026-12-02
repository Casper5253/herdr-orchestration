# R2 · Retrying a rollback can undo it

**Measured.** Rollback reads the current pair, selects its previous installation and publishes the reversed pair. In the test both builds pass the real local export comparison. The first switch commits B as current. Its reply is lost. The retry succeeds with A as current. A whole-file atomic switch protects the pair against tearing while each invocation still selects a new target. [Test](../repro/test_publication.py) · [Observed assertion](../scratch/pytest-current.txt)

**Proposed change.** Give a retryable rollback an explicit expected starting build and target. Under the activation lock, validate the pair and switch only from that starting build. Return success when the requested target is already active and reject a third state. Preserve deliberate rollback to a different build as a separate request. A retry can then distinguish an applied request from an intervening release.

**Acceptance.** Repeat the same logical request after a lost reply and observe B both times. A distinct request can still switch back to A. Exercise an intervening C and require an explicit conflict. Preserve the existing release, identity and content checks. The fault test uses synthetic installs and stubs the host and Git boundaries. [Production rollback](../../../hx/runtime.py)
