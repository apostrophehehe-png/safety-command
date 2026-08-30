from fastapi import APIRouter, Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReturnDocument
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional
from pathlib import Path
from datetime import datetime, timezone, timedelta
import asyncio, bcrypt, csv, io, jwt, logging, os, re, requests, uuid

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")
mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]
JWT_SECRET = os.environ["JWT_SECRET"]
MODEL_PATH = os.environ["MODEL_PATH"]
APP_NAME = os.environ.get("APP_NAME", "safeguard")
STORAGE_BASE = (os.environ.get("INTEGRATION_PROXY_URL") or "").strip() or "https://integrations.emergentagent.com"
STORAGE_URL = STORAGE_BASE.rstrip("/") + "/objstore/api/v1/storage"
EMERGENT_KEY = os.environ.get("EMERGENT_LLM_KEY")
RESEND_API_KEY = (os.environ.get("RESEND_API_KEY") or "").strip()
SENDER_EMAIL = os.environ.get("SENDER_EMAIL", "onboarding@resend.dev")
TWILIO_SID = (os.environ.get("TWILIO_ACCOUNT_SID") or "").strip()
TWILIO_TOKEN = (os.environ.get("TWILIO_AUTH_TOKEN") or "").strip()
TWILIO_FROM = (os.environ.get("TWILIO_PHONE_NUMBER") or "").strip()
def email_configured(): return bool(RESEND_API_KEY)
def sms_configured(): return bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM)
storage_key = None
security = HTTPBearer(auto_error=False)
api_router = APIRouter(prefix="/api")

def init_storage(force: bool = False):
    global storage_key
    if storage_key and not force: return storage_key
    if not EMERGENT_KEY: return None
    try:
        resp = requests.post(f"{STORAGE_URL}/init", json={"emergent_key": EMERGENT_KEY}, timeout=30)
        resp.raise_for_status(); storage_key = resp.json()["storage_key"]; return storage_key
    except Exception as exc:
        logging.getLogger(__name__).warning("Storage init failed: %s", exc); return None
def put_object(path: str, data: bytes, content_type: str) -> Optional[dict]:
    key = init_storage()
    if not key: return None
    try:
        resp = requests.put(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key, "Content-Type": content_type}, data=data, timeout=60)
        if resp.status_code == 404:
            key = init_storage(force=True)
            if not key: return None
            resp = requests.put(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key, "Content-Type": content_type}, data=data, timeout=60)
        resp.raise_for_status(); return resp.json()
    except Exception as exc:
        logging.getLogger(__name__).warning("Storage upload failed: %s", exc); return None
def get_object(path: str):
    key = init_storage()
    if not key: return None, None
    try:
        resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key}, timeout=60)
        if resp.status_code == 404:
            key = init_storage(force=True)
            if not key: return None, None
            resp = requests.get(f"{STORAGE_URL}/objects/{path}", headers={"X-Storage-Key": key}, timeout=60)
        resp.raise_for_status(); return resp.content, resp.headers.get("Content-Type", "application/octet-stream")
    except Exception as exc:
        logging.getLogger(__name__).warning("Storage download failed: %s", exc); return None, None

SECTORS = {"Construction": ["Helmet", "Safety Vest", "Gloves", "Safety Boots"], "Mining": ["Helmet", "Reflective Vest", "Respirator", "Goggles", "Boots"], "Oil & Gas": ["Helmet", "FR Clothing", "Gloves", "Goggles", "Face Shield", "Harness", "Gas Protection"], "Power/Electrical": ["Helmet", "Insulated PPE/Gloves", "Arc-Rated Clothing", "Safety Shoes"], "Welding/Metalwork": ["Welding Helmet", "Gloves", "Goggles", "Protective Clothing"], "Chemical Industry": ["Chemical Suit", "Gloves", "Goggles", "Respirator", "Face Shield", "Spill Protection"], "Pharmaceutical": ["Mask", "Hairnet", "Shoe Covers", "Hygiene Gear"], "Food Processing": ["Hairnet", "Gloves", "Mask/Apron", "Safety Shoes"], "Aviation/Ground Operations": ["High-Visibility Vest", "Hearing Protection", "Safety Shoes"], "Steel/Cement": ["Helmet", "Goggles", "Gloves", "Respirator", "Hearing & Heat Protection"]}

