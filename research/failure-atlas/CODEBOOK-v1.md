# Initial codebook

Written before inspecting historical incidents. Study local calendar days through the end of November. Freeze the final fourteen complete days as validation. Development samples use earlier events exclusively. Count a tool invocation once at its terminal result. References to prior failures, sample code, quoted instructions and embedded logs do not establish a new incident.

|Candidate class|Positive evidence|Exclusions|
|---|---|---|
|Sandbox startup|Tool host reports a failed setup before command execution|A denied operation inside a running sandbox|
|Permission barrier|Runtime explicitly rejects the attempted tool or operation|Safety policies quoted in prompts|
|Shell dialect|Interpreter rejects syntax from a different shell|A valid command whose program fails|
|Encoding loss|A runtime exception identifies encoding or decoding failure|Discussions of Unicode|
|Wrong edit context|Edit tool fails to locate expected source text or a target path|A deliberate missing-file probe|
|Test rework|A test runner executed and failed|Successful verification and routine green builds|
|Duplicate dispatch|Same work sent after uncertain delivery without disambiguation|Retries known to be safe|
|False completion|An acceptance check directly contradicts an earlier completion claim|A generic done message|
|Creator correction|Creator restates a prior requirement that was missed|New scope, team messages, generated instructions|
|Git repair|Explicit revert or fixup of identifiable change|All commits merely called fix|
|Context loss|Compaction causes demonstrable repeated work|Routine compaction|
|Missing command|Shell cannot resolve executable or command|Absence tested on purpose|

Measure elapsed tool time only when its origin and call pairing are documented. Model tokens apply to their owning turn. Leave causal waste unknown when the observation cannot identify it. Use zero only for a measured zero. Require independent human inspection of output and call context for detector precision.
