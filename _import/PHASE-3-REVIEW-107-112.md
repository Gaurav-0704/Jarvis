# Review of PRs #107 and #112 (2026-12-02)

Verdict: both OK to merge. No blocking bug or security hole found. CI green on all 8 jobs for each (#107 at d6b4b06, #112 at b34be40).

## Method
- #112: read the server proof check (auth/dpop.py), request authentication (auth/deps.py), the container entrypoint, the keyed chain in guardian/audit.py, db/roles.py, ADR 0015 and OWNER_ACTIONS #11. Not read line by line: audit_checkpoint.py, the app's dpop.ts, the migrations, the tests.
- #107: re-ran every earlier probe against the converter and the ability check, plus new variants; probed the new quote splitter and time-zone conversion. Not read line by line: desk.py and verifier.py changes, the fixtures.

## #112 (session binding #17, audit log #18, hosting ADR 0017)
- Proof check is strict: ES256 only, public P-256 key only, method, URL, 60 s age window, one-time jti, token hash. The session is bound to the key thumbprint; a replayed proof is refused; the replay record is committed before the route runs.
- Audit: v2 entries are HMAC-keyed with a key from the environment; a v1 entry after a keyed one fails; the app role can only SELECT and INSERT on the audit tables; signed checkpoints go to a file on a volume. The ADR states the limits plainly (someone holding both the database and the environment; entries newer than the last checkpoint).
- Logged, not blocking:
  - The root start path of the entrypoint (`RAILWAY_RUN_UID=0`, then `setpriv` to uid 10001) is not exercised by CI. Watch the first deploy after owner step 3; a failed deploy leaves the old version serving.
  - The app signs proofs with the device clock and has no correction from server time. A device clock more than 60 s slow or 30 s fast gets 401 on everything, including sign-in, with no explanation.

## #107 (eval fixes, converter, ability check)
- All five converter gaps from the first review are fixed. Normal emails still pass clean; slow-input probes all under 1.4 s.
- Ability check: 0 of 18 earlier harmless replies refused (was 4), 8 of 8 false claims caught. New variants: 1 harmless reply of 5 refused ("I see your point about the meeting."), 1 false claim of 7 missed ("Just searched: the store closes at 9.").
- Quotes: the security boundary is in code (an owner's commitment may only cite the owner's own messages); the splitter is a labelling aid and misses inline quotes, which is acceptable for that reason.
- Time zones: common forms convert correctly (UTC, PST, CET, IST, GMT+5:30, BST, JST, "Pacific time", "London time"). Not recognised: ISO timestamps ("2026-12-03T23:00:00Z", "+0000"), "0900Z", "11 p.m. U.T.C.", "3 PM Eastern". An unrecognised time is left as written, which is the behaviour before this PR, not a regression.
- New converter misses found with fresh variants: a horizontal clip (`width:20px; overflow:hidden; padding-left:900px`) and `-webkit-line-clamp`. Logged as issues only. The converter is a filter and more CSS tricks will always exist; the boundary is the quarantined reader with no tools, typed fields, the verifier and approval. No further converter review rounds unless a real email gets through.

## Review recommendations on the two open decisions
- #106 (external stylesheet): flag only, keep the text. Dropping the text would blank every newsletter that links a web font. The reader has no tools, so flagged text is contained.
- Root entrypoint: accept it. About ten lines run as root before the app starts, then privileges are dropped with no-new-privs. A separate writer service adds a moving part for little gain.

## Order after review
1. Merge #107, wait for the staging deploy, run the #66 eval before using chat that day (worst case $4.72 against the $5 daily cap; the tool refuses if the remaining budget is too small).
2. Merge #112, sign in again on every device, click through.
3. Owner steps for #18 in order: audit key, database role, volume.
4. Slice 3 prompt only after the eval passes with 0 flips and a complete run.
