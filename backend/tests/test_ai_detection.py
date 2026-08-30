"""SafeGuard real-AI PPE detection suite (iteration 7).

Covers: demo login bypass, real YOLO detection on Construction with per-person
association, non-Construction gating, worker photo upload, alerts stats,
alert lifecycle (create -> view -> resolve).
"""
import io
import os
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

frontend_env = dotenv_values("/app/frontend/.env")
base_url = os.environ.get("REACT_APP_BACKEND_URL") or frontend_env.get("REACT_APP_BACKEND_URL")
if not base_url:
    raise RuntimeError("REACT_APP_BACKEND_URL missing")
BASE_URL = base_url.rstrip("/")
ASSET = Path("/app/backend/tests/assets/construction_worker.jpg")


def demo_token(role):
    r = requests.post(f"{BASE_URL}/api/auth/demo", json={"role": role}, timeout=30)
    assert r.status_code == 200, f"demo login {role} failed: {r.status_code} {r.text[:300]}"
    data = r.json()
    assert data["role"] == role
    assert isinstance(data["access_token"], str) and len(data["access_token"]) > 20
    return data["access_token"]


@pytest.fixture(scope="session")
def op_headers():
    return {"Authorization": f"Bearer {demo_token('Operator')}"}


@pytest.fixture(scope="session")
def sup_headers():
    return {"Authorization": f"Bearer {demo_token('Supervisor')}"}


# ---------------- auth / demo bypass ----------------
class TestDemoAuth:
    def test_demo_login_both_roles(self):
        for role in ("Operator", "Supervisor"):
            token = demo_token(role)
            me = requests.get(f"{BASE_URL}/api/auth/me", headers={"Authorization": f"Bearer {token}"}, timeout=30)
            assert me.status_code == 200
            assert me.json()["role"] == role
            assert me.json()["email"] == f"{role.lower()}@safeguard.demo"

    def test_demo_login_bad_role_defaults_operator(self):
        r = requests.post(f"{BASE_URL}/api/auth/demo", json={"role": "Hacker"}, timeout=30)
        assert r.status_code == 200
        assert r.json()["role"] == "Operator"

    def test_protected_endpoint_requires_token(self):
        r = requests.get(f"{BASE_URL}/api/alerts", timeout=30)
        assert r.status_code == 401