class WorkerCreate(BaseModel):
    name: str; employee_number: str; phone: str; sector: str; worksite: str = "Main Site"; photo_url: Optional[str] = None
class Worker(WorkerCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())); registered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
class AlertCreate(BaseModel):
    worker_name: str; employee_number: str; sector: str; worksite: str = "Main Site"; missing_equipment: List[str]; captured_image: Optional[str] = None; captured_at: Optional[str] = None
class Alert(AlertCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())); status: str = "Open"; timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
class RegisterInput(BaseModel):
    email: str; password: str; role: str = "Operator"
class FrameResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str; sector: str; worksite: str; detections: list; missing_equipment: List[str]; model_ready: bool; evidence_path: Optional[str] = None; persons: list = []; message: Optional[str] = None; frame_width: int = 0; frame_height: int = 0
class NotificationSettings(BaseModel):
    digest_emails: List[str] = []; sms_numbers: List[str] = []; sms_enabled: bool = True; digest_enabled: bool = True
DEFAULT_NOTIFY = {"digest_emails": [], "sms_numbers": [], "sms_enabled": True, "digest_enabled": True}
async def get_notify_settings():
    doc = await db.settings.find_one({"key": "notifications"}, {"_id": 0}) or {}
    return {k: doc.get(k, v) for k, v in DEFAULT_NOTIFY.items()}

def now_iso(): return datetime.now(timezone.utc).isoformat()
def clean_datetime(doc, key):
    if isinstance(doc.get(key), str): doc[key] = datetime.fromisoformat(doc[key])
    return doc
def token_for(user):
    return jwt.encode({"sub": user["id"], "email": user["email"], "role": user["role"], "exp": datetime.now(timezone.utc) + timedelta(hours=8)}, JWT_SECRET, algorithm="HS256")
async def current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials: raise HTTPException(401, "Sign in required")
    try: payload = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError: raise HTTPException(401, "Invalid or expired session")
    user = await db.users.find_one({"id": payload.get("sub"), "disabled": {"$ne": True}}, {"_id": 0})
    if not user: raise HTTPException(401, "User not found")
    return user
def require_role(*roles):
    async def check(user=Depends(current_user)):
        if user["role"] not in roles: raise HTTPException(403, "This workspace is restricted")
        return user
    return check

@api_router.get("/")
async def root(): return {"message": "SafeGuard API online"}
@api_router.get("/sectors")
async def get_sectors(): return SECTORS
@api_router.post("/auth/register")
async def register(input: RegisterInput):
    if input.role not in {"Operator", "Supervisor"} or len(input.password) < 8: raise HTTPException(400, "Choose a valid role and password of at least 8 characters")
    doc = {"id": str(uuid.uuid4()), "email": input.email.lower().strip(), "password_hash": bcrypt.hashpw(input.password.encode(), bcrypt.gensalt()).decode(), "role": input.role, "disabled": False, "created_at": now_iso()}
    try: await db.users.insert_one(doc)
    except Exception: raise HTTPException(409, "Email already registered")
    return {"access_token": token_for(doc), "role": doc["role"], "email": doc["email"]}
@api_router.post("/auth/login")
async def login(input: RegisterInput):
    user = await db.users.find_one({"email": input.email.lower().strip()}, {"_id": 0})
    if not user or not bcrypt.checkpw(input.password.encode(), user["password_hash"].encode()): raise HTTPException(401, "Incorrect email or password")
    return {"access_token": token_for(user), "role": user["role"], "email": user["email"]}
@api_router.post("/auth/demo")
async def demo_login(input: dict):
    role = input.get("role") if input.get("role") in {"Operator", "Supervisor"} else "Operator"
    email = f"{role.lower()}@safeguard.demo"
    user = await db.users.find_one({"email": email}, {"_id": 0})
    if not user:
        user = {"id": str(uuid.uuid4()), "email": email, "password_hash": bcrypt.hashpw(uuid.uuid4().hex.encode(), bcrypt.gensalt()).decode(), "role": role, "disabled": False, "created_at": now_iso()}
        await db.users.insert_one(dict(user))
    return {"access_token": token_for(user), "role": user["role"], "email": user["email"]}
