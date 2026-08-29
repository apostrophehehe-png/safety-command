"""Seed one alert whose captured_image is a real Object Storage evidence path, and one legacy http URL alert."""
import io
import os
import uuid

import requests
from dotenv import dotenv_values

BASE_URL = (os.environ.get("REACT_APP_BACKEND_URL")
            or dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"]).rstrip("/")

tok = requests.post(f"{BASE_URL}/api/auth/login",
                    json={"email": "supervisor@safeguard.demo", "password": "Supervisor#2026"},
                    timeout=20).json()["access_token"]
H = {"Authorization": f"Bearer {tok}"}

# Use a real, visible JPEG (solid red 64x64) so the supervisor card image is verifiable
import struct
from PIL import Image
buf = io.BytesIO()
Image.new("RGB", (200, 120), (220, 40, 40)).save(buf, format="JPEG")
raw = buf.getvalue()

r = requests.post(f"{BASE_URL}/api/detections/frame", params={"sector": "Construction", "worksite": "TEST Evidence Site"},
                  files={"file": ("frame.jpg", io.BytesIO(raw), "image/jpeg")}, headers=H, timeout=90)
print("detect:", r.status_code, r.json())
path = r.json()["evidence_path"]

s = uuid.uuid4().hex[:6]
a1 = requests.post(f"{BASE_URL}/api/alerts", json={
    "worker_name": f"TEST Evidence {s}", "employee_number": f"TEST-EV-{s}", "sector": "Construction",
    "worksite": "TEST Evidence Site", "missing_equipment": ["Helmet", "Vest"], "captured_image": path},
    headers=H, timeout=20)
print("storage-path alert:", a1.status_code, a1.json()["id"])

a2 = requests.post(f"{BASE_URL}/api/alerts", json={
    "worker_name": f"TEST Legacy {s}", "employee_number": f"TEST-LG-{s}", "sector": "Mining",
    "worksite": "TEST Legacy Site", "missing_equipment": ["Goggles"],
    "captured_image": "https://images.unsplash.com/photo-1504307651254-35680f356dfd?auto=format&fit=crop&w=400&q=60"},
    headers=H, timeout=20)
print("legacy-url alert:", a2.status_code, a2.json()["id"])

dl = requests.get(f"{BASE_URL}/api/files/{path}", params={"auth": tok}, timeout=60)
print("download:", dl.status_code, dl.headers.get("Content-Type"), len(dl.content), dl.content == raw)
print("PATH=", path)
