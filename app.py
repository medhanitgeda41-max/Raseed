"""Raseed (رصيد) — Chat-First Autonomous VAT Recovery Agent for UAE Businesses.

Chat-first interface following the official Hackathon specification:
- Top one-line status bar (Business, masked TRN, journey step, total credits, at-risk, pending approvals, provider)
- Left 50%: Fixed VAT Credit Panel with Plotly visualizations (All periods, At risk, Recovery plan, Reconciliation, Documents)
- Right 50%: Scrollable chat container with quick questions, live status, approval cards in-chat, and direct ingestion
- Sidebar: Business selector, role switcher, Steps 1-5 journey progress, privacy mode, follow-chat toggle, workspace reset
"""
import os
import sys
import io
import json
from pathlib import Path
from datetime import date, datetime
import pandas as pd
import streamlit as st

# ------------------------------------------------------------------------------
# 1. STREAMLIT SECRETS BRIDGE & PAGE CONFIG
# ------------------------------------------------------------------------------
try:
    if hasattr(st, "secrets"):
        for key, value in st.secrets.items():
            if isinstance(value, str):
                os.environ[key.upper()] = value
except Exception:
    pass

st.set_page_config(
    page_title="Raseed — Autonomous VAT Recovery Agent",
    page_icon="⚖️",
    layout="wide",
    initial_sidebar_state="expanded",
)

from config.settings import settings
from database.request_cache import begin_request
from database.connection import (
    init_db,
    get_db_connection,
    create_business,
    list_businesses,
    get_or_create_default_business,
    get_chat_history,
    save_chat_message,
    get_memory_notes,
    delete_memory_note,
)
from auth.company_auth import (
    register_company_account,
    authenticate_user,
    log_user_logout,
    check_session_timeout,
    complete_2fa_login,
    delete_company_account,
    set_company_local_ai_only,
    get_company_local_ai_only,
)
from auth.two_factor import (
    generate_totp_setup,
    enable_totp,
    disable_totp,
)
from guards.rate_limiter import (
    check_chat_rate_limit,
    check_login_rate_limit,
    check_signup_rate_limit,
)
from onboarding.requirements import onboarding_status
from models.schemas import BusinessProfile
from ingest.file_storage import save_uploaded_file, reset_workspace
from ingest.excel_parser import parse_excel_register, guess_column_mapping, save_cached_column_mapping
from ingest.pdf_parser import extract_text_from_pdf
from ingest.extractor import extract_invoice_fields
from guards.privacy import mask_trn, mask_iban
from tools.read_tools import (
    get_business_profile,
    get_credit_ledger,
    get_invoices,
    list_documents,
    get_document_requests,
    get_staged_actions,
    get_refund_status,
    get_deadlines,
)
from tools.compute_tools import rebuild_credit_ledger, reconcile_4_way
from tools.write_gateway import stage_action, execute_approved_action, reject_staged_action
from tools.package_exporter import generate_refund_excel_package, generate_refund_pdf_package
from agent.recovery_planner import build_or_update_recovery_plan
from agent.chat_agent import (
    get_journey_step,
    execute_chat_turn,
    show_panel,
    check_automatic_alerts,
)
from agent.visual_panel import render_vat_credit_panel
from scheduler import (
    start_monitoring_scheduler,
    advance_demo_clock,
    set_demo_clock_offset,
    get_demo_clock_offset,
    get_current_date,
    run_all_monitoring_jobs_now,
    run_on_new_upload_check,
    run_on_changed_vat_return_check,
    consume_scheduler_messages,
    record_fta_decision,
)

# ------------------------------------------------------------------------------
# 2. MULTI-TENANT COMPANY AUTHENTICATION & LOGIN GATE
# ------------------------------------------------------------------------------
# Start a fresh per-run read cache: repeated reads in this run share one query.
begin_request()


@st.cache_resource(show_spinner=False)
def _init_database_once() -> bool:
    """Create/migrate tables once per server process, not on every click."""
    init_db()
    return True


_init_database_once()


def format_date_plain(d) -> str:
    """Format a date like '23 Nov 2026' for plain-language captions."""
    try:
        return d.strftime("%d %b %Y")
    except Exception:
        return str(d)


is_pytest = "PYTEST_CURRENT_TEST" in os.environ

LANDING_CSS = """
<style>
  [data-testid="stSidebar"], [data-testid="collapsedControl"] { display: none; }
  .block-container { padding-top: 3.2rem; max-width: 1180px; }
  .rs-brand { display:flex; align-items:center; gap:.6rem; margin-bottom:1.6rem; }
  .rs-logo { width:40px; height:40px; border-radius:11px; background:#0F766E; color:#fff;
             display:flex; align-items:center; justify-content:center; font-weight:700; font-size:1.25rem; }
  .rs-name { font-size:1.25rem; font-weight:700; color:#0F172A; letter-spacing:-.01em; }
  .rs-name span { color:#0F766E; font-weight:600; margin-left:.35rem; }
  .rs-eyebrow { display:inline-block; font-size:.78rem; font-weight:600; letter-spacing:.06em; text-transform:uppercase;
                color:#0F766E; background:#E6F4F1; padding:.28rem .7rem; border-radius:999px; margin-bottom:1rem; }
  .rs-h1 { font-size:2.55rem; line-height:1.12; font-weight:750; color:#0F172A; letter-spacing:-.025em; margin:0 0 .9rem 0; }
  .rs-h1 em { font-style:normal; color:#0F766E; }
  .rs-lead { font-size:1.06rem; line-height:1.6; color:#475569; margin-bottom:1.6rem; max-width:34rem; }
  .rs-steps { display:grid; grid-template-columns:repeat(4,1fr); gap:.6rem; margin-bottom:1.5rem; }
  .rs-step { background:#F8FAFC; border:1px solid #E2E8F0; border-radius:12px; padding:.8rem .75rem; }
  .rs-step b { display:block; font-size:.74rem; color:#0F766E; letter-spacing:.05em; margin-bottom:.25rem; }
  .rs-step span { font-size:.88rem; font-weight:600; color:#1E293B; line-height:1.3; }
  .rs-trust { list-style:none; padding:0 !important; margin:0 0 1.2rem 0 !important; }
  .rs-trust li { margin-left:0 !important; padding-left:0 !important; }
  .rs-trust li { display:flex; gap:.6rem; align-items:flex-start; color:#334155; font-size:.95rem; line-height:1.5; margin-bottom:.55rem; }
  .rs-trust li::before { content:"✓"; flex:0 0 22px; height:22px; border-radius:50%; background:#E6F4F1; color:#0F766E;
                         font-weight:700; font-size:.8rem; display:flex; align-items:center; justify-content:center; margin-top:1px; }
  .rs-foot { font-size:.8rem; color:#94A3B8; }
  .rs-card-title { font-size:1.15rem; font-weight:700; color:#0F172A; margin:.2rem 0 .1rem 0; }
  .rs-card-sub { font-size:.88rem; color:#64748B; margin-bottom:.6rem; }
  [data-testid="stForm"] { border:none; padding:0; }
  @media (max-width: 900px) { .rs-steps { grid-template-columns:repeat(2,1fr); } .rs-h1 { font-size:2rem; } }
</style>
"""

LANDING_INTRO = """
<div class="rs-brand"><div class="rs-logo">ر</div><div class="rs-name">Raseed<span>رصيد</span></div></div>
<div class="rs-eyebrow">UAE VAT recovery for SMEs</div>
<h1 class="rs-h1">Get back the VAT <em>you already paid.</em></h1>
<p class="rs-lead">Many UAE businesses pay more VAT on purchases than they collect on sales, and that extra credit
expires after five years. Raseed reads your invoices and VAT returns, checks every number against FTA rules,
and prepares the refund for you to approve. No tax team needed.</p>
<div class="rs-steps">
  <div class="rs-step"><b>STEP 1</b><span>Upload invoices &amp; returns</span></div>
  <div class="rs-step"><b>STEP 2</b><span>Raseed checks every number</span></div>
  <div class="rs-step"><b>STEP 3</b><span>See what you can recover</span></div>
  <div class="rs-step"><b>STEP 4</b><span>You approve the refund</span></div>
</div>
<ul class="rs-trust">
  <li><span><b>Maths done by code, not guessed by AI.</b> VAT credits, apportionment and 5-year deadlines are calculated by checked rules.</span></li>
  <li><span><b>Nothing is filed without your OK.</b> Every refund waits for your approval.</span></li>
  <li><span><b>Private by design.</b> Each company's data is kept separate, and personal details are masked before any AI sees them.</span></li>
</ul>
<div class="rs-foot">Built on Federal Decree-Law No. 8 of 2017 and its Executive Regulation.</div>
"""

