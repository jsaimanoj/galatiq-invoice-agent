"""
Approval Agent — Stage 3

Uses a 3-round reflection loop with Claude:

  Round 1 — Initial assessment:  Recommend approve or reject + reasoning.
  Round 2 — Devil's advocate:    Argue the opposite. Surface blind spots.
  Round 3 — Final decision:      Synthesise and decide definitively (via tool call).

Why a reflection loop instead of a single prompt?
  A single prompt tends to anchor on the first interpretation.
  Forcing Claude to argue against itself before the final call catches
  edge cases, raises unconsidered risks, and produces a more defensible decision.
  This mirrors how a real approval committee works (propose → challenge → decide).

Special rules:
  - Invoices >= $10,000: extra scrutiny, higher bar to approve.
  - Any fraud signals: immediate focus, likely rejection.
  - Validation failures: approval agent sees all flags and must address them.
"""

from __future__ import annotations
from typing import Callable, Optional
import anthropic
from models import Invoice, ValidationResult, ApprovalResult

MODEL = "claude-sonnet-4-6"
HIGH_VALUE_THRESHOLD = 10_000.0

SYSTEM_PROMPT = """\
You are a senior financial officer at Acme Corp responsible for approving invoice payments.
Your goal is sound, defensible decisions — protecting the company from fraud and errors
while not blocking legitimate payments.

You will receive invoice details and validation results, then go through a structured
deliberation before making your final call.
"""

FINAL_DECISION_TOOL = {
    "name": "record_decision",
    "description": "Record the final approval decision after deliberation.",
    "input_schema": {
        "type": "object",
        "properties": {
            "approved": {
                "type": "boolean",
                "description": "True to approve and pay. False to reject."
            },
            "confidence": {
                "type": "string",
                "enum": ["high", "medium", "low"],
                "description": "How confident are you in this decision?"
            },
            "final_reasoning": {
                "type": "string",
                "description": (
                    "2-4 sentences summarising the final decision rationale, "
                    "specifically addressing the key flags raised."
                )
            },
            "requires_vp_review": {
                "type": "boolean",
                "description": (
                    "True if this invoice should be escalated to VP even if approved "
                    "(e.g. high value with minor concerns)."
                )
            }
        },
        "required": ["approved", "confidence", "final_reasoning", "requires_vp_review"]
    }
}


def _format_invoice_summary(invoice: Invoice, validation: ValidationResult) -> str:
    items_str = "\n".join(
        f"  - {li.item} x{li.quantity:.0f} @ ${li.unit_price:.2f}"
        + (f" [{li.note}]" if li.note else "")
        for li in invoice.line_items
    )
    flags_str = (
        "\n".join(f"  ! {f}" for f in validation.flags)
        if validation.flags else "  (none)"
    )
    fraud_str = (
        "\n".join(f"  ⚠ {s}" for s in invoice.fraud_signals)
        if invoice.fraud_signals else "  (none)"
    )

    high_value_note = ""
    if invoice.total >= HIGH_VALUE_THRESHOLD:
        high_value_note = (
            f"\n[HIGH-VALUE ALERT] This invoice (${invoice.total:,.2f}) "
            f"exceeds the ${HIGH_VALUE_THRESHOLD:,.0f} threshold and requires enhanced scrutiny."
        )

    return (
        f"INVOICE DETAILS{high_value_note}\n"
        f"Invoice:  {invoice.invoice_number}\n"
        f"Vendor:   {invoice.vendor or '(missing)'}\n"
        f"Date:     {invoice.date or '(missing)'}\n"
        f"Due:      {invoice.due_date or '(missing/invalid)'}\n"
        f"Currency: {invoice.currency}\n"
        f"Total:    ${invoice.total:,.2f}\n"
        f"Terms:    {invoice.payment_terms or '(not specified)'}\n\n"
        f"LINE ITEMS:\n{items_str}\n\n"
        f"VALIDATION FLAGS:\n{flags_str}\n\n"
        f"FRAUD SIGNALS DETECTED:\n{fraud_str}\n\n"
        f"VALIDATION PASSED: {'YES' if validation.passed else 'NO'}"
    )


