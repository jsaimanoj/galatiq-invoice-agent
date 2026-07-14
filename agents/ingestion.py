"""
Ingestion Agent — Stage 1

Reads any invoice file format (PDF, TXT, JSON, CSV, XML) and uses Claude
to extract structured data into an Invoice model.

Why Claude for extraction?
  Invoices arrive with typos ("Vndr" instead of "Vendor"), OCR artifacts
  ("2O26" with letter-O), email formatting, varied field names, and relative
  dates ("yesterday"). A rule-based parser would need a separate handler for
  every vendor's template. Claude normalises all of this in one call.
"""

from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Optional

import anthropic

from models import Invoice, LineItem

MODEL = "claude-sonnet-4-6"

# ── Tool definition — forces Claude to return a structured JSON payload ────────

EXTRACTION_TOOL = {
    "name": "extract_invoice_data",
    "description": (
        "Extract and normalise all invoice fields from raw document content. "
        "Correct obvious typos. Normalise item names (e.g. 'Widget A' -> 'WidgetA', "
        "'Gadget X' -> 'GadgetX'). Convert dates to YYYY-MM-DD. "
        "Flag fraud signals and data quality issues."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "invoice_number": {
                "type": "string",
                "description": "Invoice number / ID (e.g. INV-1001)"
            },
            "vendor": {
                "type": "string",
                "description": "Vendor / supplier name. Empty string if truly missing."
            },
            "date": {
                "type": "string",
                "description": "Invoice date in YYYY-MM-DD. Null if missing."
            },
            "due_date": {
                "type": "string",
                "description": (
                    "Payment due date in YYYY-MM-DD. Null if missing or unparseable "
                    "(e.g. 'yesterday'). Note the issue in data_quality_issues."
                )
            },
            "line_items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "item": {
                            "type": "string",
                            "description": (
                                "Normalised item name. Remove internal spaces: "
                                "'Widget A' -> 'WidgetA'. Keep 'WidgetA (rush order)' "
                                "as item='WidgetA' with note='rush order'."
                            )
                        },
                        "quantity": {"type": "number"},
                        "unit_price": {"type": "number"},
                        "note": {"type": "string"}
                    },
                    "required": ["item", "quantity", "unit_price"]
                }
            },
            "subtotal": {"type": "number"},
            "tax_amount": {"type": "number"},
            "total": {"type": "number"},
            "currency": {
                "type": "string",
                "description": "ISO 4217 currency code (USD, EUR, GBP …)"
            },
            "payment_terms": {"type": "string"},
            "fraud_signals": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Fraud indicators: urgency language (URGENT, immediate, penalties), "
                    "wire transfer requests, items with 0 stock, implausibly large orders, "
                    "missing vendor info, amount mismatches."
                )
            },
            "data_quality_issues": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Data integrity problems: missing required fields, negative quantities, "
                    "invalid/unparseable dates, math errors, OCR artefacts, non-USD currency."
                )
            }
        },
        "required": ["invoice_number", "vendor", "line_items", "total", "currency"]
    }
}

SYSTEM_PROMPT = """\
You are an invoice data extraction specialist. Given raw invoice content in any format
(PDF text, plain text, JSON, CSV, XML, or email body), extract every field precisely.

Key rules:
- Normalise item names: remove internal spaces ('Widget A' -> 'WidgetA').
- Correct obvious typos in field names but preserve vendor names as-is.
- Dates must be YYYY-MM-DD. If a date is relative ("yesterday") or missing, set null.
- Flag ALL fraud signals — urgency language, wire transfer requests, 0-stock items.
- Flag ALL data quality issues — negative quantities, missing vendor, math errors.
- Currency: detect from symbols ($=USD, €=EUR) and return the ISO code.
- If the same item appears multiple times (e.g. bulk + rush), list each line separately.
"""


# ── Format-specific readers ───────────────────────────────────────────────────

def _read_txt(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _read_pdf(path: str) -> str:
    txt_companion = str(Path(path).with_suffix(".txt"))  # e.g. invoice_1011.txt

    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
        text = "\n".join(pages).strip()
        # Scanned / image-only PDFs yield empty text — fall back to companion
        if not text and os.path.exists(txt_companion):
            return _read_txt(txt_companion)
        if not text:
            raise RuntimeError(
                f"PDF '{Path(path).name}' produced no extractable text "
                "(possibly a scanned image). Provide a .txt companion file."
            )
        return text
    except ImportError:
        if os.path.exists(txt_companion):
            return _read_txt(txt_companion)
        raise RuntimeError("pdfplumber not installed and no .txt companion found.")


def _read_raw(path: str) -> str:
    """JSON, CSV, XML — just read as text; Claude handles the format."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def read_file(path: str) -> str:
    """Return the raw text content of an invoice file in any format."""
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return _read_pdf(path)
    elif ext in (".txt",):
        return _read_txt(path)
    else:
        return _read_raw(path)  # .json, .csv, .xml


# ── Agent ─────────────────────────────────────────────────────────────────────

class IngestionAgent:
    """
    Parses an invoice file and extracts structured data using Claude.

    Handles: TXT, JSON, CSV, XML, PDF
    Detects: typos, OCR artefacts, fraud signals, data quality issues
    """

    def __init__(self, api_key: str):
        self.client = anthropic.Anthropic(api_key=api_key)

    def run(self, file_path: str) -> Optional[Invoice]:
        raw_content = read_file(file_path)

        user_message = (
            f"Extract all invoice data from the following document:\n\n"
            f"FILE: {Path(file_path).name}\n"
            f"CONTENT:\n{raw_content}"
        )

        response = self.client.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            tools=[EXTRACTION_TOOL],
            tool_choice={"type": "any"},
            messages=[{"role": "user", "content": user_message}],
        )

        # Claude must call the tool — find the tool_use block
        tool_block = next(
            (b for b in response.content if b.type == "tool_use"), None
        )
        if tool_block is None:
            raise RuntimeError("Ingestion agent did not call the extraction tool.")

        data = tool_block.input

        line_items = [
            LineItem(
                item=li.get("item", "UNKNOWN"),
                quantity=float(li.get("quantity", 0)),
                unit_price=float(li.get("unit_price", 0)),
                amount=li.get("amount"),
                note=li.get("note"),
            )
            for li in data.get("line_items", [])
            if li.get("item")  # skip any line item with no item name
        ]

        return Invoice(
            invoice_number=data.get("invoice_number", "UNKNOWN"),
            vendor=data.get("vendor", ""),
            date=data.get("date"),
            due_date=data.get("due_date"),
            line_items=line_items,
            subtotal=data.get("subtotal"),
            tax_amount=data.get("tax_amount"),
            total=data.get("total", 0.0),
            currency=data.get("currency", "USD"),
            payment_terms=data.get("payment_terms"),
            fraud_signals=data.get("fraud_signals", []),
            data_quality_issues=data.get("data_quality_issues", []),
            source_file=file_path,
            raw_content=raw_content,
        )
