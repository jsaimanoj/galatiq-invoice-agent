# Invoice Processing Agent — Technical Documentation

## Table of Contents

1. [Business Context](#1-business-context)
2. [System Architecture](#2-system-architecture)
3. [Data Models](#3-data-models)
4. [Agent Deep-Dives](#4-agent-deep-dives)
   - 4.1 [Ingestion Agent](#41-ingestion-agent)
   - 4.2 [Validation Agent](#42-validation-agent)
   - 4.3 [Approval Agent](#43-approval-agent)
   - 4.4 [Payment Agent](#44-payment-agent)
5. [Pipeline Orchestration](#5-pipeline-orchestration)
6. [Inventory Database](#6-inventory-database)
7. [Test Invoice Catalog](#7-test-invoice-catalog)
8. [User Interface](#8-user-interface)
9. [Running the System](#9-running-the-system)
10. [Key Design Decisions](#10-key-design-decisions)
11. [Extension Points](#11-extension-points)
12. [Planned: Email Monitor Agent](#12-planned-email-monitor-agent)
13. [Code Review: Bugs Fixed & Edge Cases](#13-code-review-bugs-fixed--edge-cases)

---

## 1. Business Context

**Client:** Acme Corp — a PE-backed manufacturing firm.

**Problem:**
- All invoices arrive by email as PDFs (and other formats)
- Staff manually extract data, validate it against an inventory database, seek VP approval by email, and trigger payment
- This process has a **30% error rate**, takes **5 days end-to-end**, and costs an estimated **$2M/year** in wasted labour and penalties

**Solution:**
A multi-agent pipeline that automates all four steps — ingestion, validation, approval, and payment — reducing the process from 5 days to under 60 seconds, with a documented audit trail at every stage.

---

## 2. System Architecture

```
                         ┌──────────────────────────────────────────┐
                         │            INVOICE AGENT SYSTEM           │
                         └──────────────────────────────────────────┘

   Input: any invoice file
   (.txt, .json, .csv, .xml, .pdf)
          │
          ▼
   ┌─────────────────────────────────────────────────────────────────┐
   │  STAGE 1 — INGESTION AGENT                                      │
   │                                                                  │
   │  Format reader (Python)                                          │
   │    TXT / email → raw text                                        │
   │    JSON / CSV / XML → raw text                                   │
   │    PDF → pdfplumber → raw text                                   │
   │          │                                                        │
   │          ▼                                                        │
   │  Claude (claude-sonnet-4-6) with tool use                       │
   │    System: "You are an invoice extraction specialist"            │
   │    Tool:   extract_invoice_data (forced structured output)       │
   │            - Normalises item names (Widget A → WidgetA)         │
   │            - Converts dates to YYYY-MM-DD                        │
   │            - Detects fraud signals                               │
   │            - Flags data quality issues                           │
   │          │                                                        │
   │          ▼                                                        │
   │    Invoice model (Pydantic)                                      │
   └───────────────────┬─────────────────────────────────────────────┘
                       │
                       ▼
   ┌─────────────────────────────────────────────────────────────────┐
   │  STAGE 2 — VALIDATION AGENT                                     │
   │                                                                  │
   │  Deterministic rule engine (pure Python + SQLite)               │
   │    ✓ Vendor name not blank                                       │
   │    ✓ Due date parseable                                          │
   │    ✓ Currency is USD                                             │
   │    ✓ No negative quantities                                      │
   │    ✓ Aggregate quantities per item (handles duplicate lines)     │
   │    ✓ Each item exists in inventory                               │
   │    ✓ Each item has stock > 0                                     │
   │    ✓ Requested quantity ≤ available stock                        │
   │          │                                                        │
   │          ▼                                                        │
   │    ValidationResult (passed: bool, flags: list, item_checks)    │
   └───────────────────┬─────────────────────────────────────────────┘
                       │
                       ▼
   ┌─────────────────────────────────────────────────────────────────┐
   │  STAGE 3 — APPROVAL AGENT  (reflection / critique loop)         │
   │                                                                  │
   │  Multi-turn Claude conversation:                                 │
   │                                                                  │
   │  Round 1 — Initial assessment                                    │
   │    Prompt:  invoice summary + validation flags                   │
   │    Output:  recommend approve or reject + key reasons            │
   │                                                                  │
   │  Round 2 — Devil's advocate                                      │
   │    Prompt:  "Argue the opposite. What did you miss?"            │
   │    Output:  critical challenge of Round 1                        │
   │                                                                  │
   │  Round 3 — Final decision (structured via tool)                  │
   │    Prompt:  "Make your definitive final call."                   │
   │    Tool:    record_decision (approved, confidence, reasoning)    │
   │          │                                                        │
   │          ▼                                                        │
   │    ApprovalResult (approved, confidence, all 3 rounds saved)    │
   └───────────────────┬─────────────────────────────────────────────┘
                       │
              ┌────────┴────────┐
              │                 │
         approved?           rejected
              │                 │
              ▼                 ▼
   ┌──────────────────┐   ┌──────────────┐
   │  STAGE 4         │   │  PIPELINE     │
   │  PAYMENT AGENT   │   │  ENDS with    │
   │                  │   │  rejection    │
   │  mock_payment()  │   │  log          │
   │  → success       │   └──────────────┘
   └──────────────────┘

   Output: PipelineResult
     - invoice (extracted data)
     - validation (flags + item checks)
     - approval (all 3 rounds + final decision)
     - payment (receipt or None)
     - overall_status: "paid" | "rejected" | "error"
```

### File Structure

```
invoice_agent/
│
├── app.py                  ← Streamlit web UI
├── main.py                 ← CLI entry point
├── pipeline.py             ← Orchestrates all 4 agents
├── models.py               ← Shared Pydantic data models
├── setup_db.py             ← Creates and seeds inventory.db
├── inventory.db            ← SQLite inventory (auto-created)
│
├── agents/
│   ├── __init__.py
│   ├── ingestion.py        ← Stage 1: parse + Claude extraction
│   ├── validation.py       ← Stage 2: deterministic rule checks
│   ├── approval.py         ← Stage 3: 3-round Claude reflection loop
│   └── payment.py          ← Stage 4: mock payment processor
│
└── data/
    └── invoices/           ← Test invoice files (17 files, 7 formats)
```

---

## 3. Data Models

All agents communicate through Pydantic models defined in `models.py`. No raw dicts are passed between stages — this enforces a contract and makes the system type-safe.

### `LineItem`
```
item        str     Normalised item name (e.g. "WidgetA", not "Widget A")
quantity    float   Ordered quantity (may be negative — flagged as error)
unit_price  float   Price per unit in USD
amount      float   Line total (optional — may be absent or miscalculated)
note        str     Optional note (e.g. "Volume discount", "Rush order")
```

### `Invoice`
```
invoice_number       str              e.g. "INV-1001"
vendor               str              Supplier name
date                 str | None       YYYY-MM-DD or None if missing
due_date             str | None       YYYY-MM-DD or None if missing/invalid
line_items           List[LineItem]   All ordered items
subtotal             float | None     Pre-tax total
tax_amount           float | None
total                float            Grand total (used for approval threshold)
currency             str              ISO code — "USD", "EUR", etc.
payment_terms        str | None       e.g. "Net 30"
fraud_signals        List[str]        Detected during ingestion
data_quality_issues  List[str]        Detected during ingestion
source_file          str              Path to original file
raw_content          str              Original file text (shown in UI)
```

### `ValidationResult`
```
passed       bool             True only if ALL checks pass
flags        List[str]        Human-readable list of every issue found
item_checks  List[ItemCheck]  Per-item stock check results
```

### `ItemCheck`
```
item       str           Item name
requested  float         Total quantity requested (aggregated across all lines)
in_stock   int | None    Current inventory level (None if item not found)
status     str           "ok" | "exceeded" | "unknown" | "zero_stock" | "negative"
```

### `ApprovalResult`
```
approved             bool    Final binary decision
initial_assessment   str     Claude's Round 1 reasoning (full text)
critique             str     Claude's Round 2 devil's advocate (full text)
final_reasoning      str     Synthesised 2–4 sentence justification
confidence           str     "high" | "medium" | "low"
requires_vp_review   bool    True for high-value or borderline cases
```

### `PaymentResult`
```
processed   bool    Always True in mock
status      str     "success"
vendor      str
amount      float
currency    str
timestamp   str     ISO 8601 datetime
```

### `PipelineResult`  ← top-level output
```
source_file     str                       Path to input file
invoice         Invoice | None            Set after ingestion
validation      ValidationResult | None   Set after validation
approval        ApprovalResult | None     Set after approval
payment         PaymentResult | None      Set after payment (if approved)
stage_reached   str                       Last stage completed
overall_status  str                       "paid" | "rejected" | "error"
error           str | None                Exception detail if something crashed
```

---

## 4. Agent Deep-Dives

### 4.1 Ingestion Agent

**File:** `agents/ingestion.py`

**Purpose:** Read an invoice in any format and return a structured `Invoice` model.

> **Real-world ingestion flow:** In a production deployment, a dedicated email-retrieval agent would sit in front of this stage. It would poll the company inbox at a configured frequency (e.g. every 5 minutes), identify emails with invoice attachments, download those attachments, and pass each file path into this ingestion agent. The four-stage pipeline itself remains unchanged — the email agent is purely a feeder that replaces the manual file-drop step.

#### Format Readers

| Format | Reader | Notes |
|--------|--------|-------|
| `.txt` | `open()` with UTF-8 | Handles plain text, email-format invoices |
| `.json` | `open()` as text | JSON structure passed verbatim to Claude |
| `.csv` | `open()` as text | Both key-value (INV-1006) and tabular (INV-1007) formats |
| `.xml` | `open()` as text | XML tags passed verbatim to Claude |
| `.pdf` | `pdfplumber.open()` | Extracts raw text from all pages; falls back to `.txt` companion if pdfplumber fails |

All readers return the file contents as a plain string. Format-specific parsing is deliberately avoided — Claude handles the interpretation.

#### Why raw text → Claude (not format-specific parsers)?

A rule-based approach would need a separate parser for every vendor's template. The 17 test invoices alone span 7 formats with wildly different field names ("Vendor:" vs "Vndr:" vs "FROM:"), date formats ("2026-01-15" vs "Jan 30 2026" vs "26-Jan-2O26"), and layouts. Claude normalises all of this in a single API call.

#### Claude call — Tool Use

The agent calls Claude with `tool_choice: {"type": "any"}`, which forces Claude to call the `extract_invoice_data` tool and return a structured JSON payload. This guarantees the output shape regardless of input format.

**System prompt (condensed):**
```
You are an invoice data extraction specialist.
- Normalise item names: remove internal spaces (Widget A → WidgetA)
- Correct obvious field-name typos but preserve vendor names as-is
- Dates must be YYYY-MM-DD; if relative ("yesterday") or missing, set null
- Flag ALL fraud signals: urgency language, wire transfer requests
- Flag ALL data quality issues: negative quantities, missing vendor, math errors
- Currency: detect from symbols ($=USD, €=EUR) and return the ISO code
- If the same item appears multiple times, list each line separately
```

**Tool schema fields extracted:**
- `invoice_number`, `vendor`, `date`, `due_date`
- `line_items[]` → `{item, quantity, unit_price, note}`
- `subtotal`, `tax_amount`, `total`, `currency`, `payment_terms`
- `fraud_signals[]` — urgency language, wire transfer requests, unusual amounts
- `data_quality_issues[]` — negative quantities, invalid dates, missing fields, math errors

#### Item Name Normalisation

Claude is instructed to remove internal spaces from item names so they match the inventory database:

| Raw in invoice | Normalised |
|----------------|-----------|
| `Widget A` | `WidgetA` |
| `Gadget X` | `GadgetX` |
| `WidgetA (rush order)` | item=`WidgetA`, note=`rush order` |
| `SuperGizmo` | `SuperGizmo` (kept as-is — unknown item) |

---

### 4.2 Validation Agent

**File:** `agents/validation.py`

**Purpose:** Deterministic, auditable checks against the inventory database and business rules. No LLM — this stage must be fast, consistent, and explainable.

#### Checks (in order)

**1. Carry over ingestion flags**
Any fraud signals or data quality issues detected by Claude are immediately surfaced as validation flags, so the approval agent sees a complete picture.

**2. Vendor name**
Empty vendor → flag. Cannot process a payment to an unknown party.

**3. Due date**
`null` due date → flag. Needed for scheduling and payment prioritisation.

**4. Currency**
Non-USD currency → flag for manual FX review. INV-1014 is in EUR — flagged here.

**5. Negative quantities**
Any `quantity < 0` → flag. Could indicate a credit note or data error.

**6. Aggregate quantities per item**
```python
aggregated: dict[str, float] = defaultdict(float)
for line_item in invoice.line_items:
    aggregated[line_item.item] += line_item.quantity
```
This is critical for INV-1013, which has the same item (WidgetA, WidgetB, GadgetX) across multiple lines with different notes (volume discount, expedited, replacement). A naive line-by-line check would pass each line individually while the total exceeds stock.

**7. Inventory checks** (per aggregated item)

| Item in DB? | Stock | Requested ≤ Stock | Result |
|-------------|-------|-------------------|--------|
| No | — | — | `unknown` |
| Yes | 0 | — | `zero_stock` |
| Yes | > 0 | Yes | `ok` |
| Yes | > 0 | No | `exceeded` |

**`passed` is True only if the flags list is completely empty after all checks.**

#### Example — INV-1013 aggregation

INV-1013 has 8 line items. Aggregated GadgetX total: 5 + 3 + 1 = **9**, but only 5 in stock → `exceeded` flag.

```
Line items:      GadgetX×5, GadgetX×3 (expedited), GadgetX×1 (sample)
Naive check:     5 ≤ 5 ✓, 3 ≤ 5 ✓, 1 ≤ 5 ✓  ← WRONG, would pass
Aggregate check: 9 > 5  ← CORRECT, fails
```

---

### 4.3 Approval Agent

**File:** `agents/approval.py`

**Purpose:** Make a reasoned, auditable approve/reject decision using a 3-round reflection loop.

#### Why a Reflection Loop?

A single-prompt LLM call tends to anchor on the first interpretation and rarely challenges its own reasoning. The reflection loop forces Claude to:
1. Form an initial view
2. Actively argue against it
3. Synthesise both perspectives into a final, more robust decision

This mirrors how a real financial approval committee operates: propose → challenge → decide.

#### The Three Rounds

**Round 1 — Initial Assessment**

Input: invoice summary (all fields + amounts) + validation flags + fraud signals

Special conditions injected into the prompt:
- `total >= $10,000` → "HIGH-VALUE ALERT: This invoice exceeds the $10,000 threshold and requires enhanced scrutiny."
- `fraud_signals not empty` → "CRITICAL: Fraud signals have been detected. These must be the primary focus."

Output: Claude's initial recommendation + supporting reasons (free-form text, saved as `initial_assessment`)

**Round 2 — Devil's Advocate**

The agent detects the Round 1 recommendation from the text ("approve" / "reject") and prompts Claude to argue the opposite direction:

```python
critique_direction = "reject" if "approve" in r1_lower else "approve"
```

Prompt: "Argue for the opposite: why should we {critique_direction} instead? What risks did you underweight? What additional information would change your mind?"

Output: Counterargument (free-form text, saved as `critique`)

**Round 3 — Final Decision**

Claude is given all prior context (the full conversation) and forced to call the `record_decision` tool, which produces a structured output:

```json
{
  "approved": false,
  "confidence": "high",
  "final_reasoning": "The invoice references FakeItem with zero inventory...",
  "requires_vp_review": false
}
```

Using `tool_choice: {"type": "any"}` guarantees this structured response.

#### Conversation Structure

All three rounds are maintained as a single multi-turn Claude conversation:

```python
messages = []
messages.append({"role": "user", "content": round1_prompt})
r1 = claude.messages.create(messages=messages)
messages.append({"role": "assistant", "content": r1.content[0].text})

messages.append({"role": "user", "content": round2_prompt})
r2 = claude.messages.create(messages=messages)
messages.append({"role": "assistant", "content": r2.content[0].text})

messages.append({"role": "user", "content": final_prompt})
r3 = claude.messages.create(messages=messages, tools=[FINAL_DECISION_TOOL])
```

Claude has full visibility of all prior rounds when making the final call.

#### High-Value Threshold

Invoices at or above **$10,000** get an additional prompt instruction emphasising enhanced scrutiny. The agent may still approve them (e.g. a clean, well-documented $12K order from a known vendor) but must explicitly address the elevated risk in its reasoning.

---

### 4.4 Payment Agent

**File:** `agents/payment.py`

**Purpose:** Simulate the payment API call. In production, this would integrate with a banking API (e.g. Stripe, JP Morgan Payments, or ACH via Plaid).

Current implementation:
```python
def run(self, invoice: Invoice) -> PaymentResult:
    # In production: call banking API with invoice.total, invoice.vendor, etc.
    return PaymentResult(
        processed=True,
        status="success",
        vendor=invoice.vendor,
        amount=invoice.total,
        currency=invoice.currency,
        timestamp=datetime.now().isoformat(),
    )
```

The mock always returns success. A production implementation would handle: insufficient funds, bank routing errors, duplicate payment detection, and FX conversion for non-USD invoices.

---

## 5. Pipeline Orchestration

**File:** `pipeline.py`

The pipeline runs all four agents sequentially and collects results into a single `PipelineResult`. Key design decisions:

**1. The approval agent always runs, even if validation fails.**

A failed validation doesn't silently drop the invoice — the approval agent sees the flags and produces a reasoned rejection with a documented audit trail. This is important for compliance: you need to be able to explain *why* an invoice was rejected, not just that it was.

**2. Payment only runs if approved.**

```python
if result.approval.approved:
    result.payment = PaymentAgent().run(result.invoice)
    result.overall_status = "paid"
else:
    result.overall_status = "rejected"
```

**3. Each stage is wrapped in try/except.**

An exception in any stage sets `result.overall_status = "error"` and `result.error = traceback`, then returns early. The partial result (e.g. a successful ingestion before a validation crash) is preserved for debugging.

**4. `on_stage` callback for live UI updates.**

```python
def run_pipeline(invoice_path, api_key, on_stage=None):
    ...
    if on_stage: on_stage("ingestion")
```

The Streamlit UI passes a callback that updates the `st.status()` component in real time. The CLI passes a function that prints to stdout.

---

## 6. Inventory Database

**File:** `setup_db.py` → creates `inventory.db`

Schema:
```sql
CREATE TABLE inventory (
    item        TEXT PRIMARY KEY,
    stock       INTEGER NOT NULL,
    unit_price  REAL,
    category    TEXT
)
```

Seed data:

| Item | Stock | Unit Price | Notes |
|------|-------|-----------|-------|
| WidgetA | 15 | $250 | Enough for most invoices |
| WidgetB | 10 | $500 | INV-1007 requests 15 — will fail |
| GadgetX | 5 | $750 | INV-1002 requests 20 — will fail |
| FakeItem | 0 | $1,000 | Zero stock — triggers fraud flag |

Items **not** in the database (deliberately absent):
- `WidgetC` — INV-1016
- `SuperGizmo` — INV-1008
- `MegaSprocket` — INV-1008

These trigger the `unknown item` flag in validation.

---

## 7. Test Invoice Catalog

All 17 test files are in `data/invoices/`. The table below maps each invoice to its expected pipeline outcome.

| Invoice | Format | Key Challenge | Validation | Expected Outcome |
|---------|--------|--------------|-----------|-----------------|
| INV-1001 | TXT | Clean baseline | ✅ Pass | Paid |
| INV-1002 | TXT | Typos everywhere; GadgetX×20 > stock=5; total $15K | ❌ Stock exceeded | Rejected |
| INV-1003 | TXT | Fraudster LLC; FakeItem (0 stock); "URGENT wire transfer" | ❌ Fraud + zero stock | Rejected |
| INV-1004 | JSON | Clean, well-structured | ✅ Pass | Paid |
| INV-1004_revised | JSON | R1 revision; adds GadgetX×5 (exactly uses all stock) | ✅ Pass | Paid |
| INV-1005 | JSON | GadgetX×8 > stock=5; total $15,225 (high value) | ❌ Stock exceeded | Rejected |
| INV-1006 | CSV | Key-value format (not tabular) | ✅ Pass | Paid |
| INV-1007 | CSV | Tabular CSV; WidgetA×20 > stock=15; WidgetB×15 > stock=10 | ❌ Two items exceeded | Rejected |
| INV-1008 | TXT | Email format; SuperGizmo + MegaSprocket not in DB | ❌ Unknown items | Rejected |
| INV-1009 | JSON | Empty vendor; null address; negative quantity; total = -$250 | ❌ Multiple failures | Rejected |
| INV-1010 | TXT | Extra charges (shipping); WidgetA appears twice (8+4=12) | ✅ Pass (12 ≤ 15) | Paid |
| INV-1011 | PDF+TXT | Clean PDF | ✅ Pass | Paid |
| INV-1012 | PDF+TXT | OCR artefacts: `2O26`, `3,500.O0`; spacing in names | ✅ Pass (if normalised) | Paid |
| INV-1013 | JSON+PDF | 8 lines; GadgetX total = 5+3+1 = 9 > stock=5; total $22,562 | ❌ Aggregation fails | Rejected |
| INV-1014 | XML | EUR currency (not USD) | ❌ Non-USD currency | Rejected/Flagged |
| INV-1015 | CSV | Clean tabular CSV | ✅ Pass | Paid |
| INV-1016 | JSON | WidgetC not in inventory | ❌ Unknown item | Rejected |

### Interesting Edge Cases Explained

**INV-1002 — Typo-ridden invoice**
The raw text uses: `Vndr:`, `Inv #:`, `Dt:`, `Due Dt:`, `Itms:`, `Amt:`, `Pymnt Terms:`.
Claude's ingestion normalises all of these despite never having seen this vendor's format.

**INV-1003 — Fraud invoice**
Multiple signals: unknown vendor ("Fraudster LLC"), zero-stock item, $100,000 total, `Due Date: yesterday`, and the note "URGENT - Pay immediately to avoid penalties!!! Wire transfer preferred." Claude flags all of these during ingestion and the approval agent should catch this even if validation somehow passed.

**INV-1009 — Data integrity failure**
Quantity of `-5` for WidgetA. The subtotal is listed as $1,000 but total is -$250. Missing vendor name (empty string) and null address. The system must not process a payment to an unnamed entity.

**INV-1010 — Duplicate item lines**
WidgetA appears twice: `WidgetA × 8` and `WidgetA (rush order) × 4`. The ingestion agent extracts these as two separate line items. The validation agent aggregates them: 8 + 4 = 12 ≤ stock of 15 → passes.

**INV-1012 — OCR artefacts**
The date "26-Jan-2O26" contains a letter O instead of zero. The line total "3,500.O0" also has a letter O. The vendor name has inconsistent spacing ("Widget A", "Gadget X"). Claude corrects all of these during extraction.

**INV-1013 — Aggregation trap**
Has 8 line items for 3 products with notes: regular, volume discount, expedited, replacement, sample. GadgetX totals: 5 + 3 + 1 = 9, but only 5 in stock. A naive per-line check would pass (each individual line ≤ 5), but the aggregated check correctly fails.

---

## 8. User Interface

**File:** `app.py` — Streamlit web application

### Single Invoice Tab

```
┌─────────────────────────────────────────────────────────────────┐
│ Sidebar                  │ Main area                            │
│                          │                                       │
│ [API Key ••••••••]       │ [Single Invoice] [Batch Processing]  │
│                          │                                       │
│ Pipeline stages:         │ Input source: ● Test invoices        │
│ 1. Ingestion             │               ○ Upload file          │
│ 2. Validation            │                                       │
│ 3. Approval              │ Invoice file: [dropdown ▼]           │
│ 4. Payment               │                                       │
│                          │ [Run Pipeline ▶]                     │
│ Inventory DB: ✅ Ready   │                                       │
│                          │ ┌─ Pipeline output ──────────────┐   │
│                          │ │                                 │   │
│                          │ │ [APPROVED & PAID]               │   │
│                          │ │ Invoice: INV-1001               │   │
│                          │ │ Total: $5,000  Vendor: ...      │   │
│                          │ │                                 │   │
│                          │ │ ▼ 🔍 Stage 1 — Ingestion       │   │
│                          │ │ ▼ ✅ Stage 2 — Validation      │   │
│                          │ │ ▼ ✅ Stage 3 — Approval        │   │
│                          │ │ ▼ 💳 Stage 4 — Payment         │   │
│                          │ └─────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

**Stage 1 (Ingestion) expander shows:**
- Raw file content (left column)
- Extracted line items table (right column)
- Fraud signals and data quality issues (if any)

**Stage 2 (Validation) expander shows:**
- Pass/fail status
- All flags as a bullet list
- Inventory check table: item, requested qty, in-stock qty, status icon

**Stage 3 (Approval) expander shows:**
- Final decision badge (APPROVED / REJECTED) with confidence
- VP escalation warning if `requires_vp_review = True`
- Final reasoning text
- Round 1 (initial assessment) in a sub-expander
- Round 2 (devil's advocate critique) in a sub-expander

**Stage 4 (Payment) expander shows:**
- Payment confirmation with amount, vendor, timestamp
- Or rejection message if invoice was not approved

### Batch Processing Tab

Processes all invoices in `data/invoices/` sequentially, shows a live progress bar, then renders:
- A summary table: file, invoice #, vendor, total, validation status, approval, outcome
- Four metrics: Total processed, Approved count, Rejected count, Errors

---

## 9. Running the System

### Prerequisites

```bash
# Install dependencies
pip install anthropic streamlit pydantic pdfplumber pandas

# Set up inventory database (run once)
python setup_db.py

# Set your API key (or enter it in the UI sidebar)
export ANTHROPIC_API_KEY=sk-ant-...
```

### Option A — Streamlit UI

```bash
streamlit run app.py
# Opens at http://localhost:8501
```

1. Enter your Anthropic API key in the sidebar
2. **Single Invoice tab**: select an invoice from the dropdown → Run Pipeline
3. **Batch tab**: click Run All Invoices → view summary table

### Option B — Command Line

```bash
# Process a single invoice
python main.py --invoice_path data/invoices/invoice_1001.txt

# Use a specific API key
python main.py --invoice_path data/invoices/invoice_1003.txt --api_key sk-ant-...
```

CLI output example:
```
Processing: data/invoices/invoice_1003.txt
============================================================
Stage 1 — Ingestion (Claude extraction)...
Stage 2 — Validation (inventory check)...
Stage 3 — Approval (3-round reflection)...
============================================================
RESULT
============================================================
Invoice:   INV-1003
Vendor:    Fraudster LLC
Total:     $100,000.00 USD
Fraud signals: ['URGENT payment demand', 'Wire transfer request', ...]

Validation: FAILED
  ! FRAUD SIGNAL: URGENT payment demand with penalty threats
  ! FRAUD SIGNAL: Wire transfer payment requested
  ! Item 'FakeItem' has zero stock — suspicious order.

Approval:  REJECTED (confidence: high)
Reasoning: This invoice exhibits multiple serious fraud indicators...

Final status: REJECTED
```

---

## 10. Key Design Decisions

### LLM for extraction, rules for validation

The ingestion agent uses Claude because extraction requires understanding of messy, varied, natural-language documents. The validation agent uses pure Python + SQLite because inventory checks are deterministic rules that must be consistent, fast, and auditable without LLM latency or cost.

Mixing both is intentional: use AI where human-level flexibility is needed; use code where exactness is required.

### Tool use (not prompt-to-JSON)

Both Claude calls that need structured output use the Anthropic tool use API with `tool_choice: {"type": "any"}`. This forces the model to populate a JSON schema rather than producing free-form text that then needs fragile parsing. If Claude doesn't call the tool, the code raises an explicit error rather than silently parsing something malformed.

### Approval runs even on validation failure

The approval agent sees validation flags and produces a documented, reasoned rejection rather than a silent drop. This creates a complete audit trail — every invoice gets a human-readable explanation of exactly why it was paid or not.

### Quantity aggregation before stock check

The validation agent sums all quantities for each item across all line items before checking stock. Without this, INV-1013 would pass (each individual GadgetX line is within stock limits) when the total is not.

### Conversation maintained across all 3 approval rounds

All three rounds are sent as a single multi-turn conversation (`messages` list grows with each round). This means Claude in Round 3 has full context of both its own Round 1 recommendation and its Round 2 challenge — it synthesises rather than starting over.

### PDF with TXT fallback

If `pdfplumber` is not installed or the PDF is image-only (scanned), the reader looks for a `.txt` companion file in the same directory. The test suite provides these for INV-1011, INV-1012, and INV-1013.

---

## 11. Extension Points

| Extension | Where to change | Notes |
|-----------|----------------|-------|
| Add a new inventory item | `setup_db.py` | Add a row to the `INSERT` statement and re-run |
| Add a new file format | `agents/ingestion.py` → `read_file()` | Add an `elif ext == ".xlsx"` branch |
| Change the $10K approval threshold | `agents/approval.py` → `HIGH_VALUE_THRESHOLD` | |
| Add a vendor whitelist / blacklist | `agents/validation.py` | Query a `vendors` table in SQLite |
| Add duplicate invoice detection | `agents/validation.py` | Check `invoice_number` against a `processed_invoices` table |
| Real payment API | `agents/payment.py` → `PaymentAgent.run()` | Replace the mock with a real API call |
| Add email notification on rejection | `pipeline.py` | Send email after `result.overall_status = "rejected"` |
| Persist results to a DB | `pipeline.py` | Write `result.model_dump()` to SQLite or Postgres after each run |
| Switch LLM provider | `agents/ingestion.py` and `agents/approval.py` | Replace `anthropic.Anthropic` with any OpenAI-compatible client |


---

## 12. Note on Real-World Email Ingestion

In a production scenario, invoices arrive as email attachments rather than files placed on disk. An email-retrieval agent would be added as a pre-stage before ingestion: it polls the company mailbox at a configured frequency, downloads invoice attachments from new emails, and feeds each file path into the existing 4-stage pipeline. See the real-world ingestion note in section 4.1 for details.

---

## 13. Code Review: Bugs Fixed & Edge Cases

A full 360 audit was performed across every file. The following bugs were identified, explained, and fixed. The table is grouped by severity.

---

### Bugs (would break the pipeline at runtime)

#### 1. `agents/ingestion.py` — PDF fallback path used string `.replace()`

**Before:**
```python
txt_path = path.replace(".pdf", ".txt")
```
**Problem:** `str.replace()` replaces the *first* occurrence of `.pdf` anywhere in the string. A path like `C:/my.pdfs/invoice.pdf` becomes `C:/my.txts/invoice.pdf` — the wrong directory.

**After:**
```python
txt_companion = str(Path(path).with_suffix(".txt"))
```
`Path.with_suffix()` only changes the final extension, regardless of what appears earlier in the path.

---

#### 2. `agents/ingestion.py` — Scanned/image PDFs returned empty string to Claude

**Problem:** `pdfplumber` successfully opens a scanned PDF but extracts `""` because the file contains images, not text. This empty string was sent to Claude, which would return an empty extraction or hallucinate data.

**Fix:** After pdfplumber extraction, if `text.strip()` is empty, the agent now checks for a `.txt` companion file before raising a clear error:
```python
if not text and os.path.exists(txt_companion):
    return _read_txt(txt_companion)
if not text:
    raise RuntimeError("PDF produced no extractable text (scanned image). Provide a .txt companion.")
```

---

#### 3. `agents/ingestion.py` — `max_tokens=1024` could truncate the tool call response

**Problem:** For a complex invoice with 8+ line items, fraud signals, and quality flags, the JSON payload Claude must produce inside the `extract_invoice_data` tool call can approach 1024 tokens. If it hits the limit mid-call, the tool block is absent and the pipeline raises `RuntimeError: did not call the extraction tool`.

**Fix:** Raised to `max_tokens=2048`.

---

#### 4. `agents/ingestion.py` — `KeyError` on line item construction

**Before:**
```python
LineItem(
    item=li["item"],          # KeyError if Claude omits this field
    quantity=li["quantity"],  # KeyError if Claude omits this field
    ...
)
```
**Problem:** If Claude returns a partial tool call (network timeout, API hiccup), accessing required dict keys raises `KeyError` and crashes the ingestion stage.

**Fix:** Changed to `.get()` with safe defaults, and skip any line item with no item name:
```python
LineItem(
    item=li.get("item", "UNKNOWN"),
    quantity=float(li.get("quantity", 0)),
    unit_price=float(li.get("unit_price", 0)),
    ...
)
for li in data.get("line_items", [])
if li.get("item")
```

---

#### 5. `agents/approval.py` — `IndexError` if API returns empty content

**Before:**
```python
initial_assessment = r1.content[0].text
```
**Problem:** If the Anthropic API returns an empty content list (e.g. after a retry on a 429 rate-limit), `r1.content[0]` raises `IndexError`.

**Fix:** Added an explicit guard before both Round 1 and Round 2 access:
```python
if not r1.content:
    raise RuntimeError("Approval agent Round 1 returned empty content from API.")
initial_assessment = r1.content[0].text
```

---

#### 6. `agents/approval.py` — `max_tokens=400` for Round 3 was too low

**Problem:** The Round 3 tool call must encode `final_reasoning` (2–4 sentences), `confidence`, `approved`, and `requires_vp_review` inside a JSON tool call. 400 tokens is too tight for a complex invoice. Hitting the limit means the tool block is absent and the unreliable text fallback fires.

**Fix:** Raised to `max_tokens=600`.

---

#### 7. `agents/approval.py` — Fallback approval logic was inverted

**Before:**
```python
approved = "reject" not in final_text.lower()
```
**Problem:** Any sentence containing the word "reject" — including "there is no reason to reject this invoice" — would set `approved=False`, incorrectly rejecting a legitimate invoice.

**Fix:** Replaced with explicit phrase matching:
```python
_text_approve = any(p in ft_lower for p in ("approve", "approved", "should be paid", ...))
_text_reject  = any(p in ft_lower for p in ("reject", "rejected", "do not pay", ...))
approved = _text_approve and not _text_reject
```
Additionally, the fallback now always sets `requires_vp_review=True` so a human reviews any case where the structured tool call failed.

---

#### 8. `app.py` — Division by zero in batch metrics

**Before:**
```python
c2.metric("Approved", paid, delta=f"{paid/total:.0%}")
```
**Problem:** If the `data/invoices/` directory exists but contains no files with supported extensions, `invoice_files` is empty, `results` is empty, `total=0`, and `paid/total` crashes with `ZeroDivisionError`.

**Fix:**
```python
delta=f"{paid/total:.0%}" if total else "—"
```

---

#### 9. `agents/payment.py` — No guard on negative total before "paying"

**Problem:** INV-1009 has `total = -$250`. If it somehow reached the payment stage (e.g. approval logic error), `PaymentAgent.run()` would record a payment of -$250 with no error.

**Fix:** Added an explicit check at the top of `run()`:
```python
if amount <= 0:
    raise ValueError(f"Cannot process payment: invoice total is ${amount:,.2f}.")
```

---

### Edge cases fixed (incorrect behaviour, not crashes)

#### 10. `agents/approval.py` — Devil's advocate direction heuristic was too simplistic

**Before:**
```python
if "approve" in r1_lower and "reject" not in r1_lower:
    critique_direction = "reject"
```
**Problem:** This fails on nuanced responses. "I cannot approve this without more information" contains "approve" but is clearly leaning toward rejection. "I see no reason to reject" contains "reject" and would trigger the wrong direction.

**Fix:** Replaced with explicit recommendation phrases:
```python
_lean_approve = any(p in r1_lower for p in (
    "recommend approval", "recommend approving", "should approve", ...
))
_lean_reject = any(p in r1_lower for p in (
    "recommend rejection", "recommend rejecting", "should reject", ...
))
```
When ambiguous (neither phrase matched), defaults to arguing for rejection — the more cautious direction.

---

#### 11. `agents/validation.py` — `due_date` check only tested for `None`

**Problem:** Claude might return `"TBD"`, `"N/A"`, `"asap"`, or `"2026-01"` (partial date) instead of `null` for an unparseable date. These non-null values bypassed the `due_date is None` check and appeared valid.

**Fix:** Added a regex check on any non-null value:
```python
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

elif not self._DATE_RE.match(invoice.due_date):
    flags.append(f"Due date '{invoice.due_date}' is not a valid YYYY-MM-DD date.")
```

---

#### 12. `agents/validation.py` — Negative or zero total not flagged

**Problem:** INV-1009 has `total = -$250`. The validation agent never checked the total sign, so it passed through to the approval agent without a dedicated flag for this obvious data error.

**Fix:**
```python
if invoice.total <= 0:
    flags.append(f"Invoice total is ${invoice.total:,.2f} — zero or negative totals cannot be paid.")
```

---

#### 13. `agents/validation.py` — Empty `line_items` not flagged

**Problem:** An invoice with zero line items would pass all stock checks (there is nothing to check). The approval agent would be asked to approve a payment for nothing.

**Fix:**
```python
if not invoice.line_items:
    flags.append("Invoice contains no line items — nothing to validate or pay for.")
```

---

#### 14. `app.py` — Uploaded files polluted the test invoice dropdown

**Problem:** Uploaded files were saved directly to `data/invoices/`:
```python
tmp_path = Path(__file__).parent / "data" / "invoices" / uploaded.name
```
They permanently appeared in the "Test invoices" dropdown on every subsequent session, indistinguishable from the 17 test cases.

**Fix:** Uploads now go to `data/uploads/`, which the dropdown does not scan.

---

### Code quality fixes

#### 15. SQLite connections not in context managers

**Files:** `agents/validation.py`, `setup_db.py`

**Before:** `conn = sqlite3.connect(...)` / `conn.close()` — connection leaks if an exception is raised between the two lines.

**Fix:** Both files now use `with sqlite3.connect(...) as conn:` which guarantees the connection is closed and the transaction is rolled back on error.

---

#### 16. `agents/payment.py` — Naive local timestamp

**Before:**
```python
timestamp = datetime.now().isoformat()
```
Produces `"2026-07-14T09:31:00.123"` — ambiguous (is this UTC? BST? IST?). Payment records with no timezone are unreliable for audit trails.

**Fix:**
```python
from datetime import datetime, timezone
timestamp = datetime.now(timezone.utc).isoformat()
```
Now produces `"2026-07-14T09:31:00.123+00:00"`.

---

#### 17. `agents/payment.py` — `print()` used for payment logging

`print()` goes to stdout and is invisible to any log aggregator, monitoring tool, or file handler. Replaced with:
```python
import logging
logger = logging.getLogger(__name__)
logger.info("Payment processed: %s %.2f %s to '%s' for %s", ...)
```

---

#### 18. `app.py` — Dead `stages_done` variable

```python
stages_done = []         # created
...
stages_done.append(stage)  # populated
# never read
```
The list was populated inside the `on_stage` callback but never used anywhere after. Removed.

---

### Known remaining limitations (not fixed — require design decisions)

| Limitation | Risk | What's needed |
|------------|------|---------------|
| No duplicate invoice detection | Same invoice file processed twice → double payment | Add `processed_invoices` table; check `invoice_number` before approval |
| Mock payment has no idempotency key | Retry after network timeout → second payment | Generate a UUID per pipeline run; pass to payment API |
| No retry on Anthropic API failures | Transient 529/5xx → pipeline error instead of retry | Wrap Claude calls with exponential backoff |
| Stock levels are read-only | Approved invoice doesn't deduct stock | Add `UPDATE inventory SET stock = stock - qty WHERE item = ?` in payment stage |
| No authentication on the Streamlit app | Anyone with the URL can run the pipeline | Add `st.secrets`-based login or deploy behind a VPN |
| `source_file` stores absolute paths | Leaks filesystem structure in exported results | Store only `Path(source_file).name` in exported records |