class ApprovalAgent:
    def __init__(self, api_key: str):
        self.client = anthropic.Anthropic(api_key=api_key)

    def run(
        self,
        invoice: Invoice,
        validation: ValidationResult,
        on_token: Optional[dict] = None,
    ) -> ApprovalResult:
        summary = _format_invoice_summary(invoice, validation)
        is_high_value = invoice.total >= HIGH_VALUE_THRESHOLD
        has_fraud = bool(invoice.fraud_signals)

        messages: list[dict] = []

        # ── Round 1: Initial assessment ───────────────────────────────────────
        round1_prompt = (
            f"{summary}\n\n"
            f"Based on the above, provide your INITIAL recommendation:\n"
            f"- Should we approve or reject this invoice?\n"
            f"- What are your 2-3 key supporting reasons?\n"
            f"- What is your overall risk assessment?\n"
        )
        if is_high_value:
            round1_prompt += (
                "\nRemember: this exceeds the high-value threshold. "
                "Apply enhanced scrutiny and err on the side of caution."
            )
        if has_fraud:
            round1_prompt += (
                "\nCRITICAL: Fraud signals have been detected. "
                "These must be the primary focus of your assessment."
            )

        messages.append({"role": "user", "content": round1_prompt})
        cb_r1 = on_token.get("round1") if on_token else None
        if cb_r1:
            with self.client.messages.stream(
                model=MODEL, max_tokens=600,
                system=SYSTEM_PROMPT, messages=messages,
            ) as stream:
                initial_assessment = ""
                for text in stream.text_stream:
                    initial_assessment += text
                    cb_r1(text)
        else:
            r1 = self.client.messages.create(
                model=MODEL, max_tokens=600,
                system=SYSTEM_PROMPT, messages=messages,
            )
            if not r1.content:
                raise RuntimeError("Approval agent Round 1 returned empty content from API.")
            initial_assessment = r1.content[0].text
        messages.append({"role": "assistant", "content": initial_assessment})

        # ── Round 2: Devil's advocate critique ────────────────────────────────
        # Detect the leaning of Round 1 by looking for explicit recommendation
        # phrases rather than isolated words (avoids "I cannot approve" → wrong direction).
        r1_lower = initial_assessment.lower()
        _lean_approve = any(p in r1_lower for p in (
            "recommend approval", "recommend approving", "should approve",
            "i approve", "approve this", "approve the invoice",
        ))
        _lean_reject = any(p in r1_lower for p in (
            "recommend rejection", "recommend rejecting", "should reject",
            "i reject", "reject this", "reject the invoice",
        ))
        if _lean_approve and not _lean_reject:
            critique_direction = "reject"
        elif _lean_reject and not _lean_approve:
            critique_direction = "approve"
        else:
            # Ambiguous — always argue for more caution (rejection)
            critique_direction = "reject"

        round2_prompt = (
            f"You've given your initial assessment. Now play devil's advocate.\n"
            f"Argue for the opposite: why should we {critique_direction} instead?\n"
            f"- What risks or red flags did you underweight?\n"
            f"- What additional information would change your mind?\n"
            f"- Is there any edge case or precedent that complicates this?\n"
            f"Be rigorous — this is your opportunity to catch what you might have missed."
        )

        messages.append({"role": "user", "content": round2_prompt})
        cb_r2 = on_token.get("round2") if on_token else None
        if cb_r2:
            with self.client.messages.stream(
                model=MODEL, max_tokens=500,
                system=SYSTEM_PROMPT, messages=messages,
            ) as stream:
                critique = ""
                for text in stream.text_stream:
                    critique += text
                    cb_r2(text)
        else:
            r2 = self.client.messages.create(
                model=MODEL, max_tokens=500,
                system=SYSTEM_PROMPT, messages=messages,
            )
            if not r2.content:
                raise RuntimeError("Approval agent Round 2 returned empty content from API.")
            critique = r2.content[0].text
        messages.append({"role": "assistant", "content": critique})

        # ── Round 3: Final decision (structured via tool) ─────────────────────
        messages.append({
            "role": "user",
            "content": (
                "You've assessed the invoice and challenged your own reasoning. "
                "Now make your FINAL definitive decision. "
                "Use the record_decision tool. Be decisive."
            )
        })
        r3 = self.client.messages.create(
            model=MODEL,
            max_tokens=600,
            system=SYSTEM_PROMPT,
            tools=[FINAL_DECISION_TOOL],
            tool_choice={"type": "any"},
            messages=messages,
        )

        tool_block = next(
            (b for b in r3.content if b.type == "tool_use"), None
        )
        if tool_block is None:
            # Fallback: parse text response. Look for explicit approval language
            # rather than "reject" absence — avoids "I cannot reject this" → approved=False.
            final_text = r3.content[0].text if r3.content else ""
            ft_lower = final_text.lower()
            _text_approve = any(p in ft_lower for p in (
                "approve", "approved", "should be paid", "recommend paying",
            ))
            _text_reject = any(p in ft_lower for p in (
                "reject", "rejected", "should not be paid", "do not pay",
            ))
            approved = _text_approve and not _text_reject
            return ApprovalResult(
                approved=approved,
                initial_assessment=initial_assessment,
                critique=critique,
                final_reasoning=final_text[:400] or "Tool call failed; decision inferred from text.",
                confidence="low",
                requires_vp_review=True,  # always escalate when fallback is used
            )

        d = tool_block.input
        return ApprovalResult(
            approved=d["approved"],
            initial_assessment=initial_assessment,
            critique=critique,
            final_reasoning=d["final_reasoning"],
            confidence=d["confidence"],
            requires_vp_review=d["requires_vp_review"],
        )
