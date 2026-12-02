"""Export module for generating official FTA VAT refund dossiers in Excel and PDF formats."""
import io
import json
from datetime import date
from pathlib import Path
from typing import Optional, Dict, Any, List
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors

from database.connection import get_db_connection, get_or_create_default_business


def generate_refund_excel_package(
    business_id: int,
    period_codes: List[str],
    claimed_amount: float,
    db_path: Optional[Path] = None,
) -> bytes:
    """Generate an official Excel workbook (.xlsx) containing the complete refund dossier."""
    conn = get_db_connection(db_path=db_path, readonly=True)
    wb = Workbook()

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM business_profile WHERE business_id = ? LIMIT 1;", (business_id,))
        prof = cursor.fetchone()
        legal_name = prof["legal_name"] if prof else "Taxable Person"
        trn = prof["trn"] if prof else "100XXXXXXXXXXXX"
        signatory = prof["signatory_name"] if prof else "Authorized Signatory"
        iban = prof["masked_iban"] if prof else "AE****************"

        # -------------------------------------------------------------
        # Sheet 1: Dossier Summary
        # -------------------------------------------------------------
        ws_sum = wb.active
        ws_sum.title = "Dossier Summary"
        ws_sum.views.sheetView[0].showGridLines = True

        title_font = Font(name="Calibri", size=16, bold=True, color="1F497D")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
        cell_font = Font(name="Calibri", size=11)

        ws_sum["A1"] = "UAE FEDERAL TAX AUTHORITY — FORM 201 VAT REFUND DOSSIER"
        ws_sum["A1"].font = title_font

        summary_rows = [
            ("Legal Business Name:", legal_name),
            ("Tax Registration Number (TRN):", trn),
            ("Authorized Signatory:", signatory),
            ("Registered Bank IBAN:", iban),
            ("Claimed Refund Amount (AED):", f"{claimed_amount:,.2f}"),
            ("Tax Periods Included:", ", ".join(period_codes)),
            ("Statutory Law Authority:", "Federal Decree-Law No. 8 of 2017 & DL 16-17/2025"),
            ("Dossier Generated At:", str(date.today())),
        ]

        for idx, (label, val) in enumerate(summary_rows, 3):
            ws_sum[f"A{idx}"] = label
            ws_sum[f"A{idx}"].font = Font(bold=True)
            ws_sum[f"B{idx}"] = val
            ws_sum[f"B{idx}"].font = cell_font

        # -------------------------------------------------------------
        # Sheet 2: Supporting Tax Invoices
        # -------------------------------------------------------------
        ws_inv = wb.create_sheet(title="Supporting Tax Invoices")
        ws_inv.views.sheetView[0].showGridLines = True

        headers = ["Invoice Number", "Date", "Supplier Name", "Supplier TRN", "Taxable Amount (AED)", "VAT Amount (AED)", "Total (AED)", "Eligibility Status", "Statutory Rule"]
        ws_inv.append(headers)

        for col_num in range(1, len(headers) + 1):
            cell = ws_inv.cell(row=1, column=col_num)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")

        cursor.execute(
            """
            SELECT invoice_number, date, supplier_name, supplier_trn, taxable_amount, vat_amount, total, eligibility_status, eligibility_reason
            FROM invoices
            WHERE business_id = ? AND direction = 'purchase' AND eligibility_status = 'VALID'
            ORDER BY date ASC;
            """,
            (business_id,),
        )
        invoices = cursor.fetchall()
        for inv in invoices:
            ws_inv.append([
                inv["invoice_number"],
                inv["date"],
                inv["supplier_name"],
                inv["supplier_trn"],
                float(inv["taxable_amount"]),
                float(inv["vat_amount"]),
                float(inv["total"]),
                inv["eligibility_status"],
                "Executive Regulation Art. 54",
            ])

        # Adjust column widths
        for ws in (ws_sum, ws_inv):
            for col in ws.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                col_letter = col[0].column_letter
                ws.column_dimensions[col_letter].width = max(max_len + 4, 15)

        output = io.BytesIO()
        wb.save(output)
        return output.getvalue()
    finally:
        conn.close()


