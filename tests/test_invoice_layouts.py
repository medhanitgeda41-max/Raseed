"""Invoice layouts that broke or could break the reader, and the AI second-reader safety rules."""
import io

import pytest
from reportlab.lib.pagesizes import A4
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table
from reportlab.lib.styles import getSampleStyleSheet

from ingest.doc_classifier import document_text
from ingest.invoice_reader import read_invoice

SS = getSampleStyleSheet()


def _pdf(parts):
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4).build(parts)
    return document_text(buf.getvalue(), "x.pdf")["text"]


def P(x):
    return Paragraph(x, SS["Normal"])


def test_user_invoice_with_vat_column_header():
    # 'VAT 5% (AED)' column header: the next line's last number is the ROW TOTAL, not the VAT
    text = _pdf([Paragraph("TAX INVOICE", SS["Title"]), P("Invoice Number: PI-2026-001"), P("Invoice Date: 2026-07-05"),
                 P("Supplier: Desert Office Supplies LLC | TRN: 100100000000001"),
                 P("Customer: Desert Horizon Trading LLC | TRN: 100555000000003"),
                 Table([["Description", "Amount (AED)", "VAT 5% (AED)", "Total (AED)"],
                        ["Commercial office workstations", "10000.00", "500.00", "10500.00"]]),
                 P("Subtotal: AED 10000.00"), P("VAT (5%): AED 500.00"), P("Total: AED 10500.00")])
    r = read_invoice(text, "x.pdf", own_trn="100555000000003")
    assert (r["invoice_number"], r["date"], r["taxable_amount"], r["vat_amount"], r["total"]) == \
        ("PI-2026-001", "2026-07-05", 10000.0, 500.0, 10500.0)
    assert r["amounts_agree"] and r["notes"] == []


def test_many_line_items_use_the_invoice_totals():
    text = _pdf([Paragraph("TAX INVOICE", SS["Title"]), P("Sharjah Office Mart LLC TRN 100500600700003"),
                 P("Invoice No.: SOM-7781 Date: 21/06/2026"),
                 Table([["Item", "Amount", "VAT", "Total"], ["Chairs", "2,000.00", "100.00", "2,100.00"],
                        ["Desks", "6,000.00", "300.00", "6,300.00"]]),
                 P("Subtotal: 8,000.00"), P("VAT 5%: 400.00"), P("Total: 8,400.00")])
    r = read_invoice(text, "x.pdf")
    assert (r["taxable_amount"], r["vat_amount"], r["total"]) == (8000.0, 400.0, 8400.0)


def test_part_paid_balance_is_not_the_total():
    text = _pdf([Paragraph("TAX INVOICE", SS["Title"]), P("Invoice No: AC-310 Date: 2026-07-15"),
                 P("Subtotal: AED 6,000.00"), P("VAT (5%): AED 300.00"), P("Invoice Total: AED 6,300.00"),
                 P("Paid: AED 3,000.00"), P("Balance due: AED 3,300.00")])
    r = read_invoice(text, "x.pdf")
    assert r["total"] == 6300.0 and r["vat_amount"] == 300.0


def test_ocr_confusions_in_labels_and_codes():
    r = read_invoice("lnvoiceNumber:Pl-2026-001\nInvoiceDate:2026-07-05\nSubtotal:AED10000.00\nVAT(5%):AED500.00\n"
                     "Total:AED10500.00", "x.jpg")
    assert (r["invoice_number"], r["date"], r["vat_amount"], r["total"]) == ("PI-2026-001", "2026-07-05", 500.0, 10500.0)


def test_mismatched_amounts_are_flagged_not_invented():
    from ingest.extractor import deterministic_fallback_parse
    d = deterministic_fallback_parse("TAX INVOICE\nInvoice No: X-1\nDate 2026-01-02\nSubtotal 1,000.00\nVAT 70.00\nTotal 1,300.00")
    assert d["total"] == 1300.0                        # the printed total is kept, never 'fixed'
    assert d["eligibility_status"] == "NEEDS_REVIEW"


def test_ai_second_reader_only_accepts_checked_answers():
    from llm_client import LLMResponse, set_mock_llm
    from ingest.ai_invoice_reader import ai_read_invoice
    text = "Invoice\nRef A-77\nGoods 2,000.00\nTax 100.00\nGross 2,100.00"
    try:
        set_mock_llm(lambda m, t: LLMResponse(content='{"invoice_number":"A-77","net":2000,"vat":100,"total":2100}', provider="groq"))
        assert ai_read_invoice(text)["total"] == 2100.0
        set_mock_llm(lambda m, t: LLMResponse(content='{"invoice_number":"A-77","net":3000,"vat":150,"total":3150}', provider="groq"))
        assert ai_read_invoice(text) is None           # numbers not on the invoice
        set_mock_llm(lambda m, t: LLMResponse(content='{"net":2000,"vat":300,"total":2300}', provider="groq"))
        assert ai_read_invoice(text) is None           # maths doesn't work
        assert ai_read_invoice(text, local_ai_only=True) is None
    finally:
        set_mock_llm(None)
