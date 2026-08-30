"""SafeGuard PPE backend regression suite: auth, workers, alerts, detections+evidence storage,
file download auth, analytics (date/shift filters), reports, and role restrictions."""
import io
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from dotenv import dotenv_values

frontend_env = dotenv_values("/app/frontend/.env")
base_url = os.environ.get("REACT_APP_BACKEND_URL") or frontend_env.get("REACT_APP_BACKEND_URL")
if not base_url:
    raise RuntimeError("REACT_APP_BACKEND_URL missing")
BASE_URL = base_url.rstrip("/")

OPERATOR = {"email": "operator@safeguard.demo", "password": "Operator#2026"}
SUPERVISOR = {"email": "supervisor@safeguard.demo", "password": "Supervisor#2026"}

# Minimal valid JPEG bytes (1x1)
JPEG_BYTES = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300ffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffc00011080001000101"
    "011100ffc40014000100000000000000000000000000000003ffda0008010100003f0054dfff"
    "d9"
)


def login(creds):
    r = requests.post(f"{BASE_URL}/api/auth/login", json=creds, timeout=20)
    if r.status_code != 200:
        pytest.fail(f"Login failed for {creds['email']}: {r.status_code} {r.text[:300]}")
    return r.json()


@pytest.fixture(scope="session")
def sup_token():
    return login(SUPERVISOR)["access_token"]


@pytest.fixture(scope="session")
def op_token():
    return login(OPERATOR)["access_token"]


@pytest.fixture(scope="session")
def sup_headers(sup_token):
    return {"Authorization": f"Bearer {sup_token}"}


@pytest.fixture(scope="session")
def op_headers(op_token):
    return {"Authorization": f"Bearer {op_token}"}


