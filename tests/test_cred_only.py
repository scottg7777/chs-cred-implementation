"""Credentialing-only Closed/Won deals (t259u): project_sync creates customer (company-not-contact naming) + Credentialing project
for NEW deals only; the Closed/Won summary renders the Cred section without RCM; cred_sync creates a missing project for a
submitted linked form. Runs on a throwaway COPY of customers.db; the real DB is checked unchanged. No network, no emails."""
import hashlib, json, os, sqlite3, subprocess, sys, tempfile, shutil
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CS = "/workspace/customer-sat"
REAL = f"{CS}/customers.db"
PT = ZoneInfo("America/Los_Angeles")
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "sync"))


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def _copy(tmp):
    cdb = os.path.join(tmp, "customers.db")
    s = sqlite3.connect(REAL); d = sqlite3.connect(cdb); s.backup(d); d.close(); s.close()
    return cdb


def _deal(c, i, when, **kw):
    cols = [r[1] for r in c.execute("PRAGMA table_info(deals)")]
    r = dict(id=i, gmail_message_id=f"TEST-{i}", deal_stage="Closed Won", in_scope=0, rcm_sold="No", products_services_sold="Credentialing",
             contact_name="Pat Testperson", contact_email="pat.testperson@example.com", deal_name="Pat Testperson - Credentialing",
             customer_name="Pat Testperson", hubspot_fields_json=json.dumps({"Buyer organization": "ZZ TEST Cred Only Clinic PLLC",
                                                                             "Buyer full name": "Pat Testperson"}),
             close_date=when[:10], email_date=when, parsed_at=when, create_date=when)
    r.update(kw)
    r = {k: v for k, v in r.items() if k in cols}
    c.execute(f"INSERT INTO deals ({','.join(r)}) VALUES ({','.join('?' * len(r))})", tuple(r.values()))


