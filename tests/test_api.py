"""End-to-end API test against a running server with clearly fake data. Usage: BASE=http://127.0.0.1:8096 pytest tests/test_api.py
Reads the admin password / sync token from .secrets/admin.env (or env) and never prints them. Deletes everything it creates."""
import datetime as dt
import io
import os
import sqlite3

import httpx
import pytest
from openpyxl import load_workbook

from fake_data import OWNER_UIDS, PROV_UIDS, answers, sensitive, upload_plan

BASE = os.environ.get("BASE", "http://127.0.0.1:8096")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".secrets", "admin.env")) if "=" in l)
PW = ENV["ADMIN_PASSWORD"]
SYNC = os.environ.get("SYNC_TOKEN_TEST") or ENV.get("SYNC_TOKEN", "")
PDF = b"%PDF-1.4\n% FAKE TEST DOCUMENT - not a real record\n"
LOCAL_DB = os.environ.get("CRED_DB_PATH_TEST", "")  # optional: inspect the SQLite file for encryption at rest
CREATED: list[int] = []


@pytest.fixture(scope="module")
def admin():
    c = httpx.Client(base_url=BASE, timeout=60)
    assert c.post("/api/admin/login", json={"password": "wrong"}).status_code == 401
    assert c.post("/api/admin/login", json={"password": PW}).status_code == 200
    yield c
    for sid in CREATED:
        c.delete(f"/api/admin/submissions/{sid}", params={"confirm": "DELETE"})


def _invite(admin, practice="Testwell Behavioral Health PLLC (TEST)"):
    inv = admin.post("/api/admin/invites", json={"practice": practice, "contact_name": "Taylor Testwell",
                                                "contact_email": "taylor.testwell@example.com", "is_test": True}).json()
    CREATED.append(inv["id"])
    return inv["id"], inv["link"].rsplit("/", 1)[1]


