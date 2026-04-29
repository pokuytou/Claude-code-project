"""
Agent 4 — Response Agent
=========================

Input  : ClassifiedLead + RoutingDecision
Output : Personalised message sent via WhatsApp (360Dialog) or Instagram Graph API

Actions:
1. Generate response with Claude (tone-matched, multilingual)
2. Include Calendly link for ready_to_book leads
3. Send via appropriate channel API
4. Return send timestamp + message_id
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Optional

import httpx
import structlog
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.agents.base_agent import BaseAgent
from src.prompts.classifier_prompts import (
    RESPONSE_SYSTEM_PROMPT_READY_TO_BOOK,
    RESPONSE_SYSTEM_PROMPT_WANTS_INFO,
    build_response_user_prompt,
)
from src.schemas.lead import ClassifiedLead, Intent

logger = structlog.get_logger(__name__)

CALENDLY_LINK = os.environ.get("CALENDLY_EVENT_URL", "https://calendly.com/clinic/consultation")
WABA_API_KEY = os.environ.get("WABA_API_KEY", "")
WABA_URL = os.environ.get("WABA_URL", "https://waba.360dialog.io/v1")
IG_ACCESS_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "")
IG_PAGE_ID = os.environ.get("IG_PAGE_ID", "")


class ResponseAgent(BaseAgent):
    """
    Agent 4 — Response Agent.

    Generates a personalised AI reply and dispatches it via the correct
    channel API. Logs the send timestamp back to the lead object.
    """

    name = "ResponseAgent"

    def run(
        self,
        classified_lead: ClassifiedLead,
        *,
        clinic_name: str = "Our Clinic",
        clinic_location: str = "Dubai, UAE",
    ) -> dict:
        lead = classified_lead.lead
        classification = classified_lead.classification
        log = self.log.bind(lead_id=lead.lead_id, channel=lead.source)

        # Select system prompt based on intent.
        if classification.intent == Intent.ready_to_book:
            system = RESPONSE_SYSTEM_PROMPT_READY_TO_BOOK.format(
                clinic_name=clinic_name,
                clinic_location=clinic_location,
                language=classification.language,
                calendly_link=CALENDLY_LINK,
            )
        else:
            system = RESPONSE_SYSTEM_PROMPT_WANTS_INFO.format(
                clinic_name=clinic_name,
                clinic_location=clinic_location,
                language=classification.language,
                calendly_link=CALENDLY_LINK,
            )

        user_prompt = build_response_user_prompt(
            classified_lead_json=classified_lead.model_dump_json(indent=2),
            clinic_context=f"Clinic: {clinic_name} | Location: {clinic_location}",
        )

        log.info("generating_response", intent=classification.intent)
        message_text = self._generate_message(system, user_prompt)

        send_start = time.monotonic()
        result = self._dispatch(lead.source, lead.phone, lead.ig_handle, message_text, log)
        send_elapsed = time.monotonic() - send_start

        log.info(
            "response_sent",
            channel=lead.source,
            send_elapsed_ms=round(send_elapsed * 1000),
            message_len=len(message_text),
        )

        return {
            "sent": True,
            "channel": lead.source,
            "message_text": message_text,
            "sent_at": datetime.now(tz=timezone.utc).isoformat(),
            "send_result": result,
        }

    def _generate_message(self, system: str, user_prompt: str) -> str:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=512,
            system=system,
            messages=[{"role": "user", "content": user_prompt}],
        )
        self._log_api_usage(response.usage, context="response_agent")
        for block in response.content:
            if block.type == "text":
                return block.text.strip()
        raise ValueError("Response Agent: Claude returned no text block.")

    def _dispatch(self, source: str, phone: Optional[str], ig_handle: Optional[str], text: str, log) -> dict:
        if source == "whatsapp" and phone:
            return self._send_whatsapp(phone, text, log)
        elif source == "instagram" and ig_handle:
            return self._send_instagram(ig_handle, text, log)
        else:
            log.warning("dispatch_no_contact", source=source, phone=phone, ig=ig_handle)
            return {"error": "no_contact_info"}

    @retry(
        retry=retry_if_exception_type(httpx.HTTPStatusError),
        wait=wait_exponential(min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _send_whatsapp(self, phone: str, text: str, log) -> dict:
        """Send via 360Dialog WhatsApp Business API."""
        url = f"{WABA_URL}/messages"
        payload = {
            "to": phone,
            "type": "text",
            "text": {"body": text},
        }
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                url,
                json=payload,
                headers={"D360-API-KEY": WABA_API_KEY, "Content-Type": "application/json"},
            )
        resp.raise_for_status()
        data = resp.json()
        log.info("whatsapp_send_ok", message_id=data.get("messages", [{}])[0].get("id"))
        return data

    @retry(
        retry=retry_if_exception_type(httpx.HTTPStatusError),
        wait=wait_exponential(min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _send_instagram(self, recipient_id: str, text: str, log) -> dict:
        """Send via Instagram Graph API Messenger."""
        url = f"https://graph.facebook.com/v19.0/{IG_PAGE_ID}/messages"
        payload = {
            "recipient": {"id": recipient_id},
            "message": {"text": text},
            "messaging_type": "RESPONSE",
        }
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                url,
                json=payload,
                params={"access_token": IG_ACCESS_TOKEN},
            )
        resp.raise_for_status()
        data = resp.json()
        log.info("instagram_send_ok", message_id=data.get("message_id"))
        return data
