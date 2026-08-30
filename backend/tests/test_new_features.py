"""SafeGuard iteration-5 feature suite: worksites endpoint, notification settings,
weekly digest (Resend gracefully disabled), SMS config status, analytics/report worksite
filters, and chunked PPE model upload (with cleanup back to 'not installed')."""
import csv
import io
import os
import uuid
import zipfile
from pathlib import Path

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
MODEL_FILE = Path("/app/backend/models/ppe.pt")


def login(creds):
    r = requests.post(f"{BASE_URL}/api/auth/login", json=creds, timeout=30)
    if r.status_code != 200:
        pytest.fail(f"Login failed for {creds['email']}: {r.status_code} {r.text[:300]}")
    return r.json()


@pytest.fixture(scope="module")
def sup_headers():
    return {"Authorization": f"Bearer {login(SUPERVISOR)['access_token']}"}


@pytest.fixture(scope="module")
def op_headers():
    return {"Authorization": f"Bearer {login(OPERATOR)['access_token']}"}


def fake_pt_bytes(size_hint=200000):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("archive/data.pkl", b"x" * size_hint)
    return buf.getvalue()


# ---------------- Worksites ----------------
class TestWorksites:
    def test_worksites_both_roles(self, sup_headers, op_headers):
        rs = requests.get(f"{BASE_URL}/api/worksites", headers=sup_headers, timeout=30)
        ro = requests.get(f"{BASE_URL}/api/worksites", headers=op_headers, timeout=30)
        assert rs.status_code == 200, rs.text[:300]
        assert ro.status_code == 200, ro.text[:300]
        sites = rs.json()
        assert isinstance(sites, list) and len(sites) >= 1
        assert all(isinstance(s, str) and s for s in sites)
        assert sites == sorted(sites)
        assert sites == ro.json()

    def test_worksites_unauthenticated(self):
        r = requests.get(f"{BASE_URL}/api/worksites", timeout=30)
        assert r.status_code in (401, 403)


