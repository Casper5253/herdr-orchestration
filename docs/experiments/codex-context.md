# Codex context: limit, compaction, clear and pace

Running experiment, started 25 December 2026 on the creator's request (Q-2784):
"make this a running experiment where we balance autocompact limits, token usage and
potential clears to balance context and token pacing".

Question: which mix of limit and clears loses the least time, forgets nothing, and keeps
Codex a few points under its weekly pace?

Measure with `python -I tools/seat_context.py [YYYY-MM-DD]`. It reads session logs only.

## Before the experiment

| | 21 Dec, about 200K or higher | 23 to 25 Dec, 80K, compact only |
|---|---|---|
| Weekly points per 1000 calls | 5.8 | 2.3 |
| Compactions per 1000 calls | about 1 | about 16 |
| Director, share of its time spent compacting | no such seat | 24 Dec 11%, 25 Dec 26% |
| Size after compacting | 28K to 35K | 28K rising to 68K |

The lower limit was set on 22 December at 17:13. The work differed between those days, so the
cost comparison is an indication, not proof. A fresh session starts near 26K.

## Setups

| | Limit | Clear | State |
|---|---|---|---|
| A | 80K | never | measured, 23 to 25 December |
| B | 80K | when a compaction leaves more than 45K | running: director from 25 December 13:36 |
| C | 120K | same as B | next, director only |

Change one thing at a time and give each setup at least 500 calls on the seat.

## Rules

- Clear only at a quiet moment: the seat writes a handover, the lead reads it, clears, and points
  the seat to it. The seat then names its open work per pod. A missing or wrong item is a loss.
- C starts only when B has its 500 calls and Codex is at least 5 points under pace. Ahead of
  pace, every seat goes back to 80K.
- Two losses in one setup end that setup.
- Winner: least time compacting with no losses, at no more than 14 points of the week a day.

## Log

| Date | Seat | Setup | Calls | Time compacting | Size after | Losses |
|---|---|---|---|---|---|---|
| 25 Dec to 13:31 | director | A | 915 | 60 of 235 min | 28K to 56K | none seen |
| 25 Dec 13:36 | director | B | starts | | 26K | none, open work named correctly |
| 25 Dec to 18:09 | Sol 2 | A | 2452 | 121 of 510 min | 28K to 68K | none seen |
| 25 Dec to 18:09 | Sol 1 | A | 1405 | 35 of 508 min | 29K to 55K | none seen |
| 25 Dec 13:36 to 18:09 | director | B | 859 | 15 of 272 min | 28K to 50K | none seen |
| 25 Dec 18:10 | Sol 1 and Sol 2 | B | start | | 26K | |
| 25 Dec 18:10 to 21:39 | director | B, rule applied late | 536 | 45 of 212 min | 50K to 65K | cleared 21:39; the stall watch now raises full-seats above 45K |
| 25 Dec to 21:54 | Astra | A | 291 | 12 of 357 min | 27K to 28K | compacts every 29 calls: the limit is too low for reading, the floor is fine |
| 25 Dec next start | Astra | D: 160K | starts | | | |
