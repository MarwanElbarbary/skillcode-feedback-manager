# V8.1 — no indefinite login wait

## Why the wait occurred
V8 kept one shared browser slot, since the existing service reported a 512 MB memory limit. A queued login was blocked behind an active login or job and Release browser was disabled while busy. Refreshing did not stop the existing request. A closed tab could leave a queued pre-authentication runtime until the prior session expiry, and a foreground login with no input could keep its browser for three minutes.

## Changes
- Sign-in waits for a browser for at most 30 seconds, then returns to a clear retryable Browser busy state. No login has been started if this deadline expires. It does not enqueue an indefinite login task.
- Cancel request/Cancel opening remains usable during a queued or opening sign-in. Cancellation is cooperative: if a browser launch or navigation is in progress, it releases at the next safe login checkpoint. The worker never closes another trainer's browser.
- An abandoned pre-authentication page is detected after 45 seconds without a request. Waiting login requests are removed, open unused login browsers are released, and the session janitor checks for abandoned sessions every 10 seconds. Therefore actual cleanup can take a few additional seconds, or wait for an in-progress browser operation. The existing three-minute login input inactivity timeout remains.
- Once verified, the normal workspace session/automation lease and safe-stop logic are unchanged. Queued evaluation/collection jobs retain their normal behavior and can be stopped as before.
- Optional SKILLCODE_BROWSER_SLOTS (integer 1–4, default 1) defines the maximum number of separate Chromium processes across the service. Two or more slots allow separate trainers to use distinct browsers concurrently only if the server has sufficient memory. The existing free service should remain at 1; two browsers could exceed the memory limit. This setting does not bypass authentication, MongoDB isolation or per-instructor lease protection.
- The login page has a countdown, cancellation state, and retry state instead of an indefinite disabled screen. All V8 dashboard styling and workflows are retained.

## Deployment
1. Let running evaluation jobs finish or stop safely; redeploying restarts the process and requires sign-in again.
2. Replace the project with this archive (or replace app.py, runtime.py, login.html and index.html at minimum), commit and push to the existing branch.
3. In Render, keep all existing environment variables and the same MongoDB database. No new variable is needed with the existing one-slot service.
4. Manual Deploy > Deploy latest commit. Wait for Live; open a fresh tab and make sure V8.1 is displayed. Try logging in with one tab and then cancelling a second independent browser's login request. No production report submission is required.
5. Optional, only on a larger instance that can sustain multiple Chromium processes: set SKILLCODE_BROWSER_SLOTS=2 and redeploy. Test memory and actual parallel use. Do not set it to 2 on a 512 MB instance without proving sufficient capacity.

## Important limitation
No queue timeout or UI change creates extra memory. If an active trainer's automation occupies the only browser, another trainer may still need to retry. If all slots are genuinely occupied, V8.1 shows that fact, never reports false readiness or interrupts ongoing feedback to prioritize a login. Truly parallel sign-in/automation requires enough capacity or an authorized API-based authentication architecture.

## Validation
22 mock-backed Python tests and two frontend Node checks pass, including all prior account separation and job-control tests. Live SkillCode/Render login, real Chromium memory use and concurrent capacity have not been verified.
