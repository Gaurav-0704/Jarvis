# ADR 0028: Web research, the owner-approved fetch path

Status: **proposed** (Phase 5 slice 3a, #147, #99). Owner decision 2 of 2026-12-05 (phase-05.md) chose option (a): web pages are fetched only from an owner-approved list, by the executor, through the egress allowlist, with no paid search API. The design points below that go beyond that decision were sent to the owner through the coordinator on 2026-12-06 and are marked **(asked)**. Protected paths: `packages/guardian/` (egress), `services/executor/`, approval kinds (`jarvis_core/actions.py`), and the executor's repo boundary test.

## Context
Strategy & Research works only from the owner's own material (slices 1-2). Web research is the only new outbound step in Phase 5. Three things make it different from the Google writes the executor already runs (ADR 0022):
- **The hosts aren't known in advance.** ADR 0020's allowlist is a static list of hosts per purpose; research pages can be anywhere.
- **The request itself can leak data.** A GET to a URL chosen by a model, or by text the model read, can carry data out in its query string or path (ADR 0014 point 5).
- **The answer is untrusted.** Page text can hold instructions aimed at the assistant (ADR 0014).

Slice 3 is split. **3a (this ADR)** covers the fetch path, ending in stored, cleaned page text that no model has read. **3b** covers the quarantined web reader, `web:` sources in the verification desk, the department naming pages, and the injection evals (#149, #152).

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | **A new action kind `web.fetch`**: up to 5 URLs in one card, signed with one passkey (ADR 0022 D2). It needs no Google connection: `ActionKind.scope` is `None`, and the executor skips the Google checks for such a kind. Everything else in D3 applies unchanged: signature re-verified over the payload as stored, stop-all, kill switch, payload re-parse, DLP and rate limits. The rate limit key is each distinct host, so the per-recipient limits (3 per hour, 10 per day) are per site | Owner decision 2: one tap per research batch, and no fetch the owner didn't sign |
| 2 | **URL rules (asked)** (`egress.web_url`), applied when the card is made and again in the executor's payload re-parse:<br>- https on port 443; no user info;<br>- **no query string and no fragment**;<br>- no IP literal, no single-label host, **no internationalised (`xn--`) host** (look-alikes);<br>- no host that another egress purpose uses (model provider, Google, push);<br>- a path of at most 200 characters, with no encoded `/`, `\` or `.`, no dot segments and no dot files;<br>- printable ASCII only.<br>The URL is stored and signed in its canonical form (lower-case host, `/` for an empty path). A URL the DLP filter flags is refused, never redacted | The query string and long paths are the easy channels for data. The owner can't judge an opaque query. Trade-off: search-results pages and some dynamic pages can't be read in Phase 5 |
| 3 | **A new egress purpose `web_fetch` with no static hosts (asked).** The executor sets the allowed set to exactly the hosts in the signed payload for the length of that run (`egress.fetching_from`). Outside a run the purpose allows nothing, and a reserved host stays refused even if a payload named it. On top of ADR 0020's checks (https, port 443, public addresses pinned against DNS rebinding, redirects refused, no proxy; IPv4-mapped, NAT64 `64:ff9b::/96` and IPv4-compatible `::/96` addresses are judged by the IPv4 address inside them):<br>- GET only;<br>- no query string and no user info at request time;<br>- the path length cap.<br>A repo test keeps `Purpose.WEB_FETCH` and `fetching_from` inside the executor's page fetcher and the egress module | ADR 0020 says a new integration adds a purpose, never a raw client. A static list can't serve research, so the signed card is the list |
| 4 | **What a fetch may return (asked):**<br>- status 200 only;<br>- `text/html` or `text/plain` only (not `application/xhtml+xml`; it is rare for articles and can be added if needed);<br>- at most 2 MB, counted while reading and after decompression (a declared larger length is refused before reading);<br>- a 15 s timeout per read and a 30 s deadline for the whole fetch, so a server dripping bytes can't hold the run;
- a declared charset that isn't a text encoding (for example `base64`) falls back to UTF-8 rather than failing the run;<br>- a fresh client per page, so no cookie carries over; no credentials ever.<br>A failed page is recorded with a short code (`http_404`, `content_type`, `too_large`, `blocked`, `unreachable`) and the rest of the card still runs. A card with no page fetched is a failed run (`no_page_fetched`) | Bounded work and storage. The codes tell the owner what happened without echoing the site |
| 5 | **What is stored** (`web_pages`, migration 0033, written by the executor only):<br>- the visible text from the #67 converter, so hidden text is dropped and only counted in `flags`;<br>- links rewritten as data, never followed (#68);<br>- the DLP filter applied;<br>- capped at 50,000 characters.<br>URL and text are sealed (ADR 0009), and every row has `owner_id`. **No model reads it in 3a.** The app sees URL, status, size and flags only, never page text | Rule 7: untrusted text is read only by the quarantined reader (3b). The owner can see what was fetched and why a page failed |
| 6 | **Who names pages (asked):** in 3a, the owner, in the Business task's "Web pages" panel (`POST /web/fetch`, session and DPoP). In 3b, also the Strategy & Research department, at most 5 per card and checked by the same rules. **A link found inside a fetched page never becomes a proposal** (#68 stays) | The owner signs every URL. Agent-named URLs come from the owner's own material, never from web text |
| 7 | **The approval card lists every URL** the passkey signs, plus "Nothing is sent; links in them are not opened." | The card is the list the owner approves (decision 2) |

## Open question for the owner (asked 2026-12-06)
Decision 2 says "an owner-approved list of sites". 3a reads the signed card itself as that list: each card names its pages, and the egress set is exactly that card's hosts. The other reading is a **standing site allowlist** that the owner keeps in Settings (adding a site with step-up), where a card may only name pages on listed sites. That adds one step the first time a new site is used and gives a second check against a mistaken or injected URL. If the owner picks it, it is one table and one check in `WebFetch` and the executor, added before 3a merges.

## Consequences
- Four protected areas change in one reviewed PR: egress, the executor, action kinds and the executor's boundary test.
- `web` stays unconnected in the router until 3b, so chat still answers "can't yet" for live web research.
- Rule 1 holds: a GET carries no owner data (no query, no body, no credentials, no cookies), and it runs only after a signed approval.
- Rule 13: no new listening port. The fetch is outbound only, from the core's job worker.

## Known gaps
- Only the exact hosts other purposes use are reserved (`api.anthropic.com`, `gmail.googleapis.com`, `www.googleapis.com` and so on). Other `*.googleapis.com` hosts can be fetched, because the owner signs each URL and the request carries no credentials.
- No retention limit or owner delete for `web_pages` yet: #269.
- Pages that need a query string (search results, many shops) can't be read. Revisit with the owner if research needs them; a per-site query allowance would be the smallest change.
- A path can still carry up to 200 characters chosen by whoever named the page. The owner sees it in full on the card; 3b's department proposals will be checked like the owner's.
- Robots rules and site terms aren't read. Fetches are rare, owner-initiated and rate-limited per host.
- No JavaScript is run, so pages that build their text in the browser read as nearly empty. Recorded as `chars`.
