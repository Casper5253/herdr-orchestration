# Failure attribution codebook, revision 2

Frozen after inspecting earlier Claude call/result pairs stratified by shell, tool and command family. The final two Singapore weeks remain reserved. Run review.py to see the development sample as bounded diagnostic vocabulary. Version 1 remains on disk.

|Class|Unit and positive evidence|Exclusions and interpretation|
|---|---|---|
|Unconfirmed team send|One paired shell call containing an executable hx say command, with a terminal receipt line reporting uncertain (sent with no evidence). A batch counts once.|Reading an old pane, quoting a receipt, printing a fixture, or inspecting status is insufficient. Unknown delivery does not establish a duplicate or a dropped message.|
|Policy refusal|One tool request whose own result begins with a host classifier refusal. Record classifier outages separately.|A blocked action can be the correct outcome. Measure the attempt and its wait. A safe mechanism can record the decision and suppress an identical retry within an unchanged context. It must preserve the denial.|
|Runtime diagnostic|Pair an explicit tool error with a matching diagnostic. Keep the narrow categories from v1 plus read bounds, stale reads, invalid arguments, sibling cancellation and timeouts.|Diagnostic strings in nested output can describe another operation. Totals are candidates until reviewed. Failed test duration includes diagnostic work.|
|Creator correction|A direct creator turn correcting a specific earlier request, linked to its earlier turn when available.|Exclude team relays, copied instructions and newly requested scope. Cues alone only identify candidates.|
|Unresolved|Generic nonzero exits, reported completion, compaction, recurring requests and revert-like commits are leads.|No loss charged without direct contradictory evidence. A subsequent commit or green test alone cannot establish avoidability.|

**Units.** One terminal result per provider call ID. Allocate at most one primary diagnostic per result, retain secondary flags. Report paired elapsed time and provider-reported runtime separately. Model usage belongs to a turn. Wasted tokens, creator minutes and saved time are unknown unless traced. Track attention first when a repeated creator turn is confirmed, then compare measured elapsed exposure and construction estimates. Do not convert a creator turn to an arbitrary number of minutes.

**Validation.** Freeze detectors before opening holdout examples. Draw a reproducible hash-ordered sample of hits in each period. Inspect the requested action, result envelope and diagnostic location individually. Label each as corroborated, false or indeterminate. Count indeterminate hits against precision. Separately inspect a sample of negatives for missed class members. The prior codebook requests independent human review. Preserve the fresh-session analyst labels for that review and distinguish them from human sign-off.