@api_router.get("/auth/me")
async def me(user=Depends(current_user)): return {"email": user["email"], "role": user["role"]}

@api_router.post("/workers/photo")
async def upload_worker_photo(file: UploadFile = File(...), _user=Depends(require_role("Operator", "Supervisor"))):
    raw = await file.read()
    if len(raw) > 5_000_000: raise HTTPException(413, "Photo too large (max 5MB)")
    obj_path = f"{APP_NAME}/workers/{uuid.uuid4()}.jpg"
    result = await asyncio.to_thread(put_object, obj_path, raw, file.content_type or "image/jpeg")
    if not result: raise HTTPException(503, "Photo storage unavailable, try again shortly")
    return {"path": result["path"]}
@api_router.post("/workers", response_model=Worker)
async def create_worker(input: WorkerCreate, _user=Depends(require_role("Operator", "Supervisor"))):
    if input.sector not in SECTORS: raise HTTPException(400, "Unknown sector")
    worker = Worker(**input.model_dump()); doc = worker.model_dump(); doc["registered_at"] = doc["registered_at"].isoformat(); await db.workers.insert_one(doc); return worker
@api_router.get("/workers", response_model=List[Worker])
async def get_workers(_user=Depends(require_role("Operator", "Supervisor"))):
    docs = await db.workers.find({}, {"_id": 0}).sort("registered_at", -1).to_list(1000)
    return [clean_datetime(d, "registered_at") for d in docs]
@api_router.post("/alerts", response_model=Alert)
async def create_alert(input: AlertCreate, _user=Depends(require_role("Operator", "Supervisor"))):
    alert = Alert(**input.model_dump())
    captured = parse_dt(input.captured_at)
    if captured: alert.timestamp = captured
    cutoff = (alert.timestamp - timedelta(seconds=60)).isoformat()
    existing = await db.alerts.find_one({"worker_name": alert.worker_name, "employee_number": alert.employee_number, "sector": alert.sector, "worksite": alert.worksite, "missing_equipment": alert.missing_equipment, "status": {"$ne": "Resolved"}, "timestamp": {"$gte": cutoff, "$lte": alert.timestamp.isoformat()}}, {"_id": 0})
    if existing: return clean_datetime(existing, "timestamp")
    doc = alert.model_dump(); doc["timestamp"] = doc["timestamp"].isoformat(); await db.alerts.insert_one(doc)
    asyncio.create_task(send_sms_for_alert(alert))
    return alert
@api_router.get("/alerts", response_model=List[Alert])
async def get_alerts(_user=Depends(require_role("Operator", "Supervisor"))):
    docs = await db.alerts.find({}, {"_id": 0}).sort("timestamp", -1).to_list(1000); return [clean_datetime(d, "timestamp") for d in docs]
@api_router.get("/alerts/stats")
async def alert_stats(_user=Depends(require_role("Operator", "Supervisor"))):
    docs = await db.alerts.find({}, {"_id": 0, "timestamp": 1, "status": 1}).to_list(20000)
    today = datetime.now(timezone.utc).date()
    def day_of(v):
        dt = parse_dt(v) if isinstance(v, str) else v
        return dt.date() if isinstance(dt, datetime) else None
    violations_today = sum(1 for d in docs if day_of(d.get("timestamp")) == today)
    unresolved = sum(1 for d in docs if d.get("status") not in {"Resolved", "Closed"})
    dets = await db.detections.find({"model_ready": True}, {"_id": 0, "created_at": 1, "missing_equipment": 1}).to_list(20000)
    dets_today = [d for d in dets if day_of(d.get("created_at")) == today]
    compliant = sum(1 for d in dets_today if not d.get("missing_equipment"))
    rate = round(compliant / len(dets_today) * 100) if dets_today else 100
    return {"violations_today": violations_today, "unresolved": unresolved, "compliance_rate": rate, "scans_today": len(dets_today)}
