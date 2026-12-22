# V7 validation report

Passed offline:
- Python compile of all backend and automation modules.
- JavaScript syntax check of login and dashboard pages.
- FastAPI integration with mocked Chromium and storage: pre-authentication denial of workspace data; SkillCode-only server-verified account transition; pending approval and suspension; owner gets legacy history, other verified instructor starts empty; private writes and backups; cross-account backup restore denied; CSRF token rejected across sessions; manual uncertainty resolution and unchanged legacy snapshot; logout.
- Two concurrent mock browsers: shared queue prevents simultaneous browser access, per-session screenshots are isolated, release clears images; second actor obtains a fresh context.
- Two trainers' mocked collection jobs use their own verified browser snapshots and produce different scoped rosters.
- Real MongoStore migration/lease/filter logic exercised against a small in-memory Mongo-shaped fake: migration is owner-only, copy preserves old snapshot, fresh other workspace, second lease blocked, expired lease cannot write, migration is not repeated, duplicate report claim blocked.
- Identity verifier rejects an arbitrary API host and missing/invalid identifier types.

Not tested against live SkillCode, real Chromium, a real Atlas cluster, a Docker build, or Render. The environment has no usable real Chromium executable or PyMongo installation. Browser and Mongo behavior were simulated. The exact real SkillCode current-account endpoint, stable ID field and configured owner's ID still require confirmation from DevTools. The deployment intentionally blocks login when these are absent. This is a candidate for an authorized controlled trial, not a production security audit.

## V7.1
See UPDATE_V7_1.md for additional offline identity and safe diagnostics checks. Live integration is still pending verification.

## V7.2
All 12 offline tests passed (6 FastAPI integration tests, 1 storage test, 5 identity tests). The new handoff regression test verifies that the status poll is read-only, invalid nonces fail, the top-level POST returns the dashboard and rotates the cookie and CSRF token, the first dashboard API request and root reload succeed, and the old session is denied. Python and JavaScript syntax checks passed. The test environment uses mocked browser and storage clients; actual Render/Firefox behavior still requires a trial.

## V7.3
Passed 16 offline Python tests (10 FastAPI integration, 1 storage, 5 identity), plus a Node test of the dashboard control state and per-student action availability. New integration coverage: collection pause/resume/stop, refresh during paused collection, safe cancellation while queued, manual confirmation and reset, rejection of confirmed or empty retry selections, evaluation of exactly one eligible student, preservation of a submission completed during stop, and no next student after stop. Python and JS syntax checked. Tests use fake browser and database; actual Render and SkillCode runtime remain unverified.

## V8 interface refresh
All 16 offline Python regression tests and the Node dashboard control / per-student action test passed on V8. HTML structural checks confirmed 64 unique dashboard IDs and 12 unique login IDs; every prior ID and inline click, input, change and keydown handler remains present. All static JavaScript element references resolve. Python backends, automation, identity, storage, Dockerfile, requirements, environment example and Render configuration are byte-for-byte identical to V7.3. Both scripts passed Node syntax checks.

A real browser visual check was attempted but the installed Chromium launcher has no underlying Chromium binary. Desktop/mobile rendering and actual SkillCode/Render operation therefore require a live authorized check. No production data, credentials or real feedback submissions were used during tests.

## V8.1
22 offline Python tests pass (16 FastAPI integration tests, 1 storage test and 5 identity tests), plus both Node frontend tests. New tests cover cancellation while waiting and opening, bounded queue timeout/retry, cleanup of abandoned waiting and active login requests, concurrent browser slots with isolated screenshots, and the enabled cancel/retry controls. The existing automation stop/pause, single-student evaluation, verified session handoff and tenant isolation tests also pass. This is mock-browser/mock-database validation, not a live Render or SkillCode login/load test.

## V8.2
23 offline Python tests (17 FastAPI integration, 1 storage, 5 identity), and three Node checks passed. New tests exercise hidden removed accounts, denied re-login, protected owner, admin-only removal and restore, preservation of private workspace and existing history, and saved evaluation matching by stable student ID and normalized name, with no fabricated missing ratings or notes. Browser and database are simulated; no live SkillCode login, actual feedback submission, Render deployment or visual browser verification was performed.
