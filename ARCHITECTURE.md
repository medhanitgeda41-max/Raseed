# Raseed — Agent, LangGraph and Retrieval Architecture

## Correct form separation

- **VAT201** is the periodic VAT return. Raseed produces a VAT201 reconciliation/workpaper from source records.
- **VAT311** is the separate refund request. Raseed produces a VAT311 supporting dossier, evidence checklist and credit summary.
- Neither export is the official EmaraTax form. A human reviews the drafts and submits through EmaraTax.

## 1. LangGraph workflow: main VAT recovery agent

```mermaid
flowchart TD
    A([User uploads files / asks question]) --> B[Security and ingestion gate]
    B --> C[Onboarding node]
    C -->|Required profile or records missing| D[Ask user for missing evidence]
    D --> Z([Wait for user])
    C -->|Ready| E[Perceive node: parse and validate records]
    E --> F{Research requested?}
    F -->|Yes| G[Research subgraph]
    G --> H[Plan recovery actions]
    F -->|No| H
    H --> I[Deterministic VAT / deadline / reconciliation tools]
    I --> J[Guard node: rules, duplicate checks, permissions]
    J -->|Fails / uncertain| K[Replan or escalate to human]
    K --> H
    J -->|Passes| L{Action risk?}
    L -->|Low risk| M[Execute through write gateway]
    L -->|Refund / consequential| N[Human approval interrupt]
    N -->|Rejected| O[Record rejection and audit event]
    N -->|Approved| M
    M --> P[Evaluate result]
    P -->|More work remains| H
    P -->|Complete| Q[Update ledger, report and audit trail]
    O --> Q
    Q --> R([Respond to user])
```

### Node responsibilities

| Node | Responsibility | Allowed tools |
|---|---|---|
| Onboard | Check business profile and minimum evidence | onboarding status, document list |
| Perceive | Extract, classify, validate and refresh ledger | parsers, invoice validator, deterministic checks |
| Research | Retrieve legal passages and current official guidance | local RAG, official-domain web search |
| Plan | Choose the next safe recovery task | recovery planner, read-only tools |
| Guard | Enforce tax rules, access and safety checks | eligibility rules, refund guard, injection filter |
| Route | Execute low-risk tasks or pause for approval | transactional write gateway, LangGraph interrupt |
| Evaluate | Verify that the action produced the expected state | reconciliation and ledger tools |
| Remember | Persist status, actions and audit trail | SQLite / checkpoint store |

## 2. Research subgraph: RAG + web search + LLM synthesis

```mermaid
flowchart TD
    A([Tax question + optional tax period]) --> B[Local RAG retrieval]
    B --> C[Version-aware BM25 search over indexed FTA documents]
    C --> D[Official web search]
    D --> E[Restrict results to FTA / UAE Ministry / UAE legislation domains]
    E --> F[LLM synthesizer]
    F --> G[Answer with source citations and uncertainty]
    G --> H{Evidence adequate?}
    H -->|No| I[Escalate for human tax review]
    H -->|Yes| J([Return sourced explanation])
```

The current local RAG uses **BM25 keyword retrieval**, not embeddings. That is a valid lightweight RAG approach: retrieve relevant official passages, then give those passages to the LLM as context. The live web-search tool is an additional source, not a replacement for the curated local corpus.

## 3. AI agent architecture

```mermaid
flowchart TB
    UI[React + Vite website] --> ORCH[LangGraph orchestrator]
    ORCH <--> LLM[LLM: planning, language, extraction, explanation]
    ORCH --> RAG[Knowledge retrieval tool]
    ORCH --> WEB[Official web search tool]
    ORCH --> DOC[Document tools: PDF / OCR / Excel]
    ORCH --> TAX[Deterministic tax engine]
    ORCH --> REC[Reconciliation and credit ledger]
    ORCH --> DEAD[Deadline and eligibility guards]
    ORCH --> PKG[VAT201 / VAT311 package builders]
    TAX --> DB[(SQLite / business-isolated records)]
    REC --> DB
    DOC --> DB
    PKG --> DB
    ORCH --> HITL[Human approval checkpoint]
    HITL --> WRITE[Single transactional write gateway]
    WRITE --> DB
    ORCH --> AUDIT[Audit log and citations]
```

### What is the LLM allowed to do?

- Understand the user's request and decide which tools should be called.
- Read and structure unstructured invoice text into a proposed schema.
- Ask for missing information.
- Summarise retrieved official guidance with citations.
- Explain reconciliation discrepancies and draft evidence requests.

### What must remain deterministic Python?

- VAT arithmetic, rounding and totals.
- Input-tax eligibility rules and apportionment.
- Duplicate prevention and credit allocation.
- Statutory deadline calculations.
- Reconciliation and refund amount calculation.
- Permission checks and final validation before a package is approved.

The LLM proposes; the Python engine verifies. Refund submission and other consequential actions always require an authorised human.

## 4. Tool catalogue

| Tool | Purpose |
|---|---|
| `search_tax_knowledge(query, tax_period)` | Local, version-aware FTA RAG |
| `search_web(query)` | Live search restricted to official UAE tax/legal domains |
| `extract_invoice_fields(file)` | Read invoice fields from uploaded documents |
| `validate_tax_invoice(invoice)` | Deterministic field and arithmetic checks |
| `classify_transaction(transaction)` | Categorise VAT treatment for review |
| `compute_refund_claim(business_id)` | Calculate the claim from the verified ledger |
| `reconcile_4_way(business_id)` | Compare invoices, VAT returns, ledger and credits |
| `calculate_credit_expiry(...)` | Apply configured deadline rules |
| `generate_vat201_workpaper(...)` | Create a VAT201 return reconciliation workpaper |
| `generate_vat311_support_package(...)` | Create a VAT311 refund evidence workpaper |
| `stage_action(...)` | Stage actions for audit and approval |

## 5. Setup for web search

Add to `.env`:

```env
TAVILY_API_KEY=your_tavily_api_key
```

Without this key, local RAG still works; live web search reports that it is not configured. Search results are restricted to `tax.gov.ae`, `mof.gov.ae` and `uaelegislation.gov.ae`.

## 6. Important implementation limits

- The RAG index only knows documents that have actually been uploaded and indexed. Add current FTA guides, VAT legislation and public clarifications to the knowledge base.
- BM25 is keyword-based; a later upgrade can add embeddings and a vector store, but do not claim semantic vector retrieval until implemented.
- Web results can change and may be incomplete. Store URLs and retrieval dates in the audit trail in a production release.
- The package exports are supporting workpapers, not official VAT201/VAT311 forms and not a direct EmaraTax integration.
- Never submit a return or refund request automatically. Require authorised review and approval.
