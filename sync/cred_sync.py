#!/usr/bin/env python3
"""Box-side sync: Cred Implementation app (live on Render) -> customers.db + per-customer Kickoff Project Timeline workbooks.

The live app can't reach this box, so this script pulls from it:
  1. pushes the customers.db directory (id, practice name, services, status, deal id, project ids) so admins can link forms;
  2. pulls GET /api/sync/linked (bearer SYNC_TOKEN): forms linked to a customer or a deal, with generated task status/owner/dates;
  3. for each form whose status/tasks changed since the last run:
       - backs up customers.db (python sqlite3 backup API) once per run, before the first write;
       - if linked to a customer with a Credentialing project: project_checklist (15 cred_* items), M4 (form submitted ->
         Credentialing Project in Progress) / M7 (CRED-94 Complete -> Credentialing Maintenance Active, sets
         credentialing_completed_date), milestone history, key_milestones.cred_implementation_app, notes on milestone events,
         opening-date-risk agent alert;
       - writes exports/kickoff/customers/<Customer>_Kickoff_Timeline.xlsx (from the template if missing): Deal Basics facts
         (blank cells only; TIN masked; no SSN/DOB/bank numbers), CR-01..CR-11 / CM-01 rows (column R "Cred app sync"),
         and a "Cred Implementation Tasks" sheet. Deal-only links (no customer yet) get the workbook only.
  4. runs the Closed/Won Cred provisioner as a backstop (cutoff, no backfill) unless --no-provision.
Logs contain counts and IDs only (no field values, no PHI).

Usage:
  .venv/bin/python sync/cred_sync.py              # live app (URL from sync/config.json), real customers.db
  .venv/bin/python sync/cred_sync.py --dry-run    # show what would change, write nothing
  options: --base URL --customers-db PATH --kickoff-dir DIR --state PATH --force --include-test --no-push --no-provision
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from zoneinfo import ZoneInfo

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "sync"))
PT = ZoneInfo("America/Los_Angeles")
CS = "/workspace/customer-sat"
TEMPLATE = f"{CS}/exports/kickoff/Kickoff_Project_Timeline_Template.xlsx"
ACTOR = "agent:cred_implementation_sync"
AGENT = "cred_implementation_sync"
RICHER = {"Unverified", "In Progress", "Done"}
CHK_STATUS = {"Complete": "Done", "In Progress": "In Progress", "Blocked": "Blocked", "Not Started": "Not Started", "N/A": "N/A"}
SYNC_COL = 18  # column R "Cred app sync" (RCM sync uses column Q)


def now_pt() -> dt.datetime:
    return dt.datetime.now(PT)


def log(msg: str) -> None:
    line = f"{now_pt():%Y-%m-%d %H:%M:%S %Z} {msg}"
    print(line)
    with open(os.path.join(ROOT, "sync", "sync.log"), "a") as f:
        f.write(line + "\n")


def load_cfg(args) -> tuple[str, str]:
    p = os.path.join(ROOT, "sync", "config.json")
    cfg = json.load(open(p)) if os.path.exists(p) else {}
    base = (args.base or os.environ.get("CRED_SYNC_BASE") or ((cfg.get("targets") or {}).get(cfg.get("target", "")) or cfg.get("base_url")) or "").rstrip("/")
    env = dict(l.strip().split("=", 1) for l in open(os.path.join(ROOT, ".secrets", args.secrets)) if "=" in l)
    tok = env.get("SYNC_TOKEN", "")
    if not base or not tok:
        sys.exit("Missing base URL or SYNC_TOKEN.")
    return base, tok


def directory(cdb: str) -> list[dict]:
    c = sqlite3.connect(f"file:{cdb}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    projs: dict[int, list] = {}
    for p in c.execute("SELECT project_id, customer_id, project_type, status FROM projects"):
        projs.setdefault(p["customer_id"], []).append(dict(p))
    out = [{"id": r["id"], "practice_name": r["practice_name"], "services": r["services"], "status_as_stated": r["status_as_stated"],
            "deal_id": r["deal_id"] if isinstance(r["deal_id"], int) else None, "projects": projs.get(r["id"], [])}
           for r in c.execute("SELECT id, practice_name, services, status_as_stated, deal_id FROM existing_customers")]
    c.close()
    return out


def digest(s: dict) -> str:
    keep = {k: s.get(k) for k in ("status", "submitted_at", "verified_at", "opening_date", "opening_risk", "earliest_all_effective",
                                  "link", "profile", "enrollments", "m7_declared", "edit_count", "info_needed_total")}
    keep["tasks"] = [(t["task_code"], t["status"], t["named_owner"], t["start_date"], t["due_date"]) for t in s["tasks"]]
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


def backup(cdb: str) -> str:
    dst = os.path.join(os.path.dirname(cdb), f"customers.backup-cred-sync-{now_pt():%Y-%m-%d-%H%M%S}.db")
    src, out = sqlite3.connect(cdb), sqlite3.connect(dst)
    src.backup(out)
    out.close()
    src.close()
    for o in sorted(glob.glob(os.path.join(os.path.dirname(cdb), "customers.backup-cred-sync-*.db")))[:-10]:
        os.remove(o)
    return dst


def d10(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        return dt.datetime.fromisoformat(iso).astimezone(PT).date().isoformat() if "T" in iso else iso[:10]
    except ValueError:
        return iso[:10]


def _agg(ts: list[dict]) -> str:
    st = [t["status"] for t in ts]
    if all(x in ("Complete", "N/A") for x in st):
        return "Complete" if "Complete" in st else "N/A"
    if "Blocked" in st:
        return "Blocked"
    if any(x in ("In Progress", "Complete") for x in st):
        return "In Progress"
    return "Not Started"


def resolve_project(c: sqlite3.Connection, link: dict) -> dict | None:
    if link.get("project_id"):
        r = c.execute("SELECT * FROM projects WHERE project_id = ?", (link["project_id"],)).fetchone()
        if r and r["project_type"] == "Credentialing":
            return dict(r)
    r = c.execute("SELECT * FROM projects WHERE customer_id = ? AND project_type = 'Credentialing' ORDER BY "
                  "CASE WHEN linked_deal_id = ? THEN 0 ELSE 1 END, project_id DESC LIMIT 1", (link["customer_id"], link.get("deal_id"))).fetchone()
    return dict(r) if r else None


def create_project(c: sqlite3.Connection, s: dict, stamp: str) -> dict | None:
    """t259u: a SUBMITTED form linked to a customer with no Credentialing project -> create one (M1, owner TBD).
    Skips Termed customers. Only runs for linked, submitted forms (never a bulk backfill)."""
    from provision_cred_from_closed_won import is_termed
    ec = c.execute("SELECT * FROM existing_customers WHERE id = ?", (s["link"]["customer_id"],)).fetchone()
    if not ec or is_termed(ec):
        return None
    deal = s["link"].get("deal_id") or (ec["deal_id"] if isinstance(ec["deal_id"], int) else None)
    d = c.execute("SELECT close_date FROM deals WHERE id = ?", (deal,)).fetchone() if deal else None
    m1 = d10((d["close_date"] if d else None)) or d10(s.get("created_at")) or now_pt().date().isoformat()
    cur = c.execute(
        "INSERT INTO projects (customer_id, practice_name, project_type, status, phase, owner, start_date, linked_deal_id, source, key_milestones, notes, "
        "milestone, milestone_name, milestone_start_date, milestone_history, m1_closed_won_date, needs_review, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ec["id"], ec["practice_name"], "Credentialing", "Not Started", "Credentialing", "TBD (Credentialing AM)", m1, deal,
         f"cred-implementation app form #{s['submission_id']}" + (f"; deals.id={deal}" if deal else ""),
         json.dumps({"_field_sources": {"status": f"created by {ACTOR} (t259u): submitted form, no Credentialing project",
                                        "owner": "placeholder until Credentialing AM assigned"}}),
         f"Credentialing project created by the Cred Implementation sync from form #{s['submission_id']} (no project existed).",
         1, "Closed-Won Deal", m1, json.dumps([{"milestone": 1, "name": "Closed-Won Deal", "start": m1, "finish": None,
                                                 "source": f"created by {ACTOR} from form #{s['submission_id']}"}]), m1, 0, stamp, stamp))
    return dict(c.execute("SELECT * FROM projects WHERE project_id = ?", (cur.lastrowid,)).fetchone())


def apply_db(c: sqlite3.Connection, s: dict, stamp: str) -> dict:
    """Updates one linked Credentialing project. Returns a counts summary (no values)."""
    from app.tasks import CHECKLIST
    res = {"checklist": 0, "milestone": None, "alert": None, "skipped": None, "project_id": None}
    if not s["link"].get("customer_id"):
        res["skipped"] = "deal-only link (no customer yet)"
        return res
    proj = resolve_project(c, s["link"])
    if not proj and s["status"] in ("submitted", "verified"):
        proj = create_project(c, s, stamp)
        res["created_project"] = bool(proj)
    if not proj:
        res["skipped"] = "no Credentialing project for customer"
        return res
    pid, cid = proj["project_id"], proj["customer_id"]
    res["project_id"] = pid
    if (proj["status"] or "") == "Termed":
        res["skipped"] = "project Termed"
        return res
    sid = s["submission_id"]
    tasks = {t["task_code"]: t for t in s["tasks"]}
    by_key: dict[str, list] = {}
    for t in s["tasks"]:
        if t.get("checklist_key"):
            by_key.setdefault(t["checklist_key"], []).append(t)
    existing = {r["item_key"]: dict(r) for r in c.execute("SELECT * FROM project_checklist WHERE project_id = ?", (pid,))}
    for i, (key, label) in enumerate(CHECKLIST, 1):
        ts = by_key.get(key)
        if not ts:
            continue
        status = CHK_STATUS.get(_agg(ts), "Unknown")
        owners = sorted({t["named_owner"] for t in ts if t["named_owner"]})
        owner = ", ".join(owners) or f"TBD ({ts[0]['owner_role']})"
        ev = f"Cred Implementation app tasks {', '.join(t['task_code'] for t in ts[:6])}{'…' if len(ts) > 6 else ''} = {status}; form #{sid}"
        row = existing.get(key)
        if row:
            if status == "Not Started" and row["status"] in RICHER and row["updated_by"] != ACTOR:
                continue
            if (row["status"], row["owner"], row["evidence"]) == (status, owner, ev):
                continue
            c.execute("UPDATE project_checklist SET status=?, owner=?, evidence=?, evidence_source=?, updated=?, updated_by=? WHERE id=?",
                      (status, owner, ev, "cred-implementation app (sync)", stamp, ACTOR, row["id"]))
        else:
            c.execute("INSERT INTO project_checklist (project_id, customer_id, item_key, item_label, ord, status, evidence, evidence_source, owner, updated, updated_by) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (pid, cid, key, label, 100 + i, status, ev, "cred-implementation app (sync)", owner, stamp, ACTOR))
        res["checklist"] += 1
    try:
        km = json.loads(proj["key_milestones"] or "{}")
        if not isinstance(km, dict):
            km = {"_previous": km}
    except json.JSONDecodeError:
        km = {"_previous_text": proj["key_milestones"]}
    en = s.get("enrollments") or {}
    km["cred_implementation_app"] = {
        "source": f"cred-implementation app form #{sid} (synced {stamp})", "form_status": s["status"], "submitted": d10(s["submitted_at"]),
        "verified": d10(s["verified_at"]), "edits_after_submit": s.get("edit_count"), "opening_date": s.get("opening_date"),
        "opening_risk": s.get("opening_risk"), "planned_all_effective": s.get("earliest_all_effective"),
        "planned_medicare_effective": s.get("earliest_medicare_effective"), "info_still_needed": s.get("info_needed_total"),
        "enrollments": en.get("by_status"), "enrollments_total": en.get("total"), "last_effective_date": en.get("last_effective"),
        "tasks_total": len(tasks), "tasks_open": sum(1 for t in tasks.values() if t["status"] not in ("Complete", "N/A")),
        "tasks_blocked": sum(1 for t in tasks.values() if t["status"] == "Blocked")}
    hist = json.loads(proj["milestone_history"] or "[]")
    notes = proj["notes"] or ""
    upd = {"key_milestones": json.dumps(km), "updated_at": stamp}
    ms = proj["milestone"] or 0
    today = now_pt().date().isoformat()
    if s["status"] in ("submitted", "verified") and ms < 4 and proj["status"] not in ("On Hold",):
        d = d10(s["submitted_at"]) or today
        hist.append({"milestone": 4, "name": "Credentialing Project in Progress", "start": d, "finish": None,
                     "source": f"Cred Implementation form submitted (cred-implementation app #{sid}); set by {ACTOR}"})
        upd.update(milestone=4, milestone_name="Credentialing Project in Progress", milestone_start_date=d, milestone_finish_date=None,
                   status="In Progress", phase="Credentialing — form received", milestone_updated_at=stamp)
        notes += f"\n{today}: Cred Implementation form submitted via the app (#{sid}); M4 Credentialing Project in Progress."
        res["milestone"] = "M4"
    m7 = tasks.get("CRED-94")
    if m7 and m7["status"] == "Complete" and ms < 7:
        d = d10(m7["updated_at"]) or today
        for h in hist:
            if h.get("milestone") == 4 and not h.get("finish"):
                h["finish"] = d
        hist.append({"milestone": 7, "name": "Credentialing Maintenance Active", "start": d, "finish": None,
                     "source": f"CRED-94 Complete in cred-implementation app #{sid}; set by {ACTOR}"})
        upd.update(milestone=7, milestone_name="Credentialing Maintenance Active", milestone_start_date=d, milestone_finish_date=None,
                   status="Active", phase="Maintenance", milestone_updated_at=stamp)
        if not proj.get("credentialing_completed_date"):
            upd["credentialing_completed_date"] = d
        notes += f"\n{today}: M7 Credentialing Maintenance Active declared in the Cred Implementation app (#{sid})."
        res["milestone"] = "M7"
    upd["milestone_history"] = json.dumps(hist)
    if notes != (proj["notes"] or ""):
        upd["notes"] = notes.strip()
    c.execute("UPDATE projects SET " + ", ".join(f"{k} = ?" for k in upd) + " WHERE project_id = ?", tuple(upd.values()) + (pid,))
    key = f"cred_implementation_opening_risk:{sid}"
    row = c.execute("SELECT id, status FROM agent_alerts WHERE dedupe_key = ?", (key,)).fetchone()
    if s.get("opening_risk"):
        msg = (f"Practice opening date {s.get('opening_date')} is earlier than the planned payer effective dates (all by "
               f"{s.get('earliest_all_effective')}) per the Cred Implementation task chain (form #{sid}). Discuss at kickoff.")
        if row:
            c.execute("UPDATE agent_alerts SET status='open', message=?, last_seen=?, updated=?, due_date=? WHERE id=?",
                      (msg, stamp, stamp, s.get("opening_date"), row[0]))
        else:
            c.execute("INSERT INTO agent_alerts (agent_key, customer_id, project_id, severity, type, message, evidence, created, status, due_date, dedupe_key, last_seen, updated) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (AGENT, cid, pid, "yellow", "opening_date_risk", msg,
                                                            f"cred-implementation app task CRED-00, form #{sid}", stamp, "open",
                                                            s.get("opening_date"), key, stamp, stamp))
        res["alert"] = "open"
    elif row and row[1] == "open":
        c.execute("UPDATE agent_alerts SET status='resolved', resolved_at=?, updated=?, resolution_note=? WHERE id=?",
                  (stamp, stamp, "Opening-date risk cleared in the Cred Implementation app", row[0]))
        res["alert"] = "resolved"
    return res


def register_agent(c: sqlite3.Connection, stamp: str, n: int, skipped: int) -> None:
    summary = f"Synced {n} Cred Implementation form(s) from the live app" + (f"; {skipped} skipped for DB (deal-only / no Credentialing project)" if skipped else "")
    cmd = "/workspace/cred-implementation/.venv/bin/python /workspace/cred-implementation/sync/cred_sync.py"
    if c.execute("SELECT 1 FROM agents WHERE agent_key = ?", (AGENT,)).fetchone():
        c.execute("UPDATE agents SET last_run_at=?, last_status=?, last_summary=?, updated_at=? WHERE agent_key=?", (stamp, "ok", summary, stamp, AGENT))
    else:
        c.execute("INSERT INTO agents (agent_key, name, purpose, schedule, enabled, owner, script, command, last_run_at, last_status, last_summary, created_at, updated_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (AGENT, "Cred Implementation Sync", "Pull Cred Implementation form status, task list and enrollment progress from the live app into Credentialing projects (M4/M7), project_checklist, alerts and per-customer kickoff timelines",
                   "every 30 min, Mon-Fri 7am-7pm PT (routine)", 1, "Scott Graham", "/workspace/cred-implementation/sync/cred_sync.py", cmd,
                   stamp, "ok", summary, stamp, stamp))


def write_kickoff(s: dict, customer: str, deal_id, kdir: str) -> tuple[str, int]:
    import openpyxl
    from openpyxl.cell.cell import MergedCell
    from openpyxl.styles import Font
    from app.exports import _tasks_sheet
    os.makedirs(kdir, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9]+", "_", customer).strip("_")[:60] or f"deal_{deal_id}"
    path = os.path.join(kdir, f"{safe}_Kickoff_Timeline.xlsx")
    if not os.path.exists(path):
        shutil.copyfile(TEMPLATE, path)
    wb = openpyxl.load_workbook(path)
    stamp = now_pt().strftime("%m-%d-%Y %H:%M %Z")
    dbw = wb["Deal Basics"]
    if str(dbw["A2"].value or "").startswith("[Customer Name]"):
        dbw["A2"] = str(dbw["A2"].value).replace("[Customer Name]", customer).replace("[_____]", str(deal_id or "_____"))
    dbw["B11"] = "Y"
    p = s.get("profile") or {}
    facts = {"Legal entity name": p.get("legal_name"), "DBA": p.get("dba"), "TIN / EIN": p.get("tin_masked"), "Entity type": p.get("entity_type"),
             "Group NPI (Type 2)": p.get("type2_npi"), "Billing / pay-to / mailing address": p.get("mailing_address"),
             "EFT bank on file confirmed": "Yes (bank letter / voided check uploaded; numbers encrypted in the app)" if p.get("eft_bank_on_file") else None,
             "Provider count": p.get("provider_count"), "Location count": p.get("location_count")}
    for r in range(10, 60):
        a = str(dbw.cell(r, 1).value or "")
        if isinstance(dbw.cell(r, 2), MergedCell):
            continue
        for k, v in facts.items():
            if a.startswith(k) and v not in (None, "") and dbw.cell(r, 2).value in (None, ""):
                dbw.cell(r, 2, value=f"{v} (Cred form)" if k in ("Provider count", "Location count") else v)
                dbw.cell(r, 3, value="Cred Implementation form")
    tl = wb["Project Timeline"]
    by_ref: dict[str, list[dict]] = {}
    for t in s["tasks"]:
        if t.get("kickoff_ref"):
            by_ref.setdefault(t["kickoff_ref"], []).append(t)
    tl.cell(8, SYNC_COL, value="Cred app sync").font = Font(bold=True, color="FFFFFF")
    tl.cell(8, SYNC_COL).fill = tl.cell(8, 16).fill.copy()
    tl.column_dimensions["R"].width = 40
    n = 0
    for r in range(9, tl.max_row + 1):
        tid = tl.cell(r, 1).value
        if tid not in by_ref:
            continue
        ts = by_ref[tid]
        starts = [t["start_date"] for t in ts if t["start_date"]]
        dues = [t["due_date"] for t in ts if t["due_date"]]
        if starts:
            tl.cell(r, 9, value=dt.date.fromisoformat(min(starts))).number_format = "mm/dd/yy"
        if dues:
            tl.cell(r, 10, value=dt.date.fromisoformat(max(dues))).number_format = "mm/dd/yy"
        owners = sorted({t["named_owner"] for t in ts if t["named_owner"]})
        if owners:
            tl.cell(r, 8, value=", ".join(owners))
        tl.cell(r, 14, value=_agg(ts))
        codes = [t["task_code"] for t in ts]
        tl.cell(r, SYNC_COL, value=f"{', '.join(codes[:8])}{' +' + str(len(codes) - 8) if len(codes) > 8 else ''} · {stamp}")
        n += 1
    if "Cred Implementation Tasks" in wb.sheetnames:
        del wb["Cred Implementation Tasks"]
    ws = wb.create_sheet("Cred Implementation Tasks", wb.sheetnames.index("Project Timeline") + 1)
    row = {"id": s["submission_id"], "legal_name": s["legal_name"], "invited_practice": customer, "opening_date": s.get("opening_date"),
           "opening_risk": s.get("opening_risk"), "earliest_all_effective": s.get("earliest_all_effective")}
    _tasks_sheet(ws, {"row": row, "tasks": [dict(t, notes="", rule=t.get("rule", "")) for t in s["tasks"]]})
    ws["A5"] = f"Synced from the Cred Implementation app (form #{s['submission_id']}) {stamp}. Edit statuses in the app, not here."
    wb.save(path)
    return path, n


def run_provisioner(args, base: str) -> None:
    if getattr(args, "no_provision", False):
        return
    try:
        from provision_cred_from_closed_won import run as provision_run
        extra = ["--db", args.customers_db, "--base", base, "--secrets", args.secrets]
        if args.dry_run:
            extra.append("--dry-run")
        rc = provision_run(extra)
        if rc:
            log(f"provisioner exit {rc}")
    except Exception as e:
        log(f"provisioner skipped: {type(e).__name__}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--secrets", default="admin.env")
    ap.add_argument("--customers-db", default=f"{CS}/customers.db")
    ap.add_argument("--kickoff-dir", default=f"{CS}/exports/kickoff/customers")
    ap.add_argument("--state", default=os.path.join(ROOT, "sync", "state.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--include-test", action="store_true", help="also sync forms marked TEST (never use with the real customers.db)")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--no-provision", action="store_true", help="do not also run the Closed/Won Cred provisioner")
    args = ap.parse_args()
    base, tok = load_cfg(args)
    with httpx.Client(timeout=60, headers={"Authorization": f"Bearer {tok}"}) as http:
        if not args.no_push and not args.dry_run:
            http.post(f"{base}/api/sync/customers", json={"customers": directory(args.customers_db)}).raise_for_status()
        r = http.get(f"{base}/api/sync/linked")
        r.raise_for_status()
        feed = r.json()["submissions"]
    state = json.load(open(args.state)) if os.path.exists(args.state) else {}
    todo = []
    for s in feed:
        if s["is_test"] and not args.include_test:
            continue
        h = digest(s)
        if args.force or state.get(str(s["submission_id"])) != h:
            todo.append((s, h))
    log(f"pulled {len(feed)} linked form(s); {len(todo)} changed" + (" [dry-run]" if args.dry_run else ""))
    if args.dry_run or not todo:
        for s, _ in todo:
            log(f"  would sync form #{s['submission_id']} -> customer {s['link'].get('customer_id')} deal {s['link'].get('deal_id')} ({len(s['tasks'])} tasks, status {s['status']})")
        run_provisioner(args, base)
        return 0
    log(f"backed up customers.db -> {os.path.basename(backup(args.customers_db))}")
    stamp = now_pt().strftime("%Y-%m-%d %H:%M:%S")
    c = sqlite3.connect(args.customers_db)
    c.row_factory = sqlite3.Row
    try:
        results = [(s, h, apply_db(c, s, stamp)) for s, h in todo]
        c.commit()
    except Exception:
        c.rollback()
        raise
    register_agent(c, stamp, len(results), sum(1 for *_, r in results if r["skipped"]))
    c.commit()
    for s, h, res in results:
        cid = s["link"].get("customer_id")
        cust = c.execute("SELECT practice_name, deal_id FROM existing_customers WHERE id = ?", (cid,)).fetchone() if cid else None
        name = (cust["practice_name"] if cust else None) or s["link"].get("customer_practice_name") or s.get("legal_name") or f"deal_{s['link'].get('deal_id')}"
        path, n = write_kickoff(s, name, (cust["deal_id"] if cust else None) or s["link"].get("deal_id"), args.kickoff_dir)
        state[str(s["submission_id"])] = h
        log(f"form #{s['submission_id']} -> customer {cid} deal {s['link'].get('deal_id')}: project {res.get('project_id')} checklist rows {res['checklist']}, "
            f"{'created Credentialing project, ' if res.get('created_project') else ''}milestone {res['milestone'] or 'unchanged'}, alert {res['alert'] or '-'}{', skipped DB: ' + res['skipped'] if res['skipped'] else ''}; "
            f"kickoff rows {n} -> {os.path.basename(path)}")
    c.close()
    json.dump(state, open(args.state, "w"), indent=1)
    run_provisioner(args, base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
