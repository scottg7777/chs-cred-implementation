"""Sync test: local app -> a COPY of customers.db + a temp kickoff folder. The real customers.db is never touched.
Usage: BASE=http://127.0.0.1:8096 .venv/bin/python -m pytest -q tests/test_sync.py"""
import datetime as dt, hashlib, json, os, shutil, sqlite3, subprocess, tempfile
import httpx, openpyxl
from fake_data import answers, sensitive, upload_plan

BASE = os.environ.get("BASE", "http://127.0.0.1:8096")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = "/workspace/customer-sat/customers.db"
PW = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".secrets", "admin.env")) if "=" in l)["ADMIN_PASSWORD"]
PDF = b"%PDF-1.4\n% FAKE TEST DOCUMENT\n"
RAW = ("3456789", "123456780", "000111222333", "123-45-678", "123-45-679", "Fake Home St")


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def run_sync(tmp, cdb, kdir, *extra):
    r = subprocess.run([os.path.join(ROOT, ".venv/bin/python"), os.path.join(ROOT, "sync/cred_sync.py"), "--base", BASE,
                        "--customers-db", cdb, "--kickoff-dir", kdir, "--state", os.path.join(tmp, "state.json"),
                        "--include-test", "--no-push", "--no-provision", *extra], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    for raw in RAW:
        assert raw not in r.stdout
    return r.stdout


def _form(admin, practice):
    inv = admin.post("/api/admin/invites", json={"practice": practice, "is_test": True}).json()
    return inv["id"], inv["link"].rsplit("/", 1)[1]


def test_sync():
    before = md5(REAL)
    tmp = tempfile.mkdtemp(prefix="credsync-")
    cdb, kdir = os.path.join(tmp, "customers_copy.db"), os.path.join(tmp, "kickoff")
    src = sqlite3.connect(REAL); dst = sqlite3.connect(cdb); src.backup(dst); dst.close(); src.close()
    c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
    proj = c.execute("SELECT * FROM projects WHERE project_type='Credentialing' AND COALESCE(milestone,0) < 4 AND status='Not Started' LIMIT 1").fetchone()
    c.close()
    assert proj, "need a not-started Credentialing project in the copy"
    admin = httpx.Client(base_url=BASE, timeout=60)
    assert admin.post("/api/admin/login", json={"password": PW}).status_code == 200
    sid, token = _form(admin, "Sync Test Cred (TEST)")
    sid2, token2 = _form(admin, "Deal Only Cred (TEST)")
    try:
        cl = httpx.Client(base_url=BASE, timeout=60)
        a = answers(dt.date.today() + dt.timedelta(days=20))
        r = cl.put(f"/api/f/{token}/answers", json={"answers": a, "step": 7, "sensitive": sensitive()}).json()
        assert not r["sens_rejected"]
        for k, ref in upload_plan():
            cl.post(f"/api/f/{token}/uploads", params={"kind": k, "ref": ref}, files={"file": (f"{k}.pdf", PDF, "application/pdf")})
        assert cl.post(f"/api/f/{token}/submit").status_code == 200, "submit"
        assert admin.post(f"/api/admin/submissions/{sid}/link", json={"customer_id": proj["customer_id"], "project_id": proj["project_id"]}).status_code == 200
        assert admin.post(f"/api/admin/submissions/{sid2}/link", json={"deal_id": 999000111}).status_code == 200
        out = run_sync(tmp, cdb, kdir)
        assert "2 changed" in out and "milestone M4" in out and "deal-only link" in out, out
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        p = c.execute("SELECT * FROM projects WHERE project_id=?", (proj["project_id"],)).fetchone()
        assert p["milestone"] == 4 and p["status"] == "In Progress" and p["milestone_name"] == "Credentialing Project in Progress"
        km = json.loads(p["key_milestones"])["cred_implementation_app"]
        assert km["form_status"] == "submitted" and km["opening_risk"] is True and km["tasks_total"] > 20
        chk = c.execute("SELECT * FROM project_checklist WHERE project_id=? AND item_key LIKE 'cred_%'", (proj["project_id"],)).fetchall()
        assert len(chk) >= 10
        assert c.execute("SELECT status FROM agent_alerts WHERE dedupe_key=?", (f"cred_implementation_opening_risk:{sid}",)).fetchone()[0] == "open"
        assert c.execute("SELECT 1 FROM agents WHERE agent_key='cred_implementation_sync'").fetchone()
        dump = "\n".join(c.iterdump())
        for raw in RAW:
            assert raw not in dump
        c.close()
        files = sorted(os.listdir(kdir))
        assert len(files) == 2, files
        assert "0 changed" in run_sync(tmp, cdb, kdir)  # idempotent
        # finish everything incl. CRED-94 -> M7
        for t in admin.get(f"/api/admin/submissions/{sid}").json()["tasks"]:
            assert admin.patch(f"/api/admin/tasks/{t['id']}", json={"status": "Complete", "named_owner": "Test PM"}).status_code == 200
        out = run_sync(tmp, cdb, kdir)
        assert "1 changed" in out and "milestone M7" in out, out
        c = sqlite3.connect(cdb); c.row_factory = sqlite3.Row
        p = c.execute("SELECT * FROM projects WHERE project_id=?", (proj["project_id"],)).fetchone()
        assert p["milestone"] == 7 and p["status"] == "Active" and p["phase"] == "Maintenance" and p["credentialing_completed_date"]
        assert [h["milestone"] for h in json.loads(p["milestone_history"])][-2:] == [4, 7]
        assert all(r[0] in ("Done", "N/A") for r in c.execute("SELECT status FROM project_checklist WHERE project_id=? AND item_key LIKE 'cred_%'", (proj["project_id"],)))
        c.close()
        kw = [f for f in files if f.startswith(proj["practice_name"][:4].replace(" ", "_"))] or files
        wb = openpyxl.load_workbook(os.path.join(kdir, [f for f in os.listdir(kdir) if "Deal_Only" not in f][0]))
        assert "Cred Implementation Tasks" in wb.sheetnames
        tl = wb["Project Timeline"]
        assert tl.cell(8, 18).value == "Cred app sync"
        rows = {tl.cell(r, 1).value: r for r in range(9, tl.max_row + 1)}
        assert tl.cell(rows["CR-01"], 14).value == "Complete" and tl.cell(rows["CR-01"], 18).value
        assert tl.cell(rows["CM-01"], 14).value == "Complete"
        db = wb["Deal Basics"]
        tin = [db.cell(r, 2).value for r in range(10, 60) if str(db.cell(r, 1).value or "").startswith("TIN / EIN")][0]
        assert tin and tin.endswith("6789") and "3456789" not in tin
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for v in row:
                    for raw in RAW:
                        assert raw not in str(v or "") or raw == "3456789" and str(v).startswith("••")
    finally:
        for s in (sid, sid2):
            admin.delete(f"/api/admin/submissions/{s}", params={"confirm": "DELETE"})
        shutil.rmtree(tmp, ignore_errors=True)
    assert md5(REAL) == before, "real customers.db must not change"
