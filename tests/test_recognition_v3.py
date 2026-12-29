"""Recognition v3: looser-but-safe file checks, scored column headers, demo persistence, storage health."""
import pandas as pd
import pytest

from ingest.doc_classifier import classify_text
from ingest.excel_parser import guess_column_mapping


@pytest.mark.parametrize("text", [
    "TAX INVOICE\nSeller TRN: 100-1234-5678-9000-3\nInvoice No 55\nSubtotal AED 9,000\nVAT 5% AED 450\nTotal AED 9,450",
    "TAX INV0ICE\nTRN 100555666777003\nlnvoice No: 88\nSub total 1,000.00\nV.A.T 5% 50.00\nTotal 1,050.00",
    "فاتورة ضريبية\nالرقم الضريبي 100555666777003\nالمجموع الفرعي 1,000.00\nضريبة القيمة المضافة 50.00\nالإجمالي 1,050.00",
])
def test_real_invoices_written_differently_are_accepted(text):
    assert classify_text(text)["type"] == "invoice"


def test_borderline_invoice_asks_for_confirmation_instead_of_rejecting():
    r = classify_text("Invoice\nInvoice No: 77  Date: 03/03/2026\nConsulting 2,000.00\nVAT 5% 100.00\nTotal 2,100.00")
    assert r["type"] == "other" and r["maybe"] == "invoice"


@pytest.mark.parametrize("text", [
    "Lecture 7: Accounting for VAT. An invoice must show the TRN. Output tax and input tax. Homework chapter 4.",
    "Milk 5.00\nBread 3.50\nEggs 12.00",
])
def test_non_vat_text_is_still_rejected_without_a_maybe(text):
    r = classify_text(text)
    assert r["type"] == "other" and not r.get("maybe")


@pytest.mark.parametrize("cols,expect", [
    (["Doc No", "Dated", "Party", "TRN No", "Amount Excl. VAT", "VAT @5%", "Amount Incl. VAT"],
     {"invoice_number": "Doc No", "taxable_amount": "Amount Excl. VAT", "vat_amount": "VAT @5%", "total": "Amount Incl. VAT"}),
    (["Ref", "Date", "Supplier", "Supplier TRN", "Value before VAT", "VAT (AED)", "Total (AED)"],
     {"invoice_number": "Ref", "taxable_amount": "Value before VAT", "vat_amount": "VAT (AED)", "total": "Total (AED)"}),
    (["Tax Invoice No.", "Date of Supply", "Customer Name", "Customer TRN", "Taxable Value", "Output VAT", "Invoice Total"],
     {"invoice_number": "Tax Invoice No.", "date": "Date of Supply", "vat_amount": "Output VAT"}),
])
def test_scored_header_mapping(cols, expect):
    df = pd.DataFrame([["A1", "01/02/2026", "X", "100555666777003", "100", "5", "105"]], columns=cols)
    mapping, _conf, unmapped = guess_column_mapping(columns=cols, df=df)
    for k, v in expect.items():
        assert mapping.get(k) == v, (k, mapping)
    assert mapping.get("supplier_trn") != "Tax Invoice No."
    assert unmapped == []


def test_demo_keeps_uploads_and_deletions(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "up"))
    from database.connection import init_db
    from onboarding.demo_account import ensure_demo_account, reset_demo_data
    from ingest.document_manager import list_cloud_documents, delete_cloud_documents
    db = tmp_path / "demo.db"
    init_db(db_path=db)
    ok, _m, sess = ensure_demo_account(db_path=db)
    assert ok
    biz = sess["business_id"]
    first = list_cloud_documents(biz, db_path=db)
    assert first
    delete_cloud_documents(biz, [first[0]["id"]], db_path=db)
    ensure_demo_account(db_path=db)                       # next visit: the deletion stays
    assert len(list_cloud_documents(biz, db_path=db)) == len(first) - 1
    delete_cloud_documents(biz, [d["id"] for d in list_cloud_documents(biz, db_path=db)], db_path=db)
    ensure_demo_account(db_path=db)                       # even an empty demo is not re-seeded
    assert list_cloud_documents(biz, db_path=db) == []
    reset_demo_data(biz, db_path=db)                      # only the button restores the samples
    assert len(list_cloud_documents(biz, db_path=db)) == len(first)


def test_storage_health_warns_on_render_without_r2(monkeypatch):
    from ingest.storage_interface import storage_health
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    h = storage_health()
    assert not h["db_ok"] and not h["files_ok"]
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    monkeypatch.setenv("STORAGE_BACKEND", "r2")
    for k in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        monkeypatch.setenv(k, "x")
    h = storage_health()
    assert h["db_ok"] and h["files_ok"]


def test_old_uncertain_scan_flags_are_rechecked_field_by_field(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from database.connection import init_db, get_db_connection
    from tools.compute_tools import rebuild_credit_ledger, document_problems
    db = tmp_path / "r.db"
    init_db(db_path=db)
    conn = get_db_connection(db_path=db)
    with conn:
        for num, trn in (("SI-2026-001", "100555666777003"), ("SI-2026-002", "")):
            conn.execute(
                "INSERT INTO invoices (business_id, direction, supplier_name, supplier_trn, invoice_number, date, taxable_amount, "
                "vat_amount, total, currency, description_lines, eligibility_status, eligibility_reason) "
                "VALUES (1, 'purchase', 'Gulf LLC', ?, ?, '2026-02-01', 1000, 50, 1050, 'AED', '[]', 'NEEDS_REVIEW', "
                "'Uncertain OCR scan - awaiting owner confirmation');", (trn, num))
    conn.close()
    rebuild_credit_ledger(business_id=1, db_path=db)
    conn = get_db_connection(db_path=db)
    st = {r["invoice_number"]: (r["eligibility_status"], r["eligibility_reason"])
          for r in conn.execute("SELECT invoice_number, eligibility_status, eligibility_reason FROM invoices").fetchall()}
    conn.close()
    assert st["SI-2026-001"] == ("VALID", None)                       # everything was read correctly
    assert st["SI-2026-002"][0] == "NEEDS_REVIEW" and "TRN" in st["SI-2026-002"][1]
    msgs = [m for v in document_problems(1, db_path=db).values() for m in v["problems"]]
    assert not any("Uncertain OCR" in m for m in msgs)