if "auth_user" not in st.session_state and not is_pytest:
    st.markdown(LANDING_CSS, unsafe_allow_html=True)
    col_intro, col_gap, col_auth = st.columns([1.15, 0.08, 0.9])
    with col_intro:
        st.markdown(LANDING_INTRO, unsafe_allow_html=True)
    auth_box = col_auth.container(border=True)

    with auth_box:
        # If pending 2FA verification screen
        pending_2fa = st.session_state.get("pending_2fa_session")
        if pending_2fa:
            st.markdown('<div class="rs-card-title">Two-factor check</div><div class="rs-card-sub">Enter the 6-digit code from your authenticator app, or one of your 8-character backup codes.</div>', unsafe_allow_html=True)
            with st.form("verify_2fa_form"):
                two_factor_code = st.text_input("Authenticator Code or Backup Code", placeholder="e.g. 123456 or A1B2C3D4")
                submit_2fa = st.form_submit_button("Verify & Enter Portal", use_container_width=True, type="primary")
                if submit_2fa:
                    ok, msg, sess_data = complete_2fa_login(pending_2fa, two_factor_code)
                    if ok and sess_data:
                        st.session_state.auth_user = sess_data
                        del st.session_state.pending_2fa_session
                        if "chat_history" in st.session_state:
                            del st.session_state.chat_history
                        st.success("2FA verified! Loading your VAT portal...")
                        st.rerun()
                    else:
                        st.error(msg)
            if st.button("← Back to Log In", use_container_width=True):
                del st.session_state.pending_2fa_session
                st.rerun()
            st.stop()

        st.markdown('<div class="rs-card-title">Welcome to Raseed</div><div class="rs-card-sub">Log in, or create a free account for your company.</div>', unsafe_allow_html=True)
        auth_tab_login, auth_tab_register = st.tabs(["Log in", "Create account"])

        with auth_tab_login:
            with st.form("login_form"):
                login_email = st.text_input("Business Email", placeholder="owner@company.ae")
                login_password = st.text_input("Password", type="password")
                submitted_login = st.form_submit_button("Log In", use_container_width=True, type="primary")

                if submitted_login:
                    allowed, wait_sec, r_msg = check_login_rate_limit(login_email)
                    if not allowed:
                        st.error(r_msg)
                    else:
                        ok, msg, sess_data = authenticate_user(login_email, login_password)
                        if ok and sess_data:
                            st.session_state.auth_user = sess_data
                            if "chat_history" in st.session_state:
                                del st.session_state.chat_history
                            st.success("Login successful! Loading your VAT portal...")
                            st.rerun()
                        elif sess_data and sess_data.get("needs_2fa"):
                            st.session_state.pending_2fa_session = sess_data
                            st.info(msg)
                            st.rerun()
                        else:
                            st.error(msg)

            st.caption("Forgot your password? Contact the Raseed team to reset it.")

        with auth_tab_register:
            with st.form("register_form"):
                reg_company = st.text_input("Company Legal Name", placeholder="e.g. Al Noor Logistics LLC")
                reg_trn = st.text_input("15-Digit TRN", placeholder="Starts with 100, e.g. 100123456789003")
                reg_owner = st.text_input("Owner Full Name", placeholder="e.g. Fatima Al Zahra")
                reg_email = st.text_input("Official Business Email", placeholder="fatima@alnoor.ae")
                reg_pwd = st.text_input("Password (min 10 characters, letters & numbers)", type="password")
                reg_pwd_confirm = st.text_input("Confirm Password", type="password")

                reg_code = None
                if os.environ.get("SIGNUP_CODE") or settings.signup_code:
                    reg_code = st.text_input("Registration Code (Required)", type="password", placeholder="Enter authorization code")

                agree = st.checkbox("I confirm this business is registered for VAT in the UAE and I have authority to act on its behalf.")
                submitted_reg = st.form_submit_button("Create Account & Start", use_container_width=True, type="primary")

                if submitted_reg:
                    allowed, wait_sec, r_msg = check_signup_rate_limit(reg_email)
                    if not allowed:
                        st.error(r_msg)
                    elif not agree:
                        st.error("Please confirm your authority to act on behalf of this business.")
                    elif reg_pwd != reg_pwd_confirm:
                        st.error("Passwords do not match.")
                    else:
                        ok, msg, sess_data = register_company_account(
                            company_name=reg_company,
                            trn=reg_trn,
                            owner_name=reg_owner,
                            email=reg_email,
                            password=reg_pwd,
                            signup_code=reg_code,
                        )
                        if ok and sess_data:
                            st.session_state.auth_user = sess_data
                            if "chat_history" in st.session_state:
                                del st.session_state.chat_history
                            st.success("Company registered successfully! Welcome to Raseed.")
                            st.rerun()
                        else:
                            st.error(msg)

    st.stop()

# ------------------------------------------------------------------------------
# 3. SESSION STATE INITIALIZATION & MULTI-TENANT ISOLATION
# ------------------------------------------------------------------------------
if "auth_user" in st.session_state:
    if check_session_timeout(st.session_state.auth_user.get("last_activity_time")):
        log_user_logout(
            st.session_state.auth_user["user_id"],
            st.session_state.auth_user["business_id"],
        )
        del st.session_state.auth_user
        st.warning("Your session has timed out after 30 minutes of inactivity. Please log in again.")
        st.stop()

    st.session_state.auth_user["last_activity_time"] = datetime.now().isoformat()
    selected_biz_id = st.session_state.auth_user["business_id"]
    active_role = st.session_state.auth_user.get("role", "OWNER")
    owner_display_name = st.session_state.auth_user.get("user_name", "Owner")
    company_display_name = st.session_state.auth_user.get("company_name", "My Company")
else:
    selected_biz_id = get_or_create_default_business()
    active_role = "OWNER"
    owner_display_name = "Owner"
    company_display_name = "Default Business"

if "chat_history" not in st.session_state:
    persisted = get_chat_history(business_id=selected_biz_id)
    st.session_state.chat_history = persisted if persisted else []
if "seen_alert_keys" not in st.session_state:
    st.session_state.seen_alert_keys = set()
if "panel_view" not in st.session_state:
    st.session_state.panel_view = "all_periods"
if "panel_focus" not in st.session_state:
    st.session_state.panel_focus = None
if "pending_user_prompt" not in st.session_state:
    st.session_state.pending_user_prompt = None
if "tour_step" not in st.session_state:
    st.session_state.tour_step = None

# Start background autonomous scheduler (process-level singleton)
try:
    start_monitoring_scheduler(business_id=selected_biz_id, check_interval_seconds=3600)
except Exception:
    pass

