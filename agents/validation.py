"""
Validation Agent — Stage 2

Deterministic checks against the SQLite inventory database.
No LLM — this is pure business logic that must be fast and auditable.

Checks performed:
  1. Vendor name is not blank
  2. No negative quantities
  3. Currency is USD (flag non-USD for manual review)
  4. Each item exists in inventory
  5. Each item has stock > 0
  6. Aggregated quantity per item does not exceed available stock
     (INV-1013 has the same item on multiple lines — we must sum them)
"""

from __future__ import annotations
import os
import re
import sqlite3
import tempfile
from collections import defaultdict
from pathlib import Path

from models import Invoice, ValidationResult, ItemCheck

# Mirror the same writable-directory logic used in app.py:
# on Streamlit Cloud the source dir is read-only, so the DB lives in /tmp instead.
_project_root = Path(__file__).parent.parent
DB_PATH = str(
    _project_root / "inventory.db"
    if os.access(str(_project_root), os.W_OK)
    else Path(tempfile.gettempdir()) / "inventory.db"
)


class ValidationAgent:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path

    _DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

    def _get_stock(self) -> dict[str, int]:
        """Load the full inventory from SQLite."""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute("SELECT item, stock FROM inventory").fetchall()
        return {row[0]: row[1] for row in rows}

    def run(self, invoice: Invoice) -> ValidationResult:
        flags: list[str] = []
        item_checks: list[ItemCheck] = []

        # ── Carry over ingestion-level signals as validation flags ─────────────
        for sig in invoice.fraud_signals:
            flags.append(f"FRAUD SIGNAL: {sig}")
        for issue in invoice.data_quality_issues:
            flags.append(f"DATA QUALITY: {issue}")

        # ── 1. Vendor check ────────────────────────────────────────────────────
        if not invoice.vendor.strip():
            flags.append("Missing vendor name — cannot process payment to unknown party.")

        # ── 2. Due date check ─────────────────────────────────────────────────
        if invoice.due_date is None:
            flags.append("Missing or unparseable due date.")
        elif not self._DATE_RE.match(invoice.due_date):
            # Catches "TBD", "N/A", "yesterday", partial dates like "2026-01"
            flags.append(
                f"Due date '{invoice.due_date}' is not a valid YYYY-MM-DD date."
            )

        # ── 3. Currency check ─────────────────────────────────────────────────
        if invoice.currency.upper() != "USD":
            flags.append(
                f"Non-USD currency ({invoice.currency}) — requires FX conversion and manual review."
            )

        # ── 4. Total sanity check ─────────────────────────────────────────────
        if invoice.total <= 0:
            flags.append(
                f"Invoice total is ${invoice.total:,.2f} — zero or negative totals cannot be paid."
            )

        # ── 5. Empty line items check ─────────────────────────────────────────
        if not invoice.line_items:
            flags.append("Invoice contains no line items — nothing to validate or pay for.")

        # ── 6. Negative quantity check ────────────────────────────────────────
        for li in invoice.line_items:
            if li.quantity < 0:
                flags.append(
                    f"Negative quantity ({li.quantity}) for item '{li.item}' — "
                    "possible credit note or data error."
                )

        # ── 7. Aggregate quantities per item (handle duplicate line items) ────
        aggregated: dict[str, float] = defaultdict(float)
        for li in invoice.line_items:
            aggregated[li.item] += li.quantity

        # ── 8. Stock checks ───────────────────────────────────────────────────
        if not os.path.exists(self.db_path):
            flags.append(
                "Inventory database not found. Run: python setup_db.py"
            )
            return ValidationResult(passed=False, flags=flags, item_checks=item_checks)

        inventory = self._get_stock()

        for item_name, total_qty in aggregated.items():
            if total_qty < 0:
                # Already flagged above, but record the check
                item_checks.append(ItemCheck(
                    item=item_name, requested=total_qty,
                    in_stock=inventory.get(item_name),
                    status="negative",
                ))
                continue

            if item_name not in inventory:
                flags.append(
                    f"Item '{item_name}' not found in inventory — unknown product."
                )
                item_checks.append(ItemCheck(
                    item=item_name, requested=total_qty,
                    in_stock=None, status="unknown",
                ))
                continue

            stock = inventory[item_name]

            if stock == 0:
                flags.append(
                    f"Item '{item_name}' has zero stock — suspicious order."
                )
                item_checks.append(ItemCheck(
                    item=item_name, requested=total_qty,
                    in_stock=0, status="zero_stock",
                ))
                continue

            if total_qty > stock:
                flags.append(
                    f"Item '{item_name}': requested {total_qty:.0f} but only {stock} in stock."
                )
                item_checks.append(ItemCheck(
                    item=item_name, requested=total_qty,
                    in_stock=stock, status="exceeded",
                ))
            else:
                item_checks.append(ItemCheck(
                    item=item_name, requested=total_qty,
                    in_stock=stock, status="ok",
                ))

        passed = len(flags) == 0
        return ValidationResult(passed=passed, flags=flags, item_checks=item_checks)
