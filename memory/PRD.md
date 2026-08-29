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

### 2026-06 (this session)
- Site Selector: worksite dropdown on Site Analytics and Incident Reports; backend `?worksite=` filter on `/api/analytics`, `/api/reports/alerts.csv`, `/api/reports/alerts.pdf`; new `GET /api/worksites`. Legacy alerts without a worksite field are counted under "Main Site" consistently in both display and filter paths (`site_query` helper).
- Weekly Digest Email (Resend): supervisor "Alerts & model" settings page; `GET/PUT /api/settings/notifications` (digest emails, SMS numbers, toggles); `POST /api/digest/send` (send now), `GET /api/digest/preview`; background scheduler sends every Monday >= 07:00 UTC (dedup by ISO week in settings doc). GRACEFULLY DISABLED until `RESEND_API_KEY` is set in backend/.env (`SENDER_EMAIL` defaults to onboarding@resend.dev).
- SMS Escalation (Twilio): `POST /api/alerts` fires background SMS to configured supervisor numbers on every new PPE breach. GRACEFULLY DISABLED until `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` are set in backend/.env. Settings page shows CONFIGURED / KEYS MISSING pills.
- PPE Model Upload: chunked browser upload (3MB chunks) from the settings page; chunks are staged in Emergent Object Storage (`safeguard/uploads/{id}/{n}`), assembled on complete, validated (.pt extension, zip magic bytes, AND ultralytics YOLO load test) before installing at `/app/backend/models/ppe.pt`; the model is mirrored to Object Storage (`safeguard/models/ppe.pt`) and auto-restored at startup if the local file is missing.
- Fixed SettingsPage StrictMode race that could clobber typed input; success notes use green styling (.inline-note.ok).
- Tested: iteration_5.json (44/45 backend, all frontend flows) + all reported issues fixed and re-verified (worksite filter parity, input clobber, invalid .pt rejected 400, real yolov8n.pt accepted then cleaned up).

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
- User uploads the trained PPE `.pt` checkpoint (now possible from the supervisor "Alerts & model" page) and validates class labels against sector equipment lists.
- User adds RESEND_API_KEY and/or TWILIO_* keys to backend/.env to activate digest emails and SMS escalation.
- Tune continuous detection thresholds and temporal smoothing using real site footage.

### P1
- Worker search and filtering in the directory.
- Alert filters and station identifiers.

### P2
- Configurable equipment requirements per site.
- Offline capture queue for low-connectivity worksites.