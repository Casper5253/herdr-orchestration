# Q-1306 · hx coordination protocol

**Goal.** Determine which hx coordination guarantees survive a process exit, a concurrent caller, or a retry after a lost reply. **Playbook.** Investigation. **Principles applied.** Prove It Works required a failing assertion in current hx for each implementation finding. Model the Domain separated project task identity from machine-wide reservations. Make Operations Idempotent determined where to interrupt a write and repeat the same request.

**Measured first report, 1 December 2026.** Six synthetic pytest cases against the current checkout failed at the invariant assertion. No test failed during setup. The local checker independently reproduced all three retained state counts and detected all nine initial safety mutations. Every fixture used the research scratch directory. [Pytest evidence](scratch/pytest-initial.txt) · [Checker output with shortest traces](scratch/checker-initial.jsonl)

| Finding | Bound and shortest observed model sequence | Real hx observation | Fix spec |
|---|---|---|---|
| K1 · Two callers entered one critical section | 2 waiters, 24 states. Both classify the dead holder. A unlinks and enters. B unlinks the replacement and enters. | The second caller returned from real lock acquisition while the first remained inside its context. | [Stable lock ownership](fixes/01-lock-recovery.md) |
| T1 · Two open tasks owned the same file | 2 tasks, 13 states. Publish A's ledger, interrupt publication of leases, add B. | After reopening the ledger, both first and second had an open claim on shared.py. | [Authoritative ownership](fixes/02-file-admission.md) |
| T2 · Generic completion had no checkpoint | One task, 9 states across the close paths. Set status to done. | Ledger returned done with a null checkpoint. The dedicated completion command has a separate validated writer. This disproves the proposed universal guarantee. | [Completion contract](fixes/03-completion.md) |
| T3 · One failed attempt counted twice | One task, 9 states. Commit failed, lose reply, submit same failure. | The counter rose from 1 to 2 on retry without assignment or new work. | [Attempt identity](fixes/04-failure-retry.md) |
| S1 · Closing B/build released A/build's seat | 2 projects, 10 states. Assign A/build, close B/build. | The real machine-format sessions map changed from one held entry to empty while A/build remained assigned. | [Project-qualified seats](fixes/05-session-scope.md) |
| C4 · One lead recovery consumed two guard charges | One physical compaction, two confirmations, 9 states. Write baseline, observe a fresh lower sample, increment, exit, retry. | The guard count became 2 after the same proof was accepted twice. | [Consume a recovery once](fixes/06-lead-confirmation.md) |

**Inferred implications.** K1 can invalidate proofs that assume exclusive access during dead-owner recovery. T1 also occurs with perfectly exclusive locks. It arises because admission consults the derived lease table after the authoritative task update has already committed. S1 needs neither a crash nor concurrent execution.

**Measured history retained from the previous window.** Three indexed routing logs contained 266 rows, including 41 linked outcomes for 36 distinct decisions. Five outcomes had no observed predecessor and 86 rows fell outside the keyed projection. No linked transition was forbidden. Six of 40 indexed Herdr done tasks carried a null checkpoint reference. All 82 completed Portfolio rows carried references. The first report predates direct local replay.

**Outside check.** From the repository root in PowerShell:

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
python -B research/protocol-model/check_model.py
python -B -m pytest -q -p no:cacheprovider --confcutdir=research/protocol-model/repro --tb=line research/protocol-model/repro
```

**Scope.** The BFS checks finite reachable graphs to exhaustion. Subsystem counts are independent. Real tests use production Python paths and synthetic host observations. The fault injection unwinds at a publication boundary. K1 separately exercises actual Windows lock-file concurrency. Power loss and abrupt real terminal effects require separate evidence.

Throughput checkpoint: n/a, read-only investigation.
