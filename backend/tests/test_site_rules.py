"""Site equipment rules, detection with site rules, alert captured_at."""
import io
import os

import pytest
import requests
from dotenv import dotenv_values

frontend_env = dotenv_values("/app/frontend/.env")
base_url = os.environ.get("REACT_APP_BACKEND_URL") or frontend_env.get("REACT_APP_BACKEND_URL")
if not base_url:
    raise RuntimeError("REACT_APP_BACKEND_URL missing")
BASE_URL = base_url.rstrip("/")

SUP = {"email": "supervisor@safeguard.demo", "password": "Supervisor#2026", "role": "Supervisor"}
OPS = {"email": "operator@safeguard.demo", "password": "Operator#2026", "role": "Operator"}
CONSTRUCTION_DEFAULT = ["Helmet", "Safety Vest", "Gloves", "Safety Boots"]
ASSET = "/app/backend/tests/assets/construction_worker.jpg"
TEST_SITE = "TEST_QA_SITE"


def login(creds):
    r = requests.post(f"{BASE_URL}/api/auth/login", json=creds, timeout=30)
    if r.status_code != 200:
        pytest.fail(f"Login failed {r.status_code}: {r.text[:300]}")
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def sup_headers():
    return {"Authorization": f"Bearer {login(SUP)}"}


@pytest.fixture(scope="module")
def op_headers():
    return {"Authorization": f"Bearer {login(OPS)}"}


@pytest.fixture(scope="module", autouse=True)
def cleanup(sup_headers):
    yield
    requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": TEST_SITE, "sector": "Construction", "required_equipment": []}, headers=sup_headers, timeout=30)