def _project_sync(cdb):
    env = dict(os.environ, RCM_SKIP_PROVISION="1", CRED_SKIP_PROVISION="1")
    r = subprocess.run([sys.executable if False else "python3", f"{CS}/project_sync.py", "--db", cdb, "--all-new"], capture_output=True, text=True, env=env, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def test_cred_only_flow():
    before = md5(REAL)
    tmp = tempfile.mkdtemp(prefix="credonly-")
    try:
        cdb = _copy(tmp)
        now = datetime.now(PT).isoformat(timespec="seconds")
        old = "2026-11-01T10:00:00-08:00"
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        n_cust = c.execute("SELECT COUNT(*) FROM existing_customers").fetchone()[0]
        n_proj = c.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        _deal(c, 990100001, now)                                                     # eligible: new, cred-only
        _deal(c, 990100002, old, hubspot_fields_json=json.dumps({"Buyer organization": "ZZ TEST Old Cred Clinic LLC"}),
              contact_name="Old Tester", customer_name="Old Tester", deal_name="Old Tester - Credentialing")   # before cutoff
        _deal(c, 990100003, now, deal_stage="Closed Lost", hubspot_fields_json=json.dumps({"Buyer organization": "ZZ TEST Lost LLC"}),
              contact_name="Lost Tester", customer_name="Lost Tester")
        _deal(c, 990100004, now, products_services_sold="Tebra SPIF", deal_name="ZZ TEST SPIF - Tebra SPIF",
              hubspot_fields_json=json.dumps({"Buyer organization": "ZZ TEST SPIF LLC"}), contact_name="Spif Tester", customer_name="Spif Tester")
        c.commit(); c.close()
        out = _project_sync(cdb)
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        d1 = c.execute("SELECT * FROM deals WHERE id=990100001").fetchone()
        assert d1["customer_id"], out
        ec = c.execute("SELECT * FROM existing_customers WHERE id=?", (d1["customer_id"],)).fetchone()
        assert ec["practice_name"] == "ZZ TEST Cred Only Clinic PLLC"   # company, not the contact
        projs = c.execute("SELECT * FROM projects WHERE customer_id=?", (ec["id"],)).fetchall()
        assert [p["project_type"] for p in projs] == ["Credentialing"]
        p = projs[0]
        assert p["owner"] == "TBD (Credentialing AM)" and p["milestone"] == 1 and p["milestone_name"] == "Closed-Won Deal" and p["linked_deal_id"] == 990100001
        for i in (990100002, 990100003, 990100004):   # no backfill / closed-lost / SPIF-only: nothing created
            assert c.execute("SELECT customer_id FROM deals WHERE id=?", (i,)).fetchone()[0] is None
        assert c.execute("SELECT COUNT(*) FROM existing_customers").fetchone()[0] == n_cust + 1
        assert c.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == n_proj + 1
        # human edits are never overwritten and milestones never lowered
        c.execute("UPDATE projects SET owner='Jane Human', milestone=4, milestone_name='Credentialing Project in Progress', status='In Progress' WHERE project_id=?", (p["project_id"],))
        c.commit(); c.close()
        _project_sync(cdb)
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        p2 = c.execute("SELECT * FROM projects WHERE project_id=?", (p["project_id"],)).fetchone()
        assert p2["owner"] == "Jane Human" and p2["milestone"] >= 4 and p2["status"] == "In Progress"
        assert c.execute("SELECT COUNT(*) FROM projects WHERE customer_id=?", (ec["id"],)).fetchone()[0] == 1
        # internal summary renders the Cred Implementation section for a cred-only deal (no RCM)
        c.execute("CREATE TABLE IF NOT EXISTS cred_implementation_links (deal_id INTEGER PRIMARY KEY, customer_id INTEGER, project_id INTEGER, "
                  "submission_id INTEGER, form_url TEXT NOT NULL, provisioned_at TEXT NOT NULL, is_test INTEGER NOT NULL DEFAULT 0)")
        c.execute("INSERT INTO cred_implementation_links VALUES (990100001, ?, ?, 1, 'https://example.invalid/f/FAKE', ?, 1)", (ec["id"], p["project_id"], now))
        c.commit(); c.close()
        r = subprocess.run(["python3", f"{CS}/templates/render_closed_won_summary.py", "990100001", "--db", cdb,
                            "--html-out", f"{tmp}/o.html", "--text-out", f"{tmp}/o.txt"], capture_output=True, text=True, cwd=f"{CS}/templates")
        assert r.returncode == 0, r.stderr[-1500:]
        html, txt = open(f"{tmp}/o.html").read(), open(f"{tmp}/o.txt").read()
        assert "Cred Implementation" in html and "CRED IMPLEMENTATION" in txt and "example.invalid/f/FAKE" in html
        assert "{{" not in html
        # cred_sync: submitted form linked to a customer with no Credentialing project -> project created, then M4
        import cred_sync
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        c.execute("DELETE FROM projects WHERE project_id=?", (p["project_id"],))
        s = {"submission_id": 999, "status": "submitted", "submitted_at": now, "verified_at": None, "created_at": now, "edit_count": 0,
             "opening_date": None, "opening_risk": False, "earliest_all_effective": None, "earliest_medicare_effective": None,
             "info_needed_total": 0, "enrollments": {}, "tasks": [], "link": {"customer_id": ec["id"], "deal_id": 990100001, "project_id": None}}
        res = cred_sync.apply_db(c, s, now)
        assert res.get("created_project") and res["milestone"] == "M4" and not res["skipped"], res
        np = c.execute("SELECT * FROM projects WHERE customer_id=? AND project_type='Credentialing'", (ec["id"],)).fetchone()
        assert np["milestone"] == 4 and np["owner"] == "TBD (Credentialing AM)"
        # draft form: no project created
        c.execute("DELETE FROM projects WHERE project_id=?", (np["project_id"],))
        res = cred_sync.apply_db(c, dict(s, status="draft", submitted_at=None), now)
        assert res["skipped"] and not res.get("created_project")
        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    assert md5(REAL) == before, "real customers.db must not change"
