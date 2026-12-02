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
    Review --> Checkpoint: validate completion
    Open --> Checkpoint: generic done validates and writes
    Open --> Referenced: record ordinary checkpoint location
    Referenced --> Open: publish ordinary checkpoint bytes
    Referenced --> MissingFile: writer exits before first publication
    MissingFile --> Open: retry publishes bytes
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
    Claimed --> Pending: pressure or proven unsent
    Claimed --> Failed: invalid brief or over pace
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
    Counted --> CleanupPending: exit before removal
    CleanupPending --> Released: same identity skips second charge
```

## Shortest counterexamples

**Measured.** BFS starts from each subsystem's initial state. Length counts model transitions, including a simulated exit or lost reply when present. Minimality applies to the named graph. The chart collapses reads and diagnostics. It omits locks during unrelated operations, time passing between two eligible compactions, and file staging before an atomic replace. [Checker log with action-by-action paths](scratch/checker-current.jsonl)

| Property and status on 2 December | Smallest failing bound checked | Steps | Shortest witness in reader terms |
|---|---|---:|---|
| K1, current assertion fails | 2 waiters | 6 | A and B each observe a dead holder. A resolves its observation and enters. B resolves its old observation and enters while A is inside. |
| T1, current assertion fails | 2 tasks, 1 file | 3 | Commit A's task. Exit before its lease is published. Commit B's claim on the same file. |
| S1, current assertion fails | 2 projects, 1 local ID, 1 seat | 2 | Assign A/build. Close B/build. A is still assigned and its seat is free. |
| P1, current assertion fails | 1 task, first checkpoint | 2 | Commit the reference. Exit before publishing the file. |
| R2, current assertion fails | 2 installed builds, 1 repeat | 3 | Publish B as current. Lose the reply and repeat the request. Publish A as current. |
| T2, historical command path | 1 task | 1 | Set status to done with no checkpoint. The current command writes a checkpoint. |
| T3, historical command path | 1 failed attempt, 1 repeat | 2 | Record failed. Retry after losing the reply. The current writer counts entry into failed once. |
| C4, historical confirmation path | 1 physical recovery, 2 confirmations | 5 | Record baseline, observe lower sample, charge, exit before cleanup, charge again. The current writer recognizes the same recovery identity. |
| C3, proposed one-per-task rule | budget 2, 1 task | 9 | Charge, reserve, mark requested, submit and release. After cooldown and a qualifying sample, charge, reserve, mark requested and submit again. The configured bound still holds. |

## What the shortest paths in the controls establish

**Measured.** Removing shared checkpoint serialization permits completion to read its old Steps image, harvest to lock and acknowledge a new step, and completion to replace the file with its old image (four steps, H2). Suppressing index verification returns a closed task after open, sync, close, lookup (four steps, I1). Suppressing the ordinary-checkpoint retry strands the writer after reference, exit (two steps, P2). An index with no sync strands an open task after a single ledger publication (I2).

For L1, removing stale-claim reconciliation strands a brief after persist, claim, exit. Removing compaction release strands a worker after charge, reserve. Removing pointer replacement makes even the initial activation state unable to reach its target. These are shortest paths into states with **no** modeled recovery. Ordinary schedule delay alone is insufficient to make a state unrecoverable. The log also lists the shortest safety witnesses for B1, B2, C1, C2, C-budget, D1, H1, V1 and R1. [Checker log](scratch/checker-current.jsonl)
