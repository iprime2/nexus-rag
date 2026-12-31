# Admin panel: login, rights and the web page

Lessons in simple words, for revision. Decisions: [ADR-0017](../adr/0017-admin-panel-backend-and-web-folders.md). Spec: [login-and-rights.md](../specs/login-and-rights.md).

## Lesson 1: two different questions (2026-12-29)
| Question | Name | In the laundry |
|---|---|---|
| Who are you? | Authentication | You show your staff card |
| What may you do? | Authorization | The card opens the counter, but not the safe |

**The hidden button.** If the page hides "Cancel" from members, that is only a door without a handle. Anyone can call the address with `curl`. The backend must check the role at every request.

**Session or JWT.** A session is a cloakroom ticket: the number means something only because the server has the list. Delete the entry, and the ticket is worthless at once. A JWT is a stamped day pass: everyone can check the stamp without asking, but it stays valid until the evening.

## Lesson 2: a password is never stored (2026-12-29)
If the database is stolen, the passwords must not be in it. So we store a hash: easy to calculate from the password, not possible to turn back.

But a thief can guess: calculate the hash of a million common passwords and compare. So the hash must be **slow and need much memory**. One login doesn't notice it; a million guesses do.

| Secret | Hash | Why |
|---|---|---|
| API key (43 random characters) | SHA-256, fast | Nobody can guess it, so slowness protects nothing |
| Password (made up by a person) | Argon2id, slow | People choose words that can be guessed |

**What S1 built** (`app/auth/passwords.py`). Each stored hash holds its own salt and settings, so two people with the same password have different hashes, and we can make the hash slower later without breaking old ones.

**A mistake the test found:** the rule removes easy words and looks at what is left. With 8 characters left as the limit, `NexusRAG-2026-12-30` passed, because the date alone has 8. Now 10 must remain.

## Lesson 3: the browser sends the cookie by itself (2026-12-29)
Sara is logged in as an admin. In another tab she opens a harmless-looking page. That page secretly sends "cancel guide 7" to our address. The browser adds Sara's cookie, and for the server it looks like Sara.

This is **CSRF** (cross-site request forgery). An API key doesn't have this problem, because the browser never adds it by itself. The fix: with a cookie, the server accepts changes only when the browser says that the request comes from our own page.

### Check questions (honest record)
| # | Question | Record |
|---|---|---|
| Q46 | A stolen laptop: session or 24-hour JWT? | Answer given by Claude |
| Q47 | Is a hidden button enough? | Answer given by Claude |
