"""Live verification against the deployed app. Fake data only; deletes what it creates. Prints pass/fail only (no secrets/values).
Usage: .venv/bin/python tests/verify_live.py https://chs-cred-implementation-xxxx.onrender.com"""
import os, subprocess, sys
import httpx
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = sys.argv[1].rstrip("/")
env = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".secrets", "admin.env")) if "=" in l)
ok = True


def check(name, cond):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name)


c = httpx.Client(base_url=BASE, timeout=60, follow_redirects=False)
r = c.get("/healthz"); check("healthz 200, sqlite, encryption on", r.status_code == 200 and r.json().get("store") == "sqlite" and r.json().get("encryption"))
r = c.get("/"); check("home page loads", r.status_code == 200 and "<html" in r.text.lower())
check("HSTS header", "strict-transport-security" in r.headers)
check("CSP strict (no unsafe-inline)", "unsafe-inline" not in r.headers.get("content-security-policy", "x unsafe-inline"))
check("http redirects to https", httpx.get(BASE.replace("https://", "http://") + "/", follow_redirects=False).status_code in (301, 302, 307, 308))
check("robots disallow", "Disallow" in c.get("/robots.txt").text)
check("templates downloadable", c.get("/static/templates/bank_letter_template_eft.docx").status_code == 200)
r = c.post("/api/admin/login", json={"password": env["ADMIN_PASSWORD"]})
check("admin login with shared admin password", r.status_code == 200)
sc = r.headers.get("set-cookie", "").lower()
check("admin cookie Secure+HttpOnly+SameSite=Strict", "secure" in sc and "httponly" in sc and "samesite=strict" in sc)
check("sync feed with token", c.get("/api/sync/linked", headers={"Authorization": "Bearer " + env["SYNC_TOKEN"]}).status_code == 200)
p = subprocess.run([os.path.join(ROOT, ".venv/bin/python"), "-m", "pytest", "-q", "test_api.py"], cwd=os.path.join(ROOT, "tests"),
                   env=dict(os.environ, BASE=BASE), capture_output=True, text=True)
last = (p.stdout.strip().splitlines() or ["?"])[-1]
check(f"full API/security suite on live: {last}", p.returncode == 0)
rows = c.get("/api/admin/submissions").json().get("submissions", [])
left = [x["id"] for x in rows if x.get("is_test")]
for sid in left:
    c.delete(f"/api/admin/submissions/{sid}", params={"confirm": "DELETE"})
check("no test submissions left on live", not [x for x in c.get("/api/admin/submissions").json().get("submissions", []) if x.get("is_test")])
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