# ---------------- real AI detection ----------------
class TestRealDetection:
    def test_model_status_ready(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/model/status", headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["ready"] is True

    def test_construction_detection_per_person(self, op_headers):
        assert ASSET.exists(), "test asset missing"
        with ASSET.open("rb") as fh:
            r = requests.post(
                f"{BASE_URL}/api/detections/frame",
                params={"sector": "Construction", "worksite": "Main Site"},
                headers=op_headers,
                files={"file": ("frame.jpg", fh, "image/jpeg")},
                timeout=120,
            )
        assert r.status_code == 200, r.text[:400]
        d = r.json()
        assert d["model_ready"] is True
        assert d["frame_width"] > 0 and d["frame_height"] > 0
        assert len(d["persons"]) >= 1, f"no persons detected: {d}"
        p = d["persons"][0]
        assert len(p["box"]) == 4
        assert isinstance(p["missing"], list)
        assert p["compliant"] == (not p["missing"])
        # helmet is worn in the reference image -> must be associated to the person
        assert "Helmet" not in d["missing_equipment"], f"helmet wrongly reported missing: {d['missing_equipment']}"
        assert set(d["missing_equipment"]) == {"Gloves", "Safety Boots", "Safety Vest"}, d["missing_equipment"]
        assert "worker(s) missing required PPE" in (d["message"] or "")
        assert d["evidence_path"], "evidence not uploaded to object storage"
        # evidence is retrievable
        token = op_headers["Authorization"].split(" ", 1)[1]
        ev = requests.get(f"{BASE_URL}/api/files/{d['evidence_path']}", params={"auth": token}, timeout=60)
        assert ev.status_code == 200 and len(ev.content) > 1000

    def test_non_construction_sector_gated(self, op_headers):
        with ASSET.open("rb") as fh:
            r = requests.post(
                f"{BASE_URL}/api/detections/frame",
                params={"sector": "Mining"},
                headers=op_headers,
                files={"file": ("frame.jpg", fh, "image/jpeg")},
                timeout=60,
            )
        assert r.status_code == 200
        d = r.json()
        assert d["model_ready"] is False
        assert "Construction" in (d["message"] or "")
        assert d["missing_equipment"] == [] and d["persons"] == [] and d["evidence_path"] is None

    def test_unknown_sector_400(self, op_headers):
        with ASSET.open("rb") as fh:
            r = requests.post(
                f"{BASE_URL}/api/detections/frame",
                params={"sector": "Nonsense"},
                headers=op_headers,
                files={"file": ("frame.jpg", fh, "image/jpeg")},
                timeout=60,
            )
        assert r.status_code == 400


# ---------------- workers + photo upload ----------------
class TestWorkers:
    created = []

    def test_photo_upload_and_worker_created(self, op_headers):
        with ASSET.open("rb") as fh:
            up = requests.post(
                f"{BASE_URL}/api/workers/photo",
                headers=op_headers,
                files={"file": ("photo.jpg", fh, "image/jpeg")},
                timeout=90,
            )
        assert up.status_code == 200, up.text[:300]
        path = up.json()["path"]
        assert isinstance(path, str) and path

        payload = {
            "name": "TEST_QA AI Worker",
            "employee_number": "TEST-AI-1",
            "phone": "+15550001111",
            "sector": "Construction",
            "worksite": "Main Site",
            "photo_url": path,
        }
        cr = requests.post(f"{BASE_URL}/api/workers", json=payload, headers=op_headers, timeout=30)
        assert cr.status_code == 200, cr.text[:300]
        worker = cr.json()
        assert worker["photo_url"] == path
        TestWorkers.created.append(worker["id"])

        lst = requests.get(f"{BASE_URL}/api/workers", headers=op_headers, timeout=30)
        assert lst.status_code == 200
        match = [w for w in lst.json() if w["employee_number"] == "TEST-AI-1"]
        assert match and match[0]["name"] == payload["name"]
        assert "_id" not in match[0]

        # photo is servable
        token = op_headers["Authorization"].split(" ", 1)[1]
        img = requests.get(f"{BASE_URL}/api/files/{path}", params={"auth": token}, timeout=60)
        assert img.status_code == 200 and len(img.content) > 1000

    def test_photo_upload_requires_auth(self):
        r = requests.post(f"{BASE_URL}/api/workers/photo", files={"file": ("a.jpg", io.BytesIO(b"x"), "image/jpeg")}, timeout=30)
        assert r.status_code == 401


# ---------------- alerts + stats ----------------
class TestAlertsAndStats:
    def test_stats_shape_operator_access(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/alerts/stats", headers=op_headers, timeout=30)
        assert r.status_code == 200, r.text[:300]
        s = r.json()
        for k in ("violations_today", "unresolved", "compliance_rate", "scans_today"):
            assert k in s and isinstance(s[k], int), s
        assert 0 <= s["compliance_rate"] <= 100

    def test_alert_lifecycle_and_stats_delta(self, op_headers, sup_headers):
        before = requests.get(f"{BASE_URL}/api/alerts/stats", headers=sup_headers, timeout=30).json()
        payload = {
            "worker_name": "TEST_QA AI Worker",
            "employee_number": "TEST-AI-1",
            "sector": "Construction",
            "worksite": "Main Site",
            "missing_equipment": ["Gloves", "Safety Vest"],
        }
        cr = requests.post(f"{BASE_URL}/api/alerts", json=payload, headers=op_headers, timeout=30)
        assert cr.status_code == 200, cr.text[:300]
        alert = cr.json()
        assert alert["status"] == "Open"
        alert_id = alert["id"]

        mid = requests.get(f"{BASE_URL}/api/alerts/stats", headers=sup_headers, timeout=30).json()
        assert mid["violations_today"] == before["violations_today"] + 1
        assert mid["unresolved"] == before["unresolved"] + 1

        listing = requests.get(f"{BASE_URL}/api/alerts", headers=sup_headers, timeout=30)
        assert listing.status_code == 200
        found = [a for a in listing.json() if a["id"] == alert_id]
        assert found and found[0]["missing_equipment"] == payload["missing_equipment"]
        assert "_id" not in found[0]

        # resolve (supervisor only)
        forbidden = requests.patch(f"{BASE_URL}/api/alerts/{alert_id}", params={"status": "Resolved"}, headers=op_headers, timeout=30)
        assert forbidden.status_code == 403
        res = requests.patch(f"{BASE_URL}/api/alerts/{alert_id}", params={"status": "Resolved"}, headers=sup_headers, timeout=30)
        assert res.status_code == 200 and res.json()["status"] == "Resolved"

        after = requests.get(f"{BASE_URL}/api/alerts/stats", headers=sup_headers, timeout=30).json()
        assert after["unresolved"] == mid["unresolved"] - 1

    def test_patch_unknown_alert_404(self, sup_headers):
        r = requests.patch(f"{BASE_URL}/api/alerts/does-not-exist", params={"status": "Resolved"}, headers=sup_headers, timeout=30)
        assert r.status_code == 404


# ---------------- regression quick pass ----------------
class TestRegression:
    def test_sectors_and_construction_items(self):
        r = requests.get(f"{BASE_URL}/api/sectors", timeout=30)
        assert r.status_code == 200
        s = r.json()
        assert len(s) == 10
        assert s["Construction"] == ["Helmet", "Safety Vest", "Gloves", "Safety Boots"]

    def test_analytics_supervisor_only(self, op_headers, sup_headers):
        assert requests.get(f"{BASE_URL}/api/analytics", headers=op_headers, timeout=30).status_code == 403
        r = requests.get(f"{BASE_URL}/api/analytics", headers=sup_headers, timeout=60)
        assert r.status_code == 200
        for k in ("total_alerts", "by_sector", "missing_equipment", "by_shift", "daily_trend"):
            assert k in r.json()

    def test_reports_download(self, sup_headers):
        csv_r = requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=sup_headers, timeout=60)
        assert csv_r.status_code == 200 and "Timestamp" in csv_r.text.splitlines()[0]
        pdf_r = requests.get(f"{BASE_URL}/api/reports/alerts.pdf", headers=sup_headers, timeout=90)
        assert pdf_r.status_code == 200 and pdf_r.content[:4] == b"%PDF"

    def test_effective_rule_default(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": "Main Site", "sector": "Construction"}, headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["custom"] is False
        assert r.json()["required_equipment"] == ["Helmet", "Safety Vest", "Gloves", "Safety Boots"]
