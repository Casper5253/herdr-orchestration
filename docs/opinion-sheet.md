# Opinion sheets

`tools/teamboard/opinions.py` renders one same-origin opinion sheet per review and stores picks as agent-readable JSON. It is not wired into the live team board yet. `hx board` and `serve.py` keep their existing behavior unless a caller explicitly injects an `OpinionStore`.

## Files and stable path

The caller owns a root directory. The intended future location is `.hx/spar-opinions`, making the stable paths:

- `.hx/spar-opinions/<review_id>/manifest.json` — creator content and computed revisions.
- `.hx/spar-opinions/<review_id>/picks.json` — the current pick per page, directly readable by an agent.

Tests and future integration inject a temporary root instead of writing `.hx` state. The server does not create a store or expose a listing API.

## Manifest schema

Write a manifest with `OpinionStore(root).write_manifest(manifest)`, or place the same JSON at `<root>/<review_id>/manifest.json`.

```json
{
  "schema": "spar-opinion-manifest-v1",
  "review_id": "spars-2026-12-19",
  "title": "Products — 19 December",
  "pages": [
    {
      "page_id": "product-1",
      "title": "Local first product",
      "question": "Which product should we prove next?",
      "claims": [
        {"claim": "The shortest useful proof is browser-only.", "evidence": "Source note."}
      ],
      "options": [
        {"key": "local-first", "label": "Local first", "detail": "What choosing this starts."},
        {"key": "other", "label": "Something else", "detail": "Describe another answer."}
      ]
    }
  ]
}
```

`page_id` and option keys are stable identifiers matching `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Review IDs follow the same pattern in lowercase, excluding trailing dots and Windows device names to keep filesystem identities distinct. Options are ordered, duplicate keys are rejected, and `other` is required. `claims` and page-level `title` are optional; `title` falls back to the question, and the review `title` falls back to `review_id`.

Each page gets a deterministic SHA-256 `revision` over its normalized `review_id`, `page_id`, title, question, claims, and ordered options, including their labels and details. Changing question content, claims, options, or their order changes the revision.

## Sheet and handler

Inject a store into the existing handler factory:

```python
import opinions
import serve

store = opinions.OpinionStore(root)
handler = serve.make_handler(collect_fn, opinion_store=store)
```

`GET /opinions/<review_id>` renders every page as a section with its own form: escaped title, question, claims, option labels and consequences, one radio per option (none selected before a pick exists), optional other text, and Save. There is no JavaScript, download flow, manual copy step, or recommended marker.

The form posts `application/x-www-form-urlencoded` to the same sheet with `page_id`, `revision`, `pick`, optional `other_text`, and optional `review_id`. The server validates the exact loopback `Host` and `Origin` for the actual listening port, rejects missing, foreign, and `null` origins, caps the body at 16 KiB, and rejects unknown or duplicate fields and invalid IDs or text. It writes `picks.json` atomically under a lock, then redirects with `303` to the sheet and shows the saved pick. A failed write returns an explicit non-saved error. A changed manifest revision leaves the old pick untouched, visibly asks the creator to repick, and returns `409` for a stale post.

`picks.json` is a JSON object keyed by `page_id`:

```json
{
  "product-1": {
    "schema": "spar-opinion-v1",
    "review_id": "spars-2026-12-19",
    "page_id": "product-1",
    "revision": "<current revision>",
    "pick": "local-first",
    "other_text": "",
    "saved_at": "2026-12-19T12:34:56.123456Z"
  }
}
```

Only the current saved revision is checked or prefilled on reload. `other_text` is trimmed, limited to 2,000 characters, and required when `pick` is `other`; creator content is escaped when rendered.

## Remaining integration

Before live use, the lead must approve wiring a real store root into the board server and restarting it, plus any publishing links from existing `.spars` pages to `/opinions/<review_id>`. The static spar pages and `.spars/2026-12-19/` were not read or changed by this build.
