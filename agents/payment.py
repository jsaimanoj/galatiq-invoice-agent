"""
Payment Agent — Stage 4

Mock payment processor. In production this would call a real banking API.
Logs the payment and returns a result record.
"""

from __future__ import annotations
import logging
from datetime import datetime, timezone
from models import Invoice, PaymentResult

logger = logging.getLogger(__name__)


class PaymentAgent:
    def run(self, invoice: Invoice) -> PaymentResult:
        vendor = invoice.vendor or "Unknown"
        amount = invoice.total
        currency = invoice.currency

        if amount <= 0:
            raise ValueError(
                f"Cannot process payment: invoice total is ${amount:,.2f}. "
                "Positive amount required."
            )

        # UTC timestamp so records are unambiguous regardless of server location
        timestamp = datetime.now(timezone.utc).isoformat()

        logger.info(
            "Payment processed: %s %.2f %s to '%s' for %s",
            currency, amount, currency, vendor, invoice.invoice_number,
        )

        return PaymentResult(
            processed=True,
            status="success",
            vendor=vendor,
            amount=amount,
            currency=currency,
            timestamp=timestamp,
        )
