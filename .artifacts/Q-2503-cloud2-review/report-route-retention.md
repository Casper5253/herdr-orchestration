# Q-2503 report-route retention — Pod2 report recognition under coordinator relabel

Synthetic observation investigated: sol2 → astra plain team message rejected with "sol2 cannot message astra directly; use hx say astra for reports/merge requests, RELEASED/RAM". All evidence static from exact live `1f6b241` — no host calls.

## 1. Exact machinery (say_routing.py)

**Purpose recognition** — `_purpose` (L219-234):
- `_TEAM_HEADER = ^\[team( report)? from ([A-Za-z0-9_-]+)\]` — the ONLY header shape recognized.
- Header present + `report` marker → purpose `report`; header sender-name MUST equal the verified sender's `name` exactly, else purpose `spoofed` and the route is refused with "a message header naming the verified sender".
- No header: bare `[team report` prefix also yields report.
- Otherwise first whitespace-delimited token uppercased, colon stripped, mapped: `MERGE/PUSH/GOLIVE/ACTIVATE` → merge; `RELEASED` → release; `RAM` → ram; `DEFECT` → defect; anything else → ordinary.
- Critical semantic (docstring L256-258): "Message text can narrow an otherwise reserved purpose, but never widens a route" — purpose is a fence, not an escalator.

**Route matrix** — `_v1_route_refusal` (L252+):
- Roles outside the known set (`{lead_role, astra, sol1, sol2, cloud1, cloud2, opencode, astra-deep} | specs`) bypass the matrix entirely — legacy flat-roster behavior preserved.
- sol2's correct-target string is exactly the observed error tail: "`hx say astra` for reports/merge requests, RELEASED/RAM; `hx say lead` for reserved merge or recorded Pod2 RELEASED".
- Acceptance rule (L338-340): `target == "astra" and purpose in {"report","merge","release","ram"}` → route passes. A PLAIN (ordinary-purpose) sol2→astra message is refused — matching the synthetic observation exactly.
- Spoofed headers refuse before any purpose acceptance.

## 2. Fail-closed boundaries

1. Unknown roles → matrix silent (legacy behavior) — NOT a fail-close; documented as pre-v1 preservation.
2. Same-role self-message → refused ("another seat").
3. Spoofed report header → refused regardless of route.
4. Purpose mismatch → refused with the correct-channel string.
5. `fly`-dependent branches fail closed on ownership-unavailable (LockTimeout included) — but these retire with the seat.
6. Header-name comparison is against verified Member identity, never self-asserted text — spoof-proof by construction.

## 3. Test scenarios to preserve under the Q-2503 coordinator relabel

| # | Scenario | Required post-integration outcome |
| --- | --- | --- |
| P1 | sol2→astra `[team report from sol2]` body | passes — report purpose through canonical resolution |
| P2 | sol2→astra plain ordinary message | refused with exact correct-channel string |
| P3 | sol2→astra `RELEASED Q-1234 …` first-token | passes — release purpose |
| P4 | sol2→astra `RAM …` | passes — ram purpose |
| P5 | sol2→astra `MERGE …` / PUSH / GOLIVE / ACTIVATE | pass — merge purpose family |
| P6 | spoofed header `[team report from sol1]` sent by sol2 | refused — spoof detection survives relabel |
| P7 | header naming a RETIRED alias after relabel | header validity binds to verified sender identity, not role labels — unchanged; but roster-driven name resolution must be canonical |
| P8 | purpose token lowercase/mixed-case (`released …`) | upper-cased before mapping — passes; regression-pin the case folding |
| P9 | `DEFECT` sol2→sol1 direction and sol1→sol2 direction | matrix asymmetric entries preserved exactly |
| P10 | sol2→cloud2 direct | parent/child spec routing — cloud workers route through owning Sol; unchanged by relabel |
| P11 | unknown/retired role as source or target | matrix bypass → legacy behavior — must NOT accidentally become fail-closed-refusal or fail-open-allow |
| P12 | coordinator-canonical rename of lead_role | every `lead_role` comparison in the matrix must resolve through canonical identity — a hardcoded pre-relabel string anywhere in this file is a relabel bug |

## 4. Relabel-specific hazards

- The known-set construction is dynamic (`lead_role` from policy) — post-relabel configs change the matrix boundary itself; P11/P12 pin this.
- `_opencode_ownership` and both opencode branches retire with the seat — the matrix sections between target==opencode and the parent-spec handling must be excised without disturbing the lead/astra/sol sections; the splice is mid-function, the highest-risk edit in this file.
- Purpose recognition itself is role-agnostic and needs no change — but tests for it live in files that use retiring fixtures; migration must not drop P1-P9 coverage.
- Unknown pending combined candidate: whether `sol1`/`sol2`/`cloud1`/`cloud2` names survive the coordinator topology unchanged or become canonicalized themselves — if they canonicalize, every matrix literal needs re-resolution and P9/P10 become the critical regression pins.
