"""Raseed web application: FastAPI backend + React frontend (no Streamlit)."""
from __future__ import annotations

import json
import os
import io
import re
import zipfile
from datetime import date
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from database.connection import init_db
from database.request_cache import begin_request, end_request
from auth.company_auth import authenticate_user, register_company_account, log_user_logout, check_session_timeout
from tools.read_tools import (
    get_business_profile, get_credit_ledger, get_deadlines, get_invoices,
    get_refund_status, get_staged_actions, get_vat_returns, list_documents,
)
from agent.chat_agent import execute_chat_turn
from ingest.file_storage import save_uploaded_file
from tools.write_gateway import execute_approved_action, reject_staged_action
from tools.compliance_packages import generate_vat201_workpaper, generate_vat311_support_package

app = FastAPI(title="Raseed API", version="2.0.0")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET", "CHANGE_THIS_SESSION_SECRET_BEFORE_PRODUCTION"),
    same_site="lax",
    https_only=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    max_age=60 * 60 * 8,
)


@app.middleware("http")
async def request_cache_middleware(request: Request, call_next):
    begin_request()
    try:
        return await call_next(request)
    finally:
        end_request()


@app.on_event("startup")
def startup() -> None:
    init_db()


def _session(request: Request) -> dict[str, Any]:
    data = request.session.get("user")
    if not data:
        raise HTTPException(status_code=401, detail="Please sign in to continue.")
    if check_session_timeout(data.get("last_activity_time")):
        request.session.clear()
        raise HTTPException(status_code=401, detail="Your session expired. Please sign in again.")
    data["last_activity_time"] = datetime.now().isoformat()
    request.session["user"] = data
    return data


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class LoginBody(BaseModel):
    email: str
    password: str


class RegisterBody(BaseModel):
    company_name: str
    trn: str
    owner_name: str
    email: str
    password: str
    signup_code: Optional[str] = None


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    history: list[dict[str, Any]] = Field(default_factory=list)


class DecisionBody(BaseModel):
    note: str = ""


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "raseed-api"}


@app.get("/api/ai/status")
def ai_status():
    from config.settings import settings
    configured = bool(settings.groq_api_key or settings.gemini_api_key)
    return {"configured": configured, "mode": settings.llm_mode, "provider": "cloud LLM" if configured else "not configured"}


@app.get("/api/auth/me")
def me(request: Request):
    user = request.session.get("user")
    return {"authenticated": bool(user), "user": user}


@app.post("/api/auth/demo")
def demo_login(request: Request):
    """Open the shared, pre-populated demo workspace for visitors and judges."""
    try:
        from onboarding.demo_account import ensure_demo_account
        ok, message, session_data = ensure_demo_account()
    except Exception as exc:
        # Keep internal details out of the public response; details remain in Render logs.
        import logging
        logging.getLogger(__name__).exception("Could not initialise the Raseed demo account")
        raise HTTPException(status_code=503, detail="The demo workspace is temporarily unavailable. Please try again shortly.") from exc

    if not ok or not session_data:
        raise HTTPException(status_code=503, detail=message or "The demo workspace could not be opened.")
    request.session.clear()
    request.session["user"] = session_data
    return {"message": "Demo workspace ready.", "user": session_data, "demo": True}


@app.post("/api/auth/login")
def login(body: LoginBody, request: Request):
    ok, message, session_data = authenticate_user(body.email, body.password)
    if not ok:
        if session_data and session_data.get("needs_2fa"):
            raise HTTPException(status_code=403, detail="Two-factor authentication is enabled. The web authenticator flow must be completed before access.")
        raise HTTPException(status_code=401, detail=message)
    request.session["user"] = session_data
    return {"message": message, "user": session_data}


@app.post("/api/auth/register")
def register(body: RegisterBody, request: Request):
    ok, message, session_data = register_company_account(
        company_name=body.company_name, trn=body.trn, owner_name=body.owner_name,
        email=body.email, password=body.password, signup_code=body.signup_code,
    )
    if not ok or not session_data:
        raise HTTPException(status_code=400, detail=message)
    request.session["user"] = session_data
    return {"message": message, "user": session_data}


