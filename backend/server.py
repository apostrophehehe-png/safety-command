from fastapi import FastAPI, APIRouter
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional
import uuid
from datetime import datetime, timezone


ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Create the main app without a prefix
app = FastAPI()

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")


# Define Models
class StatusCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")  # Ignore MongoDB's _id field
    
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    client_name: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class StatusCheckCreate(BaseModel):
    client_name: str

SECTORS = {
    "Construction": ["Helmet", "Vest", "Gloves", "Boots"],
    "Mining": ["Helmet", "Reflective Vest", "Respirator", "Goggles", "Boots"],
    "Oil & Gas": ["Helmet", "FR Clothing", "Gloves", "Goggles", "Face Shield", "Harness", "Gas Protection"],
    "Power/Electrical": ["Helmet", "Insulated PPE/Gloves", "Arc-Rated Clothing", "Safety Shoes"],
    "Welding/Metalwork": ["Welding Helmet", "Gloves", "Goggles", "Protective Clothing"],
    "Chemical Industry": ["Chemical Suit", "Gloves", "Goggles", "Respirator", "Face Shield", "Spill Protection"],
    "Pharmaceutical": ["Mask", "Hairnet", "Shoe Covers", "Hygiene Gear"],
    "Food Processing": ["Hairnet", "Gloves", "Mask/Apron", "Safety Shoes"],
    "Aviation/Ground Operations": ["High-Visibility Vest", "Hearing Protection", "Safety Shoes"],
    "Steel/Cement": ["Helmet", "Goggles", "Gloves", "Respirator", "Hearing & Heat Protection"],
}

class WorkerCreate(BaseModel):
    name: str
    employee_number: str
    phone: str
    sector: str
    photo_url: Optional[str] = None

class Worker(WorkerCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    registered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class AlertCreate(BaseModel):
    worker_name: str
    employee_number: str
    sector: str
    missing_equipment: List[str]
    captured_image: Optional[str] = None

class Alert(AlertCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    status: str = "Open"
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

# Add your routes to the router instead of directly to app
@api_router.get("/")
async def root():
    return {"message": "Hello World"}

@api_router.post("/status", response_model=StatusCheck)
async def create_status_check(input: StatusCheckCreate):
    status_dict = input.model_dump()
    status_obj = StatusCheck(**status_dict)
    
    # Convert to dict and serialize datetime to ISO string for MongoDB
    doc = status_obj.model_dump()
    doc['timestamp'] = doc['timestamp'].isoformat()
    
    _ = await db.status_checks.insert_one(doc)
    return status_obj

@api_router.get("/status", response_model=List[StatusCheck])
async def get_status_checks():
    # Exclude MongoDB's _id field from the query results
    status_checks = await db.status_checks.find({}, {"_id": 0}).to_list(1000)
    
    # Convert ISO string timestamps back to datetime objects
    for check in status_checks:
        if isinstance(check['timestamp'], str):
            check['timestamp'] = datetime.fromisoformat(check['timestamp'])
    
    return status_checks

@api_router.get("/sectors")
async def get_sectors():
    return SECTORS

@api_router.post("/workers", response_model=Worker)
async def create_worker(input: WorkerCreate):
    if input.sector not in SECTORS:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Unknown sector")
    worker = Worker(**input.model_dump())
    doc = worker.model_dump()
    doc["registered_at"] = doc["registered_at"].isoformat()
    await db.workers.insert_one(doc)
    return worker

@api_router.get("/workers", response_model=List[Worker])
async def get_workers():
    docs = await db.workers.find({}, {"_id": 0}).sort("registered_at", -1).to_list(1000)
    for doc in docs:
        if isinstance(doc.get("registered_at"), str):
            doc["registered_at"] = datetime.fromisoformat(doc["registered_at"])
    return docs

@api_router.post("/alerts", response_model=Alert)
async def create_alert(input: AlertCreate):
    alert = Alert(**input.model_dump())
    doc = alert.model_dump()
    doc["timestamp"] = doc["timestamp"].isoformat()
    await db.alerts.insert_one(doc)
    return alert

@api_router.get("/alerts", response_model=List[Alert])
async def get_alerts():
    docs = await db.alerts.find({}, {"_id": 0}).sort("timestamp", -1).to_list(1000)
    for doc in docs:
        if isinstance(doc.get("timestamp"), str):
            doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    return docs

@api_router.patch("/alerts/{alert_id}", response_model=Alert)
async def update_alert(alert_id: str, status: str):
    doc = await db.alerts.find_one_and_update({"id": alert_id}, {"$set": {"status": status}}, return_document=True, projection={"_id": 0})
    if not doc:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Alert not found")
    if isinstance(doc.get("timestamp"), str):
        doc["timestamp"] = datetime.fromisoformat(doc["timestamp"])
    return doc

# Include the router in the main app
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()