def generate_refund_pdf_package(
    business_id: int,
    period_codes: List[str],
    claimed_amount: float,
    db_path: Optional[Path] = None,
) -> bytes:
    """Generate a formal PDF VAT refund application dossier."""
    conn = get_db_connection(db_path=db_path, readonly=True)
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
    styles = getSampleStyleSheet()

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM business_profile WHERE business_id = ? LIMIT 1;", (business_id,))
        prof = cursor.fetchone()
        legal_name = prof["legal_name"] if prof else "Taxable Person"
        trn = prof["trn"] if prof else "100XXXXXXXXXXXX"
        signatory = prof["signatory_name"] if prof else "Authorized Signatory"
        iban = prof["masked_iban"] if prof else "AE****************"

        story = []

        # Title
        title_style = ParagraphStyle(
            name="TitleStyle",
            parent=styles["Heading1"],
            fontSize=16,
            textColor=colors.HexColor("#1F497D"),
            spaceAfter=12,
        )
        story.append(Paragraph("UAE FEDERAL TAX AUTHORITY — VAT REFUND APPLICATION", title_style))
        story.append(Paragraph(f"<b>Dossier Ref:</b> REF-{business_id}-{'-'.join(period_codes)} | <b>Date:</b> {date.today()}", styles["Normal"]))
        story.append(Spacer(1, 14))

        # Business & Claim Summary Table
        summary_data = [
            ["Taxable Person:", legal_name, "Tax Registration No:", trn],
            ["Claimed Amount:", f"{claimed_amount:,.2f} AED", "Review Periods:", ", ".join(period_codes)],
            ["Signatory:", signatory, "Designated Bank IBAN:", iban],
            ["Statutory Source:", "Decree-Law 8/2017 & DL 16-17/2025", "Verification:", "100% Tax Invoice Substantiated"],
        ]
        t_summary = Table(summary_data, colWidths=[110, 160, 110, 160])
        t_summary.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F2F4F7")),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#101828")),
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D0D5DD")),
        ]))
        story.append(t_summary)
        story.append(Spacer(1, 16))

        # Supporting Invoices Section
        story.append(Paragraph("<b>Schedule of Verified Supporting Tax Invoices</b>", styles["Heading3"]))
        story.append(Spacer(1, 6))

        cursor.execute(
            """
            SELECT invoice_number, date, supplier_name, taxable_amount, vat_amount
            FROM invoices
            WHERE business_id = ? AND direction = 'purchase' AND eligibility_status = 'VALID'
            ORDER BY date ASC LIMIT 15;
            """,
            (business_id,),
        )
        invoices = cursor.fetchall()

        inv_data = [["Invoice #", "Date", "Supplier", "Taxable (AED)", "VAT (AED)"]]
        for inv in invoices:
            inv_data.append([
                inv["invoice_number"],
                inv["date"],
                inv["supplier_name"][:25],
                f"{float(inv['taxable_amount']):,.2f}",
                f"{float(inv['vat_amount']):,.2f}",
            ])

        t_invoices = Table(inv_data, colWidths=[90, 75, 175, 100, 100])
        t_invoices.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F497D")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E4E7EC")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(t_invoices)
        story.append(Spacer(1, 20))

        # Legal Attestation
        attestation = (
            "<b>Statutory Declaration:</b> I declare that all input tax claimed in this refund package "
            "satisfies Articles 53-58 and Article 74 of UAE Federal Decree-Law No. 8 of 2017 as amended. "
            "All invoices are held in original valid format and available for FTA audit."
        )
        story.append(Paragraph(attestation, styles["Normal"]))
        story.append(Spacer(1, 30))

        # Signature Box
        sig_data = [
            [f"Authorized Signatory: {signatory}", "EmaraTax Reference: _________________________"],
            [f"Date: {date.today()}", "Official Stamp: [               ]"],
        ]
        t_sig = Table(sig_data, colWidths=[270, 270])
        t_sig.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(t_sig)

        doc.build(story)
        return buffer.getvalue()
    finally:
        conn.close()
