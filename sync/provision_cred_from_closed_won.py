#!/usr/bin/env python3
"""Create a Cred Implementation draft (and private /f/<token> link) for NEW Closed/Won deals that purchased Credentialing.

Eligibility (the HubSpot Deal record, mirrored in customers.db `deals`, is the source of truth):
  - Credentialing sold: "credential" in products_services_sold / deal_name / deal_description
    (same rule as customer-sat project_sync.sold_credentialing). RCM is NOT required.
  - Deal stage is Closed Won (pending, proposal-live and closed-lost never get a link)
  - not Tebra SPIF/SPIFF-only
  - if the deal is linked to a customer, that customer is not Termed
    (credentialing-only deals are in_scope=0 and often have no customer yet: they still get a deal-only link)
  - deal at/after the cutoff in sync/cred_provision_cutoff.txt (no backfill unless --backfill)
  - no Cred Implementation provision exists yet for this deal_id (idempotent: cred_implementation_links)

Usage:
  .venv/bin/python sync/provision_cred_from_closed_won.py --dry-run
  .venv/bin/python sync/provision_cred_from_closed_won.py              # called by customer-sat project_sync --all-new
  .venv/bin/python sync/provision_cred_from_closed_won.py --deal-id 123 [--is-test]

Never emails anyone. Logs counts and IDs only: never field values, tokens or form URLs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
CS = "/workspace/customer-sat"
PT = ZoneInfo("America/Los_Angeles")
CUTOFF_FILE = ROOT / "sync" / "cred_provision_cutoff.txt"
LINKS_DDL = """
CREATE TABLE IF NOT EXISTS cred_implementation_links (
  deal_id INTEGER PRIMARY KEY,
  customer_id INTEGER,
  project_id INTEGER,
  submission_id INTEGER,
  form_url TEXT NOT NULL,
  provisioned_at TEXT NOT NULL,
  is_test INTEGER NOT NULL DEFAULT 0
);
"""
TERM_RE = re.compile(r"\btermed\b|\bterminat", re.I)


def now_pt() -> datetime:
    return datetime.now(PT)


def log(msg: str) -> None:
    line = f"{now_pt().strftime('%Y-%m-%d %H:%M:%S %Z')} {msg}"
    print(line, file=sys.stderr)
    with (ROOT / "sync" / "provision.log").open("a") as fh:
        fh.write(line + "\n")


def load_secrets(path: Path) -> dict:
    env = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def load_cfg(args) -> tuple[str, str]:
    cf = ROOT / "sync" / "config.json"
    cfg = json.loads(cf.read_text()) if cf.exists() else {}
    base = (args.base or os.environ.get("CRED_SYNC_BASE") or ((cfg.get("targets") or {}).get(cfg.get("target", "")) or cfg.get("base_url")) or "").rstrip("/")
    secrets = Path(args.secrets)
    if not secrets.is_absolute():
        secrets = ROOT / ".secrets" / secrets
    tok = load_secrets(secrets).get("SYNC_TOKEN") or os.environ.get("CRED_SYNC_TOKEN") or ""
    if not base or not tok:
        raise SystemExit("base URL and SYNC_TOKEN are required (sync/config.json + .secrets/admin.env)")
    return base, tok


def parse_cutoff(text: str) -> datetime:
    text = text.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    d = datetime.fromisoformat(text)
    return d if d.tzinfo else d.replace(tzinfo=PT)


def load_cutoff(path: Path, override: str | None) -> datetime:
    if override:
        return parse_cutoff(override)
    if path.exists():
        return parse_cutoff(path.read_text())
    return now_pt()


def is_termed(e) -> bool:
    if not e:
        return False
    e = dict(e)
    if (e.get("csat_status_group") or "").startswith("Termed"):
        return True
    return any(TERM_RE.search(e.get(k) or "") for k in ("status_as_stated", "lifecycle_stage", "exclusion_reason"))


def spif_only(d: dict) -> bool:
    sold = " ".join(str(d.get(k) or "") for k in d.keys()
                    if any(t in k.lower() for t in ("sold", "product", "service", "deal_name", "subject"))).lower()
    if "spif" not in sold:
        return False
    rest = re.sub(r"tebra[\s_-]*spiff?s?|referral|closed/won|notify|pending|fw:|[^a-z]+", " ", sold)
    return not re.search(r"rcm|credential|billing|consult|website|marketing|coding|audit|branding|mrr", rest)


def sold_credentialing(d: dict) -> bool:
    return bool(re.search(r"credential", " ".join(str(d.get(k) or "") for k in ("products_services_sold", "deal_name", "deal_description")), re.I))


def rcm_sold(d: dict) -> bool:
    return d.get("rcm_purchased") in (1, True, "1") or (d.get("rcm_sold") or "").strip().lower() == "yes"


def event_ts(d: dict) -> datetime | None:
    for k in ("email_date", "parsed_at", "close_date", "create_date"):
        v = (d.get(k) or "").strip()
        if not v:
            continue
        try:
            if v.endswith("Z"):
                v = v[:-1] + "+00:00"
            dt_ = datetime.fromisoformat(v[:19] + (v[19:] if len(v) > 19 and v[19] in "+-" else ""))
        except ValueError:
            try:
                dt_ = datetime.fromisoformat(v[:10])
            except ValueError:
                continue
        return dt_ if dt_.tzinfo else dt_.replace(tzinfo=PT)
    return None


def backup_db(path: str) -> str:
    folder = os.path.dirname(os.path.abspath(path))
    dest_path = os.path.join(folder, f"customers.backup-cred-provision-{now_pt().strftime('%Y-%m-%d-%H%M%S')}.db")
    src, dest = sqlite3.connect(path), sqlite3.connect(dest_path)
    src.backup(dest)
    dest.close()
    src.close()
    for old in sorted(p for p in os.listdir(folder) if p.startswith("customers.backup-cred-provision-") and p.endswith(".db"))[:-10]:
        try:
            os.remove(os.path.join(folder, old))
        except OSError:
            pass
    return dest_path


def cred_project(conn, customer_id, deal_id):
    if not customer_id:
        return None
    return conn.execute("SELECT * FROM projects WHERE customer_id = ? AND project_type = 'Credentialing' AND COALESCE(status,'') != 'Termed' "
                        "ORDER BY CASE WHEN linked_deal_id = ? THEN 0 ELSE 1 END, project_id DESC LIMIT 1", (customer_id, deal_id)).fetchone()


def eligibility_reason(d: dict) -> str | None:
    if not sold_credentialing(d):
        return "Credentialing not sold"
    stage = (d.get("deal_stage") or "").strip().lower()
    if stage != "closed won":
        return "closed-lost" if "lost" in stage else f"deal stage is not Closed Won ({d.get('deal_stage') or 'blank'})"
    if spif_only(d):
        return "Tebra SPIF-only"
    return None


def candidates(conn, *, backfill: bool, cutoff: datetime, deal_id: list[int] | None, already: set[int]) -> list[dict]:
    if deal_id:
        rows = conn.execute(f"SELECT * FROM deals WHERE id IN ({','.join('?' * len(deal_id))})", tuple(deal_id)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM deals WHERE lower(trim(COALESCE(deal_stage,''))) = 'closed won' ORDER BY id").fetchall()
    out = []
    for raw in rows:
        d = dict(raw)
        reason = eligibility_reason(d)
        cust = None
        if not reason and d.get("customer_id"):
            cust = conn.execute("SELECT * FROM existing_customers WHERE id = ?", (d["customer_id"],)).fetchone()
            if cust and is_termed(cust):
                reason = "customer is Termed"
        if not reason and d["id"] in already:
            reason = "already provisioned"
        if not reason and not backfill:  # cutoff applies to --deal-id too (no backfill of old deals)
            ts = event_ts(d)
            if ts is None or ts < cutoff:
                reason = "before cutoff (not auto-backfilled)"
        if reason == "Credentialing not sold":
            continue  # don't list every non-credentialing deal in the summary
        proj = cred_project(conn, d.get("customer_id"), d["id"]) if not reason else None
        rec = {"deal_id": d["id"], "customer_id": d.get("customer_id") if cust else None,
               "practice_name": ((cust["practice_name"] if cust else None) or d.get("customer_name") or d.get("hubspot_deal_name") or d.get("deal_name") or ""),
               "contact_name": d.get("contact_name") or (cust["contact_name"] if cust and "contact_name" in cust.keys() else "") or "",
               "contact_email": d.get("contact_email") or (cust["contact_email"] if cust and "contact_email" in cust.keys() else "") or "",
               "contact_phone": d.get("contact_mobile") or d.get("contact_phone") or "",
               "providers_expected": d.get("num_providers") if isinstance(d.get("num_providers"), int) else None,
               "rcm_also_sold": rcm_sold(d), "project_id": proj["project_id"] if proj else None,
               "services": (cust["services"] if cust else d.get("products_services_sold")) or "",
               "status": (cust["status_as_stated"] if cust else "") or ""}
        if reason:
            rec["skip"] = reason
        out.append(rec)
    return out


def provision_one(http, base: str, rec: dict, is_test: bool) -> dict:
    body = {k: rec.get(k) for k in ("deal_id", "customer_id", "project_id", "practice_name", "contact_name", "contact_email", "contact_phone",
                                     "providers_expected", "services", "status")}
    body.update(is_test=is_test, credentialing_sold=True, rcm_also_sold=1 if rec.get("rcm_also_sold") else 0)
    r = http.post(f"{base}/api/sync/provision", json=body)
    r.raise_for_status()
    return r.json()


def already_ids(conn) -> set[int]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cred_implementation_links'").fetchone():
        return set()
    return {r[0] for r in conn.execute("SELECT deal_id FROM cred_implementation_links")}


def store_link(conn, rec: dict, resp: dict, is_test: bool) -> None:
    conn.executescript(LINKS_DDL)
    conn.execute("INSERT INTO cred_implementation_links (deal_id, customer_id, project_id, submission_id, form_url, provisioned_at, is_test) "
                 "VALUES (?,?,?,?,?,?,?) ON CONFLICT (deal_id) DO UPDATE SET customer_id=excluded.customer_id, project_id=excluded.project_id, "
                 "submission_id=excluded.submission_id, form_url=excluded.form_url, provisioned_at=excluded.provisioned_at, is_test=excluded.is_test",
                 (rec["deal_id"], rec.get("customer_id"), rec.get("project_id") or resp.get("project_id"), resp["id"], resp["link"],
                  now_pt().isoformat(), 1 if is_test else 0))


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.path.join(CS, "customers.db"))
    ap.add_argument("--base")
    ap.add_argument("--secrets", default="admin.env")
    ap.add_argument("--cutoff-file", default=str(CUTOFF_FILE))
    ap.add_argument("--since", help="ISO cutoff override (America/Los_Angeles if no offset)")
    ap.add_argument("--deal-id", type=int, action="append", help="only consider these deal(s); repeatable. Eligibility and cutoff still apply")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--backfill", action="store_true", help="include deals before the cutoff. Off by default (no backfill).")
    ap.add_argument("--is-test", action="store_true", help="mark created submissions as test data")
    ap.add_argument("--print-links", action="store_true", help="include form URLs in the JSON stdout (default IDs only)")
    args = ap.parse_args(argv)

    cutoff = load_cutoff(Path(args.cutoff_file), args.since)
    uri = f"file:{args.db}?mode=ro" if args.dry_run else args.db
    conn = sqlite3.connect(uri, uri=uri.startswith("file:"))
    conn.row_factory = sqlite3.Row
    recs = candidates(conn, backfill=args.backfill, cutoff=cutoff, deal_id=args.deal_id, already=already_ids(conn))
    todo = [r for r in recs if not r.get("skip")]
    skipped = [r for r in recs if r.get("skip")]
    summary = {"cutoff": cutoff.isoformat(), "mode": "backfill" if args.backfill else "after cutoff", "dry_run": args.dry_run,
               "eligible": len(todo), "skipped": len(skipped),
               "to_provision": [{"deal_id": r["deal_id"], "customer_id": r["customer_id"], "practice": r["practice_name"],
                                 "project_id": r.get("project_id")} for r in todo],
               "skip_reasons": {}, "created": [], "existing": [], "errors": []}
    for r in skipped:
        summary["skip_reasons"][r["skip"]] = summary["skip_reasons"].get(r["skip"], 0) + 1
    log(f"cred scan: {len(todo)} eligible, {len(skipped)} skipped, cutoff {cutoff.isoformat()}" + (" [dry-run]" if args.dry_run else ""))
    if args.dry_run or not todo:
        print(json.dumps(summary, indent=1))
        conn.close()
        return 0
    base, tok = load_cfg(args)
    if os.path.abspath(args.db) == os.path.abspath(os.path.join(CS, "customers.db")):
        conn.close()
        log(f"backed up customers.db -> {os.path.basename(backup_db(args.db))}")
        conn = sqlite3.connect(args.db)
        conn.row_factory = sqlite3.Row
    import httpx  # lazy: project_sync.py imports the eligibility helpers with the system python
    with httpx.Client(timeout=60, headers={"Authorization": f"Bearer {tok}"}) as http:
        for rec in todo:
            try:
                resp = provision_one(http, base, rec, args.is_test)
                store_link(conn, rec, resp, args.is_test)
                conn.commit()
                item = {"deal_id": rec["deal_id"], "customer_id": rec["customer_id"], "submission_id": resp["id"], "existing": bool(resp.get("existing"))}
                if args.print_links:
                    item["link"] = resp.get("link")
                (summary["existing"] if resp.get("existing") else summary["created"]).append(item)
                log(f"{'existing' if resp.get('existing') else 'created'} deal {rec['deal_id']} customer {rec['customer_id']} submission #{resp['id']}")
            except Exception as exc:
                conn.rollback()
                summary["errors"].append({"deal_id": rec["deal_id"], "error": type(exc).__name__})
                log(f"error deal {rec['deal_id']}: {type(exc).__name__}")
    conn.close()
    print(json.dumps(summary, indent=1))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(run())
