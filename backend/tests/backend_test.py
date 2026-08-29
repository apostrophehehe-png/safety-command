"""Regression coverage for workers, alerts, sectors, and alert status persistence."""
import os
import uuid
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
AUTH = {"Authorization": "Bearer " + requests.post(
    f"{BASE_URL}/api/auth/login",
    json={"email": "supervisor@safeguard.demo", "password": "Supervisor#2026", "role": "Supervisor"},
    timeout=15,
).json().get("access_token", "")}


def test_workers_and_alerts_crud_flow():
    assert BASE_URL
    suffix = uuid.uuid4().hex[:8]
    worker_payload = {
        "name": f"TEST Worker {suffix}",
        "employee_number": f"TEST-{suffix}",
        "phone": "+1 555 0100",
        "sector": "Construction",
        "photo_url": "https://example.com/worker.jpg",
    }
    worker = requests.post(f"{BASE_URL}/api/workers", json=worker_payload, headers=AUTH, timeout=15)
    assert worker.status_code == 200, worker.text
    worker_data = worker.json()
    assert worker_data["name"] == worker_payload["name"]
    workers = requests.get(f"{BASE_URL}/api/workers", headers=AUTH, timeout=15)
    assert workers.status_code == 200
    assert any(w["id"] == worker_data["id"] for w in workers.json())

    alert_payload = {
        "worker_name": worker_payload["name"],
        "employee_number": worker_payload["employee_number"],
        "sector": "Construction",
        "missing_equipment": ["Gloves", "Boots"],
        "captured_image": "https://example.com/capture.jpg",
    }
    alert = requests.post(f"{BASE_URL}/api/alerts", json=alert_payload, headers=AUTH, timeout=15)
    assert alert.status_code == 200, alert.text
    alert_data = alert.json()
    assert alert_data["status"] == "Open"
    assert alert_data["missing_equipment"] == ["Gloves", "Boots"]
    updated = requests.patch(
        f"{BASE_URL}/api/alerts/{alert_data['id']}", params={"status": "Acknowledged"}, headers=AUTH, timeout=15
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "Acknowledged"
    fetched = requests.get(f"{BASE_URL}/api/alerts", headers=AUTH, timeout=15)
    assert fetched.status_code == 200
    persisted = next(a for a in fetched.json() if a["id"] == alert_data["id"])
    assert persisted["status"] == "Acknowledged"


def test_invalid_sector_rejected():
    response = requests.post(
        f"{BASE_URL}/api/workers",
        json={"name": "TEST Invalid", "employee_number": "TEST-invalid", "phone": "0", "sector": "Unknown"},
        headers=AUTH, timeout=15,
    )
    assert response.status_code == 400
    assert "Unknown sector" in response.text