"""Separate VAT201 return workpaper and VAT311 refund-support package exports.

These are preparatory workpapers, NOT official FTA forms and NOT EmaraTax submissions.
"""
from __future__ import annotations
import io
from datetime import date
from typing import Optional, List
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from database.connection import get_db_connection
from knowledge.retriever import parse_tax_period_dates


def _rows(conn, sql, params):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _format_sheet(ws):
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="174A5B")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for col in ws.columns:
        letter = col[0].column_letter
        width = min(max(max(len(str(c.value or "")) for c in col) + 2, 13), 34)
        ws.column_dimensions[letter].width = width


def generate_vat201_workpaper(business_id: int, period_code: str,
                              db_path: Optional[str] = None) -> bytes:
    """Export a reconciliation workpaper for one filed/draft VAT201 period."""
    conn = get_db_connection(db_path=db_path, readonly=True)
    wb = Workbook()
    try:
        ws = wb.active
        ws.title = "VAT201 Reconciliation"
        ws.append(["VAT201 RETURN WORKPAPER — NOT AN OFFICIAL FTA FORM"])
        ws.append(["Business ID", business_id])
        ws.append(["Tax period", period_code])
        ws.append(["Generated", date.today().isoformat()])
        ws.append([])
        ws.append(["Period", "Output VAT (AED)", "Input VAT (AED)", "Net VAT (AED)", "Filing date"])
        returns = _rows(conn,
            "SELECT period, output_tax, input_tax, net_payable_refundable, filing_date "
            "FROM vat_returns WHERE business_id = ? AND period = ? ORDER BY id DESC",
            (business_id, period_code))
        for r in returns:
            ws.append([r.get("period"), r.get("output_tax"), r.get("input_tax"),
                       r.get("net_payable_refundable"), r.get("filing_date")])
        inv_ws = wb.create_sheet("Invoice Support")
        inv_ws.append(["Invoice", "Date", "Direction", "Supplier / Customer", "TRN",
                       "Taxable amount AED", "VAT AED", "Total AED", "Eligibility", "Reason"])
        period_start, period_end = parse_tax_period_dates(period_code)
        if period_start and period_end:
            invoices = _rows(conn,
                "SELECT invoice_number, date, direction, supplier_name, supplier_trn, taxable_amount, "
                "vat_amount, total, eligibility_status, eligibility_reason FROM invoices "
                "WHERE business_id = ? AND date >= ? AND date <= ? ORDER BY date",
                (business_id, period_start, period_end))
        else:
            invoices = []
        for r in invoices:
            inv_ws.append([r.get("invoice_number"), r.get("date"), r.get("direction"),
                           r.get("supplier_name"), r.get("supplier_trn"), r.get("taxable_amount"),
                           r.get("vat_amount"), r.get("total"), r.get("eligibility_status"),
                           r.get("eligibility_reason")])
        ledger_ws = wb.create_sheet("Ledger Support")
        ledger_ws.append(["Date", "Account code", "Account name", "Description", "Debit AED", "Credit AED"])
        ledgers = _rows(conn,
            "SELECT entry_date, account_code, account_name, description, debit_aed, credit_aed "
            "FROM ledger_entries WHERE business_id = ? ORDER BY entry_date", (business_id,))
        for r in ledgers:
            ledger_ws.append([r.get("entry_date"), r.get("account_code"), r.get("account_name"),
                              r.get("description"), r.get("debit_aed"), r.get("credit_aed")])
        for sheet in wb.worksheets:
            _format_sheet(sheet)
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    finally:
        conn.close()


def generate_vat311_support_package(business_id: int, period_codes: List[str],
                                    claimed_amount: float, db_path: Optional[str] = None) -> bytes:
    """Export a VAT311 evidence checklist and credit summary workpaper."""
    conn = get_db_connection(db_path=db_path, readonly=True)
    wb = Workbook()
    try:
        prof = conn.execute("SELECT * FROM business_profile WHERE business_id = ? LIMIT 1",
                            (business_id,)).fetchone()
        ws = wb.active
        ws.title = "VAT311 Claim Summary"
        ws.append(["VAT311 REFUND SUPPORT PACKAGE — NOT AN OFFICIAL FTA FORM"])
        ws.append(["Business", prof["legal_name"] if prof else ""])
        ws.append(["TRN", prof["trn"] if prof else ""])
        ws.append(["Tax periods", ", ".join(period_codes)])
        ws.append(["Proposed refund amount AED", round(float(claimed_amount), 2)])
        ws.append(["Prepared", date.today().isoformat()])
        ws.append([])
        ws.append(["Required supporting evidence", "Status / notes"])
        for item in [
            "Filed VAT201 return(s) establishing net refundable position",
            "Output tax report for selected tax periods",
            "Input tax report for selected tax periods",
            "Tax invoices supporting recoverable input tax",
            "Supporting documents for adjustments / imports / reverse charge, where relevant",
            "Bank IBAN evidence if required by the FTA",
            "Reconciliation of credit balance and prior refunds / offsets",
            "Human review of blocked, mixed-use, or uncertain expenses",
        ]:
            ws.append([item, "Confirm before EmaraTax submission"])
        credit_ws = wb.create_sheet("Credit Period Breakdown")
        credit_ws.append(["Tax period", "Period end", "Output VAT AED", "Verified input VAT AED",
                          "Net excess AED", "Expiry date", "Status", "Refund already claimed AED"])
        if period_codes:
            placeholders = ",".join("?" for _ in period_codes)
            credits = _rows(conn,
                "SELECT period_code, period_end_date, output_tax_aed, verified_input_tax_aed, "
                "net_excess_aed, expiry_date, status, claimed_refund_amount_aed FROM credit_ledger "
                "WHERE business_id = ? AND period_code IN (" + placeholders + ") ORDER BY period_end_date",
                [business_id] + list(period_codes))
            for r in credits:
                credit_ws.append([r.get("period_code"), r.get("period_end_date"), r.get("output_tax_aed"),
                                  r.get("verified_input_tax_aed"), r.get("net_excess_aed"), r.get("expiry_date"),
                                  r.get("status"), r.get("claimed_refund_amount_aed")])
        inv_ws = wb.create_sheet("Eligible Purchase Invoices")
        inv_ws.append(["Invoice", "Date", "Supplier", "Supplier TRN", "Taxable AED", "Input VAT AED", "Eligibility"])
        ranges = [parse_tax_period_dates(code) for code in period_codes]
        ranges = [(start, end) for start, end in ranges if start and end]
        if ranges:
            date_clauses = " OR ".join("(date >= ? AND date <= ?)" for _ in ranges)
            date_params = [value for pair in ranges for value in pair]
            invoices = _rows(conn,
                "SELECT invoice_number, date, supplier_name, supplier_trn, taxable_amount, vat_amount, "
                "eligibility_status FROM invoices WHERE business_id = ? AND direction='purchase' "
                "AND eligibility_status='VALID' AND (" + date_clauses + ") ORDER BY date",
                [business_id] + date_params)
        else:
            invoices = []
        for r in invoices:
            inv_ws.append([r.get("invoice_number"), r.get("date"), r.get("supplier_name"),
                           r.get("supplier_trn"), r.get("taxable_amount"), r.get("vat_amount"),
                           r.get("eligibility_status")])
        for sheet in wb.worksheets:
            _format_sheet(sheet)
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
    finally:
        conn.close()
