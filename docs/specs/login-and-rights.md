# Login and rights spec (admin panel, step WA-b)

- **Status:** Approved by the owner with LG1 to LG4 as recommended (2026-12-30). S1 is built
- **Authorship:** the **owner chose** WA1 to WA6 ([ADR-0017](../adr/0017-admin-panel-backend-and-web-folders.md)) and answers 1, 3, 4 and 5 below, all as Claude recommended. **Answer 2 (who may do what) and the three test cases were given by Claude** at the owner's request
- **Lessons:** [08-admin-panel-concepts.md](../learning/08-admin-panel-concepts.md)

## 1. Purpose
A person logs in with email and password, and the API knows who it is and what this person may do. Then the panel (WA-c) can be built on it.

**Not in this step:** the panel itself, creating people in the panel, "forgot password" by email, a second factor, one person in several companies.

## 2. The five answers

| # | Question | Answer |
|---|---|---|
| 1 | Roles | Two: `admin` and `member` |
| 2 | Who may do what | The table in section 3 |
| 3 | Companies per person | One |
| 4 | Automatic logout | First answer: after 8 hours without activity. **Corrected by LG1:** 8 hours after login, an admin also after 30 minutes without activity |
| 5 | Many wrong passwords | A pause of 15 minutes after 5 tries |

**Decisions** (chosen by the owner on 2026-12-30, all as recommended)

| # | Decision | Recommendation | Why |
|---|---|---|---|
| LG1 | Automatic logout | **Everyone 8 hours after login; an admin also after 30 minutes without activity** | Hangar computers are shared. OWASP names 15 to 30 minutes without activity and 4 to 8 hours in total. A member can only read and ask, so one login per shift is fine |
| LG2 | Password rule | **At least 15 characters, no rule about digits or symbols, not built from easy words** | NIST asks for 15 when the password is the only proof. "Summer2026!" follows the old rules and is easy to guess |
| LG3 | Remember who did what | **Yes, a table for upload, cancel, restore and retry** | "Who cancelled this guide?" is the reason for WA3 |
| LG4 | How to build it | **Two pull requests:** first login, then rights and the new addresses | Each can be reviewed and defended on its own |

## 3. Who may do what

| Action | member | admin | API key |
|---|---|---|---|
| Ask a question | yes | yes | yes, as today |
| See the guides and their state | yes | yes | one guide by its number, as today |
| Upload a guide | **no** | yes | yes, as today |
| Cancel and restore a guide | **no** | yes | **no** |
| See the queue and failed jobs | **no** | yes | one job by its number, as today |
| Retry a failed job | **no** | yes | **no** |

The rule behind it: **a member reads, an admin changes what everybody gets as an answer.** At SkyBridge, Quality & Compliance are admins and technicians are members.

This is stricter than the first [API design](../api-specification.md), where a member may upload.

## 4. Rules
**People**
1. A person has one email, one company, one role. Upper and lower case in the email don't matter.
2. Commands: `create-user`, `list-users`, `set-password`, `block-user` (with `--undo`). The password is typed hidden, never as an argument, because arguments stay in the terminal's history.
3. Only an Argon2id hash of the password is stored, with at least OWASP's minimum (19 MiB, 2 rounds). Neither password nor hash appears in logs or output.

**Login**

4. `POST /v1/auth/login` with email and password sets a cookie that JavaScript can't read. `POST /v1/auth/logout` deletes the session on the server. `GET /v1/me` says who is logged in.
5. A wrong password, an unknown email and a blocked person get **the same answer, after about the same work**, so nobody can find out who has an account.
6. After 5 wrong tries for one email, login for it pauses for 15 minutes, also with the right password. This counts for unknown emails too. `set-password` ends the pause.
7. The database keeps only a hash of the session number.
8. Logout as in LG1. The server checks it, not the page.
9. `block-user` and `set-password` end all sessions of this person at once. A suspended company ends the access of all its people.

**Requests**

10. A request carries a cookie or an API key. With both, it is refused.
11. With a cookie, a changing request is only accepted from our own page (protection against CSRF).
12. The table in section 3 is checked in the backend for every request. Not allowed: `403 NOT_ALLOWED`. Another company's guide or job: `404`, as today.
13. New addresses: `GET /v1/documents`, `POST /v1/documents/{id}/cancel`, `POST /v1/documents/{id}/restore`, `GET /v1/jobs`, `POST /v1/jobs/{id}/retry`.
14. **Retry only finds jobs of the own company.** Today's `retry-job` takes any customer's job number. That is right for our own team, and would be a hole as an address.
15. Causes on our side, such as an unpaid bill, stay hidden from customers, also from their admins, as today.
16. Upload, cancel, restore and retry are recorded: who, what, when (LG3).
17. Existing API keys and commands work as before.

## 5. Tests
The three main cases:

| # | Test | Expected | Rule |
|---|---|---|---|
| 1 | A **member** calls cancel with `curl` | `403`, and the guide is still used for answers | 12 |
| 2 | An **admin of company A** cancels a guide and retries a job of **company B** | `404` twice, nothing changes at B | 12, 14 |
| 3 | Someone types a wrong password **5 times**, then the right one | refused; works after 15 minutes | 6 |

And:

| # | Test | Expected | Rule |
|---|---|---|---|
| 4 | Every address with every role, from one table | exactly section 3; a new address without an entry turns the test red | 12 |
| 5 | Unknown email and wrong password | same status, same text, the hash is computed both times | 5 |
| 6 | An old cookie after logout, block, new password, 8 hours, 30 minutes (admin) | `401` | 8, 9 |
| 7 | A foreign page sends an upload with the cookie | refused, nothing stored | 11 |
| 8 | Search database and logs for password and session number | not found | 3, 7 |
| 9 | An admin cancels a guide | the record names the person, the guide and the time | 16 |
| 10 | Database down during login | `503`, nobody gets in | 4 |
| 11 | All existing tests with API keys | still green | 17 |

## 6. Plan
| Slice | What | Shown by |
|---|---|---|
| **PR 1, login** | | |
| S1 | Tables for people, sessions and wrong tries; password rule and hash; the commands | 8 |
| S2 | Login, logout, `/v1/me`, end of a session, pause after wrong tries | 3, 5, 6, 10 |
| S3 | Protection against foreign pages | 7, 11 |
| **PR 2, rights** | | |
| S4 | Rights table; list, cancel and restore | 1, 4 |
| S5 | Queue, retry inside the own company, the record | 2, 9 |

**New dependency:** `argon2-cffi`, for the password hash. Python's own `hashlib` has `scrypt`, which OWASP names as the second choice; Argon2id is its first choice. The package also stores the settings inside the hash, so they can be raised later.

**Database:** new tables only, so going back a version is possible. The design planned `tenant_memberships` for people with several companies; with one company per person a column is enough. That table can come later.

## 7. Known limits
- Someone who knows an admin's email can pause their login again and again. `set-password` ends the pause. A limit per network address comes with the public version (Phase 6).
- The rule against easy words (after removing them, 10 characters must remain) isn't a full list of leaked passwords, which NIST asks for.
- No second factor. Before a real customer uses it on the internet, admins should have one.

**Sources:** [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b/authenticators), OWASP on [password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) and [sessions](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html), read as search summaries on 2026-12-29.