# ---------------- Notification settings + digest ----------------
class TestSettingsAndDigest:
    def test_operator_forbidden_on_supervisor_endpoints(self, op_headers):
        for method, path in [
            ("get", "/api/settings/notifications"),
            ("put", "/api/settings/notifications"),
            ("post", "/api/digest/send"),
            ("get", "/api/digest/preview"),
        ]:
            r = requests.request(method, f"{BASE_URL}{path}", headers=op_headers,
                                 json={"digest_emails": [], "sms_numbers": []}, timeout=30)
            assert r.status_code == 403, f"{method} {path} -> {r.status_code} {r.text[:200]}"
        r = requests.post(f"{BASE_URL}/api/model/upload/chunk?upload_id=abcd-test&chunk_index=0",
                          headers=op_headers, files={"file": ("c", b"x")}, timeout=30)
        assert r.status_code == 403, r.text[:200]

    def test_settings_read_shape(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/settings/notifications", headers=sup_headers, timeout=30)
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        for key in ("digest_emails", "sms_numbers", "sms_enabled", "digest_enabled",
                    "email_configured", "sms_configured"):
            assert key in d, f"missing {key} in {d}"
        # Keys are intentionally empty in .env -> gracefully disabled
        assert d["email_configured"] is False
        assert d["sms_configured"] is False

    def test_settings_update_and_persist(self, sup_headers):
        original = requests.get(f"{BASE_URL}/api/settings/notifications",
                                headers=sup_headers, timeout=30).json()
        payload = {
            "digest_emails": ["TEST_qa@safeguard.demo", "TEST_qa2@safeguard.demo"],
            "sms_numbers": ["+15550001111"],
            "sms_enabled": False,
            "digest_enabled": False,
        }
        put = requests.put(f"{BASE_URL}/api/settings/notifications", headers=sup_headers,
                           json=payload, timeout=30)
        assert put.status_code == 200, put.text[:300]
        assert put.json()["digest_emails"] == payload["digest_emails"]
        got = requests.get(f"{BASE_URL}/api/settings/notifications",
                           headers=sup_headers, timeout=30).json()
        assert got["digest_emails"] == payload["digest_emails"]
        assert got["sms_numbers"] == payload["sms_numbers"]
        assert got["sms_enabled"] is False
        assert got["digest_enabled"] is False
        # restore
        requests.put(f"{BASE_URL}/api/settings/notifications", headers=sup_headers, json={
            "digest_emails": original.get("digest_emails", []),
            "sms_numbers": original.get("sms_numbers", []),
            "sms_enabled": original.get("sms_enabled", True),
            "digest_enabled": original.get("digest_enabled", True),
        }, timeout=30)

    def test_digest_send_gracefully_disabled(self, sup_headers):
        r = requests.post(f"{BASE_URL}/api/digest/send", headers=sup_headers, timeout=60)
        assert r.status_code == 400, f"{r.status_code} {r.text[:300]}"
        assert "RESEND_API_KEY" in r.json().get("detail", "")

    def test_digest_preview_stats(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/digest/preview", headers=sup_headers, timeout=60)
        assert r.status_code == 200, r.text[:300]
        d = r.json()
        assert set(d) >= {"total", "open", "offenders", "equipment", "sites"}
        assert isinstance(d["total"], int) and isinstance(d["open"], int)
        assert d["open"] <= d["total"]
        for key in ("offenders", "equipment", "sites"):
            assert isinstance(d[key], list) and len(d[key]) <= 5
            for pair in d[key]:
                assert len(pair) == 2 and isinstance(pair[1], int)
        assert sum(c for _n, c in d["sites"]) <= d["total"]


# ---------------- Analytics / reports worksite filter ----------------
class TestWorksiteFilters:
    def test_analytics_worksite_filter(self, sup_headers):
        sites = requests.get(f"{BASE_URL}/api/worksites", headers=sup_headers, timeout=30).json()
        base = requests.get(f"{BASE_URL}/api/analytics", headers=sup_headers, timeout=60)
        assert base.status_code == 200, base.text[:300]
        total_all = base.json()["total_alerts"]
        per_site = 0
        for site in sites:
            r = requests.get(f"{BASE_URL}/api/analytics", headers=sup_headers,
                             params={"worksite": site}, timeout=60)
            assert r.status_code == 200, r.text[:300]
            data = r.json()
            per_site += data["total_alerts"]
            assert data["total_alerts"] <= total_all
            if data["total_alerts"]:
                assert list(data["by_site"].keys()) == [site], data["by_site"]
        # KNOWN DEFECT: legacy alerts stored without a `worksite` field are displayed as
        # "Main Site" in unfiltered by_site, but the ?worksite= query uses an exact match so
        # they disappear when that site is selected -> per-site sums < unfiltered total.
        assert per_site == total_all, (
            f"sum of per-worksite totals {per_site} != unfiltered total {total_all}; "
            "legacy alerts without a worksite field are counted as 'Main Site' in by_site "
            "but excluded by the ?worksite= filter")

    def test_analytics_unknown_worksite_empty(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/analytics", headers=sup_headers,
                         params={"worksite": "TEST_NoSuchSite"}, timeout=60)
        assert r.status_code == 200, r.text[:300]
        assert r.json()["total_alerts"] == 0

    def test_csv_worksite_filter(self, sup_headers):
        sites = requests.get(f"{BASE_URL}/api/worksites", headers=sup_headers, timeout=30).json()
        site = sites[0]
        full = requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=sup_headers, timeout=60)
        assert full.status_code == 200 and "csv" in full.headers.get("content-type", "")
        filtered = requests.get(f"{BASE_URL}/api/reports/alerts.csv", headers=sup_headers,
                                params={"worksite": site}, timeout=60)
        assert filtered.status_code == 200, filtered.text[:300]
        rows = list(csv.reader(io.StringIO(filtered.text)))
        header, body = rows[0], [r for r in rows[1:] if r]
        assert any("orksite" in h for h in header), header
        idx = [i for i, h in enumerate(header) if "orksite" in h][0]
        assert body, "filtered CSV had no data rows"
        assert all(r[idx] == site for r in body), {r[idx] for r in body}
        assert len(body) <= len([r for r in list(csv.reader(io.StringIO(full.text)))[1:] if r])

    def test_pdf_worksite_filter(self, sup_headers):
        sites = requests.get(f"{BASE_URL}/api/worksites", headers=sup_headers, timeout=30).json()
        r = requests.get(f"{BASE_URL}/api/reports/alerts.pdf", headers=sup_headers,
                         params={"worksite": sites[0]}, timeout=60)
        assert r.status_code == 200, r.text[:200]
        assert r.content[:4] == b"%PDF", r.content[:20]
        assert len(r.content) > 500


# ---------------- Chunked model upload ----------------
# SKIPPED: the real production SH17 checkpoint is now installed at MODEL_PATH.
# These tests assert "not installed" and one of them overwrites/deletes MODEL_PATH,
# which would destroy the production model. Keep skipped unless testing on a clean env.
@pytest.mark.skip(reason="Real ppe.pt installed; these tests are destructive to MODEL_PATH")
class TestModelUpload:
    def test_status_initially_not_installed(self, sup_headers):
        r = requests.get(f"{BASE_URL}/api/model/status", headers=sup_headers, timeout=30)
        assert r.status_code == 200, r.text[:300]
        assert r.json()["ready"] is False, "a model was already installed before upload test"

    def test_invalid_upload_id_rejected(self, sup_headers):
        r = requests.post(f"{BASE_URL}/api/model/upload/chunk?upload_id=b@d&chunk_index=0",
                          headers=sup_headers, files={"file": ("c", b"x")}, timeout=30)
        assert r.status_code == 400, r.text[:200]

    def test_complete_without_chunks_rejected(self, sup_headers):
        uid = uuid.uuid4().hex[:12]
        r = requests.post(f"{BASE_URL}/api/model/upload/complete",
                          params={"upload_id": uid, "filename": "ppe.pt"},
                          headers=sup_headers, timeout=30)
        assert r.status_code == 400 and "chunk" in r.json()["detail"].lower(), r.text[:200]

    def test_non_pt_filename_rejected(self, sup_headers):
        uid = uuid.uuid4().hex[:12]
        blob = fake_pt_bytes(1000)
        up = requests.post(f"{BASE_URL}/api/model/upload/chunk",
                          params={"upload_id": uid, "chunk_index": 0},
                          headers=sup_headers, files={"file": ("c0", blob)}, timeout=60)
        assert up.status_code == 200, up.text[:200]
        r = requests.post(f"{BASE_URL}/api/model/upload/complete",
                          params={"upload_id": uid, "filename": "model.bin"},
                          headers=sup_headers, timeout=60)
        assert r.status_code == 400 and ".pt" in r.json()["detail"], r.text[:200]
        assert not MODEL_FILE.exists()

    def test_non_zip_pt_rejected(self, sup_headers):
        uid = uuid.uuid4().hex[:12]
        up = requests.post(f"{BASE_URL}/api/model/upload/chunk",
                           params={"upload_id": uid, "chunk_index": 0}, headers=sup_headers,
                           files={"file": ("c0", b"just plain text pretending to be a checkpoint")},
                           timeout=60)
        assert up.status_code == 200, up.text[:200]
        r = requests.post(f"{BASE_URL}/api/model/upload/complete",
                          params={"upload_id": uid, "filename": "ppe.pt"},
                          headers=sup_headers, timeout=60)
        assert r.status_code == 400, r.text[:200]
        assert "PyTorch" in r.json()["detail"] or "valid" in r.json()["detail"]
        assert not MODEL_FILE.exists()
        status = requests.get(f"{BASE_URL}/api/model/status", headers=sup_headers, timeout=30).json()
        assert status["ready"] is False

    def test_valid_chunked_upload_then_cleanup(self, sup_headers):
        blob = fake_pt_bytes(300000)
        uid = uuid.uuid4().hex[:12]
        parts = [blob[i:i + 120000] for i in range(0, len(blob), 120000)]
        assert len(parts) >= 2
        total = 0
        for i, part in enumerate(parts):
            r = requests.post(f"{BASE_URL}/api/model/upload/chunk",
                              params={"upload_id": uid, "chunk_index": i}, headers=sup_headers,
                              files={"file": (f"c{i}", part)}, timeout=90)
            assert r.status_code == 200, r.text[:200]
            total += len(part)
            assert r.json()["size"] == total
            assert r.json()["received"] == i
        done = requests.post(f"{BASE_URL}/api/model/upload/complete",
                             params={"upload_id": uid, "filename": "ppe.pt"},
                             headers=sup_headers, timeout=120)
        assert done.status_code == 200, done.text[:300]
        body = done.json()
        assert body["ready"] is True
        assert body["size"] == len(blob), (body["size"], len(blob))
        status = requests.get(f"{BASE_URL}/api/model/status", headers=sup_headers, timeout=30).json()
        assert status["ready"] is True
        assert MODEL_FILE.exists() and MODEL_FILE.stat().st_size == len(blob)

        # CLEANUP: remove the fake model so app returns to mock/not-installed state
        MODEL_FILE.unlink()
        after = requests.get(f"{BASE_URL}/api/model/status", headers=sup_headers, timeout=30).json()
        assert after["ready"] is False, "model still reported ready after local file removal"