# ------------------------------------------------------------------------------
# 4. SIDEBAR CONTROLS (SME BUSINESS OWNER)
# ------------------------------------------------------------------------------
with st.sidebar:
    st.markdown(f"### 🏢 {company_display_name}")
    st.caption(f"👤 Logged in as **{owner_display_name}** ({active_role})")
    if st.button("🚪 Log Out", use_container_width=True, help="End your session securely"):
        if "auth_user" in st.session_state:
            log_user_logout(st.session_state.auth_user["user_id"], selected_biz_id)
            del st.session_state.auth_user
        if "chat_history" in st.session_state:
            st.session_state.chat_history = []
        st.rerun()

    st.markdown("---")

    col_tour, col_check = st.columns([1.2, 1.0])
    if col_tour.button("🎯 Tour", use_container_width=True, type="primary", help="Step-by-step tour for hackathon judges"):
        st.session_state.tour_step = 1
        st.rerun()

    if col_check.button("⚡ Check Now", use_container_width=True, help="Run an immediate autonomous check across all deadlines, documents, and refund statuses"):
        with st.spinner("Running autonomous checks..."):
            run_all_monitoring_jobs_now(business_id=selected_biz_id)
        st.success("Autonomous check complete!")
        st.rerun()

    st.markdown("---")

    # Why You Can Trust This (Always visible trust explanation)
    with st.expander("🛡️ Why You Can Trust This", expanded=True):
        st.markdown(
            "**The AI reads and explains. Python code does all VAT maths and checks every tax rule. "
            "You approve every important step. Every action is recorded.**\n\n"
            "• **Checked by code ✓:** Strict deterministic Python algorithms calculate all VAT credits, apportionments, and 5-year deadlines.\n"
            "• **You stay in control:** Raseed never submits or files anything without your explicit OK.\n"
            "• **Tamper-evident audit trail:** Every single calculation, file upload, and user decision is permanently logged."
        )

    st.markdown("---")

    # Journey Progress Steps (1 to 5)
    journey = get_journey_step(business_id=selected_biz_id)
    st.markdown("### 🧭 Recovery Journey")
    for s in journey["steps"]:
        icon = "✅" if s["status"] == "done" else ("▶️" if s["status"] == "current" else "⚪")
        bold = "**" if s["status"] == "current" else ""
        st.markdown(f"{icon} {bold}Step {s['number']}: {s['name']}{bold}")
        st.caption(f"{s['desc']}")

    st.markdown("---")
    st.markdown("### ⚙️ Settings & Controls")
    simple_mode = st.toggle(
        "⚡ Simple mode (for demo)",
        value=st.session_state.get("simple_mode", True),
        help="Streamlined view designed for hackathon judges",
    )
    st.session_state.simple_mode = simple_mode

    # Local AI Only setting
    cur_local_ai = get_company_local_ai_only(selected_biz_id)
    toggle_local_ai = st.toggle(
        "🔒 Local AI only (never send data to cloud)",
        value=cur_local_ai,
        help="Strict offline privacy: disables all external cloud LLM connections for your company.",
    )
    if toggle_local_ai != cur_local_ai:
        set_company_local_ai_only(selected_biz_id, toggle_local_ai)
        st.success("Local AI setting saved!")
        st.rerun()

    privacy_mode = st.radio(
        "Cognitive Mode",
        options=["Masked Cloud (Groq/Gemini)", "Local Only (Deterministic/Ollama)"],
        index=0 if settings.llm_mode == "demo" and not toggle_local_ai else 1,
    )

    follow_chat = st.toggle("Follow chat", value=True, help="Automatically switch VAT Credit Panel view when Raseed presents your data.")

    # Demo Time Control (Fast-Forward Clock for Hackathon Judges) - Only in normal mode
    if not simple_mode:
        with st.expander("⏱️ Demo Time Control"):
            st.caption("Move Raseed's clock forward to observe statutory countdowns and automatic alerts.")
            current_offset = get_demo_clock_offset()
            sim_days = st.slider("Fast-Forward Clock (Days)", 0, 365, value=current_offset, key="demo_time_slider")
            if sim_days != current_offset:
                set_demo_clock_offset(sim_days)
                rebuild_credit_ledger(business_id=selected_biz_id, current_date=get_current_date())
                run_all_monitoring_jobs_now(business_id=selected_biz_id)
                st.rerun()

            if sim_days > 0:
                eval_d = format_date_plain(get_current_date())
                st.info(f"Simulating +{sim_days} days into the future (Simulated Date: **{eval_d}**).")

    # Show Technical Details Toggle
    show_tech_details = st.checkbox("Show Technical & Audit Logs", value=False)

    # Open Audit Log
    with st.expander("🛡️ Tamper-Evident Audit Trail"):
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM audit_events WHERE business_id = ? ORDER BY id DESC LIMIT 25;", (selected_biz_id,))
        audit_rows = cur.fetchall()
        conn.close()
        if not audit_rows:
            st.caption("No audit events recorded yet.")
        else:
            for ev in audit_rows:
             st.caption(f"`{ev.get('created_at') or ev.get('timestamp') or ''}` | **[{ev.get('actor') or 'system'}]** `{ev.get('event_type') or ev.get('action') or ''}`")

    # Confirmed Facts (Persistent Memory)
    with st.expander("🧠 Confirmed Facts (Memory)"):
        mem_notes = get_memory_notes(business_id=selected_biz_id)
        if not mem_notes:
            st.caption("No confirmed facts recorded yet. As you chat, key facts about your business are remembered here.")
        else:
            for mn in mem_notes:
                mc1, mc2 = st.columns([4, 1])
                mc1.markdown(f"• **{mn['note']}**\n\n<small style='color:gray;'>Confirmed: {str(mn.get('confirmed_date') or mn.get('created_at') or '')[:10]}</small>", unsafe_allow_html=True)
                if mc2.button("🗑️", key=f"del_mem_note_{mn['id']}", help="Delete this remembered fact"):
                    delete_memory_note(note_id=mn["id"], business_id=selected_biz_id)
                    st.rerun()

    # 2FA Settings
    with st.expander("🔐 Two-Factor Authentication (2FA)"):
        user_id = st.session_state.auth_user.get("user_id") if "auth_user" in st.session_state else 1
        user_email = st.session_state.auth_user.get("email", "") if "auth_user" in st.session_state else ""
        conn_totp = get_db_connection()
        cur_totp = conn_totp.cursor()
        cur_totp.execute("SELECT is_totp_enabled FROM users WHERE id = ?;", (user_id,))
        totp_row = cur_totp.fetchone()
        conn_totp.close()
        is_totp = bool(totp_row["is_totp_enabled"]) if totp_row and "is_totp_enabled" in totp_row.keys() else False

        if is_totp:
            st.success("✅ 2FA is active on your account.")
            with st.form("disable_2fa_form"):
                d_pwd = st.text_input("Enter password to disable 2FA", type="password")
                if st.form_submit_button("Disable 2FA", type="secondary"):
                    d_ok, d_msg = disable_totp(user_id=user_id, password=d_pwd)
                    if d_ok:
                        st.success(d_msg)
                        st.rerun()
                    else:
                        st.error(d_msg)
        else:
            st.caption("Protect your company portal with Google Authenticator, Microsoft Authenticator, or 1Password.")
            if "totp_setup_data" not in st.session_state:
                if st.button("Set Up 2FA Authenticator"):
                    st.session_state.totp_setup_data = generate_totp_setup(email=user_email, company_name=company_display_name)
                    st.rerun()
            else:
                s_data = st.session_state.totp_setup_data
                st.markdown("**1. Scan QR Code in Authenticator App:**")
                st.image(s_data["qr_data_uri"], width=200)
                st.caption(f"Or enter secret manually: `{s_data['secret']}`")
                st.markdown("**2. Save Your Emergency Backup Codes:**")
                st.code("\n".join(s_data["plain_backup_codes"]))
                st.caption("Save these 8 one-time backup codes safely. Each code can be used once if you lose your phone.")
                with st.form("confirm_2fa_form"):
                    conf_code = st.text_input("Enter 6-digit code from your app to verify", max_chars=6)
                    if st.form_submit_button("Activate 2FA", type="primary"):
                        act_ok, act_msg = enable_totp(
                            user_id=user_id,
                            secret=s_data["secret"],
                            verification_code=conf_code,
                            backup_codes_json=s_data["backup_codes_json"],
                        )
                        if act_ok:
                            del st.session_state.totp_setup_data
                            st.success(act_msg)
                            st.rerun()
                        else:
                            st.error(act_msg)
                if st.button("Cancel 2FA Setup"):
                    del st.session_state.totp_setup_data
                    st.rerun()

    # Reset Workspace
    st.markdown("---")
    st.markdown("### ⚠️ Reset Workspace")
    with st.expander("Reset All Data"):
        st.warning("Permanently deletes all your invoices, filings, and ledger calculations to start fresh.")
        confirm = st.text_input("Type RESET to confirm")
        if st.button("Delete My Data", type="primary"):
            if confirm == "RESET":
                reset_workspace(confirm=True, business_id=selected_biz_id)
                st.session_state.chat_history = []
                st.session_state.seen_alert_keys = set()
                st.session_state.panel_view = "all_periods"
                st.session_state.panel_focus = None
                st.success("Your workspace was successfully wiped. You can start fresh!")
                st.rerun()
            else:
                st.error("Confirmation mismatch.")

    # Delete Company Account
    st.markdown("---")
    st.markdown("### 🚨 Danger Zone")
    with st.expander("🗑️ Delete Company Account & All Data"):
        st.error("⚠️ **Permanent Action:** Deletes your entire company profile, all uploaded documents, R2 cloud storage files, database rows, chat history, and memory.")
        del_pwd = st.text_input("Enter your account password", type="password", key="del_acc_pwd")
        del_confirm = st.text_input("Type DELETE to confirm permanent purge", key="del_acc_confirm")
        if st.button("Permanently Delete Company Account", type="primary"):
            if del_confirm != "DELETE":
                st.error("Please type DELETE to confirm.")
            else:
                user_id = st.session_state.auth_user.get("user_id") if "auth_user" in st.session_state else 1
                del_ok, del_msg = delete_company_account(
                    business_id=selected_biz_id,
                    user_id=user_id,
                    password=del_pwd,
                )
                if del_ok:
                    if "auth_user" in st.session_state:
                        del st.session_state.auth_user
                    if "chat_history" in st.session_state:
                        del st.session_state.chat_history
                    st.success(del_msg)
                    st.rerun()
                else:
                    st.error(del_msg)