@api_router.patch("/alerts/{alert_id}", response_model=Alert)
async def update_alert(alert_id: str, status: str, _user=Depends(require_role("Supervisor"))):
    doc = await db.alerts.find_one_and_update({"id": alert_id}, {"$set": {"status": status}}, return_document=ReturnDocument.AFTER, projection={"_id": 0})
    if not doc: raise HTTPException(404, "Alert not found")
    return clean_datetime(doc, "timestamp")

class SiteRule(BaseModel):
    worksite: str; sector: str; required_equipment: List[str] = []
async def effective_requirements(sector: str, worksite: str):
    rule = await db.site_rules.find_one({"worksite": worksite, "sector": sector}, {"_id": 0})
    if rule and rule.get("required_equipment"): return rule["required_equipment"], True
    return SECTORS[sector], False
@api_router.get("/site-rules")
async def list_site_rules(_user=Depends(require_role("Supervisor"))):
    return await db.site_rules.find({}, {"_id": 0}).to_list(1000)
@api_router.get("/site-rules/effective")
async def effective_rule(worksite: str, sector: str, _user=Depends(require_role("Operator", "Supervisor"))):
    if sector not in SECTORS: raise HTTPException(400, "Unknown sector")
    required, custom = await effective_requirements(sector, worksite)
    return {"worksite": worksite, "sector": sector, "required_equipment": required, "custom": custom}
@api_router.put("/site-rules")
async def save_site_rule(input: SiteRule, _user=Depends(require_role("Supervisor"))):
    if input.sector not in SECTORS: raise HTTPException(400, "Unknown sector")
    site = input.worksite.strip()
    if not site: raise HTTPException(400, "Worksite is required")
    items = [i.strip() for i in input.required_equipment if i.strip()]
    if not items:
        await db.site_rules.delete_one({"worksite": site, "sector": input.sector})
        return {"worksite": site, "sector": input.sector, "required_equipment": SECTORS[input.sector], "custom": False}
    await db.site_rules.update_one({"worksite": site, "sector": input.sector}, {"$set": {"worksite": site, "sector": input.sector, "required_equipment": items}}, upsert=True)
    return {"worksite": site, "sector": input.sector, "required_equipment": items, "custom": True}

AI_SECTORS = {"Construction"}
ITEM_CLASSES = {"Helmet": {"helmet"}, "Safety Vest": {"safety-vest", "safety vest", "vest"}, "Gloves": {"gloves", "glove"}, "Safety Boots": {"shoes", "boots", "foot"}}
def associate_ppe(detections, required):
    persons = [d for d in detections if str(d["label"]).lower() == "person"]
    gear = [d for d in detections if str(d["label"]).lower() != "person"]
    results = []
    for p in persons:
        px1, py1, px2, py2 = p["box"]
        worn = set()
        for g in gear:
            gx1, gy1, gx2, gy2 = g["box"]
            ix = max(0.0, min(px2, gx2) - max(px1, gx1)); iy = max(0.0, min(py2, gy2) - max(py1, gy1))
            area = max(1.0, (gx2 - gx1) * (gy2 - gy1))
            if (ix * iy) / area >= 0.35: worn.add(str(g["label"]).lower())
        missing = [item for item in required if not (ITEM_CLASSES.get(item, {item.lower()}) & worn)]
        results.append({"box": p["box"], "confidence": p["confidence"], "missing": missing, "compliant": not missing})
    return results

_yolo = None
def run_yolo(frame):
    global _yolo
    if not Path(MODEL_PATH).exists(): return [], False
    try:
        if _yolo is None:
            from ultralytics import YOLO
            _yolo = YOLO(MODEL_PATH)
        result = _yolo.predict(frame, conf=0.35, imgsz=640, verbose=False)[0]; items = []
        for box in result.boxes:
            items.append({"label": result.names[int(box.cls[0])], "confidence": round(float(box.conf[0]), 3), "box": [round(float(v), 1) for v in box.xyxy[0].tolist()]})
        return items, True
    except Exception as exc:
        logging.getLogger(__name__).warning("YOLO inference unavailable: %s", exc); return [], False
