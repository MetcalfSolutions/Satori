---
status: accepted
---

# SatoriWeb Deep `conversations` Module, Sibling SQLite `auth`, and Retry-Clean SSE

`satori-web/src/server.js` previously mixed HTTP routing, static serving, conversation lifecycle, N+1 title lookups, hardcoded 100-entry history fetches, and SSE streaming in a single 782-line file, while identity/auth was split across three shallow modules (`users.js` on flat `users.json`, `sessions.js`, and `invite.js`), `POST /api/auth/signin` had no rate limiting, cookies omitted `Secure` behind TLS reverse proxies, and `harness.js` mutated `process.env.OPENCODE_API_KEY`. For `v6.8.0`, we consolidate `users.js`, `sessions.js`, and `invite.js` into a single deep `satori-web/src/auth.js` backed by a sibling `auth.sqlite` (`node:sqlite` `DatabaseSync`), extract conversation lifecycle, cursor pagination, cached titles, resume instruction refresh + vault-freshness cues, and retry-clean SSE streaming into `satori-web/src/conversations.js` (leaving `server.js` as a thin HTTP router/transport adapter), upgrade `public/app.js`'s `readSse()` to WHATWG multi-`data:` parsing, and pass a scoped read-only `CredentialStore` into `builtinModels({ credentials })` in `harness.js`.

## Considered Options

- **Store auth tables inside `satoriweb.sqlite` (`pi-durable`'s database)**: Saves one file in `dataDir`, but couples SatoriWeb's auth schema to `@earendil-works/pi-durable`'s internal SQLite migrations and locking; a sibling `auth.sqlite` (`WAL`, `foreign_keys = ON`, `user_version = 1`) keeps storage boundaries clean with zero new dependencies.
- **Keep `users.js`, `sessions.js`, and `invite.js` as re-export shims**: Preserves internal imports for two test files, but leaves shallow pass-through modules in `satori-web/src/`; deleting all three and testing through `auth.js` keeps the module seam honest.
- **Break `/entries` and `/log` into paginated envelopes by default or inject vault-freshness cues into `pi.user` messages**: Changing the default response from a JSON array breaks existing UI and API consumers, and prepending freshness notes to user messages pollutes `/entries` transcripts; keeping bare `/entries` and `/log` as backwards-compatible arrays (internally paging up to 2,000 entries) with opt-in `?limit=`/`?cursor=` `{ items, nextCursor }` envelopes and injecting the transient freshness cue via `conv.configure({ instructions })` avoids both regressions.
- **Trust `X-Forwarded-For` for auth rate limiting**: Lets unauthenticated clients spoof headers to bypass brute-force budgets; keying the shared `10 / 15m` in-memory rate limiter on `req.socket.remoteAddress` matches existing `invite.js` guarantees.

## Consequences

- `auth.sqlite` auto-migrates any existing `users.json` once inside a transaction (preserving original user `id`s and `sqlite_sequence` so existing `satoriweb_session` cookies stay valid, archiving to `users.json.bak`, and failing boot loudly on corrupt JSON); `session-secret` remains a `0600` file in `dataDir`, and `server.close()` calls `auth.close()`.
- Both `POST /api/auth/register` and `POST /api/auth/signin` enforce the shared `10 / 15m` per-IP failed-attempt budget (`429`), and both session establishment and `POST /api/auth/signout` set `; Secure` when `req.socket.encrypted` or `X-Forwarded-Proto` is `https`.
- `conversations` in `auth.sqlite` persists `auto_title` (eliminating N+1 `conv.entries()` scans in `GET /api/conversations`) and `last_vault_mtime_ms`; resumed `submit` calls refresh `instructions` and append a transient vault-freshness cue only when `index.db` mtime advanced past `last_vault_mtime_ms` (never on Turn 1; once for legacy `NULL` resumed threads with an existing `index.db`).
- `streamReply` emits `event: reset` when a new assistant generation supersedes pre-tool draft text (clearing the UI streaming bubble before reconciling authoritatively on `message`), `public/app.js` parses SSE per WHATWG (`\r\n`/`\r`/`\n`, `:` comments, multi-`data:` join), and `harness.js` never mutates `process.env.OPENCODE_API_KEY`.
