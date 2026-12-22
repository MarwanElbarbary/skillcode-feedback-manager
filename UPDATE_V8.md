# V8 — modern interface, unchanged V7.3 engine

## What changed
- Restructured dashboard with consistent white surfaces, navy navigation, indigo accents, status badges and responsive CSS.
- Four overview metrics and a student-level distribution with counts, all derived from existing data.
- Compact live progress card that remains visible while controllable automation is running; Pause, Resume and Stop safely use the same handlers.
- Student selection, filters, single-student evaluation and manual report actions use the established V7.3 logic, with clearer table layout and level/status styling.
- Consistent monthly roster, archive, notes, profile editor, account connection, backup/restore, logs and administration panels.
- System resource diagnostics are still available in an expandable panel.
- Redesigned sign-in page retains the original remote browser image, click mapping, keyboard controls, account verification and authenticated handoff JavaScript.
- No external fonts, packages, libraries or CDN dependencies are required by the design.

## Safe update on the existing Render service
The simplest update for an already working V7.3 deployment is to replace ONLY index.html and login.html in the GitHub repository. All server source files and deployment configuration in this archive are identical to V7.3. The full archive is provided for convenience; optional documentation and regression test title were updated.

1. Wait for existing automation jobs to finish; a Render redeploy restarts the process.
2. Extract the archive and replace index.html + login.html at the existing repository root. Commit/push.
3. In Render keep your existing environment variables and MongoDB database. Manual Deploy > Deploy latest commit.
4. Wait for Live, refresh the site, then sign in again if required.
5. Verify the V8 interface appears and that your monthly history is intact. Try a preview/collection before submitting feedback.

There is no migration or database reset. The UI says V8, and the existing backend diagnostics continue to say V7.3 intentionally.

## Validation
16 offline backend regression tests plus the existing frontend state/action test passed. Structural tests verified all old IDs/actions; all production backend files unchanged. Browser visual QA was attempted but Chromium is missing its executable in the test environment; live desktop/mobile preview on Render is still needed.
