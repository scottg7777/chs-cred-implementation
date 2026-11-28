"""Builds the generic, downloadable templates served at /static/templates/ (no customer data):
  bank_letter_template_eft.docx, bank_letter_template_account_verification.docx, provider_roster_template.xlsx
Dev-only dependency: python-docx (pip install python-docx). Run: .venv/bin/python tools/build_templates.py"""
import os

from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "static", "templates")
os.makedirs(OUT, exist_ok=True)


def letter(fname, title, intro, rows, closing):
    d = Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(11)
    p = d.add_paragraph()
    p.add_run("[PRINT ON BANK LETTERHEAD]").bold = True
    d.add_paragraph("[Bank name]\n[Branch street address]\n[City, State ZIP]\n[Bank phone]")
    d.add_paragraph("Date: [MM/DD/YYYY]")
    d.add_paragraph("To whom it may concern:")
    d.add_heading(title, level=2)
    d.add_paragraph(intro)
    t = d.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for k, v in rows:
        c = t.add_row().cells
        c[0].text, c[1].text = k, v
    d.add_paragraph()
    d.add_paragraph(closing)
    d.add_paragraph("\nSincerely,\n\n\n______________________________\n[Bank officer name]\n[Title]\n[Direct phone] | [Email]")
    n = d.add_paragraph()
    r = n.add_run("Instructions for the practice: ask your bank to put this on its letterhead, fill in every bracketed field, and sign it. "
                  "The account holder name must exactly match your legal business name on your IRS letter (CP575/147C) and W-9. "
                  "Upload the signed letter in your Cred Implementation form. Never email account numbers.")
    r.italic, r.font.size = True, Pt(9)
    d.save(os.path.join(OUT, fname))


ROWS = [("Account holder (legal business name)", "[Exactly as on the IRS CP575 / 147C letter]"), ("Account holder TIN / EIN", "[XX-XXXXXXX]"),
        ("Account type", "[Business checking / savings]"), ("ABA routing number", "[9 digits]"), ("Account number", "[Account number]"),
        ("Account opened", "[MM/DD/YYYY]"), ("Account status", "[Open and in good standing]")]
letter("bank_letter_template_eft.docx", "Electronic funds transfer (EFT) / direct deposit account confirmation",
       "This letter confirms the following business account at our institution, to be used for electronic funds transfer (EFT) payments "
       "from Medicare, Medicaid and commercial health plans:", ROWS,
       "This account can receive ACH credits (CCD+/CTX). Please contact me with any questions about this account.")
letter("bank_letter_template_account_verification.docx", "Bank account verification",
       "At the request of our customer, we verify that the account below is open at our institution in the name shown:", ROWS,
       "This verification is provided for the purpose of payer enrollment and EFT set-up only.")

wb = Workbook()
ws = wb.active
ws.title = "Providers"
cols = ["First name", "Last name", "Credentials (MD, LCSW...)", "Individual NPI", "Specialty", "Taxonomy code", "Email", "Phone",
        "Start date (MM/DD/YYYY)", "License state", "License number", "License expiration", "DEA number", "DEA expiration",
        "Board certified (Y/N/eligible)", "Certifying board", "CAQH ID", "PPS has CAQH access (Y/N)", "Medicare PTAN (or N/A)",
        "Malpractice carrier", "Malpractice policy #", "Malpractice expiration", "Practice location(s)"]
for i, c in enumerate(cols, 1):
    cell = ws.cell(row=1, column=i, value=c)
    cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1D3557")
    ws.column_dimensions[cell.column_letter].width = max(14, len(c) + 2)
ws.freeze_panes = "A2"
dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
ws.add_data_validation(dv)
dv.add("R2:R500")
n = wb.create_sheet("Read me")
for i, line in enumerate(["Provider roster template (Cred Implementation)", "",
                          "Use this when you have more providers than the form allows. One row per provider; add a row per extra state license.",
                          "Do NOT put SSNs, dates of birth or any passwords in this file. Each provider's SSN and DOB are entered in the secure form.",
                          "Upload the completed file in Section 6 (Providers) of your Cred Implementation form."], 1):
    n.cell(row=i, column=1, value=line).font = Font(bold=i == 1, size=13 if i == 1 else 11)
n.column_dimensions["A"].width = 120
wb.save(os.path.join(OUT, "provider_roster_template.xlsx"))
print("templates written to", OUT, sorted(os.listdir(OUT)))