def test_security_headers_and_auth():
    c = httpx.Client(base_url=BASE, timeout=30)
    r = c.get("/")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"] and "unsafe-inline" not in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert c.get("/api/admin/submissions").status_code == 401
    assert c.get("/api/sync/linked").status_code == 401
    assert c.get("/api/sync/linked", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/api/f/" + "x" * 43).status_code == 404


def test_full_flow(admin):
    sid, token = _invite(admin)
    c = httpx.Client(base_url=BASE, timeout=60)
    st = c.get(f"/api/f/{token}").json()
    assert st["status"] == "draft" and st["errors"] and st["answers"]["business"]["legal_name"].endswith("(TEST)")
    opening = dt.date.today() + dt.timedelta(days=20)
    a = answers(opening)
    # a password-like field must be ignored (never stored)
    a["providers"]["list"][0]["caqh_password"] = "should-never-be-stored"
    a["banking"]["online_banking_password"] = "should-never-be-stored"
    bad = {"business.tin": "12-34", "banking.routing": "123456789", f"owners.{OWNER_UIDS[0]}.ssn": "000-12-3456"}
    r = c.put(f"/api/f/{token}/answers", json={"answers": a, "step": 2, "sensitive": bad}).json()
    assert set(r["sens_rejected"]) == set(bad)
    assert "business.tin" in r["errors"] and "banking.routing" in r["errors"] and "owners.list.0.ssn" in r["errors"]
    assert not r["masks"]
    # bank account name mismatch is flagged
    a2 = answers(opening)
    a2["banking"]["account_name"] = "Some Other Name LLC"
    r = c.put(f"/api/f/{token}/answers", json={"answers": a2, "step": 5}).json()
    assert "banking.account_name" in r["errors"]
    r = c.put(f"/api/f/{token}/answers", json={"answers": a, "step": 7, "sensitive": sensitive()}).json()
    assert not r["sens_rejected"]
    m = r["masks"]
    assert m["business.tin"] == "••-•••6789" and m["banking.routing"].endswith("6780") and m["banking.account"].endswith("2333")
    assert m[f"owners.{OWNER_UIDS[0]}.ssn"] == "•••-••-6781" and m[f"owners.{OWNER_UIDS[0]}.dob"] == "••/••/1980"
    assert m[f"owners.{OWNER_UIDS[0]}.home_street"] == "On file (encrypted)"
    body = str(r)
    for raw in ("3456789", "123456780", "000111222333", "123-45-6781", "1980-01-15", "Fake Home St"):
        assert raw not in body, "raw sensitive value leaked into the customer response"
    assert "should-never-be-stored" not in body
    # uploads (per location and per provider) + sniffing
    assert c.post(f"/api/f/{token}/uploads", params={"kind": "w9"}, files={"file": ("w9.pdf", b"not a pdf", "application/pdf")}).status_code == 400
    assert c.post(f"/api/f/{token}/uploads", params={"kind": "provider_cv", "ref": "zzzzzz9"},
                  files={"file": ("cv.pdf", PDF, "application/pdf")}).status_code == 400
    for kind, ref in upload_plan():
        rr = c.post(f"/api/f/{token}/uploads", params={"kind": kind, "ref": ref}, files={"file": (f"{kind}.pdf", PDF, "application/pdf")})
        assert rr.status_code == 200, (kind, rr.text)
    st = rr.json()
    assert not st["errors"], st["errors"]
    assert st["completeness_pct"] == 100
    sub = c.post(f"/api/f/{token}/submit").json()
    assert sub["status"] == "submitted" and sub["tasks_generated"] > 20
    assert c.put(f"/api/f/{token}/answers", json={"answers": a}).status_code == 409

    d = admin.get(f"/api/admin/submissions/{sid}").json()
    codes = {t["task_code"]: t for t in d["tasks"]}
    for k in ("CRED-01", "CRED-03", "CRED-04", "CRED-05", "CRED-13", "CRED-20.01", "CRED-21.01", "CRED-22.01", "CRED-41", "CRED-43",
              "CRED-51", "CRED-52", "CRED-90", "CRED-91", "CRED-93", "CRED-94", "CRED-00"):
        assert k in codes, k
    assert codes["CRED-00"]["status"] == "Blocked" and "OPENING-DATE RISK" in codes["CRED-00"]["title"]
    assert codes["CRED-43"]["duration_bd"] == 45 and codes["CRED-52"]["duration_bd"] == 60
    approvals = [t for t in d["tasks"] if t["task_code"].startswith("CRED-61.")]
    assert any(t["duration_bd"] == 45 for t in approvals) and any(t["duration_bd"] == 65 for t in approvals)
    assert d["summary"]["opening_risk"] is True
    assert d["enrollments"] and any(e["enrollee"] == "group" for e in d["enrollments"])
    assert "providers" in d["info_needed"] and d["info_needed"]["caqh_note_to_am"]
    for raw in ("3456789", "123456780", "000111222333", "123-45-6781", "Fake Home St", "should-never-be-stored"):
        assert raw not in str(d)
    # reveal one value (audited by path only)
    rv = admin.post(f"/api/admin/submissions/{sid}/reveal", json={"path": "business.tin"}).json()
    assert rv["value"] == "12-3456789"
    au = admin.get(f"/api/admin/submissions/{sid}").json()["audit"]
    assert any(x["action"] == "sensitive_revealed" and x["detail"] == "business.tin" for x in au)
    assert all("3456789" not in (x["detail"] or "") for x in au)
    # task + enrollment + notes + scope
    t = codes["CRED-03"]
    assert admin.patch(f"/api/admin/tasks/{t['id']}", json={"status": "Complete", "named_owner": "TEST PM"}).json()["status"] == "Complete"
    e = d["enrollments"][0]
    assert admin.patch(f"/api/admin/enrollments/{e['id']}", json={"status": "Approved", "effective_date": "2026-12-01"}).json()["status"] == "Approved"
    assert admin.post(f"/api/admin/submissions/{sid}/notes", json={"initials": "tt", "note": "TEST note"}).status_code == 200
    sc = admin.put(f"/api/admin/submissions/{sid}/scope", json={"rec_group": "Y", "providers_expected": 3, "excluded_programs": "",
                                                              "narrative": "TEST scope", "account_manager": "TEST AM", "rcm_also_sold": True}).json()
    assert sc["tasks"] and sc["scope"]["rcm_also_sold"]
    d2 = admin.get(f"/api/admin/submissions/{sid}").json()
    c2 = {t["task_code"]: t for t in d2["tasks"]}
    assert c2["CRED-03"]["status"] == "Complete" and "CRED-92" in c2
    assert any(x["status"] == "Approved" for x in d2["enrollments"])
    assert d2["notes"][0]["initials"] == "TT" and "Deal expected 3" in d2["info_needed"]["count_note"]
    # exports: masked only
    for path in ("tasks.xlsx", "submission.xlsx"):
        x = admin.get(f"/api/admin/submissions/{sid}/{path}")
        assert x.status_code == 200
        wb = load_workbook(io.BytesIO(x.content))
        text = " ".join(str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value is not None)
        for raw in ("3456789", "123456780", "000111222333", "123-45-6781", "1980-01-15", "Fake Home St", "should-never-be-stored"):
            assert raw not in text, (path, "leak")
        if path == "submission.xlsx":
            assert "••-•••6789" in text and "•••-••-6781" in text
    csvt = admin.get("/api/admin/export.csv").text
    assert "3456789" not in csvt.replace("••-•••6789", "")
    # EDIT flow: resubmission records changes; sensitive change logged without values
    assert c.post(f"/api/f/{token}/edit").json()["status"] == "editing"
    a["practice"]["phone"] = "555-201-0177"
    r = c.put(f"/api/f/{token}/answers", json={"answers": a, "sensitive": {"banking.account": "999888777"}}).json()
    assert r["masks"]["banking.account"].endswith("8777")
    sub2 = c.post(f"/api/f/{token}/submit").json()
    assert sub2["status"] == "submitted" and sub2["changes_recorded"] >= 1 and sub2["edit_count"] == 1
    ch = admin.get(f"/api/admin/submissions/{sid}").json()["changes"]
    assert any(x["path"] == "practice.phone" and x["new_value"] == "(555) 201-0177" for x in ch)
    sens = [x for x in ch if x["path"] == "banking.account"]
    assert sens and sens[0]["change"].startswith("updated (sensitive") and not sens[0]["old_value"] and not sens[0]["new_value"]
    assert "999888777" not in str(ch)
    # encryption at rest (only when the test can see the server's SQLite file)
    if LOCAL_DB and os.path.exists(LOCAL_DB):
        con = sqlite3.connect(LOCAL_DB)
        dump = "\n".join(con.iterdump())
        for raw in ("123456789", "123456780", "000111222333", "999888777", "1980-01-15", "Fake Home St", "should-never-be-stored", "FAKE TEST DOCUMENT"):
            assert raw not in dump, raw
        con.close()
    # verify
    assert admin.post(f"/api/admin/submissions/{sid}/verify").json()["ok"]


def test_sync_provision_and_feed(admin):
    if not SYNC:
        pytest.skip("no sync token")
    h = {"Authorization": f"Bearer {SYNC}"}
    c = httpx.Client(base_url=BASE, timeout=30, headers=h)
    assert c.post("/api/sync/provision", json={"deal_id": 990000001, "practice_name": "X (TEST)", "credentialing_sold": False}).status_code == 400
    p = c.post("/api/sync/provision", json={"deal_id": 990000001, "practice_name": "Provision Test Clinic (TEST)", "contact_name": "Pat Test",
                                           "contact_email": "pat.test@example.com", "is_test": True, "providers_expected": 2,
                                           "credentialing_sold": True}).json()
    CREATED.append(p["id"])
    assert p["existing"] is False and "/f/" in p["link"]
    again = c.post("/api/sync/provision", json={"deal_id": 990000001, "practice_name": "Provision Test Clinic (TEST)"}).json()
    assert again["existing"] is True and again["id"] == p["id"]
    feed = c.get("/api/sync/linked").json()["submissions"]
    row = next(x for x in feed if x["submission_id"] == p["id"])
    assert row["link"]["deal_id"] == 990000001 and row["status"] == "draft" and row["info_needed_total"] > 0
    assert "token" not in str(row) and p["link"].rsplit("/", 1)[1] not in str(feed)
