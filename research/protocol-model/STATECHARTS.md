# Coordination lifecycles

**Inferred from source.** These views collapse retryable reads and diagnostic writes. A durable request phase and an external terminal effect are separate events.

## Task and reservations

```mermaid
stateDiagram-v2
    [*] --> Open: publish project ledger
    Open --> Assigned: admit and reserve
    Assigned --> Working: change status
    Working --> Review
    Working --> Checkpoint: publish next revision
    Checkpoint --> Done: commit completion
    Review --> Done: validated completion
    Open --> Done: generic done status
    Working --> Failed
    Assigned --> Released: persist release tombstone
    Released --> Assigned: validate claims
    Done --> Working: generic status update
```

## Brief delivery

```mermaid
stateDiagram-v2
    [*] --> Rejected: invalid work brief
    [*] --> Pending: persist accepted outbox record
    Pending --> Claimed: exclusive claim
    Claimed --> Pending: hold or explicit refusal
    Claimed --> Submitted: host accepts
    Submitted --> Delivered: persist positive evidence
    Submitted --> Uncertain: unresolved effect
    Claimed --> Uncertain: stale claim
    Pending --> Expired
    Pending --> Cancelled
```

## Compaction

```mermaid
stateDiagram-v2
    [*] --> Decision
    Decision --> Retained: refusal or defer
    Decision --> Charged: guarded worker charges budget
    Charged --> Reserved: publish session reservation
    Reserved --> Requested: checkpoint and host preconditions
    Requested --> Proving: host accepts
    Proving --> Released: proof and rebrief
    Requested --> Unknown: ambiguous effect
    Unknown --> Released: explicit recovery
    Decision --> LeadPending: persist recovery baseline
    LeadPending --> Counted: lower fresh sample and guard write
    Counted --> Released: remove pending
    Counted --> LeadPending: exit before removal
```
