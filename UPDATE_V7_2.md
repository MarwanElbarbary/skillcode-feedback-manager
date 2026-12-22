# V7.2 — authenticated dashboard handoff

The supplied V7.1 Render logs show successful SkillCode verification and workspace opening followed by a root-page request and more login-state polling. They do not show a server restart or an out-of-memory kill during that interval. The exact reason for the lost transition cannot be proven from V7.1 logs.

## What changed
- The login status poll no longer replaces session cookies in a background fetch.
- Once verification and the workspace acquisition complete, a same-origin top-level POST to /api/login/finish consumes a one-time confirmation token. The server rechecks approval and workspace lease, rotates the session ID and anti-CSRF token and returns the dashboard HTML with the authenticated cookie in the same response.
- Dashboard authentication failures remain visible instead of silently reloading the login page.
- Render logs identify safe handoff stages and missing cookie, stale session, or lost lease reasons without printing credentials, cookies, personal identity values, or student data.
- No database schema, existing instructor ID, workspace migration rules, or MongoDB collection names changed.

## Deploy to the existing Render service
1. Download and extract the V7.2 archive into a separate folder. Replace the matching project files in your existing GitHub repository with the extracted files at the repository root. Commit and push to the deployed branch (main if unchanged). Keep .env out of Git.
2. In Render, retain the existing environment variables, including MONGODB_URI, MONGODB_DB, identity URL and paths, and owner ID. Do not reset your database, delete collections, or reimport legacy data. Use a single instance/worker.
3. Manual Deploy > Deploy latest commit. Wait for the service to go Live and /health to return 200.
4. Close older tabs for the manager. Open its HTTPS address in a new private window (with first-party cookies enabled). Confirm the login header says V7.2. Open SkillCode login, enter your own credentials in the private browser, wait until SkillCode is signed in, then click Verify account & open workspace once.
5. Expected logs:

   [V7.2] login verified; workspace opened
   [V7.2] dashboard handoff completed; authenticated cookie sent
   POST /api/login/finish ... 200
   [V7.2] first authenticated dashboard request accepted
   GET /api/state ... 200

6. Confirm your existing previous months are available; do not run or submit feedback until the roster and settings have been reviewed. If a login error is shown, keep that message and copy the Render log lines from verify through the first dashboard request. Do not send any cookies, tokens, passwords or student details.

## Validation
12 offline tests pass, including the new handoff regression and the existing instructor isolation, legacy preservation, lease and identity checks. Browser and database interfaces were mocked; no live SkillCode, Atlas or Render login was performed in this test environment.