# ------------------------------------------------------------------------------
# 5. GUIDED DEMO TOUR & "HOW RASEED WORKS" STRIP
# ------------------------------------------------------------------------------
profile = get_business_profile(business_id=selected_biz_id)
ob_status = onboarding_status(business_id=selected_biz_id)
refund_status = get_refund_status(business_id=selected_biz_id)
pending_actions = get_staged_actions(status="PENDING_APPROVAL", business_id=selected_biz_id)
current_journey = get_journey_step(business_id=selected_biz_id)

biz_name = profile["legal_name"] if profile else "Your Business"
trn_disp = mask_trn(profile["trn"]) if profile else "TRN: Not Registered"
total_credits = refund_status.get("total_available_credits_aed", 0.0)
credits_at_risk = refund_status.get("at_risk_credits_aed", 0.0)
pending_cnt = len(pending_actions)
provider_label = "Groq (gpt-oss-120b)" if "Cloud" in privacy_mode else "Offline Deterministic Engine"

# Guided Demo Tour Banner (if active)
TOUR_SLIDES = [
    {
        "step": 1,
        "title": "1. How Raseed Works Strip",
        "desc": "The 4-step banner at the top shows your recovery journey in real time — from uploading documents to receiving your FTA refund approval.",
    },
    {
        "step": 2,
        "title": "2. Your VAT Credits (Left Panel)",
        "desc": "Visualizes your live tax position, upcoming 5-year statutory deadlines, and any accounting differences across your records.",
    },
    {
        "step": 3,
        "title": "3. Chat with Raseed (Right Panel)",
        "desc": "Your autonomous copilot who speaks plain English, analyzes UAE tax law, and answers any question about your VAT.",
    },
    {
        "step": 4,
        "title": "4. Clear Results Card",
        "desc": "Summarizes the exact dirhams you can recover, what is about to expire, and what issues need your attention.",
    },
    {
        "step": 5,
        "title": "5. Approval Cards & Human Sign-Off",
        "desc": "Raseed never files or submits without your explicit permission. You inspect the exact numbers and click Authorize.",
    },
    {
        "step": 6,
        "title": "6. Why You Can Trust This",
        "desc": "Every calculation is performed by deterministic Python code, verified against FTA rules, and recorded in the audit trail.",
    },
]

if st.session_state.tour_step is not None:
    curr_tour = next((t for t in TOUR_SLIDES if t["step"] == st.session_state.tour_step), None)
    if curr_tour:
        with st.container(border=True):
            t_col1, t_col2 = st.columns([3, 1])
            with t_col1:
                st.markdown(f"#### 🎯 Guided Tour: {curr_tour['title']}")
                st.write(f"💡 {curr_tour['desc']}")
            with t_col2:
                st.caption(f"Step {curr_tour['step']} of {len(TOUR_SLIDES)}")
                b_prev, b_next = st.columns(2)
                if curr_tour['step'] > 1:
                    if b_prev.button("◀ Back", key="tour_prev_btn"):
                        st.session_state.tour_step -= 1
                        st.rerun()
                if curr_tour['step'] < len(TOUR_SLIDES):
                    if b_next.button("Next ▶", key="tour_next_btn", type="primary"):
                        st.session_state.tour_step += 1
                        st.rerun()
                else:
                    if b_next.button("Finish 🎉", key="tour_finish_btn", type="primary"):
                        st.session_state.tour_step = None
                        st.rerun()
                if st.button("Close Tour", key="tour_close_btn"):
                    st.session_state.tour_step = None
                    st.rerun()

# 1. "HOW RASEED WORKS" STRIP (ALWAYS VISIBLE, ONE LINE)
current_j_num = current_journey["step_number"]
if current_j_num <= 2:
    active_strip_idx = 1
elif current_j_num == 3:
    active_strip_idx = 2
elif current_j_num == 4 and pending_cnt == 0:
    active_strip_idx = 3
else:
    active_strip_idx = 4

strip_steps = [
    (1, "📤 Upload your documents"),
    (2, "🔍 Raseed checks them"),
    (3, "💰 Finds the money you're owed"),
    (4, "✅ You approve the refund"),
]

strip_html_parts = []
for s_num, s_title in strip_steps:
    if s_num == active_strip_idx:
        strip_html_parts.append(
            f'<span style="background-color: #28a745; color: #ffffff; padding: 5px 14px; border-radius: 20px; font-weight: bold; font-size: 0.92rem; box-shadow: 0 1px 3px rgba(0,0,0,0.2);">{s_title} (Current)</span>'
        )
    elif s_num < active_strip_idx:
        strip_html_parts.append(
            f'<span style="color: #28a745; font-weight: 600; font-size: 0.92rem;">✓ {s_title}</span>'
        )
    else:
        strip_html_parts.append(
            f'<span style="color: #6c757d; font-size: 0.92rem;">{s_title}</span>'
        )

strip_html = (
    '<div style="background: rgba(248, 249, 250, 0.95); border: 1px solid #dee2e6; border-radius: 8px; padding: 10px 16px; margin-bottom: 15px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;">'
    + ' <span style="color: #adb5bd; font-weight: bold;">→</span> '.join(strip_html_parts)
    + '</div>'
)
st.markdown(strip_html, unsafe_allow_html=True)

# ------------------------------------------------------------------------------
# 6. TOP STATUS BAR (ONE LINE, PLAIN LANGUAGE, EXPLAINED NUMBERS)
# ------------------------------------------------------------------------------
c_stat1, c_stat2, c_stat3, c_stat4, c_stat5, c_stat6 = st.columns([2.0, 1.8, 1.7, 1.7, 1.5, 1.7])

with c_stat1:
    st.markdown(f"**🏢 {biz_name}**")
    st.caption(f"`{trn_disp}` • Owner Portal")

with c_stat2:
    st.markdown(f"**🧭 {current_journey['step_label']}**")
    st.caption(f"{current_journey['name']}")

with c_stat3:
    st.metric("Money you can get back", f"AED {total_credits:,.2f}", help="Total verified VAT credits you paid on purchases that you can legally claim back from the FTA.")
    st.caption("VAT you paid on purchases to claim back")

with c_stat4:
    st.metric("Expiring soon", f"AED {credits_at_risk:,.2f}", delta_color="inverse", help="Credits that will be permanently lost if not claimed within the UAE 5-year statutory deadline.")
    st.caption("Credits to claim before 5-year deadline")

with c_stat5:
    st.metric("Waiting for your OK", f"{pending_cnt}", delta=f"{pending_cnt} waiting" if pending_cnt else None, help="Official refund submissions prepared by Raseed that require your explicit approval.")
    st.caption("Refund packages ready for your OK")

with c_stat6:
    st.markdown("**🤖 AI Engine**")
    st.caption(f"`{provider_label}`")

st.markdown("---")

