# ADR-0027: People join through single-use links an admin hands over

**Status:** accepted · **Date:** 2026-12-15

## Context

Only the seeded admin had a password. Everyone else could reach the console only with an API key
an admin created for them, and there was no way to add a person to the workspace from the
console at all: members came from the seed or straight from the database. Signing in with a key
works (ADR-0026), but it hands a long-lived credential to someone who only wants to use the
console, and it leaves no way to reset a forgotten password.

## Decision

**An admin creates a link; the person opens it, chooses a password and is signed in.**

- Two kinds of link, one table (`access_links`, migration 0035):
  - an **invite** (`POST /members/invites`, email, optional name, role) for someone who is not a
    member yet;
  - a **password link** (`POST /members/{email}/password-link`) for a member who has no password
    yet or needs a new one.
- The token is 256 random bits; only its SHA-256 is stored, and the admin sees the link once,
  like an API key. An invite works for **7 days**, a password link for **24 hours**, and either
  works **once**. A new link for the same person and purpose withdraws the previous one. Admins
  see links not yet opened (`GET /members/invites`) and can withdraw them.
- The console builds the link as `/accept#<token>`. The token sits after `#`, so the browser
  never sends it to a server (no access log, no `Referer`). The page removes it from the address
  bar at once and sends it only in POST bodies: `POST /auth/access-links/inspect` says what the
  link is for, `POST /auth/access-links/accept` takes the password.
- **A pending invite gives no access.** The user and the membership are created when the person
  accepts, not when the admin invites.
- Accepting checks the `Origin` like sign-in does, needs a password of at least 12 characters
  that is not the email address, stores it with scrypt, and opens a console session (ADR-0026).
- A password link **ends the person's other console sessions**: a reset usually means the old
  password is not safe.
- Every step is audited: `member.invite`, `member.password_link`, `member.link_revoke`,
  `member.join`, `auth.password_set`.

**Admins change roles and remove members** (added 2026-12-15).

- `PATCH /members/{email}` sets the role. It applies to the person's next request, keys and
  sessions alike, since the role is read from the membership every time. An open link of theirs
  takes the new role too.
- `DELETE /members/{email}` deletes the membership, revokes the person's API keys in the
  workspace (telemetry and gateway keys included: the console warns how many), ends their
  console sessions, withdraws their open links and clears their password. Their past work and
  the audit trail stay; they can be invited again and start from nothing.
- Nobody changes or removes themselves: another admin does, so a slip cannot lock a workspace
  out. The workspace always keeps an admin; the admins' rows are locked while this is checked,
  so two admins stepping each other down at once cannot both succeed.
- Audited as `member.role_change` (from, to) and `member.remove` (role, keys revoked, sessions
  ended).

## Consequences

- The platform sends no email: the admin passes the link on by whatever channel they trust. The
  SMTP settings used for alert channels could deliver links later; links would then travel
  through mail servers, so the short lifetimes above would matter more.
- One person, one workspace: an email that is a member of another workspace cannot be invited,
  since the console has no workspace switcher. Someone removed can be invited again.
- No password rules beyond length and "not the email": long passphrases are the advice on the
  page, in line with NIST SP 800-63B.
