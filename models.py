"""
Shared data models for every stage of the invoice pipeline.
All agents read/write these Pydantic models so they're never passing raw dicts around.
"""

from __future__ import annotations
from pydantic import BaseModel, Field
from typing import List, Optional


class LineItem(BaseModel):
    item: str
    quantity: float
    unit_price: float
    amount: Optional[float] = None
    note: Optional[str] = None


class Invoice(BaseModel):
    invoice_number: str
    vendor: str
    date: Optional[str] = None
    due_date: Optional[str] = None
    line_items: List[LineItem] = Field(default_factory=list)
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = None
    total: float
    currency: str = "USD"
    payment_terms: Optional[str] = None
    fraud_signals: List[str] = Field(default_factory=list)
    data_quality_issues: List[str] = Field(default_factory=list)
    source_file: Optional[str] = None
    raw_content: Optional[str] = None   # original text shown in UI


class ItemCheck(BaseModel):
    item: str
    requested: float
    in_stock: Optional[int] = None
    status: str           # "ok" | "exceeded" | "unknown" | "zero_stock" | "negative"


class ValidationResult(BaseModel):
    passed: bool
    flags: List[str] = Field(default_factory=list)   # human-readable issue list
    item_checks: List[ItemCheck] = Field(default_factory=list)


class ApprovalResult(BaseModel):
    approved: bool
    initial_assessment: str
    critique: str
    final_reasoning: str
    confidence: str       # "high" | "medium" | "low"
    requires_vp_review: bool = False


class PaymentResult(BaseModel):
    processed: bool
    status: str
    vendor: str
    amount: float
    currency: str = "USD"
    timestamp: str


class PipelineResult(BaseModel):
    source_file: str
    invoice: Optional[Invoice] = None
    validation: Optional[ValidationResult] = None
    approval: Optional[ApprovalResult] = None
    payment: Optional[PaymentResult] = None
    stage_reached: str = "none"    # "ingestion" | "validation" | "approval" | "payment"
    overall_status: str = "error"  # "paid" | "rejected" | "error"
    error: Optional[str] = None
