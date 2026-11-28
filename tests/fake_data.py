"""Clearly fake test data for Cred Implementation. Names say TEST, emails use example.com, phone numbers use 555,
SSNs/TIN/bank numbers are made-up values that only pass format checks. NPIs are Luhn-valid numbers with no NPPES record."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.validation import npi_valid  # noqa: E402


def fake_npis(n, start=1999999990):
    out, x = [], start
    while len(out) < n:
        if npi_valid(str(x)):
            out.append(str(x))
        x -= 1
    return out


OWNER_UIDS = ["own0001", "own0002"]
PROV_UIDS = ["prv0001", "prv0002"]


def answers(opening: dt.date, providers=2, ca=False):
    npis = fake_npis(1 + providers)
    exp = (dt.date.today() + dt.timedelta(days=400)).isoformat()
    soon = (dt.date.today() + dt.timedelta(days=90)).isoformat()
    hours = {d: {"open": "08:00", "close": "17:00", "closed": False} for d in ("mon", "tue", "wed", "thu", "fri")}
    hours.update({d: {"open": "", "close": "", "closed": True} for d in ("sat", "sun")})
    st = "CA" if ca else "TX"
    return {
        "contact": {"name": "Taylor Testwell", "email": "taylor.testwell@example.com", "phone": "555-201-0101"},
        "situation": {"kind": "brand_new", "medicare": "Y", "medicaid": "Y", "california": "Y" if ca else "N", "ein_registered": "Y"},
        "business": {"legal_name": "Testwell Behavioral Health PLLC (TEST)", "entity_type": "pllc", "dba_yn": "Y",
                     "dba_name": "Testwell Counseling (TEST)", "license": "Y", "license_number": "TEST-12345", "license_state": st,
                     "license_exp": exp, "specialty": "Behavioral Health", "opening_date": opening.isoformat(), "npi_status": "have",
                     "type2_npi": npis[0], "ehr": "SimplePractice", "billing_agency": "CHS (TEST)"},
        "owners": {"count": "2", "list": [
            {"uid": OWNER_UIDS[0], "name": "Taylor Testwell", "title": "Managing Member", "pct": "60", "birth_city": "Testville",
             "birth_state": "TX", "birth_country": "USA", "home_city": "Austin", "home_state": "TX", "home_zip": "78701"},
            {"uid": OWNER_UIDS[1], "name": "Jordan Sample", "title": "Member", "pct": "40", "birth_city": "Sampletown",
             "birth_state": "OK", "birth_country": "United States", "home_city": "Austin", "home_state": "TX", "home_zip": "78702"}]},
        "signer": {"mode": "0"},
        "office_manager": {"name": "Morgan Example", "email": "morgan.example@example.com", "phone": "(555) 201-0103"},
        "practice": {"phone": "555-201-0100", "fax": "555-201-0199", "email": "office@testwell.example.com", "website": "N/A",
                     "location_count": "2", "hours_same_all": "Y", "hours_notes": "", "patient_limits": "Ages 12+",
                     "mailing_same": "Y", "mailing": {}, "remit_mode": "primary", "remit": {}, "hours": hours},
        "locations": [
            {"name": "Main office (TEST)", "street1": "100 Test Way", "street2": "Suite 1", "city": "Austin" if not ca else "Fresno",
             "state": st, "zip": "78701" if not ca else "93701", "county": "Travis" if not ca else "Fresno", "phone": "",
             "landlord": "Example Properties LLC (TEST)", "lease_start": "2026-01-01", "lease_end": "2029-12-31"},
            {"name": "North office (TEST)", "street1": "200 Example Blvd", "street2": "", "city": "Round Rock", "state": "TX",
             "zip": "78664", "county": "Williamson", "phone": "555-201-0200", "landlord": "Sample Realty (TEST)",
             "lease_start": "2026-02-01", "lease_end": ""}],
        "coverage": {"clia": "N", "clia_number": "", "gl": "Y", "gl_carrier": "Example Mutual (TEST)", "gl_policy": "GL-TEST-1",
                     "gl_eff": "2026-01-01", "gl_exp": soon, "wc": "plan", "wc_carrier": "", "wc_policy": "", "wc_eff": "", "wc_exp": ""},
        "banking": {"doc_type": "bank_letter", "bank_name": "First Example Bank (TEST)",
                    "account_name": "Testwell Behavioral Health PLLC (TEST)", "account_type": "checking"},
        "providers": {"roster": False, "list": [
            {"uid": PROV_UIDS[i], "first": "Test", "last": f"Provider{i + 1}", "credentials": "LCSW" if i else "PMHNP",
             "npi": npis[1 + i], "specialty": "Behavioral Health", "taxonomy": "1041C0700X", "email": f"provider{i + 1}@example.com",
             "phone": "555-201-0300", "start_date": "2026-03-01",
             "licenses": [{"state": st, "number": f"TEST-LIC-{i + 1}", "type": "Independent", "exp": exp}],
             "dea_yn": "NA" if i else "Y", "dea_number": "" if i else "AT1234563", "dea_state": "" if i else st, "dea_exp": "" if i else exp,
             "board": "N" if i else "Y", "board_name": "" if i else "ANCC (TEST)", "board_exp": "" if i else exp,
             "caqh_status": "active" if i == 0 else "none", "caqh_id": "1234567" if i == 0 else "", "caqh_access": "N" if i == 0 else "",
             "caqh_login_holder": "Office manager (TEST)" if i == 0 else "", "medicare_ptan": "N/A", "pecos_access": "N",
             "mal_carrier": "Example Malpractice Co (TEST)", "mal_policy": f"MAL-TEST-{i}", "mal_limits": "1M/3M", "mal_exp": exp,
             "education": "Example University (TEST), 2015", "training": "N/A", "hospitals": "N/A", "gaps": "N/A",
             "existing_enrollments": "None"} for i in range(providers)]},
        "payers": {"selected": {
            "GRAQC" if ca else "MEDICARE-TX": {"name": "Medicare Part B (TEST pick)", "group": "Government", "states": [st], "in_network": "no"},
            "MEDICAID-" + st: {"name": "Medi-Cal" if ca else "Texas Medicaid", "group": "Government", "states": [st], "in_network": "no"},
            "AETNA-TEST": {"name": "Aetna", "group": "Commercial", "states": [st], "in_network": "no"},
            "BCBS-TEST": {"name": "Blue Cross Blue Shield (TEST)", "group": "Commercial", "states": [st], "in_network": "yes"}},
            "other": "Example Health Plan (TEST)", "workers_comp": ""},
    }


def sensitive(owner_uids=OWNER_UIDS, prov_uids=PROV_UIDS):
    """Made-up values: pass format checks only."""
    s = {"business.tin": "12-3456789", "banking.routing": "123456780", "banking.account": "000111222333"}
    for i, u in enumerate(owner_uids):
        s[f"owners.{u}.dob"] = f"198{i}-01-15"
        s[f"owners.{u}.ssn"] = f"123-45-678{i + 1}"
        s[f"owners.{u}.home_street"] = f"{i + 1}00 Fake Home St (TEST)"
    for i, u in enumerate(prov_uids):
        s[f"providers.{u}.dob"] = f"199{i}-02-20"
        s[f"providers.{u}.ssn"] = f"123-45-679{i + 1}"
    return s


def upload_plan(prov_uids=PROV_UIDS, locations=2):
    out = [("ein_letter", ""), ("dba_proof", ""), ("business_license", ""), ("w9", ""), ("gl_coi", ""), ("eft_doc", "")]
    out += [("lease", str(i)) for i in range(locations)]
    for u in prov_uids:
        out += [("provider_cv", u), ("provider_coi", u)]
    return out