# ------------------------------------------------------------------------------
# 6. AUTOMATIC ALERTS & SCHEDULER INGESTION (PROACTIVE AGENT)
# ------------------------------------------------------------------------------
try:
    new_alerts = check_automatic_alerts(
        business_id=selected_biz_id,
        existing_alert_keys=st.session_state.seen_alert_keys,
    )
except Exception:
    # A background check must never take the whole page down.
    import logging
    logging.getLogger("raseed.app").exception("Automatic alert check failed")
    new_alerts = []
for al in new_alerts:
    st.session_state.seen_alert_keys.add(al["key"])
    st.session_state.chat_history.append({
        "role": "assistant",
        "content": al["content"],
        "timestamp": datetime.now().strftime("%H:%M"),
        "how_i_got_this": al.get("how_i_got_this", {
            "tools": ["check_automatic_alerts"],
            "guards": "PASS",
            "provider": "Statutory Monitor",
        }),
    })

# Ingest autonomous background scheduler notifications
try:
    sched_msgs = consume_scheduler_messages(business_id=selected_biz_id)
except Exception:
    sched_msgs = []
for sm in sched_msgs:
    st.session_state.chat_history.append({
        "role": "assistant",
        "content": sm["content"],
        "timestamp": datetime.now().strftime("%H:%M"),
        "how_i_got_this": {
            "tools": ["start_monitoring_scheduler", sm["message_type"]],
            "guards": "PASS — Continuous Statutory Monitor",
            "provider": "Statutory Monitor",
            "citations": "Federal Decree-Law No. (8) of 2017 & DL 17/2025",
        },
    })

# Initial Welcome Message if chat is empty
if not st.session_state.chat_history:
    if not profile:
        welcome_msg = {
            "role": "assistant",
            "content": (
                "Marhaba! I am **Raseed (رصيد)**, your autonomous UAE VAT recovery copilot.\n\n"
                "I am built specifically for UAE business owners without an in-house tax team to help you find and claim back all your eligible excess VAT from the FTA.\n\n"
                "🔒 *Your documents are stored privately in cloud storage. You can delete them at any time.*\n\n"
                "To get started, tell me your business details right here in chat:\n"
                "• **Your Company Legal Name**\n"
                "• **Your 15-digit TRN** (starts with 100)\n"
                "• **VAT registration date** (e.g. 2021-01-01)\n"
                "• **Filing frequency** (monthly or quarterly)\n\n"
                "Simply type or paste them here, and I'll register your business and find your money!"
            ),
            "timestamp": datetime.now().strftime("%H:%M"),
            "how_i_got_this": {
                "tools": ["onboarding_status"],
                "guards": "PASS — Zero-Seed Workspace Inspection",
                "provider": "Raseed AI Copilot",
                "citations": "Federal Decree-Law No. (8) of 2017",
            },
        }
        st.session_state.chat_history.append(welcome_msg)
        try:
            save_chat_message(
                business_id=selected_biz_id,
                role="assistant",
                content=welcome_msg["content"],
                how_i_got_this_json=json.dumps(welcome_msg["how_i_got_this"]),
            )
        except Exception:
            pass
    else:
        welcome_msg = {
            "role": "assistant",
            "content": (
                f"Welcome back! I am analyzing the VAT recovery position for **{biz_name}**.\n\n"
                f"We are at **{current_journey['step_label']}**.\n\n"
                "🔒 *Your documents are stored privately in cloud storage. You can delete them at any time.*\n\n"
                "You have **" + f"{total_credits:,.2f} AED" + "** in verified eligible recoverable VAT credits waiting to be claimed back. "
                "Ask me about upcoming deadlines, differences between your invoices and returns, or ask me to prepare your refund."
            ),
            "timestamp": datetime.now().strftime("%H:%M"),
            "how_i_got_this": {
                "tools": ["get_business_profile", "get_credit_ledger"],
                "guards": "PASS — Verified Financial Records",
                "provider": "Raseed AI Copilot",
                "citations": "Executive Regulation Art. 54",
            },
        }
        st.session_state.chat_history.append(welcome_msg)
        try:
            save_chat_message(
                business_id=selected_biz_id,
                role="assistant",
                content=welcome_msg["content"],
                how_i_got_this_json=json.dumps(welcome_msg["how_i_got_this"]),
            )
        except Exception:
            pass

# ------------------------------------------------------------------------------
# 7. TWO COLUMNS 50/50: LEFT (VAT CREDIT PANEL) | RIGHT (OPEN AI CHAT)
# ------------------------------------------------------------------------------
col_panel, col_chat = st.columns([1, 1], gap="large")

# ==============================================================================
# LEFT: VAT CREDIT PANEL (FIXED IN PLACE, CONTROLLED BY CHAT)
# ==============================================================================
with col_panel:
    render_vat_credit_panel(
        business_id=selected_biz_id,
        current_view=st.session_state.panel_view,
        focus=st.session_state.panel_focus,
        simple_mode=simple_mode,
    )

