# Opinion sheets

`tools/teamboard/opinions.py` renders one same-origin opinion sheet per review and stores picks as agent-readable JSON. `tools/teamboard/spars.py` and `tools/teamboard/spar-client.js` add the optional static-spar integration described below. `hx board` and `serve.py` keep their existing behavior unless a caller explicitly configures an opinion store and spar root.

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

For a static spar page, the manifest page also records `file` (the registered `.html` basename) and `content_sha256` (the hash of the exact page bytes). Both are included in the revision; a page content change therefore changes the revision as well.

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

## Static spar integration

`tools/teamboard/spars.py` builds one manifest from the three card files (`cards.json`, `cards-setup.json`, `cards-ideas.json`) and their registered pages:

```python
import spars
import opinions

manifest = spars.build_manifest(spar_root, review_id="spars-2026-12-19")
opinions.OpinionStore(opinions_root).write_manifest(manifest)
```

The builder validates the exact page question and option keys, labels, details and order against the card manifest before writing. It assigns each page a stable id from its filename stem, and rejects duplicate files or ids, bad names, missing pages and mismatched content.

Configure one local spar root and one opinion store root:

```powershell
hx board --port 4190 --spar-root C:/path/to/staged/spar-root --opinions-root C:/path/to/staged/opinions-root
```

`serve.py` accepts the same `--spar-root` and `--opinions-root` flags, or `HX_SPAR_ROOT` and `HX_OPINIONS_ROOT`. `hx board` uses the dated `.spars/2026-12-19` folder in the user?s `Documents/Projects` directory when it exists and no roots are configured. It passes the absolute paths for that folder and `herdr-orchestration/.hx/spar-opinions` to `serve.py --register-spars`, which builds the manifest before serving and preserves existing picks. Explicit roots or environment overrides retain their existing behavior. An already healthy board is returned without registration or restart. Direct `serve.py` callers can opt into manifest building using `--register-spars` with both roots.

The configured board serves:

- `GET /spar/<review_id>/<page_id>`: the manifest-registered static page, verified against its `content_sha256`, with an injected state template and one `<script src="/spar-client.js" defer></script>` tag. The page is read-only source content; nothing is injected into the registered file on disk. A registered file basename is also accepted as a page alias so relative setup navigation still resolves.
- `GET /spar-client.js`: the one shared script used by product, setup and idea pages.

Both routes require the exact loopback `Host` and reject a foreign or `null` `Origin` if present. The page response allows only same-origin script and connection through Content Security Policy and emits no cross-origin headers. No arbitrary page or directory is served.

The shared script turns the existing `.option[data-key]` or `.answers li[data-key]` choices into keyboard-accessible radios without changing their content, adds optional other text and Save controls, and hydrates the current persisted record. Saving posts the same form to the existing `/opinions/<review_id>` endpoint, which reuses `OpinionStore` validation and atomic writes; success redirects to the same spar page with `?saved=<page_id>`, where the server only confirms a saved state when a current persisted record exists. Missing, foreign, stale, unavailable or failed saves show an explicit non-saved message. There is no default selection, recommended marker, browser storage, download or manual copy path.

## Remaining activation

Scratch copies and the staged manifest live under `.artifacts/q1917/staged/` for lead review; the live `.spars/2026-12-19/` pages and cards remain byte-identical. Activation is the lead's step: point the production board at the spar root and opinion store root, restart the board, and publish any file:// links or copies to the same-origin `/spar/...` pages. No live board restart or activation was performed by this build.