@app.post("/api/auth/logout")
def logout(request: Request):
    user = request.session.get("user")
    if user:
        try:
            log_user_logout(user["user_id"], user["business_id"])
        except Exception:
            pass
    request.session.clear()
    return {"message": "Signed out."}


@app.get("/api/dashboard")
def dashboard(request: Request):
    user = _session(request)
    bid = int(user["business_id"])
    profile = get_business_profile(business_id=bid) or {}
    refund = get_refund_status(business_id=bid)
    ledger = get_credit_ledger(business_id=bid)
    deadlines = get_deadlines(business_id=bid)
    actions = get_staged_actions(business_id=bid)
    docs = list_documents(business_id=bid)
    returns = get_vat_returns(business_id=bid)
    invoices = get_invoices(business_id=bid)
    return _json_safe({
        "profile": profile,
        "summary": {
            "available_credit_aed": refund.get("total_available_credits_aed", 0),
            "at_risk_credit_aed": refund.get("at_risk_credits_aed", 0),
            "documents": len(docs), "invoices": len(invoices), "vat_returns": len(returns),
            "pending_approvals": sum(1 for a in actions if a.get("status") == "PENDING_APPROVAL"),
        },
        "ledger": ledger, "deadlines": deadlines,
        "pending_actions": [a for a in actions if a.get("status") == "PENDING_APPROVAL"],
        "documents": docs, "vat_returns": returns,
    })


@app.post("/api/chat")
def chat(body: ChatBody, request: Request):
    user = _session(request)
    result = execute_chat_turn(
        user_message=body.message,
        history=body.history,
        business_id=int(user["business_id"]),
        active_role=user.get("role", "OWNER"),
        follow_chat=True,
    )
    return _json_safe(result)