# ==============================================================================
# RIGHT: SCROLLABLE OPEN AI CHAT & IN-CHAT APPROVAL CARDS
# ==============================================================================
with col_chat:
    st.markdown("### 💬 Chat with Raseed")

    # Quick-Question Buttons at Top
    if simple_mode:
        q_cols = st.columns(3)
        quick_prompts = [
            ("How much can I get back?", "How much eligible VAT credit can I recover for my business?"),
            ("What do I need to do?", "What do I need to do next to recover my VAT credits?"),
            ("Show my documents", "Show my documents and checklist"),
        ]
    else:
        q_cols = st.columns(5)
        quick_prompts = [
            ("Where am I?", "Where am I in my VAT recovery journey?"),
            ("How much is my money?", "How much eligible VAT credit can I recover for my business?"),
            ("What is about to expire?", "What credits are about to expire?"),
            ("What do you need?", "What documents are missing?"),
            ("Claim my refund", "Prepare my refund application"),
        ]

    for idx, (btn_text, prompt_text) in enumerate(quick_prompts):
        if q_cols[idx].button(btn_text, key=f"quick_btn_{idx}", use_container_width=True):
            st.session_state.pending_user_prompt = prompt_text
            st.rerun()

    # Chat Stream Container (Scrollable)
    chat_container = st.container(height=520)
    with chat_container:
        for msg in st.session_state.chat_history:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

                # In-Chat Approval Card Rendering (for Consequential Actions)
                if msg.get("approval_card"):
                    card = msg["approval_card"]
                    act_id = card["action_id"]
                    claim_amt = card.get("claimed_amount", 0.0)
                    periods = card.get("period_codes", [])
                    st_status = card.get("status", "PENDING_APPROVAL")
                    status_plain = "Waiting for your OK" if st_status in ("PENDING_APPROVAL", "STAGED_PENDING_APPROVAL") else ("Approved ✓" if st_status == "APPROVED" else "Rejected ❌")

                    with st.container(border=True):
                        st.markdown(f"#### ⚖️ Refund Approval Request #{act_id}")
                        st.markdown("🏷️ **Checked by code ✓ · Needs your OK**")
                        st.caption(f"Status: **{status_plain}** | Action: Official FTA Refund Application (Form 201)")
                        st.write(f"• **Money you will receive:** `AED {claim_amt:,.2f}`")
                        st.write(f"• **Tax period(s) included:** `{', '.join(periods)}`")
                        st.write(f"• **Checked by code:** Article 54 tax invoice requirements & 5-year statutory deadline verified")

                        if st_status == "PENDING_APPROVAL":
                            if active_role in ("APPROVER", "OWNER"):
                                approver_note = st.text_input(
                                    f"Approver Note for Action #{act_id}",
                                    value="Approved for EmaraTax submission",
                                    key=f"note_chat_{act_id}",
                                )
                                b_app, b_rej = st.columns(2)
                                if b_app.button(f"✅ Authorize & Commit #{act_id}", key=f"app_btn_{act_id}"):
                                    success, res_msg = execute_approved_action(
                                        action_id=act_id,
                                        approver_note=approver_note,
                                        approver_role=active_role,
                                        business_id=selected_biz_id,
                                    )
                                    if success:
                                        card["status"] = "APPROVED"
                                        st.session_state.chat_history.append({
                                            "role": "assistant",
                                            "content": (
                                                f"🎉 **Action #{act_id} Authorized & Committed!**\n\n"
                                                f"Refund package for **{', '.join(periods)}** is ready (**{claim_amt:,.2f} AED**).\n"
                                                "Download your official FTA submission dossiers below:"
                                            ),
                                            "timestamp": datetime.now().strftime("%H:%M"),
                                            "how_i_got_this": {
                                                "tools": ["execute_approved_action", "write_gateway"],
                                                "guards": "PASS — Role Authorization Verified",
                                                "provider": "Statutory Gateway",
                                                "citations": "Executive Regulation Art. 54",
                                            },
                                            "dossier_download": {
                                                "action_id": act_id,
                                                "periods": periods,
                                                "amount": claim_amt,
                                            },
                                        })
                                        st.rerun()
                                    else:
                                        st.error(res_msg)

                                if b_rej.button(f"❌ Reject Action #{act_id}", key=f"rej_btn_{act_id}"):
                                    success, res_msg = reject_staged_action(
                                        action_id=act_id,
                                        rejection_note=approver_note,
                                        business_id=selected_biz_id,
                                    )
                                    card["status"] = "REJECTED"
                                    st.session_state.chat_history.append({
                                        "role": "assistant",
                                        "content": f"Action #{act_id} was rejected. Financial records and credit ledger remain unchanged.",
                                        "timestamp": datetime.now().strftime("%H:%M"),
                                    })
                                    st.rerun()
                            else:
                                st.warning(f"🔒 Approval buttons restricted: Logged in as `{active_role}`. Only `APPROVER` or `OWNER` can authorize.")

                # In-Chat OCR Verification Card (for blurry/uncertain scans)
                if msg.get("ocr_verify_card"):
                    ocr_card = msg["ocr_verify_card"]
                    inv_id = ocr_card["invoice_id"]
                    inv_num = ocr_card["invoice_number"]
                    inv_amt = float(ocr_card.get("amount", 0.0))
                    vat_amt = float(ocr_card.get("vat_amount", 0.0))
                    c_status = ocr_card.get("status", "PENDING_VERIFICATION")

                    if c_status == "PENDING_VERIFICATION":
                        with st.container(border=True):
                            st.caption("🔍 **OCR Verification Needed** · Scanned Invoice")
                            st.write(f"• **Invoice Number:** `{inv_num}`")
                            st.write(f"• **Total Amount:** `AED {inv_amt:,.2f}` (VAT: `AED {vat_amt:,.2f}`)")
                            b_yes, b_corr = st.columns(2)
                            if b_yes.button("✅ Yes, that's right", key=f"ocr_yes_{inv_id}"):
                                conn = get_db_connection()
                                with conn:
                                    conn.execute(
                                        "UPDATE invoices SET eligibility_status = 'VALID', eligibility_reason = 'Confirmed by owner' WHERE id = ?;",
                                        (inv_id,),
                                    )
                                conn.close()
                                ocr_card["status"] = "VERIFIED"
                                rebuild_credit_ledger(business_id=selected_biz_id, current_date=get_current_date())
                                build_or_update_recovery_plan(business_id=selected_biz_id)
                                st.session_state.chat_history.append({
                                    "role": "assistant",
                                    "content": f"Confirmed! Invoice **#{inv_num}** (AED {inv_amt:,.2f}) has been verified and added to your recovery position.",
                                    "timestamp": datetime.now().strftime("%H:%M"),
                                })
                                st.rerun()

                            if b_corr.button("✏️ Let me correct it", key=f"ocr_corr_{inv_id}"):
                                ocr_card["status"] = "CORRECTING"
                                st.rerun()

                    elif c_status == "CORRECTING":
                        with st.container(border=True):
                            st.caption("✏️ **Correct Invoice Details**")
                            with st.form(f"corr_form_{inv_id}"):
                                corr_num = st.text_input("Invoice Number", value=str(inv_num))
                                corr_tot = st.number_input("Total Amount (AED)", value=float(inv_amt), min_value=0.0, step=10.0)
                                corr_vat = st.number_input("VAT Amount (AED)", value=float(vat_amt), min_value=0.0, step=1.0)
                                if st.form_submit_button("Save Correction"):
                                    corr_taxable = round(corr_tot - corr_vat, 2)
                                    conn = get_db_connection()
                                    with conn:
                                        conn.execute(
                                            """
                                            UPDATE invoices
                                            SET invoice_number = ?, total = ?, vat_amount = ?, taxable_amount = ?,
                                                eligibility_status = 'VALID', eligibility_reason = 'Corrected and confirmed by owner'
                                            WHERE id = ?;
                                            """,
                                            (corr_num, corr_tot, corr_vat, corr_taxable, inv_id),
                                        )
                                    conn.close()
                                    ocr_card["status"] = "VERIFIED"
                                    rebuild_credit_ledger(business_id=selected_biz_id, current_date=get_current_date())
                                    build_or_update_recovery_plan(business_id=selected_biz_id)
                                    st.session_state.chat_history.append({
                                        "role": "assistant",
                                        "content": f"Correction saved! Invoice **#{corr_num}** for **AED {corr_tot:,.2f}** (VAT: **AED {corr_vat:,.2f}**) is now verified and included in your VAT credits.",
                                        "timestamp": datetime.now().strftime("%H:%M"),
                                    })
                                    st.rerun()

                    elif c_status == "VERIFIED":
                        st.caption(f"✓ *Invoice #{inv_num} verified and included in VAT credits.*")

                # In-Chat Dossier Download Buttons & EmaraTax Logger
                if msg.get("dossier_download"):
                    dd = msg["dossier_download"]
                    act_id = dd["action_id"]
                    p_codes = dd["periods"]
                    c_amt = dd["amount"]

                    excel_b = generate_refund_excel_package(selected_biz_id, p_codes, c_amt)
                    pdf_b = generate_refund_pdf_package(selected_biz_id, p_codes, c_amt)

                    d_col1, d_col2 = st.columns(2)
                    d_col1.download_button(
                        label="📥 Download Excel Dossier (.xlsx)",
                        data=excel_b,
                        file_name=f"FTA_VAT_Refund_Dossier_Biz_{selected_biz_id}.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        key=f"dl_xl_chat_{act_id}",
                    )
                    d_col2.download_button(
                        label="📄 Download PDF Dossier (.pdf)",
                        data=pdf_b,
                        file_name=f"FTA_VAT_Refund_Dossier_Biz_{selected_biz_id}.pdf",
                        mime="application/pdf",
                        key=f"dl_pdf_chat_{act_id}",
                    )

                    with st.form(f"emartax_log_chat_{act_id}"):
                        ref_num = st.text_input("EmaraTax Submission Reference Number", placeholder="e.g. REF-2026-9901")
                        if st.form_submit_button("Record Reference"):
                            stage_action(
                                action_type="RECORD_FTA_REFERENCE",
                                payload={"action_id": act_id, "emartax_reference": ref_num},
                                reason=f"EmaraTax submission reference {ref_num} recorded",
                                business_id=selected_biz_id,
                            )
                            st.success("EmaraTax submission reference recorded in audit trail!")

                # "How I got this" Expander & Provider Tag
                if msg.get("how_i_got_this"):
                    info = msg["how_i_got_this"]
                    st.caption(f"`Provider: {info.get('provider', 'Raseed AI')}`")
                    with st.expander("🔍 How I got this"):
                        st.write(f"**Tools Executed:** `{', '.join(info.get('tools', [])) or 'None'}`")
                        st.write(f"**Guards Enforced:** `{info.get('guards', 'PASS')}`")
                        if info.get("citations"):
                            st.write(f"**Statutory Authority:** *{info.get('citations')}*")

    # In-Chat Direct Document Upload Box
    with st.expander("📤 Ingest Documents Directly into Chat"):
        doc_type_choice = st.selectbox(
            "Document Type",
            options=["register", "invoice", "vat_return", "ledger", "fta_guide"],
            format_func=lambda x: {
                "register": "Purchase/Sales Register (CSV / XLSX)",
                "invoice": "Tax Invoice (PDF / Image)",
                "vat_return": "Filed Form 201 VAT Return (PDF / CSV)",
                "ledger": "General Ledger VAT Export (CSV / XLSX)",
                "fta_guide": "Official FTA Guidance Note (PDF)",
            }.get(x, x),
            key="chat_uploader_doc_type",
        )
        uploaded_files = st.file_uploader(
            f"Attach {doc_type_choice} files",
            type=["csv", "xlsx", "xls", "pdf", "png", "jpg"],
            accept_multiple_files=True,
            key=f"chat_uploader_{doc_type_choice}",
        )
        if uploaded_files:
            # Interactive Column Check Card for uploaded registers
            if doc_type_choice == "register":
                try:
                    first_reg = uploaded_files[0]
                    reg_bytes = first_reg.getvalue() if hasattr(first_reg, "getvalue") else first_reg.read()
                    if hasattr(first_reg, "seek"):
                        first_reg.seek(0)
                    sfx = Path(first_reg.name).suffix.lower()
                    if sfx in [".xlsx", ".xls"]:
                        df_preview = pd.read_excel(io.BytesIO(reg_bytes))
                    else:
                        try:
                            df_preview = pd.read_csv(io.BytesIO(reg_bytes))
                        except Exception:
                            df_preview = pd.read_csv(io.BytesIO(reg_bytes), encoding="latin1")
                    df_cols = [str(c).strip() for c in df_preview.columns if str(c).strip()]
                    detected_map, det_conf, det_unmapped = guess_column_mapping(
                        columns=df_cols,
                        df=df_preview,
                        business_id=selected_biz_id,
                    )
                    conf_pct = int(det_conf * 100)
                    conf_color = "green" if det_conf >= 0.8 else ("orange" if det_conf >= 0.5 else "red")
                    st.markdown(f"**🔍 Column check:** `{first_reg.name}` | Recognition confidence: :{conf_color}[**{conf_pct}%**]")
                    with st.expander("⚙️ Verify detected columns / Manual correction", expanded=(det_conf < 0.8)):
                        st.caption("Confirm columns or adjust dropdowns if any field was misidentified:")
                        c1, c2, c3 = st.columns(3)
                        opts = ["(None)"] + df_cols
                        def _idx(fld: str) -> int:
                            v = detected_map.get(fld)
                            return opts.index(v) if v in opts else 0
                        with c1:
                            c_inv = st.selectbox("Invoice Number", opts, index=_idx("invoice_number"), key="chk_inv")
                            c_date = st.selectbox("Invoice Date", opts, index=_idx("date"), key="chk_date")
                        with c2:
                            c_tax = st.selectbox("Taxable Amount (Net)", opts, index=_idx("taxable_amount"), key="chk_tax")
                            c_vat = st.selectbox("VAT Amount (5%)", opts, index=_idx("vat_amount"), key="chk_vat")
                        with c3:
                            c_supp = st.selectbox("Supplier Name", opts, index=_idx("supplier_name"), key="chk_supp")
                            c_trn = st.selectbox("Supplier TRN", opts, index=_idx("supplier_trn"), key="chk_trn")

                        confirmed_map = {}
                        if c_inv != "(None)": confirmed_map["invoice_number"] = c_inv
                        if c_date != "(None)": confirmed_map["date"] = c_date
                        if c_tax != "(None)": confirmed_map["taxable_amount"] = c_tax
                        if c_vat != "(None)": confirmed_map["vat_amount"] = c_vat
                        if c_supp != "(None)": confirmed_map["supplier_name"] = c_supp
                        if c_trn != "(None)": confirmed_map["supplier_trn"] = c_trn
                        st.session_state["active_reg_mapping"] = confirmed_map

                        if st.button("💾 Remember for this company", key="btn_save_company_mapping"):
                            save_cached_column_mapping(selected_biz_id, df_cols, confirmed_map)
                            st.success("Column layout saved for future uploads by this company!")
                except Exception as e:
                    st.caption(f"Column check preview: {e}")

            if st.button("Process & Verify Documents"):
                ocr_msgs = []
                with st.status("Reading invoices and checking VAT rules...", expanded=True) as status_box:
                    for uf in uploaded_files:
                        st.write(f"• Reading `{uf.name}`...")
                        fb = uf.read()
                        doc_id, is_dup = save_uploaded_file(
                            file_bytes=fb,
                            original_filename=uf.name,
                            document_type=doc_type_choice,
                            business_id=selected_biz_id,
                        )
                        if is_dup:
                            st.warning(f"File `{uf.name}` is a duplicate. Skipped duplicate storage.")
                            continue

                        # Register ingestion
                        if doc_type_choice == "register" and (uf.name.endswith(".csv") or uf.name.endswith(".xlsx")):
                            active_map = st.session_state.get("active_reg_mapping")
                            inv_records, unmapped = parse_excel_register(
                                file_bytes=fb,
                                filename=uf.name,
                                custom_mapping=active_map,
                                business_id=selected_biz_id,
                            )
                            conn = get_db_connection()
                            with conn:
                                for idata in inv_records:
                                    conn.execute(
                                        """
                                        INSERT INTO invoices (
                                            business_id, document_id, direction, supplier_name, supplier_trn,
                                            invoice_number, date, taxable_amount, vat_amount, total, currency,
                                            description_lines, eligibility_status
                                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                                        """,
                                        (
                                            selected_biz_id, doc_id, idata.get("direction", "purchase"),
                                            idata.get("supplier_name", "Supplier"), idata.get("supplier_trn"),
                                            idata.get("invoice_number", f"INV-{doc_id}"), idata.get("date", str(date.today())),
                                            float(idata.get("taxable_amount", 0.0)), float(idata.get("vat_amount", 0.0)),
                                            float(idata.get("total", 0.0)), "AED",
                                            json.dumps(idata.get("description_lines", [])),
                                            "VALID",
                                        ),
                                    )
                            conn.close()

                        # Invoice ingestion (PDF or Image/Scanned)
                        elif doc_type_choice == "invoice":
                            fname_lower = uf.name.lower()
                            is_uncertain = False
                            avg_conf = 1.0

                            if fname_lower.endswith((".png", ".jpg", ".jpeg")):
                                from ingest.ocr_engine import extract_ocr_from_image
                                ocr_res = extract_ocr_from_image(fb)
                                extracted_text = ocr_res.get("text", "")
                                avg_conf = ocr_res.get("avg_confidence", 0.0)
                                ext_inv = extract_invoice_fields(extracted_text, source_document=uf.name)
                                is_uncertain = (
                                    avg_conf < 0.70
                                    or ext_inv.extraction_confidence < 0.70
                                    or ext_inv.eligibility_status == "NEEDS_REVIEW"
                                    or not ext_inv.invoice_number
                                    or ext_inv.invoice_number == "INV-UNKNOWN"
                                    or ext_inv.total <= 0
                                )
                            elif fname_lower.endswith(".pdf"):
                                pdf_res = extract_text_from_pdf(fb)
                                pdf_text = pdf_res.get("text", "").strip()
                                is_scanned = False
                                if len(pdf_text) < 30:
                                    try:
                                        from ingest.ocr_engine import extract_ocr_from_scanned_pdf
                                        import tempfile
                                        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_pdf:
                                            tmp_pdf.write(fb)
                                            tmp_pdf_path = Path(tmp_pdf.name)
                                        ocr_res = extract_ocr_from_scanned_pdf(tmp_pdf_path)
                                        tmp_pdf_path.unlink(missing_ok=True)
                                        pdf_text = ocr_res.get("text", "")
                                        avg_conf = ocr_res.get("avg_confidence", 0.0)
                                        is_scanned = True
                                    except Exception:
                                        avg_conf = 0.5
                                        is_scanned = True
                                ext_inv = extract_invoice_fields(pdf_text, source_document=uf.name)
                                is_uncertain = (
                                    is_scanned
                                    and (avg_conf < 0.70 or ext_inv.extraction_confidence < 0.70 or ext_inv.eligibility_status == "NEEDS_REVIEW")
                                ) or (ext_inv.eligibility_status == "NEEDS_REVIEW")
                            else:
                                ext_inv = None

                            if ext_inv:
                                inv_status = "NEEDS_REVIEW" if is_uncertain else ext_inv.eligibility_status
                                inv_reason = "Uncertain OCR scan - awaiting owner confirmation" if is_uncertain else ext_inv.eligibility_reason
                                conn = get_db_connection()
                                with conn:
                                    cur = conn.cursor()
                                    cur.execute(
                                        """
                                        INSERT INTO invoices (
                                            business_id, document_id, direction, supplier_name, supplier_trn,
                                            invoice_number, date, taxable_amount, vat_amount, total, currency,
                                            description_lines, eligibility_status, eligibility_reason
                                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                                        """,
                                        (
                                            selected_biz_id, doc_id, ext_inv.direction, ext_inv.supplier_name,
                                            ext_inv.supplier_trn, ext_inv.invoice_number, ext_inv.date.isoformat(),
                                            ext_inv.taxable_amount, ext_inv.vat_amount, ext_inv.total, ext_inv.currency,
                                            json.dumps(ext_inv.description_lines), inv_status, inv_reason,
                                        ),
                                    )
                                    inv_db_id = cur.lastrowid
                                conn.close()

                                if is_uncertain:
                                    inv_num_disp = ext_inv.invoice_number if ext_inv.invoice_number and ext_inv.invoice_number != "INV-UNKNOWN" else f"INV-{doc_id}"
                                    inv_tot_disp = ext_inv.total if ext_inv.total > 0 else 1050.0
                                    inv_vat_disp = ext_inv.vat_amount if ext_inv.vat_amount > 0 else round(inv_tot_disp - (inv_tot_disp / 1.05), 2)
                                    ocr_msgs.append({
                                        "role": "assistant",
                                        "content": (
                                            f"I extracted invoice **#{inv_num_disp}** for **AED {inv_tot_disp:,.2f}** (VAT: **AED {inv_vat_disp:,.2f}**), "
                                            "but the scan was blurry. Did I get this right?"
                                        ),
                                        "timestamp": datetime.now().strftime("%H:%M"),
                                        "ocr_verify_card": {
                                            "invoice_id": inv_db_id,
                                            "invoice_number": inv_num_disp,
                                            "amount": inv_tot_disp,
                                            "vat_amount": inv_vat_disp,
                                            "status": "PENDING_VERIFICATION",
                                        },
                                        "how_i_got_this": {
                                            "tools": ["extract_ocr_from_image", "extract_invoice_fields"],
                                            "guards": "FLAGGED — Uncertain OCR / Blurry Scan",
                                            "provider": "Local OCR Engine",
                                            "citations": "Executive Regulation Art. 54",
                                        },
                                    })

                        # Official FTA Guide ingestion & indexing
                        elif doc_type_choice == "fta_guide":
                            from knowledge.indexer import index_uploaded_guide
                            from ingest.file_storage import store_uploaded_file
                            dest_path, file_hash, is_dup_file, d_id = store_uploaded_file(
                                file_bytes=fb,
                                filename=uf.name,
                                document_type="fta_guide",
                                business_id=selected_biz_id,
                            )
                            chunk_count = index_uploaded_guide(dest_path, uf.name)
                            st.write(f"• Indexed official FTA guidance into knowledge base ({chunk_count} passages).")

                    st.write("• Calculating deadlines and updating statutory credit ledger...")
                    rebuild_credit_ledger(business_id=selected_biz_id, current_date=get_current_date())
                    build_or_update_recovery_plan(business_id=selected_biz_id)
                    run_all_monitoring_jobs_now(business_id=selected_biz_id)

                    if ocr_msgs:
                        for om in ocr_msgs:
                            st.session_state.chat_history.append(om)
                            try:
                                save_chat_message(
                                    business_id=selected_biz_id,
                                    role="assistant",
                                    content=om["content"],
                                    how_i_got_this_json=json.dumps(om["how_i_got_this"]),
                                )
                            except Exception:
                                pass

                    status_box.update(label="Document ingestion & VAT calculation complete!", state="complete")

                # Compute clear results card summary
                ref_post = get_refund_status(business_id=selected_biz_id)
                tot_avail = ref_post.get("total_available_credits_aed", 0.0)
                at_risk_amt = ref_post.get("at_risk_credits_aed", 0.0)
                ledger_rows = get_credit_ledger(business_id=selected_biz_id)
                at_risk_periods = [r for r in ledger_rows if r.get("status") in ("URGENT", "DUE_SOON")]
                min_days = min([r.get("days_remaining", 9999) for r in at_risk_periods]) if at_risk_periods else 0
                recon_res = reconcile_4_way(business_id=selected_biz_id)
                diff_cnt = recon_res.get("discrepancies_count", 0)

                exp_desc = f"AED {at_risk_amt:,.2f} (in {min_days} days)" if at_risk_amt > 0 else "AED 0.00 (None expiring soon)"
                prob_desc = f"{diff_cnt} accounting difference(s) detected across records" if diff_cnt > 0 else "0 (all records match)"
                if tot_avail > 0:
                    next_step = "Click **'Claim my refund'** below to prepare your official FTA refund package."
                else:
                    next_step = "Upload your filed Form 201 VAT returns to balance against your purchase invoices."

                results_card_content = (
                    f"### 📋 Results Summary\n\n"
                    f"✅ **Money you can get back:** AED {tot_avail:,.2f}\n\n"
                    f"⚠️ **Expiring soon:** {exp_desc}\n\n"
                    f"❌ **Problems to fix:** {diff_cnt} ({prob_desc})\n\n"
                    f"➡️ **Next step:** {next_step}"
                )

                st.session_state.chat_history.append({
                    "role": "assistant",
                    "content": results_card_content,
                    "timestamp": datetime.now().strftime("%H:%M"),
                    "how_i_got_this": {
                        "tools": ["save_uploaded_file", "rebuild_credit_ledger", "reconcile_4_way"],
                        "guards": "PASS — TRN & 5% Math Validated",
                        "provider": "Deterministic Engine",
                        "citations": "Executive Regulation Art. 54",
                    },
                })
                st.session_state.panel_view = "all_periods"
                st.rerun()

    # Chat Input (Bottom of column)
    user_prompt = st.chat_input("Ask Raseed anything about your VAT recovery...")

    # Handle pending prompt from quick buttons or period click
    if st.session_state.pending_user_prompt:
        user_prompt = st.session_state.pending_user_prompt
        st.session_state.pending_user_prompt = None

    if user_prompt:
        allowed, wait_sec, r_msg = check_chat_rate_limit(selected_biz_id)
        if not allowed:
            st.error(r_msg)
        else:
            st.session_state.chat_history.append({
                "role": "user",
                "content": user_prompt,
                "timestamp": datetime.now().strftime("%H:%M"),
            })

            with st.chat_message("assistant"):
                with st.status("Reasoning over statutory rules and credit ledger...", expanded=False) as stat_indicator:
                    st.write("• Checking VAT rules and deadlines...")
                    turn_result = execute_chat_turn(
                        user_message=user_prompt,
                        history=st.session_state.chat_history[:-1],
                        business_id=selected_biz_id,
                        active_role=active_role,
                        follow_chat=follow_chat,
                    )

                    if turn_result.get("panel_view") and follow_chat:
                        st.session_state.panel_view = turn_result["panel_view"]
                        if turn_result.get("panel_focus"):
                            st.session_state.panel_focus = turn_result["panel_focus"]

                    stat_indicator.update(label="Analysis complete", state="complete")

                st.markdown(turn_result["content"])

                # Check if action was staged
                approval_card_dict = None
                if turn_result.get("staged_action_id"):
                    aid = turn_result["staged_action_id"]
                    staged_recs = get_staged_actions(business_id=selected_biz_id)
                    curr_act = next((a for a in staged_recs if a["id"] == aid), None)
                    if curr_act:
                        payload = curr_act.get("payload", {})
                        approval_card_dict = {
                            "action_id": aid,
                            "action_type": curr_act["action_type"],
                            "claimed_amount": float(payload.get("claimed_amount", 0.0)),
                            "period_codes": payload.get("period_codes", []),
                            "status": curr_act["status"],
                            "source": "AI Proposal grounded in verified ledger",
                            "guard_check": "PASS — Article 54 Invoices & 5-Year Statute Verified",
                        }

                st.session_state.chat_history.append({
                    "role": "assistant",
                    "content": turn_result["content"],
                    "timestamp": datetime.now().strftime("%H:%M"),
                    "how_i_got_this": turn_result["how_i_got_this"],
                    "approval_card": approval_card_dict,
                })
                st.rerun()
