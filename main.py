"""
CLI entry point — run a single invoice through the pipeline.

Usage:
    python main.py --invoice_path data/invoices/invoice_1001.txt
    python main.py --invoice_path data/invoices/invoice_1003.txt  # fraud case
"""

import argparse
import os
import json
import sys

from pipeline import run_pipeline


def main():
    parser = argparse.ArgumentParser(description="Invoice Processing Agent")
    parser.add_argument("--invoice_path", required=True, help="Path to the invoice file")
    parser.add_argument("--api_key", default=os.getenv("ANTHROPIC_API_KEY"), help="Anthropic API key")
    args = parser.parse_args()

    if not args.api_key:
        print("ERROR: Anthropic API key required. Set ANTHROPIC_API_KEY env var or pass --api_key.")
        sys.exit(1)

    if not os.path.exists(args.invoice_path):
        print(f"ERROR: File not found: {args.invoice_path}")
        sys.exit(1)

    print(f"\nProcessing: {args.invoice_path}")
    print("=" * 60)

    def on_stage(stage: str):
        labels = {
            "ingestion":  "Stage 1 — Ingestion (Claude extraction)...",
            "validation": "Stage 2 — Validation (inventory check)...",
            "approval":   "Stage 3 — Approval (3-round reflection)...",
            "payment":    "Stage 4 — Payment (mock API)...",
        }
        print(labels.get(stage, stage))

    result = run_pipeline(args.invoice_path, args.api_key, on_stage=on_stage)

    print("\n" + "=" * 60)
    print("RESULT")
    print("=" * 60)

    if result.error:
        print(f"ERROR: {result.error}")
        sys.exit(1)

    if result.invoice:
        inv = result.invoice
        print(f"Invoice:   {inv.invoice_number}")
        print(f"Vendor:    {inv.vendor}")
        print(f"Total:     ${inv.total:,.2f} {inv.currency}")
        print(f"Items:     {len(inv.line_items)}")
        if inv.fraud_signals:
            print(f"Fraud signals: {inv.fraud_signals}")

    if result.validation:
        val = result.validation
        status = "PASSED" if val.passed else "FAILED"
        print(f"\nValidation: {status}")
        for flag in val.flags:
            print(f"  ! {flag}")

    if result.approval:
        appr = result.approval
        decision = "APPROVED" if appr.approved else "REJECTED"
        print(f"\nApproval:  {decision} (confidence: {appr.confidence})")
        print(f"Reasoning: {appr.final_reasoning}")
        if appr.requires_vp_review:
            print("  >> Flagged for VP review")

    if result.payment:
        pay = result.payment
        print(f"\nPayment:   {pay.status.upper()} — ${pay.amount:,.2f} to {pay.vendor}")

    print(f"\nFinal status: {result.overall_status.upper()}")


if __name__ == "__main__":
    main()
