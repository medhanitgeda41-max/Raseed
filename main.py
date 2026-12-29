"""Raseed web application: FastAPI backend + React frontend (no Streamlit)."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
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


# Serve the compiled React site from the same origin when the frontend has been built.
frontend_dist = Path(__file__).parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
else:
    @app.get("/")
    def root():
        return JSONResponse({"service": "Raseed API", "message": "Build frontend/ to serve the website.", "docs": "/docs"})
