# Failure atlas

Goal: rank recurring cross-project losses and test inexpensive prevention on past incidents.

Playbook: Investigation. Principles: Build the Lever produced the input census. Model the Domain separates files, tool calls and incidents. Explain the Number distinguishes time observed from time recoverable. Prove It Works requires replay before promotion.

## First confirmed finding

Measured source coverage at the first checkpoint. Each row is a count and sum of byte bounds from the local [frozen file inventory](frame.json). Counts describe candidate files, before filtering events by date, safety or duplication. They do not estimate failures.

|Source|Files|Bytes inventoried|
|---|---:|---:|
|claude|35|622,233,993|
|codex|24|149,604,130|
|design|3|36,063|
|feedback|76|116,751|
|hx-briefs|8,178|17,781,153|
|hx-checkpoints|375|287,529|
|hx-receipts|24|8,167,338|
|hx-reports|95|505,602|
|hx-state|81|905,166|
|rule|28|347,495|
|vault-current|70|6,336,388|
|vault-history|661|10,556,351|

Reproduce with `python -B research/failure-atlas/pipeline/frame.py` from the repository root. Incident attribution and detector validation are pending.
