"""Eligibility + end-to-end tests for the Closed/Won Cred Implementation provisioner.
Uses a throwaway COPY of customers.db and the local app (BASE). Never prints secrets or form URLs. Deletes what it creates."""
from __future__ import annotations

import hashlib, json, os, sqlite3, subprocess, sys, tempfile, shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sync"))
from provision_cred_from_closed_won import candidates, eligibility_reason, sold_credentialing, spif_only, load_cutoff, CUTOFF_FILE  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
REAL = "/workspace/customer-sat/customers.db"
BASE = os.environ.get("BASE", "http://127.0.0.1:8096")
PW = dict(l.strip().split("=", 1) for l in open(ROOT / ".secrets" / "admin.env") if "=" in l)["ADMIN_PASSWORD"]


def test_rules():
    won = {"deal_stage": "Closed Won", "products_services_sold": "Credentialing; RCM"}
    assert sold_credentialing(won) and eligibility_reason(won) is None
    assert eligibility_reason({"deal_stage": "Closed Won", "products_services_sold": "RCM"}) == "Credentialing not sold"
    assert eligibility_reason({"deal_stage": "Closed Lost", "products_services_sold": "Credentialing"}) == "closed-lost"
    assert spif_only({"deal_name": "Tebra SPIF referral", "products_services_sold": "Tebra SPIF"})
    assert not spif_only({"deal_name": "Tebra SPIF + Credentialing", "products_services_sold": "Tebra SPIF, Credentialing"})


def test_no_backfill_on_real_db():
    c = sqlite3.connect(f"file:{REAL}?mode=ro", uri=True); c.row_factory = sqlite3.Row
    recs = candidates(c, backfill=False, cutoff=load_cutoff(CUTOFF_FILE, None), deal_id=None, already=set())
    ids = [r["deal_id"] for r in recs]
    assert not [r for r in recs if not r.get("skip") and r["deal_id"] in ids and False]
    # every existing deal is either before the cutoff or Termed -> nothing eligible today
    assert all(r.get("skip") for r in recs), [r["deal_id"] for r in recs if not r.get("skip")]
    # --deal-id also respects the cutoff
    if ids:
        assert all(r.get("skip") for r in candidates(c, backfill=False, cutoff=load_cutoff(CUTOFF_FILE, None), deal_id=ids[:3], already=set()))
    c.close()


def test_end_to_end_provision():
    before = hashlib.md5(open(REAL, "rb").read()).hexdigest()
    tmp = tempfile.mkdtemp(prefix="credprov-")
    cdb = os.path.join(tmp, "c.db")
    s = sqlite3.connect(REAL); d = sqlite3.connect(cdb); s.backup(d); s.close()
    cols = [r[1] for r in d.execute("PRAGMA table_info(deals)")]
    now = datetime.now(PT).isoformat(timespec="seconds")
    base = {k: None for k in cols}
    rows = {
        990000001: dict(deal_stage="Closed Won", products_services_sold="Credentialing", deal_name="ZZ TEST Cred Clinic (TEST) - Credentialing"),
        990000002: dict(deal_stage="Closed Won", products_services_sold="RCM", deal_name="ZZ TEST RCM only (TEST)"),
        990000003: dict(deal_stage="Closed Lost", products_services_sold="Credentialing", deal_name="ZZ TEST lost (TEST)"),
        990000004: dict(deal_stage="Closed Won", products_services_sold="Tebra SPIF", deal_name="ZZ TEST Tebra SPIF (TEST)"),
    }
    for i, v in rows.items():
        r = dict(base, id=i, gmail_message_id=f"TEST-{i}", **v)
        for k in ("email_date", "parsed_at", "close_date", "create_date"):
            if k in r:
                r[k] = now
        r = {k: v for k, v in r.items() if k in cols}
        d.execute(f"INSERT INTO deals ({','.join(r)}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))
    d.commit(); d.close()
    py, script = str(ROOT / ".venv/bin/python"), str(ROOT / "sync/provision_cred_from_closed_won.py")
    sub = None
    admin = httpx.Client(base_url=BASE, timeout=30)
    assert admin.post("/api/admin/login", json={"password": PW}).status_code == 200
    try:
        r = subprocess.run([py, script, "--db", cdb, "--base", BASE, "--is-test"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout)
        sub = out["created"][0]["submission_id"] if out["created"] else None
        assert [x["deal_id"] for x in out["created"]] == [990000001], out
        assert out["eligible"] == 1  # RCM-only, closed-lost and Tebra-SPIF-only test deals are not provisioned
        assert "/f/" not in r.stdout + r.stderr  # no form URLs in output by default

        c = sqlite3.connect(cdb)
        assert c.execute("SELECT submission_id FROM cred_implementation_links WHERE deal_id=990000001").fetchone()[0] == sub
        c.close()
        r2 = json.loads(subprocess.run([py, script, "--db", cdb, "--base", BASE, "--is-test"], capture_output=True, text=True).stdout)
        assert r2["eligible"] == 0 and r2["skip_reasons"].get("already provisioned") == 1  # idempotent
        det = admin.get(f"/api/admin/submissions/{sub}").json()
        assert det["summary"]["status"] == "draft"
        # API refuses a deal that did not purchase Credentialing
        tok = dict(l.strip().split("=", 1) for l in open(ROOT / ".secrets" / "admin.env") if "=" in l)["SYNC_TOKEN"]
        rr = httpx.post(f"{BASE}/api/sync/provision", headers={"Authorization": f"Bearer {tok}"},
                        json={"deal_id": 990000002, "practice_name": "x", "credentialing_sold": False})
        assert rr.status_code == 400
    finally:
        if sub:
            admin.delete(f"/api/admin/submissions/{sub}", params={"confirm": "DELETE"})
        shutil.rmtree(tmp, ignore_errors=True)
    assert hashlib.md5(open(REAL, "rb").read()).hexdigest() == before
