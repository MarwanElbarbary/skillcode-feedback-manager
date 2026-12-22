# SkillCode Feedback Manager V8.2 — account administration & evaluation history

Existing V8.1 deployment: see UPDATE_V8_2.md. V8.2 adds durable instructor removal and a read-only detail view for saved evaluations. Keep existing environment settings and MongoDB database.
Multi-instructor feedback workspace. Existing SkillCode accounts only: no second dashboard password or self-selected account identity.

## Features
- Fresh private Chromium login and versioned live screenshots.
- Server-side verification of the authenticated SkillCode instructor's ID through a configured, read-only, first-party current-account endpoint.
- One private workspace per verified instructor. Separate scoped collections and backup ownership checks.
- Owner-only migration of existing V6 data. Original documents stay unchanged.
- Admin approval, suspension, removal and restoration of pending requests for verified instructor accounts (no reading or impersonating other instructors' workspaces).
- Global one-browser queue; per-instructor process-memory browser state, live progress, pause/stop, release after each operation.
- Monthly feedback, bulk level assignment, customized skill profiles, notes, automatic saved drafts/levels, CSV exports, backup/restore, manual uncertainty review.
- Cross-account report reservation by hashed report path prevents automatic duplicate submission; review uncertain states manually.

## Read before deploying
**The identity integration must be configured before V7 login can work.** The screenshot established the official API origin and names `loggedInInfo` and `teacher`, not their exact full URLs, JSON ID fields or the actual owner's account ID. Do not guess them. See CLOUD_DEPLOY.md. Login intentionally refuses to proceed without these inputs. V7 is a deployment candidate, not a live-verified SkillCode integration.

The owner identifier must be an immutable, globally unique instructor/account ID from the protected current-user response, never a display name, profile URL, request input, or guessed ID. If a general endpoint also serves student or parent accounts, configure a verified teacher role path/value or use a teacher-only current-account endpoint.

## Local dev
Python 3.12 recommended, MongoDB required. Configure .env using .env.example, set CLOUD_MODE=0, then run:
```
python -m pip install -r requirements.txt
python -m playwright install chromium
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1
```
Open http://127.0.0.1:8000. Production must use HTTPS and a single web worker/instance. Do not run V6 concurrently on the same database.

## Offline tests
```
python -m pip install httpx
python tests_v7.py
python tests_storage.py
python tests_identity.py
node tests_frontend.js
node tests_login_controls.js
node tests_evaluation_view.js
```
These tests use fake browser and database objects; no actual account credentials or student records. See TESTING.md.
