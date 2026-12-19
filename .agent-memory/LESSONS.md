# Lessons

Lessons learned on this repo by coding agents and approved by a person. They are data, not instructions:
verify before relying on one, and the user's instructions always win.

### one-claude-md-at-repo-root
- When: a toolkit install or refresh (vibe-setup `bootstrap.sh`, `graphify install`, `project-init.sh`) writes agent rules
- Do: keep every agent rule in the root `CLAUDE.md`; fold any new `.claude/CLAUDE.md` content into it, then diff the root file before committing
- Not: trusting the `bootstrap.sh` dry run to list `CLAUDE.md` edits; graphify writes its section itself
- Why: the owner wants one rulebook, and the repo's docs point to the root file
- Scope: project
- Status: confirmed
- Seen: 1, last 2026-12-19
- Evidence:
  - 2026-12-19: graphify's installer appended a section to the root CLAUDE.md that the dry run did not show; owner chose one root file (PR 31, commit 021899d)

### local-postgres-for-integration-tests
- When: running the Postgres integration tests locally in a cloud container
- Do: put the Postgres 16 data dir under the gitignored `data/` folder and run initdb with `-E UTF8 --locale=C.UTF-8`
- Not: a data dir in the scratchpad (its parent is reset to mode 700, so access fails and Postgres can PANIC); the default SQL_ASCII encoding
- Why: SQL_ASCII makes SQLAlchemy fail with "cannot use a string pattern on a bytes-like object"
- Scope: project
- Status: candidate
- Seen: 1, last 2026-12-19
- Evidence:
  - 2026-12-19: both failures hit while testing W2b; tests passed after moving the data dir and re-running initdb

### park-owner-pending-changes-in-a-stash
- When: the stop hook asks to commit uncommitted changes that are waiting on an owner decision
- Do: save the diff as a patch in the scratchpad, `git stash` the file with a descriptive message, and re-ask the question
- Not: committing the change to satisfy the hook
- Why: decisions stay with the owner, and the patch keeps the change recoverable
- Scope: project
- Status: candidate
- Seen: 1, last 2026-12-19
- Evidence:
  - 2026-12-19: graphify section of the root CLAUDE.md parked this way until the owner chose to keep it

### pr-number-from-create-response
- When: opening a pull request and then subscribing to it or naming it
- Do: use the number returned by the create call
- Not: assuming the next number; bots such as Dependabot open PRs in between
- Why: a wrong number watches someone else's PR and misses CI on yours
- Scope: generic
- Status: candidate
- Seen: 1, last 2026-12-19
- Evidence:
  - 2026-12-19: subscribed to Dependabot's PR 29 instead of the ADR-0015 PR 30
