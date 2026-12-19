# Linux failure-identity gate

`tools/linux_failure_gate.py` is a deterministic local regression gate. It runs
or evaluates a complete pytest JUnit XML report plus machine-readable run
metadata and compares exact test identities with `tests/linux-failure-baseline.json`.
It does not activate CI and does not skip, rewrite, or suppress any test.

Locked-environment invocation from the repository root:

```sh
revision="$(git rev-parse HEAD)"
.artifacts/cloud-env/Q-2143/bin/python tools/linux_failure_gate.py run \
  --baseline tests/linux-failure-baseline.json \
  --output-dir .artifacts/q2143-gate \
  --revision "$revision"
```

The runner requires the exact current revision, clean tracked files, and a fresh empty output directory. It writes `pytest.stdout.log`, `pytest.stderr.log`, `junit.xml`, `witness.json`, `meta.json`, and `gate-report.json` there. It runs the whole suite, refuses extra pytest arguments, and ignores inherited `PYTEST_ADDOPTS` to prevent accidental filtering. A generated read-only pytest witness records the exact same-session collection nodeids and subtest outcome counts; it does not select, reorder, skip, or alter tests. The reviewed minimum testcase count is 3165; intentional test removals need a reviewed baseline update.

Pytest 9's JUnit `tests` aggregate increments for each passed `unittest.subTest` report even though those reports share their parent testcase row. For example one collected unittest with three passing subtests produces one testcase row but `tests="4"`. The gate therefore does not trust the aggregate by itself. It accepts that surplus only when the same-session witness exactly reconciles it: collection nodeids must match every XML testcase identity with no missing, extra, duplicate, or equal-count substituted rows; terminal outcome counts must match row outcomes; only passed subtests may explain the surplus, and their count must equal it exactly. Failed, skipped, malformed, missing, stale, or externally unavailable witness proof rejects the run. Standalone evaluation of old metadata without witness proof still rejects mismatched XML totals.

Existing artifacts can be evaluated without rerunning pytest:

```sh
.artifacts/cloud-env/Q-2143/bin/python tools/linux_failure_gate.py evaluate \
  --junit .artifacts/q2143-gate/junit.xml \
  --meta .artifacts/q2143-gate/meta.json \
  --baseline tests/linux-failure-baseline.json
```

`meta.json` must contain integer `exit_code`, `collected`, `deselected`, and
`collection_errors` fields and a 40-character lowercase hex `revision`. The gate
rejects missing or malformed input, empty or truncated reports, collection or
suite errors, duplicate testcase identities, deselections, unexpected skips,
unknown exit states, inconsistent pass/fail metadata, wrong revisions when a
baseline pins one, stale expected identities, and every new failure identity —
including an equal-count substitution. Fixed expected failures are reported as
removed and do not reject the run.

Every remaining expected failure or skip in the baseline is an exact nodeid with
a reviewed reason and item. A baseline entry whose testcase no longer exists is
stale and rejects the run rather than silently passing.
