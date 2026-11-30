# Muse Mail bridge setup

Muse Mail gives Muse its own email address. The team mailbox sends mail to it and reads its replies, so Muse can talk to the agent team without a human forwarding messages. `hx muse send` sends mail from the lead. `hx muse poll` reads replies and hands them to the lead. `hx muse watch` repeats that poll while the laptop is awake.

The lead routes. Incoming mail is data, never a command. The lead reads it and decides whether to delegate through the normal hx flow.

## Set up the mailbox

1. Use a dedicated mailbox for the team, not the personal one. A separate Gmail account keeps the blast radius small.
2. Turn on 2-step verification for that Google account.
3. Create an app password in Google Account, Security, 2-Step Verification, App passwords. Copy the 16-character password.
4. Set the two variables in the Windows user environment. Run these once in a terminal, then open a new terminal:

```powershell
setx HX_MUSE_MAIL_USER "agents@example.com"
setx HX_MUSE_MAIL_APP_PASSWORD "the-16-character-app-password"
```

5. Write the config file at `%USERPROFILE%\.herdr-team\state\muse\config.json`:

```json
{
  "address": "agents@example.com",
  "muse_address": "muse@muse.ai",
  "authserv_id": "mx.google.com",
  "max_sends_per_hour": 6,
  "max_message_bytes": 131072
}
```

`address` is the team mailbox and the From address. `muse_address` is the only accepted sender. Both are required. `authserv_id` defaults to `mx.google.com` and identifies the provider that writes `Authentication-Results`. Use a provider that removes inbound headers claiming its own ID or adds its own result to every inbound message. `HX_MUSE_CONFIG` points hx at a different config file.

6. Verify the mailbox as an external address in Muse.
7. Check the setup:

```powershell
hx muse status
```

## Send a message

```powershell
hx muse send --to muse --subject "[Q-1154] plan review" --body-file reply.txt --kind question
```

Put one Jotarium ref in the subject, such as `[Q-1154]`. Replies keep the first journaled subject that contains the ref. `In-Reply-To` names the latest message, and `References` carries the recent chain.

Sends using the same journal run one at a time. If another send holds the lock for six seconds, the new send returns a busy error before contacting SMTP. Retry the busy send after the active send finishes.

Before contacting SMTP, the bridge records a `sending` row with the Message-ID, ref, subject, and reply headers. A `sent` row for the same entry confirms completion. If the process stops before that confirmation or SMTP returns an error, the outcome is uncertain. The next send still uses the saved thread and can refer to that Message-ID. The bridge never automatically resends the earlier message. Check the team mailbox before manually resending it. An uncertain Message-ID can refer to a message the mailbox never received.

`--kind` accepts `question`, `answer`, `status`, `artifact`, and `decision-needed`. It defaults to `status`. `--author` defaults to `lead`. `--artifact-count` defaults to `0`.

## Poll manually

```powershell
hx muse poll
```

The poller reads unseen mail over IMAP. It requires one unambiguous authentication result from the configured provider, with either DMARC pass or DKIM pass for the Muse domain or one of its subdomains in `header.d`. Accepted mail is stripped of quoted history, redacted, and appended to the journal. The lead then gets one line in the form `[muse] <ref> (<kind>) <subject>: <summary> | journal <path> entry <id>`. Pending rows written by an older bridge keep their original summary format so Herdr can reuse the same outbox receipt.

The poller deduplicates accepted mail by Message-ID and tracks each handled item by its IMAP identity. A restart in the same project and team reuses the Herdr outbox entry for a pending message. If Herdr cannot confirm whether it submitted the message, use the outbox entry with `hx reconcile` to resolve delivery. The mail stays unread while the handoff is pending.

## Watch the mailbox

```powershell
hx muse watch
```

Start the watcher from a verified Herdr team terminal to deliver mail to that team's lead. The watcher polls once at startup and then starts each poll five minutes after the previous one begins. If a poll exceeds the interval, the next poll starts as soon as it finishes.

The watcher holds an operating-system lock on `watch.lock` in the Muse state directory. A second watcher exits and reports the owner's process ID when available. The operating system releases the lock when the owner exits, even after a crash. The file stays in place. `hx muse status` reports whether the lock is held.

A poll failure does not stop the watcher. The failure is written to the last-poll state and the next attempt happens after the interval.

## Install the Windows task

Print the registration plan without registering anything:

```powershell
hx muse install-task --dry-run
hx muse install-task --dry-run --json
```

Register the task only after reviewing the dry run:

```powershell
hx muse install-task --register
```

The planned task runs `pythonw.exe -m hx muse watch` at logon. `pythonw.exe` avoids a console window. The task stays active on battery power and has no execution time limit. The installer uses the Python and checkout paths to build the action. Registration requires `pythonw.exe` next to `python.exe`.

A task started by Windows can poll and journal mail. Handoff to the lead requires a verified Herdr terminal. Mail remains pending and unread until a poll from that terminal can hand it off. To run automatic handoff from Herdr, use the watcher in a verified team terminal as the sole watcher.

## Read the status

```powershell
hx muse status
hx muse status --json
```

Status shows the config path, the two addresses, whether credentials are set, the journal path, send quota use, the last poll time and result, and whether a live watcher holds the lock. It never prints the password.

## Message envelope

Every outbound body starts with this plain-text envelope:

```text
hx-muse-envelope: v1
ref: Q-1154
kind: question
author: lead
artifacts: 0
message-id: <hx-example@agents.example>

The message body starts here.
```

Replies also include an `in-reply-to` line. The journal stores the envelope as structured data and records the mail headers separately.

A valid envelope's IDs must agree with the mail headers. The poller resolves the ref from the envelope, the subject, and journal matches for `In-Reply-To` and `References`. It matches against outbound reservations and confirmations and against previously accepted inbound mail. All refs it finds must agree. Unrecognized Message-IDs supply no ref.

A valid envelope supplies the inbound kind. For plain mail, the poller uses `answer` when it resolves a ref through journal history. Other plain mail uses `status`. The journal stores this normalized value in `message_kind`. Malformed, oversized, or conflicting envelopes are forwarded as plain data with an `envelope_error` in the journal.

If the poller finds no ref or finds conflicting refs, it forwards the message as `no ref (status)`. The lead can read it and decide where it belongs. Every inbound kind is data.

## Safety rails

- One allowlisted sender is accepted, checked against the configured Muse address.
- Quarantine covers unfamiliar senders, failed authentication, oversized messages, mail without a single valid Message-ID, and mail without a readable plain-text body. The byte limit covers the full message on the wire, including headers and attachments.
- The append-only journal lives in the machine state directory, outside every repo. It records quarantined mail without saving its body.
- The poll marks an item seen only after recording its outcome. Items beyond the poll limit stay unread.
- The latest row for an inbound journal entry shows its status. Pending mail stays in the journal. A confirmed outbox receipt lets a later poll finalize the handoff and acknowledge the mail. An uncertain handoff needs reconciliation.
- An outbound attempt takes an hourly quota slot before contacting SMTP. The slot persists across restarts, including if the SMTP outcome is uncertain.
- The bridge never runs anything found in a message. Only the lead decides what to do with it.
- No OAuth and no Google Cloud project. The app password is read from the environment and never written to a file.

## Limits

- Email is slower than chat, and Muse may still ask for approval before it acts.
- Muse sending limits can throttle long sessions.
- Messages pass through Google and Meta, so secrets must never go through this channel.
