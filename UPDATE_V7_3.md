# V7.3 — live controls and one-student report management

## Changes
- Pause, Resume, and Stop safely are available for collection, preview and evaluation, including queued work. State is reported by the server and remains visible after refreshing a valid signed-in page.
- Checkpoints occur before and during student discovery and form filling, and before initiating the submission transaction. Pause or stop is cooperative: it waits for an ongoing browser operation to reach a checkpoint. If the submission transaction has started, it is allowed to finish and record the result; no next student is submitted. A three-minute pause still stops to release Render's shared browser. No forced browser kill.
- A cancelled or incomplete collection does not replace the last saved roster. A stopped evaluation keeps completed results.
- Current roster and monthly history include manual status review. Check the saved feedback list in SkillCode (not an empty add form), then Mark success (SUCCESS_MANUAL) or Reset pending if no report was saved. All non-confirmed statuses can be reviewed. An uncertain or in-flight row requires a manual reset before submission. Confirmed reports stay protected and cannot be reset or re-sent.
- Evaluate directly from any eligible row in the collected monthly workspace; the server validates exact target URLs and forbids empty selections or protected targets. Pending and failed-before-submit can run. Marking success is local recordkeeping, not an external submission.
- Status filters and status colors, and read-only CSV/summary exports during work. Writes, level changes, and manual review remain locked while the job is active, including paused state. Stop safely and wait for Ready before editing.
- No changes to MongoDB collection names, user identity configuration, or stored workspace schema. Manual changes record the old and new status and UTC time in review_history. Report reservations remain tenant-protected.

## Deploy
1. Wait for any current V7.2 job to finish, especially a submission. Download a JSON backup from the existing dashboard when idle.
2. Extract this archive. Replace matching files at the GitHub repository root, commit and push.
3. Keep Render environment variables and existing MongoDB database unchanged. Manual Deploy > Deploy latest commit. Wait for Live.
4. Open a fresh tab, confirm V7.3, and sign in with your verified SkillCode account again. Verify prior months and existing statuses. Test pause/stop with collection or a preview (no submissions) first.
5. To retry your existing uncertain student: locate the student in the selected month, check saved feedback in SkillCode; mark success if already saved, otherwise Reset pending. Click Evaluate on that student, review settings, and confirm. This targets only that student's report.

## Validation
16 offline Python tests and a frontend state/action test passed. No real student report was sent. Real browser, MongoDB Atlas, and Render integration must be checked using the existing authorized account.