@app.post("/api/documents/upload")
async def upload_documents(request: Request, files: list[UploadFile] = File(...)):
    user = _session(request)
    bid = int(user["business_id"])
    results = []
    from ingest.doc_classifier import classify_document
    from ingest.returns_ledger_parser import (
        parse_vat_returns, save_vat_returns, parse_general_ledger, save_ledger_entries,
    )
    from ingest.excel_parser import parse_excel_register
    from ingest.extractor import extract_invoice_fields
    from ingest.pdf_parser import extract_text_from_pdf
    from tools.compute_tools import invoice_self_check
    from database.connection import get_db_connection
    from scheduler.monitor import run_on_new_upload_check

    for upload in files:
        raw = await upload.read()
        if not raw:
            results.append({"filename": upload.filename, "status": "skipped", "message": "Empty file."})
            continue
        try:
            classified = classify_document(raw, upload.filename or "upload")
            doc_type = classified.get("type", "other")
            if doc_type == "other":
                results.append({"filename": upload.filename, "status": "rejected", "message": "This does not appear to be a supported VAT document."})
                continue
            doc_id, duplicate = save_uploaded_file(
                file_bytes=raw, original_filename=upload.filename or "upload",
                document_type=doc_type, business_id=bid,
                mime_type=upload.content_type or "application/octet-stream",
            )
            if duplicate:
                results.append({"filename": upload.filename, "status": "duplicate", "message": "Already uploaded; not counted twice."})
                continue
            extracted = classified.get("text") or ""
            conn = get_db_connection()
            try:
                if extracted:
                    with conn:
                        conn.execute("UPDATE uploaded_documents SET extracted_text = ? WHERE id = ? AND business_id = ?", (extracted[:20000], doc_id, bid))
            finally:
                conn.close()

            parsed_count = 0
            name = (upload.filename or "").lower()
            if doc_type == "register" and name.endswith((".csv", ".xlsx", ".xls")):
                records, _unmapped = parse_excel_register(file_bytes=raw, filename=upload.filename or "register", business_id=bid)
                conn = get_db_connection()
                try:
                    with conn:
                        for item in records:
                            conn.execute(
                                """INSERT INTO invoices (business_id, document_id, direction, supplier_name, supplier_trn,
                                invoice_number, date, taxable_amount, vat_amount, total, currency, description_lines, eligibility_status)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                (bid, doc_id, item.get("direction", "purchase"), item.get("supplier_name", "Supplier"),
                                 item.get("supplier_trn"), item.get("invoice_number") or f"INV-{doc_id}-{parsed_count}",
                                 item.get("date") or datetime.utcnow().date().isoformat(), float(item.get("taxable_amount", 0)),
                                 float(item.get("vat_amount", 0)), float(item.get("total", 0)), "AED",
                                 json.dumps(item.get("description_lines", [])), "VALID" if item.get("date") else "NEEDS_REVIEW"),
                            )
                            parsed_count += 1
                finally:
                    conn.close()
            elif doc_type == "vat_return":
                parsed_count = save_vat_returns(bid, doc_id, parse_vat_returns(raw, upload.filename or "return"))
            elif doc_type == "ledger":
                parsed_count = save_ledger_entries(bid, doc_id, parse_general_ledger(raw, upload.filename or "ledger"))
            elif doc_type == "invoice":
                text_content = extracted
                if not text_content and name.endswith(".pdf"):
                    text_content = extract_text_from_pdf(raw).get("text", "")
                if text_content:
                    invoice = extract_invoice_fields(text_content, source_document=upload.filename or "invoice", business_id=bid)
                    if invoice:
                        issues = invoice_self_check({
                            "invoice_number": invoice.invoice_number,
                            "date": invoice.date.isoformat() if hasattr(invoice.date, "isoformat") else str(invoice.date),
                            "supplier_name": invoice.supplier_name, "supplier_trn": invoice.supplier_trn,
                            "direction": invoice.direction, "taxable_amount": invoice.taxable_amount,
                            "vat_amount": invoice.vat_amount, "total": invoice.total,
                        })
                        status = "NEEDS_REVIEW" if issues else invoice.eligibility_status
                        conn = get_db_connection()
                        try:
                            with conn:
                                conn.execute(
                                    """INSERT INTO invoices (business_id, document_id, direction, supplier_name, supplier_trn,
                                    invoice_number, date, taxable_amount, vat_amount, total, currency, description_lines,
                                    eligibility_status, eligibility_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                    (bid, doc_id, invoice.direction, invoice.supplier_name, invoice.supplier_trn,
                                     invoice.invoice_number, str(invoice.date), invoice.taxable_amount, invoice.vat_amount,
                                     invoice.total, "AED", json.dumps(invoice.description_lines or []), status,
                                     "; ".join(issues) if issues else invoice.eligibility_reason),
                                )
                            parsed_count = 1
                        finally:
                            conn.close()
            run_on_new_upload_check(business_id=bid, document_id=doc_id)
            results.append({"filename": upload.filename, "status": "processed", "document_type": doc_type,
                            "records_read": parsed_count, "message": "Stored and passed to the reconciliation workflow."})
        except Exception as exc:
            results.append({"filename": upload.filename, "status": "error", "message": str(exc)[:400]})
    return {"results": results}


@app.delete("/api/documents/{document_id}")
def delete_document(document_id: int, request: Request):
    """Delete a document and all rows derived from it, scoped to the signed-in business."""
    user = _session(request)
    bid = int(user["business_id"])
    from database.connection import get_db_connection
    from ingest.storage_interface import get_storage_backend
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT storage_path, original_filename FROM uploaded_documents WHERE id = ? AND business_id = ?",
            (document_id, bid),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Document not found.")
        storage_path = row["storage_path"]
        with conn:
            # Remove derived records first so no orphaned accounting data remains.
            for table in ("invoices", "ledger_entries", "vat_returns", "parked_rows"):
                conn.execute(f"DELETE FROM {table} WHERE document_id = ? AND business_id = ?", (document_id, bid))
            conn.execute("DELETE FROM uploaded_documents WHERE id = ? AND business_id = ?", (document_id, bid))
            conn.execute(
                "INSERT INTO audit_events (business_id, actor, event_type, details_json) VALUES (?, 'USER', 'DOCUMENT_DELETED', ?)",
                (bid, json.dumps({"document_id": document_id, "filename": row["original_filename"]})),
            )
        try:
            get_storage_backend().delete_file(storage_path)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Stored file cleanup failed for document %s", document_id)
        return {"deleted": True, "document_id": document_id}
    finally:
        conn.close()


@app.post("/api/actions/{action_id}/approve")
def approve_action(action_id: int, body: DecisionBody, request: Request):
    user = _session(request)
    ok, message = execute_approved_action(
        action_id=action_id, approver_note=body.note, approver_role=user.get("role", "OWNER"),
        approver_user_id=user.get("user_id"), business_id=int(user["business_id"]),
    )
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"message": message}