@api_router.get("/model/status")
async def model_status(_user=Depends(require_role("Operator", "Supervisor"))): return {"ready": Path(MODEL_PATH).exists(), "model_path": MODEL_PATH, "message": "Upload a trained PPE .pt checkpoint to enable real PPE inference" if not Path(MODEL_PATH).exists() else "PPE model ready"}
@api_router.post("/detections/frame", response_model=FrameResult)
async def detect_frame(sector: str, worksite: str = "Main Site", captured_at: Optional[str] = None, file: UploadFile = File(...), user=Depends(require_role("Operator", "Supervisor"))):
    if sector not in SECTORS: raise HTTPException(400, "Unknown sector")
    raw = await file.read()
    if len(raw) > 8_000_000: raise HTTPException(413, "Frame too large")
    detections, ready, persons, missing, message, fw, fh = [], False, [], [], None, 0, 0
    if sector not in AI_SECTORS:
        message = f"AI detection covers Construction in this version. {sector} runs in checklist-only mode."
    elif not Path(MODEL_PATH).exists():
        message = "PPE model not installed"
    else:
        import cv2, numpy as np
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            fh, fw = frame.shape[:2]
            detections, ready = await asyncio.to_thread(run_yolo, frame)
        if ready:
            required, _custom = await effective_requirements(sector, worksite)
            persons = associate_ppe(detections, required)
            offenders = [p for p in persons if not p["compliant"]]
            missing = sorted({m for p in offenders for m in p["missing"]})
            if not persons: message = "No person detected in this frame"
            elif offenders: message = f"{len(offenders)} of {len(persons)} worker(s) missing required PPE"
            else: message = f"All {len(persons)} worker(s) fully compliant"
    evidence_path = None
    if ready and missing:
        obj_path = f"{APP_NAME}/evidence/{user['id']}/{uuid.uuid4()}.jpg"
        result = await asyncio.to_thread(put_object, obj_path, raw, file.content_type or "image/jpeg")
        if result: evidence_path = result["path"]
    record = {"id": str(uuid.uuid4()), "sector": sector, "worksite": worksite, "detections": detections, "missing_equipment": missing, "persons": persons, "model_ready": ready, "created_at": now_iso(), "captured_at": captured_at, "operator": user["email"], "evidence_path": evidence_path}
    await db.detections.insert_one(record)
    return FrameResult(id=record["id"], sector=sector, worksite=worksite, detections=detections, missing_equipment=missing, model_ready=ready, evidence_path=evidence_path, persons=persons, message=message, frame_width=fw, frame_height=fh)

@api_router.get("/files/{path:path}")
async def download_file(path: str, auth: Optional[str] = Query(None), authorization: Optional[str] = Header(None)):
    token = None
    if authorization and authorization.startswith("Bearer "): token = authorization.split(" ", 1)[1]
    elif auth: token = auth
    if not token: raise HTTPException(401, "Sign in required")
    try: jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError: raise HTTPException(401, "Invalid or expired session")
    data, content_type = get_object(path)
    if not data: raise HTTPException(404, "Evidence not found")
    return Response(content=data, media_type=content_type or "image/jpeg")
@api_router.get("/worksites")
async def worksites(_user=Depends(require_role("Operator", "Supervisor"))):
    a = await db.alerts.distinct("worksite"); w = await db.workers.distinct("worksite")
    return sorted({s for s in a + w if s})

@api_router.get("/settings/notifications")
async def read_notifications(_user=Depends(require_role("Supervisor"))):
    s = await get_notify_settings()
    return {**s, "email_configured": email_configured(), "sms_configured": sms_configured()}
@api_router.put("/settings/notifications")
async def save_notifications(input: NotificationSettings, _user=Depends(require_role("Supervisor"))):
    await db.settings.update_one({"key": "notifications"}, {"$set": {"key": "notifications", **input.model_dump()}}, upsert=True)
    return {**input.model_dump(), "email_configured": email_configured(), "sms_configured": sms_configured()}

def send_sms_sync(numbers, body):
    from twilio.rest import Client
    tw = Client(TWILIO_SID, TWILIO_TOKEN)
    for num in numbers:
        try: tw.messages.create(to=num, from_=TWILIO_FROM, body=body)
        except Exception as exc: logging.getLogger(__name__).warning("SMS to %s failed: %s", num, exc)
