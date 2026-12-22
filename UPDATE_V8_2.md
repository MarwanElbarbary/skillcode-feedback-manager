# V8.2 — Instructor removal and saved evaluations

## Instructor administration
- Remove hides a verified instructor from the default account list and blocks access, including a new login using the same SkillCode ID. This is a soft removal, not deletion of feedback or student records.
- The owner/admin cannot be removed, suspended or otherwise changed through this screen.
- Removed accounts lists the hidden accounts. Restore request moves an account to Pending; Approve is still required before access is restored.
- Active sessions are invalidated when an account is suspended or removed. A running browser task stops cooperatively at its next safe checkpoint, preserving duplicate-submission safeguards.
- Existing account IDs, workspaces, MongoDB collections and report claims are retained. No migration or new environment variable is required.

## Monthly history
- The history table now shows Class, Student, Status and a single View evaluation button. Existing CSV export and monthly-level reuse are unchanged.
- The detail dialog shows the saved level, actual stored note, all 20 currently configured skill questions and five rating choices, marking the stored answer for each.
- Use the saved-evaluation dropdown to switch between matching records in other months, matched by stable student ID and normalized student name.
- Historical status-review buttons are still available in the detail dialog. Confirm manual success or reset only after checking SkillCode.
- The dialog is read-only for ratings and does not retrieve original submissions from SkillCode. Missing data is labelled not recorded; an unconfirmed report may show the saved attempt rather than a submitted report. The roster level is separately labelled if the recorded evaluation level is absent.

## Deploy on existing Render service
1. Finish or safely stop jobs. Download your workspace backup if desired.
2. Extract this archive over your existing repository. Keep your existing environment variables, MongoDB URI, database name and owner configuration unchanged.
3. Commit and push to the same branch and select Manual Deploy > Deploy latest commit in Render. Existing sessions will need to sign in again.
4. Confirm the V8.2 version, open Monthly history, then View evaluation. Verify an old confirmed report with known saved ratings. Check that the month selector shows only matching student records in your own workspace.
5. For account administration, test with a pending/suspended test instructor (not an active production job). Remove the request, check Removed accounts, then Restore request if needed. Confirm that the removed account cannot access the workspace.

No changes to the browser-slot limit, feedback submission algorithm, identity endpoint configuration, or database ownership isolation.