# ---------------- Health / auth ----------------
class TestAuth:
    def test_root(self):
        r = requests.get(f"{BASE_URL}/api/", timeout=20)
        assert r.status_code == 200
        assert "SafeGuard" in r.json()["message"]

    def test_login_roles(self):
        assert login(SUPERVISOR)["role"] == "Supervisor"
        assert login(OPERATOR)["role"] == "Operator"

    def test_login_bad_password(self):
        r = requests.post(f"{BASE_URL}/api/auth/login",
                          json={"email": SUPERVISOR["email"], "password": "wrong-pass"}, timeout=20)
        assert r.status_code == 401

    def test_me(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/auth/me", headers=sup_headers, timeout=20)
        assert r.status_code == 200
        assert r.json()["role"] == "Supervisor"

    def test_unauthenticated_workers(self):
        assert requests.get(f"{BASE_URL}/api/workers", timeout=20).status_code == 401

    def test_sectors(self):
        r = requests.get(f"{BASE_URL}/api/sectors", timeout=20)
        assert r.status_code == 200
        data = r.json()
        assert "Construction" in data and len(data) == 10
        assert "Helmet" in data["Construction"]


# ---------------- Workers + alerts CRUD ----------------
class TestWorkersAlerts:
    def test_worker_create_and_persist(self, sup_headers):
        suffix = uuid.uuid4().hex[:8]
        payload = {"name": f"TEST Worker {suffix}", "employee_number": f"TEST-{suffix}",
                   "phone": "+1 555 0100", "sector": "Construction"}
        r = requests.post(f"{BASE_URL}/api/workers", json=payload, headers=sup_headers, timeout=20)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["name"] == payload["name"] and data["worksite"] == "Main Site"
        assert isinstance(data["id"], str)
        lst = requests.get(f"{BASE_URL}/api/workers", headers=sup_headers, timeout=20)
        assert lst.status_code == 200
        assert any(w["id"] == data["id"] for w in lst.json())

    def test_invalid_sector_rejected(self, sup_headers):
        r = requests.post(f"{BASE_URL}/api/workers",
                          json={"name": "TEST Invalid", "employee_number": "TEST-x", "phone": "0",
                                "sector": "Nope"}, headers=sup_headers, timeout=20)
        assert r.status_code == 400
        assert "Unknown sector" in r.text

    def test_alert_lifecycle(self, sup_headers):
        suffix = uuid.uuid4().hex[:8]
        payload = {"worker_name": f"TEST A{suffix}", "employee_number": f"TEST-{suffix}",
                   "sector": "Mining", "missing_equipment": ["Goggles", "Boots"],
                   "captured_image": "https://example.com/capture.jpg"}
        r = requests.post(f"{BASE_URL}/api/alerts", json=payload, headers=sup_headers, timeout=20)
        assert r.status_code == 200, r.text
        alert = r.json()
        assert alert["status"] == "Open"
        assert alert["missing_equipment"] == ["Goggles", "Boots"]
        upd = requests.patch(f"{BASE_URL}/api/alerts/{alert['id']}",
                             params={"status": "Acknowledged"}, headers=sup_headers, timeout=20)
        assert upd.status_code == 200, upd.text
        assert upd.json()["status"] == "Acknowledged"
        got = requests.get(f"{BASE_URL}/api/alerts", headers=sup_headers, timeout=20)
        persisted = next(a for a in got.json() if a["id"] == alert["id"])
        assert persisted["status"] == "Acknowledged"

    def test_patch_missing_alert_404(self, sup_headers):
        r = requests.patch(f"{BASE_URL}/api/alerts/{uuid.uuid4()}",
                           params={"status": "Open"}, headers=sup_headers, timeout=20)
        assert r.status_code == 404

    def test_operator_cannot_patch_alert(self, op_headers, sup_headers):
        create = requests.post(f"{BASE_URL}/api/alerts", json={
            "worker_name": "TEST RoleCheck", "employee_number": "TEST-role",
            "sector": "Construction", "missing_equipment": ["Vest"]},
            headers=sup_headers, timeout=20)
        alert_id = create.json()["id"]
        r = requests.patch(f"{BASE_URL}/api/alerts/{alert_id}", params={"status": "Closed"},
                           headers=op_headers, timeout=20)
        assert r.status_code == 403


# ---------------- Detections + Emergent Object Storage evidence ----------------
class TestDetectionEvidence:
    def test_detect_frame_returns_evidence_path_and_downloadable(self, op_headers, op_token):
        # real model installed: use the reference construction photo so a person is detected
        with open("/app/backend/tests/assets/construction_worker.jpg", "rb") as fh:
            raw = fh.read()
        files = {"file": ("frame.jpg", io.BytesIO(raw), "image/jpeg")}
        r = requests.post(f"{BASE_URL}/api/detections/frame",
                          params={"sector": "Construction", "worksite": "TEST Site"},
                          files=files, headers=op_headers, timeout=120)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["sector"] == "Construction" and data["worksite"] == "TEST Site"
        assert data["model_ready"] is True and data["detections"]
        assert data["missing_equipment"] and "Helmet" not in data["missing_equipment"]
        assert data.get("evidence_path"), f"evidence_path missing: {data}"

        path = data["evidence_path"]
        dl = requests.get(f"{BASE_URL}/api/files/{path}", params={"auth": op_token}, timeout=90)
        assert dl.status_code == 200, dl.text[:300]
        assert dl.headers.get("Content-Type", "").startswith("image/jpeg")
        assert dl.content == raw

        # Also works with Authorization header
        dl2 = requests.get(f"{BASE_URL}/api/files/{path}", headers=op_headers, timeout=90)
        assert dl2.status_code == 200
        assert dl2.content == raw

    def test_detect_frame_unknown_sector(self, op_headers):
        files = {"file": ("frame.jpg", io.BytesIO(JPEG_BYTES), "image/jpeg")}
        r = requests.post(f"{BASE_URL}/api/detections/frame", params={"sector": "Bogus"},
                          files=files, headers=op_headers, timeout=60)
        assert r.status_code == 400

    def test_detect_frame_unauthenticated(self):
        files = {"file": ("frame.jpg", io.BytesIO(JPEG_BYTES), "image/jpeg")}
        r = requests.post(f"{BASE_URL}/api/detections/frame", params={"sector": "Construction"},
                          files=files, timeout=60)
        assert r.status_code == 401

    def test_files_requires_auth(self):
        r = requests.get(f"{BASE_URL}/api/files/safeguard/evidence/none.jpg", timeout=30)
        assert r.status_code == 401

    def test_files_invalid_token(self):
        r = requests.get(f"{BASE_URL}/api/files/safeguard/evidence/none.jpg",
                         params={"auth": "not-a-real-token"}, timeout=30)
        assert r.status_code == 401

    def test_files_missing_object_404(self, op_token):
        r = requests.get(f"{BASE_URL}/api/files/safeguard/evidence/{uuid.uuid4()}.jpg",
                         params={"auth": op_token}, timeout=60)
        assert r.status_code == 404

    def test_model_status(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/model/status", headers=op_headers, timeout=20)
        assert r.status_code == 200
        assert r.json()["ready"] is True


# ---------------- Analytics with date-range + shift filters ----------------
class TestAnalytics:
    def test_analytics_base_shape(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/analytics", headers=sup_headers, timeout=30)
        assert r.status_code == 200, r.text
        d = r.json()
        for key in ["total_alerts", "open_alerts", "by_sector", "by_site",
                    "missing_equipment", "by_shift", "daily_trend"]:
            assert key in d, f"{key} missing"
        assert set(d["by_shift"].keys()) >= {"Morning", "Afternoon", "Night"}
        assert isinstance(d["daily_trend"], list)
        if d["daily_trend"]:
            assert {"date", "count"} <= set(d["daily_trend"][0].keys())
        assert sum(d["by_shift"].values()) == d["total_alerts"]

    def test_analytics_shift_filter_consistency(self, sup_headers):
        for shift in ["Morning", "Afternoon", "Night"]:
            r = requests.get(f"{BASE_URL}/api/analytics", params={"shift": shift},
                             headers=sup_headers, timeout=30)
            assert r.status_code == 200
            d = r.json()
            assert d["by_shift"][shift] == d["total_alerts"]
            others = [k for k in ["Morning", "Afternoon", "Night"] if k != shift]
            assert all(d["by_shift"][k] == 0 for k in others), d["by_shift"]

    def test_analytics_date_range_excluding_all(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/analytics",
                         params={"start_date": "1990-01-01T00:00:00+00:00",
                                 "end_date": "1990-01-02T00:00:00+00:00"},
                         headers=sup_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d["total_alerts"] == 0 and d["open_alerts"] == 0
        assert d["by_sector"] == {} and d["by_site"] == {}
        assert d["missing_equipment"] == {} and d["daily_trend"] == []
        assert d["by_shift"] == {"Morning": 0, "Afternoon": 0, "Night": 0}

    def test_analytics_date_range_includes_new_alert(self, sup_headers):
        suffix = uuid.uuid4().hex[:8]
        create = requests.post(f"{BASE_URL}/api/alerts", json={
            "worker_name": f"TEST Trend {suffix}", "employee_number": f"TEST-{suffix}",
            "sector": "Aviation/Ground Operations", "worksite": "TEST Trend Site",
            "missing_equipment": ["Hearing Protection"]}, headers=sup_headers, timeout=20)
        assert create.status_code == 200
        now = datetime.now(timezone.utc)
        r = requests.get(f"{BASE_URL}/api/analytics", params={
            "start_date": (now - timedelta(minutes=10)).isoformat(),
            "end_date": (now + timedelta(minutes=10)).isoformat()},
            headers=sup_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d["total_alerts"] >= 1
        assert d["by_site"].get("TEST Trend Site", 0) >= 1
        assert d["missing_equipment"].get("Hearing Protection", 0) >= 1
        assert len(d["daily_trend"]) >= 1

    def test_analytics_invalid_dates_ignored(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/analytics", params={"start_date": "garbage"},
                         headers=sup_headers, timeout=30)
        assert r.status_code == 200

    def test_analytics_operator_forbidden(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/analytics", headers=op_headers, timeout=30)
        assert r.status_code == 403

    def test_analytics_unauthenticated(self):
        assert requests.get(f"{BASE_URL}/api/analytics", timeout=30).status_code == 401


# ---------------- Reports ----------------
class TestReports:
    def test_csv_report(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=sup_headers, timeout=60)
        assert r.status_code == 200
        assert "text/csv" in r.headers.get("Content-Type", "")
        assert r.text.splitlines()[0].startswith("Timestamp,Worker,Employee Number")

    def test_pdf_report(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/reports/alerts.pdf", headers=sup_headers, timeout=60)
        assert r.status_code == 200
        assert r.headers.get("Content-Type") == "application/pdf"
        assert r.content[:4] == b"%PDF"

    def test_reports_operator_forbidden(self, op_headers):
        assert requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=op_headers,
                            timeout=60).status_code == 403
        assert requests.get(f"{BASE_URL}/api/reports/alerts.pdf", headers=op_headers,
                            timeout=60).status_code == 403
