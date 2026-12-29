# Raseed (رصيد) — Autonomous UAE VAT Recovery Copilot

> **UAE Federal Tax Authority (FTA) Hackathon 2026**
> *Chat-first autonomous VAT recovery built for UAE SME owners who don't have an in-house tax team.*

---

## 1. The Problem
Small and medium business owners in the UAE leave millions of dirhams in eligible VAT credits unclaimed every year:
- **Statutory Expiry (5-Year Deadline)**: Under Federal Decree-Law No. (8) of 2017 as amended by Decree-Laws No. (16) of 2024 and (17) of 2025, excess recoverable input VAT expires after **5 years**, with a strict transitional cutoff on **31 December 2026** for pre-2022 credits.
- **Complex Rules & Risk**: Business owners fear penalties from mistakes (e.g. accidentally claiming blocked entertainment or personal motor vehicle expenses under Article 53).
- **No Tax Department**: Most SMEs cannot afford dedicated tax consultants or full-time VAT accountants to perform complex multi-period reconciliations.

---

## 2. The Solution in Plain Words
**Raseed** is your autonomous VAT recovery partner. It connects conversationally with the business owner to find unclaimed money, verify invoices, calculate statutory expiry deadlines, and prepare ready-to-submit FTA refund applications.

**The Golden Safety Rule**: 
> *The AI reads, explains, and prepares. Strict deterministic Python code does all VAT maths and checks every tax rule. The business owner approves every consequential action. The AI never submits or files on its own.*

---

## 3. How Raseed Works
A simple 4-step workflow visible right across the top of the interface:

```text
📤 Upload your documents ──▶ 🔍 Raseed checks them ──▶ 💰 Finds money you're owed ──▶ ✅ You approve the refund
```

1. **Upload**: Drop in your purchase registers (Excel/CSV), tax invoices (PDF), and filed Form 201 VAT returns.
2. **Check**: Pure Python guards verify 15-digit TRNs, validate 5% VAT calculations (±0.05 AED tolerance), block ineligible expenses (entertainment/cars), and reconcile books across 4 accounting sources.
3. **Find**: Raseed builds a transaction-level VAT credit ledger, maps excess input tax per tax period, and prioritizes claims based on statutory expiry.
4. **Approve**: An interactive approval card appears in the chat. You review the exact amounts and click **Authorize & Commit** to generate official EmaraTax refund packages (.xlsx and .pdf).

---

## 4. Setup & Running

### Local Quickstart — React + FastAPI
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/Mac: source .venv/bin/activate
pip install -r requirements.txt
npm install --prefix frontend
npm run build --prefix frontend
uvicorn main:app --reload
```
Open `http://127.0.0.1:8000`. The browser UI is built with React + Vite and served by FastAPI.

### Deploying on Render
Deploy as a **Web Service** using `render.yaml`. The build installs Python dependencies and builds the React frontend; Uvicorn serves the FastAPI backend and compiled website. Configure the database, R2 and LLM environment variables, and keep `SESSION_SECRET` set to a strong secret.

## 5. 3-Minute Hackathon Demo Script: "Sara, Owner of Al Noor Trading"

### Minute 1: Onboarding from a Clean Slate
1. Open Raseed on a clean workspace. Notice the **status bar shows no numbers** and the panel states *"No VAT credits yet"*.
2. In the chat, type:
   > *"Hi, I'm Sara. My company is Al Noor Trading LLC, TRN 100123456789001, registered 2020-01-01, quarterly returns."*
3. Raseed responds warmly, automatically registers **Al Noor Trading LLC**, and guides Sara to Step 2 (Document Ingestion).
4. Use the in-chat uploader to attach purchase registers and Form 201 VAT returns.

### Minute 2: Analysis, Reconciliation & Time Travel
1. Raseed analyzes all tax periods, builds the credit ledger, and updates the left **VAT Credit Panel**.
2. Sara asks: *"What is about to expire?"*
3. The chat automatically commands the visual panel to switch to **Expiring soon** (`at_risk` view). Raseed shows her 2021 excess credits.
4. **Demo Time Acceleration**: In the sidebar, click **+90 Days** or **+365 Days**. 
   - Observe the 2021 credits immediately transition from safe green (`OK`) to orange (`DUE_SOON`) and urgent red (`URGENT`) as they approach the Decree-Law 17/2025 transitional deadline of 31 December 2026.
   - An automatic alert triggers in the chat stream warning Sara of impending forfeiture.