async def send_sms_for_alert(alert: Alert):
    try:
        if not sms_configured(): return
        s = await get_notify_settings()
        if not s["sms_enabled"] or not s["sms_numbers"]: return
        body = f"SafeGuard ALERT: {alert.worker_name} (#{alert.employee_number}) at {alert.worksite} missing {', '.join(alert.missing_equipment)} [{alert.sector}]"
        await asyncio.to_thread(send_sms_sync, s["sms_numbers"], body)
    except Exception as exc:
        logging.getLogger(__name__).warning("SMS escalation failed: %s", exc)

async def build_digest_stats():
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    docs = await db.alerts.find({"timestamp": {"$gte": since}}, {"_id": 0}).to_list(20000)
    offenders, equipment, sites = {}, {}, {}
    for d in docs:
        name = f"{d.get('worker_name', 'Unknown')} (#{d.get('employee_number', '-')})"
        offenders[name] = offenders.get(name, 0) + 1
        site = d.get("worksite", "Main Site"); sites[site] = sites.get(site, 0) + 1
        for item in d.get("missing_equipment", []): equipment[item] = equipment.get(item, 0) + 1
    top = lambda m: sorted(m.items(), key=lambda kv: -kv[1])[:5]
    return {"total": len(docs), "open": sum(1 for d in docs if d.get("status") == "Open"), "offenders": top(offenders), "equipment": top(equipment), "sites": top(sites)}
def digest_html(stats):
    def rows(pairs): return "".join(f"<tr><td style='padding:6px 12px;border-bottom:1px solid #eee'>{n}</td><td style='padding:6px 12px;border-bottom:1px solid #eee;text-align:right'><b>{c}</b></td></tr>" for n, c in pairs) or "<tr><td style='padding:6px 12px;color:#888'>No data this week</td></tr>"
    def block(title, pairs): return f"<h3 style='margin:18px 0 6px;font-family:Arial'>{title}</h3><table style='border-collapse:collapse;width:100%;font-family:Arial;font-size:13px'>{rows(pairs)}</table>"
    return f"<div style='max-width:560px;margin:auto'><h2 style='font-family:Arial'>SafeGuard weekly PPE digest</h2><p style='font-family:Arial;font-size:14px'>Past 7 days: <b>{stats['total']}</b> PPE alerts, <b>{stats['open']}</b> still open.</p>{block('Top offenders', stats['offenders'])}{block('Most missed equipment', stats['equipment'])}{block('Alerts by worksite', stats['sites'])}</div>"
async def send_digest_email():
    s = await get_notify_settings()
    if not email_configured(): return {"sent": False, "message": "Add RESEND_API_KEY to backend/.env to enable digest emails"}
    if not s["digest_emails"]: return {"sent": False, "message": "Add at least one supervisor email in notification settings"}
    import resend
    resend.api_key = RESEND_API_KEY
    stats = await build_digest_stats()
    params = {"from": SENDER_EMAIL, "to": s["digest_emails"], "subject": f"SafeGuard weekly PPE digest - {stats['total']} alerts", "html": digest_html(stats)}
    try:
        result = await asyncio.to_thread(resend.Emails.send, params)
        return {"sent": True, "message": f"Digest sent to {', '.join(s['digest_emails'])}", "email_id": result.get("id")}
    except Exception as exc:
        return {"sent": False, "message": f"Email send failed: {exc}"}
@api_router.post("/digest/send")
async def send_digest_now(_user=Depends(require_role("Supervisor"))):
    result = await send_digest_email()
    if not result["sent"]: raise HTTPException(400, result["message"])
    return result
@api_router.get("/digest/preview")
async def digest_preview(_user=Depends(require_role("Supervisor"))):
    return await build_digest_stats()
async def digest_scheduler():
    while True:
        try:
            now = datetime.now(timezone.utc)
            if now.weekday() == 0 and now.hour >= 7 and email_configured():
                s = await get_notify_settings()
                week = now.strftime("%G-%V")
                doc = await db.settings.find_one({"key": "notifications"}) or {}
                if s["digest_enabled"] and s["digest_emails"] and doc.get("digest_last_week") != week:
                    result = await send_digest_email()
                    if result["sent"]: await db.settings.update_one({"key": "notifications"}, {"$set": {"digest_last_week": week}}, upsert=True)
        except Exception as exc:
            logging.getLogger(__name__).warning("Digest scheduler error: %s", exc)
        await asyncio.sleep(1800)

