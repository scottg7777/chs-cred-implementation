# Cred Implementation (credentialing data database + customer wizard + task plan)

For customers who **purchased Credentialing**. The credentialing counterpart of RCM Onboarding: it replaces the
PPS Group Questionnaire / Provider Questionnaire / Internal Onboarding Notes packet. Receiving and verifying this form starts
kickoff milestone **M4 Credentialing Project in Progress** (kickoff template rows CR-01..CR-11) and the generated task plan ends at
**M7 Credentialing Maintenance Active** (CM-01) in `customer-sat/exports/kickoff/Kickoff_Project_Timeline_Template.xlsx`.

* Live: https://chs-cred-implementation-sk2n.onrender.com (Render service chs-cred-implementation-sk2n) · admin at `/admin`
* Stack: FastAPI + SQLite on a Render Starter web service with a 1 GB persistent disk (`/var/data/cred_implementation.db`).
* Same security, admin, token-link, sync and provisioning pattern as `chs-rcm-onboarding`.

## Customer wizard (one private link per customer, 60-day token)
0 Welcome · 1 About you (situation, contact, opening date) · 2 Business identity (legal name, TIN, entity, DBA, Type 2 NPI, IRS
CP575/147C + W-9 links to irs.gov) · 3 Owners & officials (5%+ owners, managing employees, authorized official; SSN/DOB/home address
are secure fields) · 4 Practice & locations (up to 4; hours, lease/proof of location with landlord + start/end dates per location,
mailing address) · 5 Insurance & banking (CLIA, general liability, workers' comp, EFT bank letter / voided check; generic bank-letter
templates to download; routing/account numbers are secure fields) · 6 Providers (up to 15, or roster template for more; NPI lookup
via NPPES, licenses, DEA, board, CAQH status/ID/who holds the login — **never the password**, PECOS access, malpractice, CV/COI
uploads) · 7 Payers (state payer catalog reused from the CSA-6 / prospect-wizard data, search, in-network chips, other and
workers' comp payers) · 8 Review · 9 Submitted (with **Edit** for resubmission; every change after submit is logged).
Autosaves; "Next" shows what's missing, a second press continues.

## Database (SQLite, `app/db.py`)
`cred_submissions` (group/practice facts, status draft→submitted→editing→verified, opening date + risk, scope Rec Grp / Rec Prov),
`cred_secure` (Fernet-encrypted sensitive values + last-4 masks), `cred_owners`, `cred_locations`, `cred_hours`, `cred_providers`,
`cred_provider_licenses`, `cred_payers`, `cred_uploads` + `cred_upload_blobs` (encrypted files), `cred_npi_checks`, `cred_tasks`,
`cred_enrollments` (payer × enrollee matrix), `cred_notes` (dated log with initials), `cred_changes` (edit history),
`cred_customer_links`, `cred_provisions`, `cred_audit`, `cred_customer_directory`, `cred_meta`.

## Task plan (`app/tasks.py`, business days, US holidays skipped)
Generated on submit and on every edit/scope change (status, owner and notes are kept):
CRED-00 opening-date risk (if the practice opens before planned effective dates) · CRED-01 form verified · CRED-02 scope
confirmation · CRED-03..13 group documents (TIN/legal name match, DBA, business license, Type 2 NPI if needed, CLIA, GL, WC, EFT,
locations, W-9, owners disclosure) · per provider CRED-20 file/PSV, CRED-21 CAQH create/update/attest, CRED-22 CAQH access (only if
not granted), CRED-23 NPPES · Medicare CRED-40..43 (PECOS access, 855B, 855I/855R per provider, approval) · Medicaid CRED-50..52
(state extras, e.g. Medi-Cal PAVE) · per payer CRED-60 application / CRED-61 approval / CRED-80 EFT+ERA · CRED-90 follow-up cadence ·
CRED-91 all effective dates · CRED-92 hand-off to RCM Onboarding · CRED-93 maintenance calendar · CRED-94 M7 declared.
Each task maps to a `project_checklist` key (`cred_*`, 15 items) and a kickoff row (CR-xx / CM-01).
Admin also gets "Info still needed" (Group vs each Provider) and a CAQH note to the AM.

## Security
* SSN, DOB, owner home address, TIN, bank routing and account numbers: encrypted at rest (Fernet, `ENC_KEY`), never prefilled, shown
  masked (last 4) everywhere including XLSX/CSV exports and the sync feed; admin can reveal one field at a time (audit-logged with
  the field path only; re-masks after 60 s).
* No passwords are ever collected (CAQH, PECOS, payer portals, bank). Password-like keys are dropped.
* Uploads are type-sniffed and encrypted. Strict CSP, HSTS, signed HttpOnly SameSite=Strict admin cookie, per-IP rate limits,
  `--no-access-log`, no field values in logs.

## Box-side sync and provisioning (`sync/`)
* `cred_sync.py` (run every 30 min): pushes the customers.db directory, pulls `/api/sync/linked`, backs up customers.db
  (`customers.backup-cred-sync-*`, keeps 10), updates the customer's **Credentialing** project (M4 on submit, M7 on CRED-94
  Complete + `credentialing_completed_date`, `cred_*` checklist, `key_milestones.cred_implementation_app`, notes, opening-risk
  alert) and the kickoff workbook (CR/CM rows, column R "Cred app sync", "Cred Implementation Tasks" sheet, Deal Basics with a
  masked TIN). Deal-only links get the workbook only. `--dry-run` writes nothing.
* `provision_cred_from_closed_won.py`: NEW Closed/Won deals that purchased Credentialing only (not Termed, not Tebra-SPIF-only),
  after the cutoff in `cred_provision_cutoff.txt` (no backfill). Called by `customer-sat/project_sync.py --all-new / --deal-id`
  (`CRED_SKIP_PROVISION=1` disables) and as a backstop by `cred_sync.py`. Stores links in `customers.db.cred_implementation_links`;
  the internal Closed/Won summary shows the link. Customers are never emailed automatically.
* Credentialing-only deals (t259u): for NEW Closed/Won deals that purchased Credentialing without RCM (same cutoff, never
  backfilled; Termed / closed-lost / Tebra-SPIF-only skipped), `project_sync.py --all-new / --deal-id` finds or creates the
  `existing_customers` row (named after the company / Buyer organization, not the contact) and upserts a `Credentialing` project
  (owner `TBD (Credentialing AM)`, M1 Closed-Won Deal). Existing rows only get blank fields filled: human-set values are never
  overwritten and milestones are never lowered. customers.db is backed up first (`customers.backup-credonly-*`, keeps 10, only when
  such a deal is pending). `CRED_ONLY_PROJECTS_OFF=1` disables. The internal Closed/Won summary renders the Cred Implementation
  section without needing RCM.
* `cred_sync.py` also creates the Credentialing project (M1, then M4) when a SUBMITTED form is linked to a customer that has none
  (Termed customers skipped; draft forms never create projects).

## Local dev / tests
```
./run_local.sh                                     # http://127.0.0.1:8096 (secrets from .secrets/admin.env, never printed)
BASE=http://127.0.0.1:8096 .venv/bin/python -m pytest -q tests/test_api.py tests/test_sync.py tests/test_provision.py tests/test_cred_only.py
BASE=https://<live> .venv/bin/python tests/verify_live.py   # fake data only; deletes what it creates
```