### Minute 3: In-Chat Approval & EmaraTax Package Export
1. Sara clicks the quick-question button: **"Claim my refund"**.
2. Raseed runs pre-submission safety checks and presents a clean **Refund Approval Card** directly inside the chat:
   - *Money you will receive: AED 12,400.00*
   - *Tax periods included: 2021-Q1, 2021-Q2*
   - *Status: Waiting for your OK*
3. Sara enters an approver note and clicks **✅ Authorize & Commit**.
4. Raseed locks the transaction, logs an immutable audit event, and provides one-click download buttons:
   - 📥 **Download Excel Dossier (.xlsx)**: Full FTA-compliant transaction schedule.
   - 📄 **Download PDF Dossier (.pdf)**: Formal audit summary ready for EmaraTax upload.

---

## 6. Privacy & Safety Guarantees

| Safety Layer | Implementation |
|---|---|
| **Human Authorization** | The AI **never** submits refund applications or writes off credits. Only the owner can authorize actions. |
| **Pure Python Guards** | Tax math, 5% calculation checks, and Article 53/54 exclusions are executed by deterministic code in `guards/`, never an LLM. |
| **Write Gateway with Rollback** | All state mutations pass through `tools/write_gateway.py`. Any failure triggers an automatic SQLite `ROLLBACK`. |
| **Privacy Masker** | All 15-digit TRNs, IBANs, and personal emails are masked before any payload leaves the machine for cloud LLMs. |
| **Zero Data Tracking** | `.env`, `data/`, and uploaded customer files are strictly excluded from git tracking via `.gitignore`. |

---

## 7. TechX Architecture Checklist (Manual Section 11)

- [x] **Local Execution**: Fully functional on local Ollama models (`LLM_MODE=local`) and offline deterministic rule fallback.
- [x] **Input Validation**: Pydantic v2 schemas (`models/schemas.py`) strictly validate TRNs, currencies, amounts, and dates.
- [x] **Hardcoded Safety Guards**: Code-level guards for prompt injections, arithmetic, deadlines, and eligibility.
- [x] **Human-in-the-Loop**: Consequential actions halt in `staged_actions` pending human approval.
- [x] **Transactional Gateway**: Atomic transactions with rollback guarantee zero partial writes.
- [x] **LLM Fallback Chain**: 5-tier fallback: Groq (120b) → Groq (20b) → Gemini 2.5 Flash → Ollama (qwen3) → Offline Deterministic Engine.
- [x] **Loop Caps & Timeouts**: Chat tool loops capped at 3 iterations; LangGraph graph capped at 5 steps; 30s network timeouts.
- [x] **Audit Trail**: Every user, agent, and system action recorded in `audit_events`.
- [x] **Knowledge Retrieval (RAG)**: Version-aware `rank_bm25` index over official FTA PDF guidance with page-level citations.

---

## 8. Current Limitations
- **No Direct FTA API Submission**: The UAE FTA EmaraTax platform does not offer an open public submission API for direct machine-to-machine filing. Raseed prepares the complete, pre-verified Excel and PDF dossiers for the owner to upload directly to EmaraTax.
- **Guidance Verification Status**: Rules in `config/tax_rules.yaml` marked `To verify` require the owner to upload the matching official FTA guidance PDF into the knowledge base to achieve `🟢 Verified` status. Conservative statutory safety defaults are enforced in the interim.


## VAT201 / VAT311, RAG and web research additions

See [ARCHITECTURE.md](ARCHITECTURE.md) for the LangGraph workflow, research subgraph, agent architecture and safety boundaries. VAT201 return workpapers and VAT311 refund-support packages are exported separately. Configure `TAVILY_API_KEY` in `.env` to enable official-domain live web search; local FTA RAG works independently.
