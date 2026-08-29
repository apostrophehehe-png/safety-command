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
import bcrypt, csv, io, jwt, logging, os, requests, uuid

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

SECTORS = {"Construction": ["Helmet", "Vest", "Gloves", "Boots"], "Mining": ["Helmet", "Reflective Vest", "Respirator", "Goggles", "Boots"], "Oil & Gas": ["Helmet", "FR Clothing", "Gloves", "Goggles", "Face Shield", "Harness", "Gas Protection"], "Power/Electrical": ["Helmet", "Insulated PPE/Gloves", "Arc-Rated Clothing", "Safety Shoes"], "Welding/Metalwork": ["Welding Helmet", "Gloves", "Goggles", "Protective Clothing"], "Chemical Industry": ["Chemical Suit", "Gloves", "Goggles", "Respirator", "Face Shield", "Spill Protection"], "Pharmaceutical": ["Mask", "Hairnet", "Shoe Covers", "Hygiene Gear"], "Food Processing": ["Hairnet", "Gloves", "Mask/Apron", "Safety Shoes"], "Aviation/Ground Operations": ["High-Visibility Vest", "Hearing Protection", "Safety Shoes"], "Steel/Cement": ["Helmet", "Goggles", "Gloves", "Respirator", "Hearing & Heat Protection"]}

class WorkerCreate(BaseModel):
    name: str; employee_number: str; phone: str; sector: str; worksite: str = "Main Site"; photo_url: Optional[str] = None
class Worker(WorkerCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())); registered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
class AlertCreate(BaseModel):
    worker_name: str; employee_number: str; sector: str; worksite: str = "Main Site"; missing_equipment: List[str]; captured_image: Optional[str] = None
class Alert(AlertCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())); status: str = "Open"; timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
class RegisterInput(BaseModel):
    email: str; password: str; role: str = "Operator"
class FrameResult(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str; sector: str; worksite: str; detections: list; missing_equipment: List[str]; model_ready: bool; evidence_path: Optional[str] = None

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
@api_router.get("/auth/me")
async def me(user=Depends(current_user)): return {"email": user["email"], "role": user["role"]}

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
    alert = Alert(**input.model_dump()); doc = alert.model_dump(); doc["timestamp"] = doc["timestamp"].isoformat(); await db.alerts.insert_one(doc); return alert
@api_router.get("/alerts", response_model=List[Alert])
async def get_alerts(_user=Depends(require_role("Operator", "Supervisor"))):
    docs = await db.alerts.find({}, {"_id": 0}).sort("timestamp", -1).to_list(1000); return [clean_datetime(d, "timestamp") for d in docs]
@api_router.patch("/alerts/{alert_id}", response_model=Alert)
async def update_alert(alert_id: str, status: str, _user=Depends(require_role("Supervisor"))):
    doc = await db.alerts.find_one_and_update({"id": alert_id}, {"$set": {"status": status}}, return_document=ReturnDocument.AFTER, projection={"_id": 0})
    if not doc: raise HTTPException(404, "Alert not found")
    return clean_datetime(doc, "timestamp")

def run_yolo(frame):
    if not Path(MODEL_PATH).exists(): return [], False
    try:
        from ultralytics import YOLO
        model = YOLO(MODEL_PATH); result = model.predict(frame, conf=0.4, imgsz=640, verbose=False)[0]; items = []
        for box in result.boxes:
            items.append({"label": result.names[int(box.cls[0])], "confidence": round(float(box.conf[0]), 3), "box": [round(float(v), 1) for v in box.xyxy[0].tolist()]})
        return items, True
    except Exception as exc:
        logging.getLogger(__name__).warning("YOLO inference unavailable: %s", exc); return [], False
@api_router.get("/model/status")
async def model_status(_user=Depends(require_role("Operator", "Supervisor"))): return {"ready": Path(MODEL_PATH).exists(), "model_path": MODEL_PATH, "message": "Upload a trained PPE .pt checkpoint to enable real PPE inference" if not Path(MODEL_PATH).exists() else "PPE model ready"}
@api_router.post("/detections/frame", response_model=FrameResult)
async def detect_frame(sector: str, worksite: str = "Main Site", file: UploadFile = File(...), user=Depends(require_role("Operator", "Supervisor"))):
    if sector not in SECTORS: raise HTTPException(400, "Unknown sector")
    raw = await file.read()
    if len(raw) > 8_000_000: raise HTTPException(413, "Frame too large")
    detections, ready = [], False
    if Path(MODEL_PATH).exists():
        import cv2, numpy as np
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR); detections, ready = run_yolo(frame) if frame is not None else ([], False)
    labels = {str(x["label"]).lower() for x in detections}; missing = [item for item in SECTORS[sector] if item.lower() not in labels]
    evidence_path = None
    if missing or ready:
        obj_path = f"{APP_NAME}/evidence/{user['id']}/{uuid.uuid4()}.jpg"
        result = put_object(obj_path, raw, file.content_type or "image/jpeg")
        if result: evidence_path = result["path"]
    record = {"id": str(uuid.uuid4()), "sector": sector, "worksite": worksite, "detections": detections, "missing_equipment": missing, "model_ready": ready, "created_at": now_iso(), "operator": user["email"], "evidence_path": evidence_path}
    await db.detections.insert_one(record)
    return FrameResult(id=record["id"], sector=sector, worksite=worksite, detections=detections, missing_equipment=missing, model_ready=ready, evidence_path=evidence_path)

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
async def analytics(start_date: Optional[str] = None, end_date: Optional[str] = None, shift: Optional[str] = None, _user=Depends(require_role("Supervisor"))):
    query = {}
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
async def csv_report(_user=Depends(require_role("Supervisor"))):
    docs = await db.alerts.find({}, {"_id": 0}).sort("timestamp", -1).to_list(10000); out = io.StringIO(); writer = csv.writer(out); writer.writerow(["Timestamp", "Worker", "Employee Number", "Sector", "Worksite", "Missing Equipment", "Status"]); writer.writerows(report_rows(docs)); return StreamingResponse(iter([out.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=safeguard-alerts.csv"})
@api_router.get("/reports/alerts.pdf")
async def pdf_report(_user=Depends(require_role("Supervisor"))):
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    docs = await db.alerts.find({}, {"_id": 0}).sort("timestamp", -1).to_list(1000); stream = io.BytesIO(); pdf = canvas.Canvas(stream, pagesize=letter); y = 760; pdf.setFont("Helvetica-Bold", 16); pdf.drawString(42, y, "SafeGuard PPE Incident Report"); y -= 28; pdf.setFont("Helvetica", 8)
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
@app.on_event("shutdown")
async def shutdown_db_client(): client.close()