@app.post("/api/actions/{action_id}/reject")
def reject_action(action_id: int, body: DecisionBody, request: Request):
    user = _session(request)
    ok, message = reject_staged_action(action_id, body.note, business_id=int(user["business_id"]))
    if not ok:
        raise HTTPException(status_code=400, detail=message)
    return {"message": message}


@app.get("/api/packages/vat201/{period_code}")
def vat201_package(period_code: str, request: Request):
    user = _session(request)
    content = generate_vat201_workpaper(int(user["business_id"]), period_code)
    return StreamingResponse(iter([content]), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="Raseed_VAT201_{period_code}.xlsx"'})


@app.get("/api/packages/vat311")
def vat311_package(request: Request, periods: str):
    user = _session(request)
    codes = [p.strip() for p in periods.split(",") if p.strip()]
    if not codes:
        raise HTTPException(status_code=400, detail="Choose at least one tax period.")
    ledger = get_credit_ledger(business_id=int(user["business_id"]))
    amount = sum(float(row.get("net_excess_aed") or 0) for row in ledger if row.get("period_code") in codes and row.get("status") not in ("EXPIRED", "CLAIMED"))
    content = generate_vat311_support_package(int(user["business_id"]), codes, amount)
    return StreamingResponse(iter([content]), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": 'attachment; filename="Raseed_VAT311_Support_Package.xlsx"'})


@app.get("/api/packages/vat311/summary.pdf")
def vat311_summary_pdf(request: Request, periods: str):
    """Create a printable preparation summary; the actual VAT311 is completed in EmaraTax."""
    user = _session(request)
    codes = [p.strip() for p in periods.split(",") if p.strip()]
    if not codes:
        raise HTTPException(status_code=400, detail="Choose at least one tax period.")
    bid = int(user["business_id"])
    ledger = get_credit_ledger(business_id=bid)
    rows = [r for r in ledger if r.get("period_code") in codes and r.get("status") not in ("EXPIRED", "CLAIMED")]
    amount = sum(float(r.get("net_excess_aed") or 0) for r in rows)
    from io import BytesIO
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        from reportlab.lib import colors
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="PDF generation dependency is unavailable.") from exc
    buf = BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=18*mm, leftMargin=18*mm, topMargin=18*mm, bottomMargin=18*mm)
    styles = getSampleStyleSheet(); story = [Paragraph("Raseed — VAT311 Refund Preparation Summary", styles["Title"]), Spacer(1, 8)]
    story.append(Paragraph("VAT311 REFUND APPLICATION DETAILS", styles["Heading2"]))
    story.append(Paragraph("Use this summary to complete the VAT311 refund request in EmaraTax. Raseed does not submit the application or access your EmaraTax account.", styles["BodyText"]))
    story.append(Spacer(1, 12))
    profile = get_business_profile(business_id=bid) or {}
    story.append(Paragraph(f"Business: {profile.get('legal_name') or profile.get('company_name') or user.get('company_name') or 'Not recorded'}", styles["BodyText"]))
    story.append(Paragraph(f"TRN: {profile.get('trn') or 'Confirm in EmaraTax'}", styles["BodyText"]))
    story.append(Paragraph(f"Selected tax periods: {', '.join(codes)}", styles["BodyText"]))
    story.append(Paragraph(f"Indicative credit total: AED {amount:,.2f}", styles["Heading2"]))
    data = [["Tax period", "Credit (AED)", "Ledger status", "Expiry date"]]
    data += [[str(r.get("period_code", "")), f"{float(r.get('net_excess_aed') or 0):,.2f}", str(r.get("status", "")), str(r.get("expiry_date", ""))] for r in rows]
    tbl = Table(data, repeatRows=1, colWidths=[35*mm, 35*mm, 35*mm, 45*mm]); tbl.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor('#173b3b')), ("TEXTCOLOR",(0,0),(-1,0),colors.white), ("GRID",(0,0),(-1,-1),0.4,colors.grey), ("PADDING",(0,0),(-1,-1),7)])); story += [Spacer(1,10), tbl, Spacer(1,14)]
    story.append(Paragraph("Before submission", styles["Heading2"]))
    for item in ["Confirm that the relevant VAT201 returns have been submitted and show a refundable balance.", "Reconcile the requested amount to your FTA account and accounting records.", "Prepare the output and input tax report, tax invoices and supporting documents required by the FTA.", "Confirm bank account and IBAN details in your EmaraTax profile.", "Log in to EmaraTax → VAT → VAT311, complete the online refund request, attach evidence and submit."]:
        story.append(Paragraph("• " + item, styles["BodyText"]))
    story.append(Spacer(1,10)); story.append(Paragraph("This document is a working summary only. It is not a filed claim, official FTA form, tax opinion or confirmation of eligibility. Amounts require taxpayer review.", styles["Italic"]))
    doc.build(story); return Response(buf.getvalue(), media_type="application/pdf", headers={"Content-Disposition":"attachment; filename=Raseed_VAT311_Preparation_Summary.pdf"})


