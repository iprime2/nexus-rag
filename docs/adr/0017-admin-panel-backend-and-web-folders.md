# ADR-0017: An admin panel in `web/`, the Python code in `backend/`

- **Status:** Accepted (2026-12-29)
- **Date:** 2026-12-29
- **Deciders:** project owner (WA1 to WA6, all as Claude recommended)
- **Changes:** [ADR-0013](0013-portfolio-v1-cut-line.md), which left out a web UI and users until there is a need; assumption A-7 of the [requirements](../requirements.md) (JWT); the start of Phase 4 in [ADR-0015](0015-roadmap-aligned-local-and-public-v1.md)

## Context
The owner ran the local version on their own laptop. Uploading, listing, cancelling and looking at waiting files all needed terminal commands, and the built-in API page can't upload a file. ADR-0013 names exactly this as the reason to bring a UI back: "feedback says a UI is needed to understand the demo". An admin and a normal user are also the "second user role" that it names for users and login.

## Decision

| # | Decision | Reason |
|---|---|---|
| WA1 | **Vite + React + TypeScript** | A page behind a login needs no search engines and no rendering on a server. The result is plain files, and all rules stay in Python |
| WA2 | **`backend/` and `web/`** in one repository, moved in a separate change without new behaviour | One pull request can change an address and the page that uses it. A pure move can be reviewed |
| WA3 | **Admin rights belong to a person who is logged in.** API keys keep what they can do today | A technician's or a program's key must not be able to cancel a guide |
| WA4 | **Before Phase 4** | The owner uses it daily, and the demo gets stronger |
| WA5 | **A session in a cookie** that JavaScript can't read; the server keeps only its hash | Someone who leaves is out at once. A JWT normally stays valid until it expires |
| WA6 | **The first admin is created by a command** with a hidden password, never seeded | A seeded password is in Git and gets forgotten on the real server |

`.env` and `docker-compose.yml` stay in the main folder, because they belong to all parts.

## Alternatives

| Alternative | Why not |
|---|---|
| Next.js | Works too, and is as free on Vercel as Vite. Its main advantages, pages for search engines and server code, aren't needed here, and it normally adds a Node server to run |
| JWT, as planned in A-7 | Useful when many services check a login without asking a database. Here there is one API, which reads the database anyway |
| An "admin" mark on API keys | Smaller, but nobody could say later which person cancelled a guide |
| Two repositories | A change on both sides needs two pull requests that must be merged together |

## Consequences
- New later: tables for users and sessions, a package for password hashes (argon2), and addresses to list, cancel and restore documents and to see and retry jobs. Each gets its own spec by the owner.
- A cookie is sent by the browser on its own. So every changing address needs protection against requests from foreign pages (CSRF).
- The page must come from the same address as the API, or from the same site. Where it is hosted is decided in Phase 6. The page calls the API with short addresses such as `/v1/documents`, so all options stay open.
- Phase 4 starts later. The new dates are the owner's decision and still open.
- Older documents name code by its path inside `backend/`.
