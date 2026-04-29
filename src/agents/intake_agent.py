"""
Agent 1 — Intake Agent
======================

Trigger  : Inbound WhatsApp (360Dialog) or Instagram DM (Graph API) webhook
Input    : Raw JSON payload from the platform
Output   : NormalizedLead — a canonical lead object passed to the Classifier Agent

Make.com scenario: utopyaai-agent1-intake.json
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any

import structlog

from src.agents.base_agent import BaseAgent
from src.schemas.lead import (
    InstagramMessagingEvent,
    InstagramWebhookPayload,
    NormalizedLead,
    SourceChannel,
    WhatsAppContact,
    WhatsAppMessage,
    WhatsAppWebhookPayload,
)

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalize_phone(raw: str) -> str:
    """
    Ensure phone number is in E.164 format (+CCXXXXXXXXX).
    360Dialog sends numbers without the leading '+'.
    """
    digits = re.sub(r"\D", "", raw)
    if not digits.startswith("+"):
        digits = "+" + digits
    return digits


def _safe_text(text: str | None, max_chars: int = 4000) -> str:
    """Trim message text to a safe length; replace None with empty string."""
    if not text:
        return ""
    return text.strip()[:max_chars]


# ---------------------------------------------------------------------------
# WhatsApp normalisation
# ---------------------------------------------------------------------------


def _parse_whatsapp(payload: dict[str, Any]) -> NormalizedLead | None:
    """
    Parse a 360Dialog / WhatsApp Cloud API inbound webhook.

    Returns None when the payload is a delivery status update rather than
    an inbound customer message (we should acknowledge but not process).
    """
    try:
        parsed = WhatsAppWebhookPayload(**payload)
    except Exception as exc:
        logger.warning("whatsapp_parse_error", error=str(exc), payload_keys=list(payload))
        raise ValueError(f"Could not parse WhatsApp payload: {exc}") from exc

    # Delivery/read receipts — not a patient message.
    if not parsed.messages:
        logger.debug("whatsapp_status_update_skipped")
        return None

    msg = parsed.messages[0]
    body = msg.body_text()

    if not body:
        logger.info("whatsapp_non_text_message", msg_type=msg.type)
        body = f"[{msg.type} message — no text content]"

    contact = parsed.contacts[0] if parsed.contacts else None
    patient_name = contact.display_name() if contact else None

    return NormalizedLead(
        lead_id=str(uuid.uuid4()),
        source=SourceChannel.whatsapp,
        patient_name=patient_name,
        phone=_normalize_phone(msg.from_),
        ig_handle=None,
        message_text=_safe_text(body),
        raw_payload=payload,
        received_at=datetime.now(tz=timezone.utc),
    )


# ---------------------------------------------------------------------------
# Instagram normalisation
# ---------------------------------------------------------------------------


def _parse_instagram(payload: dict[str, Any]) -> NormalizedLead | None:
    """
    Parse an Instagram Graph API Messenger webhook for DMs.

    Returns None for non-message events (e.g., reactions, read receipts).
    """
    try:
        parsed = InstagramWebhookPayload(**payload)
    except Exception as exc:
        logger.warning("instagram_parse_error", error=str(exc))
        raise ValueError(f"Could not parse Instagram payload: {exc}") from exc

    # Walk entries to find the first message event.
    for entry in parsed.entry:
        messaging_list = entry.get("messaging", [])
        for event_data in messaging_list:
            event = InstagramMessagingEvent(**event_data)
            text = event.text()
            if not text:
                logger.debug("instagram_non_message_event_skipped")
                continue

            sender_id = event.sender_id()
            # Attempt to get display name from sender dict (not always available).
            patient_name = event.sender.get("name") or event.sender.get("username") or None

            return NormalizedLead(
                lead_id=str(uuid.uuid4()),
                source=SourceChannel.instagram,
                patient_name=patient_name,
                phone=None,
                ig_handle=sender_id,
                message_text=_safe_text(text),
                raw_payload=payload,
                received_at=datetime.now(tz=timezone.utc),
            )

    logger.debug("instagram_no_actionable_message")
    return None


# ---------------------------------------------------------------------------
# Agent class
# ---------------------------------------------------------------------------


class IntakeAgent(BaseAgent):
    """
    Agent 1 — Intake Agent.

    No LLM call — pure deterministic normalisation. Fast enough to run in
    the Make.com webhook response window (<200 ms typical).
    """

    name = "IntakeAgent"

    def run(self, raw_payload: dict[str, Any], *, clinic_id: str | None = None) -> NormalizedLead | None:
        """
        Detect source channel, normalise payload, return a NormalizedLead.

        Args:
            raw_payload: The raw webhook JSON body from WhatsApp or Instagram.
            clinic_id: Optional multi-clinic identifier for routing.

        Returns:
            NormalizedLead on success, None if the event is a non-patient
            event (delivery receipt, reaction, etc.) that should be ACK'd
            but not processed further.

        Raises:
            ValueError: If the payload cannot be parsed as either channel.
        """
        log = self.log.bind(
            payload_keys=sorted(raw_payload.keys())[:8],
            clinic_id=clinic_id,
        )

        source = _detect_channel(raw_payload)
        log.info("intake_started", source=source)

        if source == "whatsapp":
            lead = _parse_whatsapp(raw_payload)
        elif source == "instagram":
            lead = _parse_instagram(raw_payload)
        else:
            raise ValueError(
                f"Unrecognised webhook payload — cannot detect channel. "
                f"Keys present: {sorted(raw_payload.keys())}"
            )

        if lead is None:
            log.info("intake_non_patient_event_skipped", source=source)
            return None

        if clinic_id:
            lead.clinic_id = clinic_id

        log.info(
            "intake_complete",
            lead_id=lead.lead_id,
            source=lead.source,
            has_name=bool(lead.patient_name),
            contact=lead.contact_identifier(),
            message_length=len(lead.message_text),
        )

        return lead


def _detect_channel(payload: dict[str, Any]) -> str:
    """
    Heuristic channel detection from raw payload structure.

    WhatsApp (360Dialog/Cloud API):
      - Top-level keys include 'messages', 'contacts', or 'statuses'.

    Instagram Graph API:
      - Top-level key 'object' is present and entry[].messaging exists.
    """
    if "messages" in payload or "statuses" in payload or "contacts" in payload:
        return "whatsapp"
    if "object" in payload and "entry" in payload:
        # Could be a page or instagram webhook; treat as instagram for DMs.
        return "instagram"
    # 360Dialog channel bundle uses different nesting
    if "entry" in payload:
        return "instagram"
    return "unknown"
