"""
Pipeline orchestrator — runs all four agents in sequence.

Flow:
  Ingestion → Validation → Approval → Payment (if approved)

All agents run regardless of earlier failures so the approval agent
always gets to log a reasoned rejection — not a silent drop.
"""

from __future__ import annotations
import traceback
from pathlib import Path
from typing import Callable, Optional

from models import PipelineResult
from agents.ingestion  import IngestionAgent
from agents.validation import ValidationAgent
from agents.approval   import ApprovalAgent
from agents.payment    import PaymentAgent


def run_pipeline(
    invoice_path: str,
    api_key: str,
    on_stage: Optional[Callable[[str], None]] = None,
    on_approval_token: Optional[dict] = None,
) -> PipelineResult:
    """
    Process a single invoice file end-to-end.

    Args:
        invoice_path:       path to the invoice file
        api_key:            Anthropic API key
        on_stage:           optional callback called with stage name for live UI updates
        on_approval_token:  optional dict with "round1"/"round2" token callbacks for streaming
    """
    result = PipelineResult(source_file=str(invoice_path))

    def _notify(stage: str):
        if on_stage:
            on_stage(stage)

    # ── Stage 1: Ingestion ────────────────────────────────────────────────────
    try:
        _notify("ingestion")
        agent = IngestionAgent(api_key=api_key)
        result.invoice = agent.run(invoice_path)
        result.stage_reached = "ingestion"
    except Exception as e:
        result.overall_status = "error"
        result.error = f"Ingestion failed: {e}\n{traceback.format_exc()}"
        return result

    # ── Stage 2: Validation ───────────────────────────────────────────────────
    try:
        _notify("validation")
        agent = ValidationAgent()
        result.validation = agent.run(result.invoice)
        result.stage_reached = "validation"
    except Exception as e:
        result.overall_status = "error"
        result.error = f"Validation failed: {e}\n{traceback.format_exc()}"
        return result

    # ── Stage 3: Approval (always runs — gives reasoned rejection on failure) ─
    try:
        _notify("approval")
        agent = ApprovalAgent(api_key=api_key)
        result.approval = agent.run(result.invoice, result.validation, on_token=on_approval_token)
        result.stage_reached = "approval"
    except Exception as e:
        result.overall_status = "error"
        result.error = f"Approval failed: {e}\n{traceback.format_exc()}"
        return result

    # ── Stage 4: Payment (only if approved) ───────────────────────────────────
    if result.approval.approved:
        try:
            _notify("payment")
            agent = PaymentAgent()
            result.payment = agent.run(result.invoice)
            result.stage_reached = "payment"
            result.overall_status = "paid"
        except Exception as e:
            result.overall_status = "error"
            result.error = f"Payment failed: {e}\n{traceback.format_exc()}"
    else:
        result.overall_status = "rejected"

    return result
