# SafeGuard AI — Product Handoff

## Original problem statement
Build a safety construction app that detects people without safety equipment, captures pictures, identifies registered name and number, alerts supervisors with a beep, and provides separate registration and supervisor portals. Support selectable industry categories and equipment checklists across Construction, Mining, Oil & Gas, Power/Electrical, Welding/Metalwork, Chemical Industry, Pharmaceutical, Food Processing, Aviation/Ground Operations, and Steel/Cement.

## Architecture decisions
- React frontend with three in-app workspaces: Monitor, Worker register, and Supervisor alerts.
- FastAPI backend with MongoDB persistence for workers and alerts.
- Frontend uses only `REACT_APP_BACKEND_URL`; backend uses existing `MONGO_URL` and `DB_NAME`.
- PPE detection is intentionally DEMO logic for this MVP; the integration point is the run-detection action.
- Browser Web Audio API provides the local beep; supervisor delivery is intentionally in-app for this MVP.
- Images use a supplied industrial safety image as the demo preview and a safe fallback for unavailable URLs.

## User personas
- Site operator: selects a sector, uploads a worker image or starts a camera, and runs a compliance scan.
- Safety administrator: registers workers with identity, contact, sector, and photo details.
- Supervisor: reviews captured PPE exceptions and acknowledges or closes alerts.

## Core requirements (static)
- Choose one sector per monitoring session.
- Show that sector’s required PPE checklist.
- Upload photo and live camera demo controls.
- Generate a detected worker, missing equipment, captured image, and timestamp.
- Beep on non-compliance and save an in-app supervisor alert.
- Register worker name, employee number, phone, sector, and photo.
- Display supervisor alert status and allow acknowledge/close actions.

## What's been implemented

### 2026-08-29
- Added Emergent Object Storage integration: violation frames are uploaded to durable object storage and a signed evidence path is stored on each alert.
- Added `/api/files/{path}` endpoint with JWT auth (header or `?auth=` query) so `<img>` tags can render evidence directly from storage.
- Added time-trend analytics: `/api/analytics` now accepts `start_date`, `end_date`, and `shift` (Morning/Afternoon/Night) query params and returns `by_shift` and `daily_trend` in addition to sector/site/equipment counts.
- Supervisor UI: date-range and shift filters on Site analytics, with Apply/Reset and a daily-trend chart.
- Fixed the Monitor "Run detection" crash on the default preview (CORS-safe canvas capture with proper error surfacing) and the Analytics Reset stale-closure bug.

### 2026-05-04
- Replaced starter placeholder with SafeGuard tactical industrial UI.
- Added all ten sector checklists and responsive monitoring workspace.
- Added photo upload preview, live camera permission flow, deterministic DEMO detection, browser beep, and scan result state.
- Added worker registration form and MongoDB-backed worker directory.
- Added MongoDB-backed supervisor alerts with image, worker details, missing equipment, timestamp, and status actions.
- Added API endpoints for sectors, workers, alerts, and alert status updates.
- Added descriptive `data-testid` hooks across interactive and critical user-facing elements.
- Added image error fallback for worker and alert evidence images.
- Verified frontend production build, backend compilation, and browser flow across desktop/mobile coverage.
- Added email/password JWT sessions with Operator and Supervisor role permissions.
- Added worksite fields to worker and alert records, continuous three-second camera sampling, YOLO checkpoint readiness and frame inference endpoints, supervisor analytics, and CSV/PDF incident report downloads.
- Real PPE inference is gated on the user-provided trained PPE `.pt` checkpoint; no checkpoint was attached to this run.

## Prioritized backlog

### P0 — next tasks
- Attach the trained PPE `.pt` checkpoint at `/app/backend/models/ppe.pt` and validate class labels against the sector equipment list.
- Tune continuous detection thresholds and temporal smoothing using real site footage.
- Add camera frame capture and durable object storage for evidence images.

### P1
- Add email/SMS escalation preferences for supervisors.
- Add worker search and filtering in the directory.
- Add alert filters and station identifiers.

### P2
- Add trend analytics by shift and time range.
- Add configurable equipment requirements per site.
- Add offline capture queue for low-connectivity worksites.