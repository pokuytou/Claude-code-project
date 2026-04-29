"""
Pydantic schemas for every object that flows through the UTOPYAAI pipeline.

Design principles:
- Every field is typed and validated at the boundary (intake → classifier → router …)
- Optional fields carry explicit None rather than being absent, so downstream
  agents can safely reference them without KeyError risk.
- JSON schema exports are used both for Claude structured-output constraints and
  for Make.com HTTP-module body mapping.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class SourceChannel(str, Enum):
    whatsapp = "whatsapp"
    instagram = "instagram"


class Intent(str, Enum):
    ready_to_book = "ready_to_book"
    wants_info = "wants_info"
    unqualified = "unqualified"


class ServiceInterest(str, Enum):
    dental = "dental"
    hair = "hair"
    unknown = "unknown"


class LeadStatus(str, Enum):
    new = "new"
    classified = "classified"
    responded = "responded"
    booked = "booked"
    follow_up = "follow_up"
    disqualified = "disqualified"


# ---------------------------------------------------------------------------
# Core lead object (output of Agent 1 / input to Agent 2)
# ---------------------------------------------------------------------------


class NormalizedLead(BaseModel):
    """Standardized lead produced by the Intake Agent (Agent 1)."""

    lead_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    source: SourceChannel
    patient_name: Optional[str] = None
    phone: Optional[str] = None          # E.164 format: +971501234567
    ig_handle: Optional[str] = None      # Instagram sender ID
    message_text: str
    raw_payload: dict = Field(default_factory=dict)
    received_at: datetime = Field(default_factory=datetime.utcnow)
    status: LeadStatus = LeadStatus.new
    clinic_id: Optional[str] = None      # Multi-clinic support

    @model_validator(mode="after")
    def contact_required(self) -> "NormalizedLead":
        if not self.phone and not self.ig_handle:
            raise ValueError("At least one of 'phone' or 'ig_handle' must be set.")
        return self

    def contact_identifier(self) -> str:
        """Return the canonical contact string for display / CRM logging."""
        return self.phone or self.ig_handle or "unknown"

    class Config:
        use_enum_values = True


# ---------------------------------------------------------------------------
# Classification result (output of Agent 2)
# ---------------------------------------------------------------------------


class ClassificationResult(BaseModel):
    """Structured output produced by the Classifier Agent (Agent 2)."""

    # Core classification
    intent: Intent
    score: int = Field(ge=0, le=100, description="Lead quality score 0–100")
    language: str = Field(description="Full language name e.g. 'Arabic'")
    language_code: str = Field(description="ISO 639-1 code e.g. 'ar'")
    service_interest: ServiceInterest
    summary: str = Field(max_length=150, description="≤150-char summary of the inquiry")
    recommended_next_step: str

    # Enrichment
    key_signals: list[str] = Field(
        default_factory=list,
        description="Top phrases/signals that drove the classification",
    )
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)
    urgency_detected: bool = False
    price_sensitive: bool = False

    # Metadata
    model_used: str = "claude-opus-4-7"
    classified_at: datetime = Field(default_factory=datetime.utcnow)
    prompt_tokens: int = 0
    completion_tokens: int = 0

    class Config:
        use_enum_values = True


# ---------------------------------------------------------------------------
# Classified lead (NormalizedLead + ClassificationResult) — input to Router
# ---------------------------------------------------------------------------


class ClassifiedLead(BaseModel):
    """Full lead object after classification — passed to Router Agent (Agent 3)."""

    lead: NormalizedLead
    classification: ClassificationResult

    class Config:
        use_enum_values = True


# ---------------------------------------------------------------------------
# CRM row (written by Logger Agent — Agent 5)
# ---------------------------------------------------------------------------


class CRMRow(BaseModel):
    """One row in the Google Sheets Live Leads tab."""

    timestamp: str                        # ISO format for Sheets
    source: str
    patient_name: str
    contact: str
    message: str
    intent: str
    score: int
    language: str
    service: str
    summary: str
    next_step: str
    response_sent: bool = False
    response_time_seconds: Optional[float] = None
    booked: bool = False
    notes: str = ""

    @classmethod
    def from_classified_lead(
        cls,
        cl: ClassifiedLead,
        *,
        response_sent: bool = False,
        response_time_seconds: Optional[float] = None,
    ) -> "CRMRow":
        return cls(
            timestamp=cl.lead.received_at.isoformat(),
            source=cl.lead.source,
            patient_name=cl.lead.patient_name or "Unknown",
            contact=cl.lead.contact_identifier(),
            message=cl.lead.message_text[:500],
            intent=cl.classification.intent,
            score=cl.classification.score,
            language=cl.classification.language,
            service=cl.classification.service_interest,
            summary=cl.classification.summary,
            next_step=cl.classification.recommended_next_step,
            response_sent=response_sent,
            response_time_seconds=response_time_seconds,
        )


# ---------------------------------------------------------------------------
# Raw API payload shapes (validated at intake boundary)
# ---------------------------------------------------------------------------


class WhatsAppMessage(BaseModel):
    """Minimal validated shape of a 360Dialog / WhatsApp Cloud API message event."""

    from_: str = Field(alias="from")
    id: str
    timestamp: str
    type: str
    text: Optional[dict] = None          # {"body": "..."}
    image: Optional[dict] = None
    audio: Optional[dict] = None
    document: Optional[dict] = None

    def body_text(self) -> str:
        if self.text:
            return self.text.get("body", "")
        if self.type != "text":
            return f"[{self.type} message]"
        return ""

    class Config:
        populate_by_name = True


class WhatsAppContact(BaseModel):
    profile: dict
    wa_id: str

    def display_name(self) -> str:
        return self.profile.get("name", "Unknown")


class WhatsAppWebhookPayload(BaseModel):
    """Top-level 360Dialog inbound webhook body."""

    messages: Optional[list[WhatsAppMessage]] = None
    contacts: Optional[list[WhatsAppContact]] = None
    statuses: Optional[list[dict]] = None


class InstagramMessagingEvent(BaseModel):
    """Single Instagram messaging entry."""

    sender: dict
    recipient: dict
    timestamp: int
    message: Optional[dict] = None

    def sender_id(self) -> str:
        return self.sender.get("id", "")

    def text(self) -> str:
        if self.message:
            return self.message.get("text", "[non-text message]")
        return ""


class InstagramWebhookPayload(BaseModel):
    """Top-level Instagram Graph API webhook body."""

    object: str
    entry: list[dict]


# ---------------------------------------------------------------------------
# JSON schema export for Claude structured output
# ---------------------------------------------------------------------------

CLASSIFICATION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": ["ready_to_book", "wants_info", "unqualified"],
            "description": "Lead intent classification",
        },
        "score": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100,
            "description": "Lead quality score: 70-100=ready_to_book, 40-69=wants_info, 0-39=unqualified",
        },
        "language": {
            "type": "string",
            "description": "Full language name in English e.g. Arabic, Turkish, English",
        },
        "language_code": {
            "type": "string",
            "description": "ISO 639-1 two-letter code e.g. ar, tr, en",
        },
        "service_interest": {
            "type": "string",
            "enum": ["dental", "hair", "unknown"],
            "description": "Treatment category the patient is enquiring about",
        },
        "summary": {
            "type": "string",
            "description": "One-sentence summary of the inquiry, maximum 150 characters",
        },
        "recommended_next_step": {
            "type": "string",
            "description": "Concrete action the clinic team should take next",
        },
        "key_signals": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Top 3 phrases/signals that drove this classification",
        },
        "confidence": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "description": "Model confidence in this classification",
        },
        "urgency_detected": {
            "type": "boolean",
            "description": "True if patient expressed time pressure or pain",
        },
        "price_sensitive": {
            "type": "boolean",
            "description": "True if patient asked about price, cost, or payment plans",
        },
    },
    "required": [
        "intent",
        "score",
        "language",
        "language_code",
        "service_interest",
        "summary",
        "recommended_next_step",
        "key_signals",
        "confidence",
        "urgency_detected",
        "price_sensitive",
    ],
    "additionalProperties": False,
}
