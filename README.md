# Galatiq Invoice Processing Agent

A multi-agent pipeline that automates end-to-end invoice processing — from raw file ingestion to payment — using Claude as the AI backbone.

Built as a technical case study based on [Galatiq AI's invoice processing scenario](https://github.com/galatiq-ai/galatiq-case-invoices): Acme Corp receives 500+ invoices/month by email, processes them manually with a 30% error rate, 5-day turnaround, and ~$2M/year in wasted cost.

---

## What it does

```
Invoice file  →  Stage 1: Ingestion  →  Stage 2: Validation  →  Stage 3: Approval  →  Stage 4: Payment
(any format)     Claude extracts         SQLite stock check      3-round reflection     Mock banking API
                 structured data         + business rules        loop (Claude)
```

| Stage | Tech | What happens |
|-------|------|-------------|
| Ingestion | Claude + tool use | Reads PDF/TXT/JSON/CSV/XML; normalises typos, OCR artefacts, item names; detects fraud signals |
| Validation | Python + SQLite | Checks vendor, due date, currency, stock levels, quantity aggregation across duplicate line items |
| Approval | Claude (3-turn conversation) | Round 1: initial assessment → Round 2: devil's advocate → Round 3: structured final decision |
| Payment | Mock API | Records payment with UTC timestamp; raises on negative totals |

---

## Key features

- **Handles 7 invoice formats** — PDF (with scanned fallback), TXT, JSON (structured + key-value), CSV (tabular + key-value), XML, email body
- **Fraud detection** — urgency language, wire transfer requests, zero-stock items flagged during ingestion
- **Quantity aggregation** — items split across multiple line items are summed before stock check (handles INV-1013: GadgetX × 5 + 3 + 1 = 9, fails at stock = 5)
- **3-round reflection loop** — approval agent argues against itself before committing; high-value (≥ $10K) invoices get enhanced scrutiny
- **Fully auditable** — every stage's reasoning is preserved in `PipelineResult`; the UI shows all 3 approval rounds

---

## Project structure

```
invoice_agent/
├── agents/
│   ├── ingestion.py    ← Claude tool use extraction
│   ├── validation.py   ← SQLite inventory checks
│   ├── approval.py     ← 3-round reflection loop
│   └── payment.py      ← mock payment processor
├── models.py           ← Pydantic shared models
├── pipeline.py         ← 4-stage orchestration
├── setup_db.py         ← SQLite DB creation + seeding
├── main.py             ← CLI entry point
├── app.py              ← Streamlit web UI
└── data/invoices/      ← 17 test invoice files (7 formats)
```

---

## Quick start

```bash
# 1. Install dependencies
pip install anthropic streamlit pydantic pdfplumber pandas

# 2. Create the inventory database
python setup_db.py

# 3a. Run the Streamlit UI
streamlit run app.py

# 3b. Or use the CLI
python main.py --invoice_path data/invoices/invoice_1001.txt
```

Set your Anthropic API key in the UI sidebar, or via environment variable:
```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

---

## Test invoice catalog

17 invoices covering a range of scenarios:

| Invoice | Challenge |
|---------|-----------|
| INV-1001 | Clean baseline — should pay |
| INV-1002 | Field name typos (`Vndr:`, `Dt:`, `Pymnt Terms:`) |
| INV-1003 | Fraud: unknown vendor, zero-stock item, $100K, "URGENT wire transfer" |
| INV-1007 | Two items over stock limit |
| INV-1009 | Empty vendor, negative quantity, total = -$250 |
| INV-1012 | OCR artefacts: `2O26`, `3,500.O0`, spacing in item names |
| INV-1013 | Same item on 8 lines — aggregated qty (9) exceeds stock (5) |
| INV-1014 | EUR currency — requires FX review |

---

## Architecture decisions

**LLM for extraction, rules for validation** — Claude handles the messy, format-agnostic document understanding. SQLite handles the deterministic inventory checks that must be consistent and fast.

**Tool use over prompt-to-JSON** — Both Claude calls that need structured output use `tool_choice: {"type": "any"}`, guaranteeing a typed payload rather than free-form text that needs fragile parsing.

**Approval always runs, even on validation failure** — Every invoice gets a documented, reasoned rejection. The audit trail explains *why*, not just *that* it was rejected.

---

## Full documentation

See [DOCUMENTATION.md](DOCUMENTATION.md) for:
- Complete data model reference
- Agent deep-dives with code examples
- All 17 test case expected outcomes
- Code review findings and edge cases handled
- Known limitations and extension points