@api_router.post("/model/upload/chunk")
async def upload_model_chunk(upload_id: str, chunk_index: int, file: UploadFile = File(...), _user=Depends(require_role("Supervisor"))):
    if not re.fullmatch(r"[A-Za-z0-9-]{4,64}", upload_id): raise HTTPException(400, "Invalid upload id")
    data = await file.read()
    result = await asyncio.to_thread(put_object, f"{APP_NAME}/uploads/{upload_id}/{chunk_index}", data, "application/octet-stream")
    if not result: raise HTTPException(503, "Object storage unavailable, try again shortly")
    return {"received": chunk_index, "size": len(data)}
@api_router.post("/model/upload/complete")
async def upload_model_complete(upload_id: str, filename: str, total_chunks: int, _user=Depends(require_role("Supervisor"))):
    if not re.fullmatch(r"[A-Za-z0-9-]{4,64}", upload_id): raise HTTPException(400, "Invalid upload id")
    if not filename.lower().endswith(".pt"): raise HTTPException(400, "Model file must be a .pt checkpoint")
    if not 1 <= total_chunks <= 500: raise HTTPException(400, "Invalid chunk count")
    parts = []
    for i in range(total_chunks):
        data, _ct = await asyncio.to_thread(get_object, f"{APP_NAME}/uploads/{upload_id}/{i}")
        if not data: raise HTTPException(400, f"Missing uploaded chunk {i}")
        parts.append(data)
    raw = b"".join(parts)
    if raw[:2] != b"PK": raise HTTPException(400, "This file does not look like a valid PyTorch .pt checkpoint")
    check_path = Path(MODEL_PATH).parent / f"check_{upload_id}.pt"
    check_path.parent.mkdir(parents=True, exist_ok=True)
    check_path.write_bytes(raw)
    def validate_yolo(path):
        from ultralytics import YOLO
        YOLO(path)
    try: await asyncio.to_thread(validate_yolo, str(check_path))
    except Exception as exc:
        check_path.unlink(); raise HTTPException(400, f"Checkpoint failed to load as a YOLO model: {str(exc)[:200]}")
    check_path.replace(Path(MODEL_PATH))
    global _yolo; _yolo = None
    await asyncio.to_thread(put_object, f"{APP_NAME}/models/ppe.pt", raw, "application/octet-stream")
    for i in range(total_chunks):
        await asyncio.to_thread(put_object, f"{APP_NAME}/uploads/{upload_id}/{i}", b"", "application/octet-stream")
    return {"ready": True, "model_path": MODEL_PATH, "size": Path(MODEL_PATH).stat().st_size, "message": "PPE model installed - real detection is now active"}

def site_query(worksite: Optional[str]):
    if not worksite: return {}
    if worksite == "Main Site": return {"$or": [{"worksite": "Main Site"}, {"worksite": {"$exists": False}}, {"worksite": None}]}
    return {"worksite": worksite}

SHIFT_HOURS = {"Morning": (6, 14), "Afternoon": (14, 22), "Night": (22, 6)}
def shift_of(dt: datetime) -> str:
    h = dt.hour
    if 6 <= h < 14: return "Morning"
    if 14 <= h < 22: return "Afternoon"
    return "Night"
def parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value: return None
    try: return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError: return None

