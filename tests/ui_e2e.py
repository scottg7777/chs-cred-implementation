"""Browser end-to-end run of the Cred Implementation wizard + admin, saving PNG previews to previews/ and sample XLSX to exports/.
Usage: .venv/bin/python tests/ui_e2e.py [BASE] [--keep]. Clearly fake data only; deletes it at the end unless --keep.
Reads the admin password from .secrets/admin.env and never prints it."""
import datetime as dt
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_data import answers, sensitive, upload_plan  # noqa: E402

BASE = (sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else "http://127.0.0.1:8096").rstrip("/")
KEEP = "--keep" in sys.argv
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "previews")
os.makedirs(OUT, exist_ok=True)
os.makedirs(os.path.join(ROOT, "exports"), exist_ok=True)
PW = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".secrets", "admin.env")) if "=" in l)["ADMIN_PASSWORD"]
PDF = b"%PDF-1.4\n% FAKE TEST DOCUMENT\n"
TMP = os.path.join(ROOT, "var", "tmp-test")
os.makedirs(TMP, exist_ok=True)
open(os.path.join(TMP, "FAKE_EIN_LETTER_TEST.pdf"), "wb").write(PDF)
errors = []


def shot(pg, name, full=False):
    pg.wait_for_timeout(600)
    if full:
        pg.evaluate("window.scrollTo(0,0); document.querySelector('#nav') && (document.querySelector('#nav').style.position='static')")
    pg.screenshot(path=os.path.join(OUT, name), full_page=full)
    if full:
        pg.evaluate("document.querySelector('#nav') && (document.querySelector('#nav').style.position='')")
    print("saved", name)


def chip(pg, path, val):
    pg.click(f'button[data-choice="{path}"][data-val="{val}"]')
    pg.wait_for_timeout(300)


def fill(pg, path, val):
    pg.fill(f'[data-path="{path}"]', val)