class TestSiteRules:
    def test_effective_default_when_no_rule(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Construction"}, headers=sup_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d["custom"] is False
        assert d["required_equipment"] == CONSTRUCTION_DEFAULT

    def test_operator_cannot_save_rule(self, op_headers):
        r = requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": TEST_SITE, "sector": "Construction", "required_equipment": ["Helmet"]}, headers=op_headers, timeout=30)
        assert r.status_code == 403

    def test_operator_cannot_list_rules(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/site-rules", headers=op_headers, timeout=30)
        assert r.status_code == 403

    def test_save_custom_rule_and_effective(self, sup_headers):
        items = ["Helmet", "Safety Boots", "TEST_Ear Plugs"]
        r = requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": TEST_SITE, "sector": "Construction", "required_equipment": items}, headers=sup_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["custom"] is True
        assert r.json()["required_equipment"] == items

        eff = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Construction"}, headers=sup_headers, timeout=30)
        assert eff.status_code == 200
        assert eff.json()["custom"] is True
        assert eff.json()["required_equipment"] == items

        lst = requests.get(f"{BASE_URL}/api/site-rules", headers=sup_headers, timeout=30)
        assert lst.status_code == 200
        rows = lst.json()
        assert any(x["worksite"] == TEST_SITE and x["sector"] == "Construction" and x["required_equipment"] == items for x in rows)
        assert all("_id" not in x for x in rows)

    def test_effective_visible_to_operator(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Construction"}, headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["custom"] is True

    def test_detection_uses_custom_rule(self, op_headers):
        # real model installed: helmet is worn in the asset, so it must be excluded from missing
        with open(ASSET, "rb") as fh:
            r = requests.post(f"{BASE_URL}/api/detections/frame", params={"sector": "Construction", "worksite": TEST_SITE}, files={"file": ("frame.jpg", fh, "image/jpeg")}, headers=op_headers, timeout=120)
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        assert d["model_ready"] is True
        assert d["missing_equipment"] == ["Safety Boots", "TEST_Ear Plugs"], d["missing_equipment"]
        assert d["worksite"] == TEST_SITE

    def test_detection_captured_at_accepted(self, op_headers):
        files = {"file": ("frame.jpg", io.BytesIO(b"\xff\xd8\xff\xd9" + b"0" * 200), "image/jpeg")}
        r = requests.post(f"{BASE_URL}/api/detections/frame", params={"sector": "Construction", "worksite": TEST_SITE, "captured_at": "2026-06-01T10:00:00Z"}, files=files, headers=op_headers, timeout=60)
        assert r.status_code == 200

    def test_unknown_sector_rejected(self, sup_headers):
        r = requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": TEST_SITE, "sector": "Nope", "required_equipment": ["Helmet"]}, headers=sup_headers, timeout=30)
        assert r.status_code == 400
        r2 = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Nope"}, headers=sup_headers, timeout=30)
        assert r2.status_code == 400

    def test_blank_worksite_rejected(self, sup_headers):
        r = requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": "   ", "sector": "Construction", "required_equipment": ["Helmet"]}, headers=sup_headers, timeout=30)
        assert r.status_code == 400

    def test_revert_deletes_rule(self, sup_headers):
        r = requests.put(f"{BASE_URL}/api/site-rules", json={"worksite": TEST_SITE, "sector": "Construction", "required_equipment": []}, headers=sup_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["custom"] is False
        assert r.json()["required_equipment"] == CONSTRUCTION_DEFAULT

        eff = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Construction"}, headers=sup_headers, timeout=30)
        assert eff.json()["custom"] is False
        lst = requests.get(f"{BASE_URL}/api/site-rules", headers=sup_headers, timeout=30).json()
        assert not any(x["worksite"] == TEST_SITE and x["sector"] == "Construction" for x in lst)

    def test_unauthenticated_rejected(self):
        r = requests.get(f"{BASE_URL}/api/site-rules/effective", params={"worksite": TEST_SITE, "sector": "Construction"}, timeout=30)
        assert r.status_code in (401, 403)


class TestAlertCapturedAt:
    def test_create_alert_with_captured_at(self, op_headers, sup_headers):
        captured = "2026-05-15T08:30:00+00:00"
        payload = {"worker_name": "TEST_QA Worker", "employee_number": "TEST-QA1", "sector": "Construction", "worksite": TEST_SITE, "missing_equipment": ["Helmet"], "captured_at": captured}
        r = requests.post(f"{BASE_URL}/api/alerts", json=payload, headers=op_headers, timeout=30)
        assert r.status_code == 200, r.text[:300]
        alert = r.json()
        assert alert["timestamp"].startswith("2026-05-15T08:30:00")
        alert_id = alert["id"]

        lst = requests.get(f"{BASE_URL}/api/alerts", headers=sup_headers, timeout=30)
        assert lst.status_code == 200
        found = [a for a in lst.json() if a["id"] == alert_id]
        assert found, "alert not persisted"
        assert found[0]["timestamp"].startswith("2026-05-15T08:30:00")
        assert found[0]["status"] == "Open"

        # cleanup: close the alert (no delete endpoint)
        ack = requests.patch(f"{BASE_URL}/api/alerts/{alert_id}", params={"status": "Closed"}, headers=sup_headers, timeout=30)
        assert ack.status_code == 200
        assert ack.json()["status"] == "Closed"

    def test_create_alert_without_captured_at_uses_now(self, op_headers):
        payload = {"worker_name": "TEST_QA Worker2", "employee_number": "TEST-QA2", "sector": "Construction", "worksite": TEST_SITE, "missing_equipment": ["Vest"]}
        r = requests.post(f"{BASE_URL}/api/alerts", json=payload, headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["timestamp"].startswith("2026-")


class TestRegression:
    def test_model_status_installed(self, op_headers):
        # real SH17 YOLOv8s checkpoint is now shipped at MODEL_PATH
        r = requests.get(f"{BASE_URL}/api/model/status", headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert r.json()["ready"] is True

    def test_worksites_list(self, op_headers):
        r = requests.get(f"{BASE_URL}/api/worksites", headers=op_headers, timeout=30)
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_analytics_with_worksite_filter(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/analytics", params={"worksite": TEST_SITE}, headers=sup_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        for key in ("total_alerts", "open_alerts", "by_site", "by_sector", "by_shift", "missing_equipment"):
            assert key in d

    def test_reports_csv_and_pdf(self, sup_headers):
        csv = requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=sup_headers, timeout=60)
        assert csv.status_code == 200
        assert len(csv.content) > 10
        pdf = requests.get(f"{BASE_URL}/api/reports/alerts.pdf", headers=sup_headers, timeout=60)
        assert pdf.status_code == 200
        assert pdf.content[:4] == b"%PDF"

    def test_settings_notifications_get(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/settings/notifications", headers=sup_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        assert d["email_configured"] is False
        assert d["sms_configured"] is False

    def test_worker_registration(self, op_headers):
        payload = {"name": "TEST_QA Reg", "employee_number": "TEST-REG1", "phone": "+15550001111", "sector": "Construction", "worksite": TEST_SITE}
        r = requests.post(f"{BASE_URL}/api/workers", json=payload, headers=op_headers, timeout=30)
        assert r.status_code == 200, r.text[:300]
        assert r.json()["name"] == "TEST_QA Reg"
        lst = requests.get(f"{BASE_URL}/api/workers", headers=op_headers, timeout=30)
        assert lst.status_code == 200
        assert any(w["employee_number"] == "TEST-REG1" for w in lst.json())