@app.get("/api/packages/vat311/download.zip")
def vat311_download_zip(request: Request, periods: str):
    """Build one review ZIP with VAT311 workpapers and available original evidence."""
    user = _session(request)
    codes = list(dict.fromkeys(p.strip() for p in periods.split(",") if p.strip()))
    if not codes:
        raise HTTPException(status_code=400, detail="Choose at least one tax period.")
    bid = int(user["business_id"])
    ledger = get_credit_ledger(business_id=bid)
    selected = [r for r in ledger if r.get("period_code") in codes and r.get("status") not in ("EXPIRED", "CLAIMED")]
    if not selected:
        raise HTTPException(status_code=400, detail="The selected periods have no available credit balance.")
    amount = sum(float(r.get("net_excess_aed") or 0) for r in selected)
    xlsx = generate_vat311_support_package(bid, codes, amount)

    # Create a printable application-details sheet. The official VAT311 request is
    # completed by the taxpayer in EmaraTax; this document contains the prepared data.
    from io import BytesIO
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    profile = get_business_profile(business_id=bid) or {}
    pdf_buf = BytesIO()
    doc = SimpleDocTemplate(pdf_buf, pagesize=A4, rightMargin=16*mm, leftMargin=16*mm, topMargin=16*mm, bottomMargin=16*mm)
    styles = getSampleStyleSheet()
    story = [Paragraph("VAT311 Refund Application Details", styles["Title"]), Spacer(1, 8),
             Paragraph("Prepared from the records currently available in this Raseed workspace. Review every field and supporting document before using these details in EmaraTax.", styles["BodyText"]), Spacer(1, 12)]
    fields = [["Application detail", "Prepared value"], ["Taxable person", str(profile.get("legal_name") or user.get("company_name") or "Not recorded")],
              ["Tax Registration Number", str(profile.get("trn") or "Not recorded")], ["Tax periods", ", ".join(codes)],
              ["Proposed refund amount", f"AED {amount:,.2f}"], ["Preparation date", date.today().isoformat()],
              ["Bank account / IBAN", str(profile.get("masked_iban") or "Confirm and enter in EmaraTax")]]
    table = Table(fields, colWidths=[52*mm, 112*mm], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#174A5B")), ("TEXTCOLOR",(0,0),(-1,0),colors.white), ("GRID",(0,0),(-1,-1),0.4,colors.grey), ("VALIGN",(0,0),(-1,-1),"TOP"), ("PADDING",(0,0),(-1,-1),7)]))
    story += [table, Spacer(1, 14), Paragraph("Review checklist", styles["Heading2"])]
    for item in ["Confirm the selected VAT201 returns were filed and the credit appears in your FTA account.", "Reconcile the proposed amount against the FTA account and accounting records.", "Check the attached input/output VAT schedules and each supporting tax invoice.", "Add any case-specific evidence requested by the FTA.", "Complete and submit the official VAT311 request through EmaraTax after review."]:
        story.append(Paragraph("• " + item, styles["BodyText"]))
    story += [Spacer(1, 10), Paragraph("This is a prepared application-details document and supporting workpaper, not an EmaraTax submission receipt. Values marked as not recorded require taxpayer completion.", styles["Italic"])]
    doc.build(story)

    # Attach all stored business documents as evidence. The storage backend supports
    # local and Cloudflare R2, and tenant ownership is checked by read_stored_document.
    from database.connection import get_db_connection
    from ingest.file_storage import read_stored_document
    conn = get_db_connection(readonly=True)
    try:
        docs = [dict(r) for r in conn.execute("SELECT id, original_filename, storage_path, document_type FROM uploaded_documents WHERE business_id = ? ORDER BY id", (bid,)).fetchall()]
    finally:
        conn.close()
    package = io.BytesIO()
    included, missing = [], []
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("01_VAT311_Application/VAT311_Application_Details.pdf", pdf_buf.getvalue())
        zf.writestr("02_Schedules/VAT311_Supporting_Schedules.xlsx", xlsx)
        for item in docs:
            try:
                raw = read_stored_document(item["storage_path"], business_id=bid, actor="PACKAGE_EXPORT")
                safe = re.sub(r"[^A-Za-z0-9._-]+", "_", item["original_filename"] or f"document_{item['id']}")
                folder = (item.get("document_type") or "other").replace("/", "_")
                zf.writestr(f"03_Original_Evidence/{folder}/{item['id']}_{safe}", raw)
                included.append({"file": safe, "type": folder, "document_id": item["id"]})
            except Exception as exc:
                missing.append({"document_id": item["id"], "filename": item.get("original_filename"), "reason": str(exc)[:180]})
        manifest = ["Raseed VAT311 refund package", f"Business ID: {bid}", f"Periods: {', '.join(codes)}", f"Proposed amount: AED {amount:,.2f}", "", "Included original evidence:"]
        manifest += [f"- {x['file']} ({x['type']})" for x in included] or ["- No original evidence files were available."]
        manifest += ["", "Evidence files not copied:"] + ([f"- {x['filename']}: {x['reason']}" for x in missing] or ["- None"])
        manifest += ["", "Review all figures and evidence. The official VAT311 application is completed and submitted by the taxpayer in EmaraTax."]
        zf.writestr("00_READ_ME/Package_Index.txt", "\n".join(manifest))
    return Response(package.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="Raseed_VAT311_Refund_Package.zip"'})


# Serve the compiled React site from the same origin when the frontend has been built.
frontend_dist = Path(__file__).parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
else:
    @app.get("/")
    def root():
        return JSONResponse({"service": "Raseed API", "message": "Build frontend/ to serve the website.", "docs": "/docs"})