@api_router.get("/analytics")
async def analytics(start_date: Optional[str] = None, end_date: Optional[str] = None, shift: Optional[str] = None, worksite: Optional[str] = None, _user=Depends(require_role("Supervisor"))):
    query = {}
    if worksite: query.update(site_query(worksite))
    start_dt = parse_dt(start_date); end_dt = parse_dt(end_date)
    if start_dt or end_dt:
        query["timestamp"] = {}
        if start_dt: query["timestamp"]["$gte"] = start_dt.isoformat()
        if end_dt: query["timestamp"]["$lte"] = end_dt.isoformat()
    docs = await db.alerts.find(query, {"_id": 0}).to_list(20000)
    sectors, sites, equipment, shifts, daily = {}, {}, {}, {"Morning": 0, "Afternoon": 0, "Night": 0}, {}
    filtered = []
    for doc in docs:
        ts = doc.get("timestamp"); dt = parse_dt(ts) if isinstance(ts, str) else ts
        if not isinstance(dt, datetime): continue
        s = shift_of(dt)
        if shift and shift != s: continue
        filtered.append(doc)
        sectors[doc.get("sector", "Unknown")] = sectors.get(doc.get("sector", "Unknown"), 0) + 1
        sites[doc.get("worksite", "Main Site")] = sites.get(doc.get("worksite", "Main Site"), 0) + 1
        shifts[s] = shifts.get(s, 0) + 1
        day = dt.date().isoformat(); daily[day] = daily.get(day, 0) + 1
        for item in doc.get("missing_equipment", []): equipment[item] = equipment.get(item, 0) + 1
    trend = [{"date": d, "count": daily[d]} for d in sorted(daily.keys())]
    return {"total_alerts": len(filtered), "open_alerts": sum(1 for d in filtered if d.get("status") == "Open"), "by_sector": sectors, "by_site": sites, "missing_equipment": equipment, "by_shift": shifts, "daily_trend": trend}
def report_rows(docs):
    rows = []
    for d in docs: rows.append([d.get("timestamp", ""), d.get("worker_name", ""), d.get("employee_number", ""), d.get("sector", ""), d.get("worksite", "Main Site"), ", ".join(d.get("missing_equipment", [])), d.get("status", "")])
    return rows
@api_router.get("/reports/alerts.csv")
async def csv_report(worksite: Optional[str] = None, _user=Depends(require_role("Supervisor"))):
    docs = await db.alerts.find(site_query(worksite), {"_id": 0}).sort("timestamp", -1).to_list(10000); out = io.StringIO(); writer = csv.writer(out); writer.writerow(["Timestamp", "Worker", "Employee Number", "Sector", "Worksite", "Missing Equipment", "Status"]); writer.writerows(report_rows(docs)); return StreamingResponse(iter([out.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=safeguard-alerts.csv"})
@api_router.get("/reports/alerts.pdf")
async def pdf_report(worksite: Optional[str] = None, _user=Depends(require_role("Supervisor"))):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    docs = await db.alerts.find(site_query(worksite), {"_id": 0}).sort("timestamp", -1).to_list(1000); stream = io.BytesIO(); pdf = canvas.Canvas(stream, pagesize=letter); y = 760; pdf.setFont("Helvetica-Bold", 16); pdf.drawString(42, y, "SafeGuard PPE Incident Report"); y -= 28; pdf.setFont("Helvetica", 8)
    for row in report_rows(docs):
        pdf.drawString(42, y, " | ".join(str(v) for v in row)[:125]); y -= 14
        if y < 45: pdf.showPage(); y = 760; pdf.setFont("Helvetica", 8)
    pdf.save(); stream.seek(0); return Response(stream.read(), media_type="application/pdf", headers={"Content-Disposition": "attachment; filename=safeguard-alerts.pdf"})

app = FastAPI(title="SafeGuard PPE API"); app.include_router(api_router); app.add_middleware(CORSMiddleware, allow_credentials=True, allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","), allow_methods=["*"], allow_headers=["*"])
logging.basicConfig(level=logging.INFO)
@app.on_event("startup")
async def startup_storage():
    key = init_storage()
    logging.getLogger(__name__).info("Storage %s", "ready" if key else "unavailable (evidence uploads will be skipped)")
    if not Path(MODEL_PATH).exists():
        data, _ct = await asyncio.to_thread(get_object, f"{APP_NAME}/models/ppe.pt")
        if data:
            Path(MODEL_PATH).parent.mkdir(parents=True, exist_ok=True); Path(MODEL_PATH).write_bytes(data)
            logging.getLogger(__name__).info("PPE model restored from object storage")
    asyncio.create_task(digest_scheduler())
@app.on_event("shutdown")
async def shutdown_db_client(): client.close()