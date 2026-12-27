# Manual history backup

Run `scripts/history_backup.py` with Python 3.11 or later on a local filesystem that supports hard links, such as NTFS or a typical Linux filesystem. The script uses the standard library. The lead owns the first real run.

To retain six months of history, run a backup manually before each provider expires data. Each run captures the eligible files present at that time. The archive grows indefinitely. There is no scheduler or automatic expiry.

## Preview a synthetic backup

From the repository root, prepare three new directories under `.artifacts/example`, named `codex`, `opencode` and `devin`. Put a made-up JSON object on one line in `codex/sessions/sample.jsonl`, a short note in `opencode/sessions/sample.json` and invented text in `devin/logs/sample.log`. Use a new sibling path for the archive.

```text
python -I -B scripts/history_backup.py --codex-root .artifacts/example/codex --opencode-root .artifacts/example/opencode --devin-root .artifacts/example/devin --destination .artifacts/example/archive
```

Preview lists file counts and bytes per provider, totals, credential skips, link skips and ignored files. It reads directory entries and metadata without opening file contents or writing anything. Check the totals and available space. Bytes count all selected files, including content already stored. To copy, repeat the same command with `--execute`. Save the exact snapshot path printed on success. A nonzero exit means the run failed.

## Scope and limits

All three source roots must exist. Use separate, non-overlapping directories for each source and the destination. The script refuses links and Windows reparse points, including junctions, in root paths and in the destination tree before copying. It refuses credential-shaped source roots. Inside each source it skips credential names before inspecting metadata and skips links without following them. Each skipped entry counts once, including a directory and its entire subtree. Credential names take precedence. Other inspection errors stop the run. Use a private, trusted directory and keep it stable during the run. Stop the providers and other writers first. File checks can catch some changes during copying. They cannot guarantee a consistent point in time across files or protect against hostile filesystem races.

| Provider | Eligible paths relative to its root |
| --- | --- |
| Codex | `sessions/**/*.jsonl`, `memories/**/*.md` |
| OpenCode | `opencode.db`, `opencode.db-shm`, `opencode.db-wal`, `sessions/**/*.json` |
| Devin | `sessions/**/*.jsonl`, `projects/**/*.jsonl`, `logs/**/*.log`, `logs/*.log.gz`, `transcripts/*.json`, `summaries/*.md`, `sessions.db`, `sessions.db-wal`, `sessions.db-shm` |

On Windows, use the Devin CLI root under `%APPDATA%\devin\cli` for the roaming history. A single `*` matches within one directory. Only `**` includes descendants. Filename rules skip known credential names, key extensions and markers such as `token`, `secret` and `cookie`. History itself can contain secrets, private conversations and source code. The backup has no content redaction or encryption. Restrict access to the entire archive and its staging directory. The script preserves file bytes and relative paths. It does not preserve permissions, ownership or timestamps.

OpenCode and Devin database files are copied separately. Close the application and all SQLite writers before copying. The script does not use a SQLite transaction or guarantee database consistency. Validate a restored database on an isolated copy before use.

## Publication and retry

Objects are stored under `objects/sha256/<first two hex digits>/<full digest>`. The script verifies existing objects before reuse. New objects and manifests are written to exclusive files under `staging`, flushed and published with a hard link that refuses to overwrite an existing name. The successful `.stage` names remain as aliases of those same files. Editing an alias would change the published file. Treat the archive as read-only between runs.

An interruption can leave partial staging files or complete objects without a snapshot. Ignore staging for recovery. After checking the cause, rerun with the same roots and destination. The script preserves earlier files and adds a new snapshot. A corrupt object or a snapshot collision stops the run. Changed and vanished paths remain available in the earlier snapshots that recorded them.

## Restore into fresh directories

1. Select the printed path under `snapshots`. The time in the filename has second precision. The random suffix does not encode order. Read the JSON Lines manifest and require a format 1 `run` row, the `file` rows and a final `complete` row. Check the file count and total bytes against the footer.
2. For every file, check the vendor and relative path. Reject absolute paths, drive prefixes, traversal, links, duplicate targets and names that collide on the restore filesystem. Derive the object path from the 64 hexadecimal digits in `sha256` and compare it with `object`. Verify the object's byte count and SHA-256 digest.
3. Copy the verified bytes into new, empty, separate directories for the three vendors. Create files exclusively and refuse existing paths. Verify the copied bytes again. Keep the originals and archive intact. For OpenCode and Devin, keep the database and any matching sidecars from the same snapshot together.

A digest checks content against the manifest. An attacker who can replace both can forge the pair. Keep the archive under trusted local control.