with sync_playwright() as p:
    b = p.chromium.launch()
    ap = b.new_context(viewport={"width": 1366, "height": 900}).new_page()
    ap.on("console", lambda m: m.type == "error" and "401" not in m.text and errors.append("admin: " + m.text))
    ap.goto(BASE + "/admin")
    ap.fill("#pw", PW)
    ap.click("#login-form button")
    ap.wait_for_selector("#dash:not(.hidden)")
    ap.fill("#i-pr", "Testwell Behavioral Health PLLC (TEST)")
    ap.fill("#i-cn", "Taylor Testwell")
    ap.fill("#i-ce", "taylor.testwell@example.com")
    ap.check("#i-test")
    ap.click("#invite-form button[type=submit]")
    ap.wait_for_selector("#new-result:not(.hidden)")
    link = ap.inner_text("#new-result code").strip()
    token = link.rsplit("/", 1)[1]
    api = f"{BASE}/api/f/{token}"

    pg = b.new_context(viewport={"width": 1100, "height": 900}).new_page()
    pg.on("console", lambda m: m.type == "error" and errors.append("wizard: " + m.text))
    pg.on("pageerror", lambda e: errors.append("wizard pageerror: " + str(e)))
    pg.goto(link)
    pg.wait_for_selector("text=Welcome")
    shot(pg, "01-welcome.png")
    pg.click("#next")
    pg.wait_for_selector("h1:has-text('About you')")
    pg.click("#next")  # blanks -> per-step validation
    pg.wait_for_selector(".field.has-err")
    shot(pg, "02-about-validation.png")
    fill(pg, "contact.email", "taylor.testwell@example.com")
    fill(pg, "contact.phone", "5552010101")
    chip(pg, "situation.kind", "brand_new")
    for k in ("medicare", "medicaid"):
        chip(pg, f"situation.{k}", "Y")
    chip(pg, "situation.california", "N")
    chip(pg, "situation.ein_registered", "Y")
    pg.click("#next")
    pg.wait_for_selector("h1:has-text('Business identity')")
    pg.fill('[data-sens="business.tin"]', "12-3456789")
    pg.wait_for_timeout(1500)
    pg.set_input_files('input[data-upload="ein_letter"]', os.path.join(TMP, "FAKE_EIN_LETTER_TEST.pdf"))
    pg.wait_for_selector("text=FAKE_EIN_LETTER_TEST.pdf")
    chip(pg, "business.dba_yn", "Y")
    pg.wait_for_selector("text=On file")
    shot(pg, "03-business-tin-masked.png")

    # seed the remaining sections with fake data through the same customer API, then walk the populated wizard
    opening = dt.date.today() + dt.timedelta(days=20)
    a = answers(opening)
    r = pg.request.put(api + "/answers", data={"answers": a, "step": 3, "sensitive": sensitive()})
    assert r.ok, r.text()
    for kind, ref in upload_plan():
        if kind == "ein_letter":
            continue
        r = pg.request.post(api + f"/uploads?kind={kind}&ref={ref}", multipart={"file": {"name": f"FAKE_{kind}_TEST.pdf", "mimeType": "application/pdf", "buffer": PDF}})
        assert r.ok, (kind, r.text())
    pg.reload()
    pg.wait_for_selector("h1:has-text('Owners')")
    shot(pg, "04-owners-masked.png", full=True)
    pg.click("#next"); pg.wait_for_selector("h1:has-text('Practice & locations')")
    shot(pg, "05-practice-locations-lease.png", full=True)
    pg.click("#next"); pg.wait_for_selector("h1:has-text('Insurance & banking')")
    shot(pg, "06-insurance-banking-eft.png", full=True)
    pg.click("#next"); pg.wait_for_selector("h1:has-text('Providers')")
    shot(pg, "07-providers.png")
    pg.click("#next"); pg.wait_for_selector("h1:has-text('Insurance plans')")
    pg.wait_for_selector(".pstate", timeout=15000)
    first = pg.locator(".pstate details[open] input[data-payer]").first
    first.check(); pg.wait_for_timeout(800)
    key = first.get_attribute("data-payer")
    pg.click(f'button[data-innet="{key}"][data-val="no"]'); pg.wait_for_timeout(500)
    shot(pg, "08-payers-picker.png")
    pg.click("#next"); pg.wait_for_selector("h1:has-text('Review')")
    if pg.is_disabled("#submit"):
        errors.append("review: submit disabled -> " + pg.inner_text("#card")[:600])
    shot(pg, "09-review.png", full=True)
    pg.click("#submit")
    pg.wait_for_selector("text=Thank you")
    shot(pg, "10-submitted-edit-button.png")
    # EDIT flow: reopen, change the practice phone, resubmit
    pg.click("#edit"); pg.wait_for_selector("text=You're updating a form")
    for _ in range(3):
        pg.click("#next"); pg.wait_for_timeout(400)
    pg.wait_for_selector("h1:has-text('Practice & locations')")
    fill(pg, "practice.phone", "555-201-0177"); pg.wait_for_timeout(1200)
    shot(pg, "11-editing-banner.png")
    for _ in range(4):
        pg.click("#next"); pg.wait_for_timeout(500)
    pg.wait_for_selector("h1:has-text('Review')")
    pg.click("#submit"); pg.wait_for_selector("text=Thank you")
    # mobile view of a section
    mp = b.new_context(viewport={"width": 414, "height": 860}, device_scale_factor=2, is_mobile=True).new_page()
    mp.goto(link); mp.wait_for_selector("text=Thank you")
    shot(mp, "12-mobile-submitted.png")

    ap.wait_for_timeout(2500)  # background NPPES checks
    ap.click("#refresh"); ap.wait_for_timeout(600)
    shot(ap, "13-admin-submissions.png")
    ap.click("button[data-open]")
    ap.wait_for_selector("table.tasks")
    ap.set_viewport_size({"width": 1366, "height": 1600})
    ap.evaluate("document.querySelector('#detail').scrollIntoView(); window.scrollBy(0,-70)")
    shot(ap, "14-admin-task-list.png")
    for tabname, fname in (("info", "15-admin-info-still-needed.png"), ("matrix", "16-admin-enrollment-matrix.png"),
                           ("answers", "17-admin-answers-masked.png"), ("notes", "18-admin-notes-scope.png"),
                           ("changes", "19-admin-change-history.png"), ("audit", "20-admin-audit.png")):
        ap.click(f'button[data-tab="{tabname}"]'); ap.wait_for_timeout(500)
        if tabname == "answers":
            ap.click('button[data-reveal="business.tin"]'); ap.wait_for_timeout(500)
        if tabname == "notes":
            ap.fill("#n-ini", "TT"); ap.fill("#n-txt", "TEST: kickoff call scheduled; CAQH access requested from provider 1."); ap.click('button[data-act="note"]'); ap.wait_for_timeout(800)
            ap.click('button[data-tab="notes"]'); ap.wait_for_timeout(300)
        ap.evaluate("document.querySelector('#detail').scrollIntoView(); window.scrollBy(0,-70)")
        shot(ap, fname)
    ap.set_viewport_size({"width": 1366, "height": 900})
    sid = int(ap.inner_text("#detail h2").split("·")[0].strip().lstrip("#"))
    resp = ap.request.get(f"{BASE}/api/admin/submissions/{sid}/tasks.xlsx")
    open(os.path.join(ROOT, "exports", "SAMPLE_Cred_Tasks_Testwell_Behavioral_Health_TEST.xlsx"), "wb").write(resp.body())
    resp = ap.request.get(f"{BASE}/api/admin/submissions/{sid}/submission.xlsx")
    open(os.path.join(ROOT, "exports", "SAMPLE_Cred_Implementation_Testwell_Behavioral_Health_TEST.xlsx"), "wb").write(resp.body())
    print("saved sample XLSX exports")
    if not KEEP:
        r = ap.request.delete(f"{BASE}/api/admin/submissions/{sid}?confirm=DELETE")
        print("test submission deleted:", r.status)
    b.close()

for f in os.listdir(TMP):
    os.remove(os.path.join(TMP, f))
os.rmdir(TMP)
print("ERRORS:" if errors else "no console errors", *errors, sep="\n")
