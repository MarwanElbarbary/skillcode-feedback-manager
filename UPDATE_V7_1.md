# V7.1 login reliability and diagnostics update

Observed: SkillCode's login and account page were visible, but Verify returned a generic login-operation error. The existing V7 error did not identify the exact failed step. This update addresses likely causes and makes remaining failures diagnosable; it is not a live-confirmed fix.

## Upgrade (same service and same database)
1. Stop active feedback jobs and preserve your previous backups. Replace the extracted project files in your private GitHub repository with these files, commit, then deploy the latest commit in Render.
2. Keep every existing environment variable, especially MONGODB_URI, MONGODB_DB and the owner ID. Do not delete or reset any MongoDB collections. V7.1 uses exactly the V7 schema, principal IDs and migration binding.
3. Wait for V7.1 to appear on the login page. Open a new login browser, sign in with your SkillCode account, then Verify account & open workspace.
4. Wait for the status to progress. If it errors, copy only the status message or the sanitized Render Logs line starting with [V7.1] login failure. Do not send screenshots of your private profile or token headers.

## Changes
- Direct read-only GET to the configured exact current-teacher API using the existing isolated BrowserContext cookie jar; no credential copying. If needed, falls back to observing a fresh completed API request triggered by the SkillCode page. No unnecessary page reload after a successful direct check.
- Anonymous endpoint protection remains enabled. Identity must come from the exact configured server response. Non-success JSON is rejected.
- Status messages show IDENTITY, REGISTER, SESSION and WORKSPACE phases, plus a safe error type and any numeric error code. Error logs do not print response bodies, exception representations, authentication headers, passwords or account details.
- Snapshot before acquiring the Atlas workspace lease, optional IndexedDB fallback; reverify identity before each automation job.
- Batch upsert protected legacy report hashes instead of issuing one Atlas insert per report. Existing claims are not overwritten; release only our lease if migration initialization fails. Cross-instructor protection remains.
- Refresh derived Atlas projections after successful dashboard authentication, rather than blocking the login. Authoritative workspaces and historical records remain intact.

## Offline validation
- Existing instructor isolation, owner migration, per-instructor collection, backup ownership, queue and manual uncertainty tests pass with mocked browser/MongoDB.
- Actual storage query shapes exercised with a Mongo-shaped fake.
- Direct identity read, fallback to a finished GET, anonymous rejection, and invalid JSON/URL rejection tested with mock responses.
- Injected a workspace failure and verified it produces a safe stage code and does not grant dashboard access.
- No live deployment, Atlas connection, or real SkillCode authentication was tested in this environment. Retest V7.1 on Render before allowing other users.

If WORKSPACE says another session is active, sign out of the other session or wait two minutes and retry. Do not clear your database.
