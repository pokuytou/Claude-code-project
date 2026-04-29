"""
Agent 6 — Rescue Agent
=======================

Trigger : Daily cron (Make.com scheduler — 09:00 clinic timezone)
Input   : Google Sheets rows where status = "wants_info" AND last_contact > 48 h ago
Output  : Personalised re-engagement message sent via original channel

Logic:
  1. Read "Live Leads" sheet, filter dormant wants_info leads
  2. For each dormant lead: generate AI re-engagement message (Claude)
  3. Send via WhatsApp or Instagram (same channel as original contact)
  4. Update sheet row — set status = "rescued", add rescue_sent_at timestamp

Make.com scenario: utopyaai-agent6-rescue.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

import httpx
import structlog
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.agents.base_agent import BaseAgent

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
SHEET_NAME = os.environ.get("GOOGLE_SHEETS_LIVE_LEADS_TAB", "Live Leads")
WABA_API_KEY = os.environ.get("WABA_API_KEY", "")
WABA_URL = os.environ.get("WABA_URL", "https://waba.360dialog.io/v1")
IG_ACCESS_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "")
IG_PAGE_ID = os.environ.get("IG_PAGE_ID", "")
CALENDLY_LINK = os.environ.get("CALENDLY_EVENT_URL", "https://calendly.com/clinic/consultation")

DORMANT_HOURS = int(os.environ.get("RESCUE_DORMANT_HOURS", "48"))

_RESCUE_SYSTEM_PROMPT = """\
You are a compassionate patient coordinator for {clinic_name}, a premium \
dental and hair transplant clinic in {clinic_location}.

A patient contacted us {hours_since_contact:.0f} hours ago asking about \
{service_interest} services but has not yet booked an appointment.

Write a SHORT, warm re-engagement message (2–3 sentences max) in {language}.

Rules:
- Do NOT sound pushy or salesy.
- Acknowledge they reached out and offer to answer any remaining questions.
- Include the booking link naturally: {calendly_link}
- Match the tone of a caring health professional, not a sales agent.
- Output ONLY the message text — no subject line, no greeting label.
"""

_RESCUE_USER_PROMPT = """\
Patient context:
- Name: {patient_name}
- Original message: {original_message}
- Service interest: {service_interest}
- Hours since last contact: {hours_since_contact:.0f}

Write the re-engagement message now.
"""


def _build_sheets_service():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not raw:
        raise EnvironmentError("GOOGLE_SERVICE_ACCOUNT_JSON is not set.")
    info = json.loads(raw)
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


class RescueAgent(BaseAgent):
    """
    Agent 6 — Rescue Agent.

    Runs on a daily schedule. Reads dormant leads from Sheets, generates a
    personalised re-engagement message per lead, dispatches it, then updates
    the sheet row.
    """

    name = "RescueAgent"

    def run(
        self,
        *,
        clinic_name: str = "Our Clinic",
        clinic_location: str = "Dubai, UAE",
        dry_run: bool = False,
    ) -> dict:
        """
        Execute the daily rescue sweep.

        Args:
            clinic_name: Used in the Claude prompt.
            clinic_location: Used in the Claude prompt.
            dry_run: If True, generate messages but do NOT send or update sheet.

        Returns:
            Summary dict with counts of leads processed, sent, and skipped.
        """
        log = self.log.bind(clinic=clinic_name, dry_run=dry_run)
        log.info("rescue_sweep_started")

        dormant_leads = self._fetch_dormant_leads(log)
        log.info("dormant_leads_found", count=len(dormant_leads))

        sent = 0
        skipped = 0

        for row_index, lead in dormant_leads:
            try:
                result = self._process_lead(
                    lead, row_index, clinic_name, clinic_location, dry_run, log
                )
                if result:
                    sent += 1
                else:
                    skipped += 1
            except Exception as exc:
                log.error("rescue_lead_failed", lead_id=lead.get("lead_id"), error=str(exc))
                skipped += 1

        log.info("rescue_sweep_complete", sent=sent, skipped=skipped)
        return {"sweep_complete": True, "sent": sent, "skipped": skipped}

    def _fetch_dormant_leads(self, log) -> list[tuple[int, dict]]:
        """
        Read Live Leads sheet and return rows where:
          - intent == 'wants_info'
          - response_sent == 'yes'
          - timestamp is older than DORMANT_HOURS hours
          - status is not already 'rescued' or 'booked'
        """
        service = _build_sheets_service()
        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{SHEET_NAME}!A:P")
            .execute()
        )
        rows = resp.get("values", [])
        if not rows:
            return []

        headers = rows[0]
        col = {h: i for i, h in enumerate(headers)}

        cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=DORMANT_HOURS)
        dormant = []

        for sheet_row_idx, row in enumerate(rows[1:], start=2):  # 1-indexed, skip header
            def _get(key: str) -> str:
                idx = col.get(key)
                return row[idx] if idx is not None and idx < len(row) else ""

            intent = _get("intent")
            response_sent = _get("response_sent")
            status = _get("status")
            ts_str = _get("timestamp")

            if intent != "wants_info":
                continue
            if response_sent != "yes":
                continue
            if status in ("rescued", "booked", "disqualified"):
                continue

            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if ts > cutoff:
                    continue
            except (ValueError, AttributeError):
                log.warning("rescue_bad_timestamp", ts=ts_str)
                continue

            dormant.append((sheet_row_idx, {
                "lead_id": _get("lead_id"),
                "source": _get("source"),
                "name": _get("name"),
                "contact": _get("contact"),
                "message": _get("message"),
                "language": _get("language"),
                "service": _get("service"),
                "timestamp": ts_str,
            }))

        return dormant

    def _process_lead(
        self,
        lead: dict,
        row_index: int,
        clinic_name: str,
        clinic_location: str,
        dry_run: bool,
        log,
    ) -> bool:
        hours_ago = self._hours_since(lead["timestamp"])
        message_text = self._generate_rescue_message(lead, clinic_name, clinic_location, hours_ago)

        log.info(
            "rescue_message_generated",
            lead_id=lead.get("lead_id"),
            channel=lead.get("source"),
            hours_ago=round(hours_ago, 1),
        )

        if dry_run:
            log.info("rescue_dry_run_skip", message_preview=message_text[:80])
            return True

        source = lead.get("source", "")
        contact = lead.get("contact", "")

        if source == "whatsapp" and contact:
            self._send_whatsapp(contact, message_text, log)
        elif source == "instagram" and contact:
            self._send_instagram(contact, message_text, log)
        else:
            log.warning("rescue_no_contact", lead_id=lead.get("lead_id"))
            return False

        self._mark_rescued(row_index, log)
        return True

    def _generate_rescue_message(
        self, lead: dict, clinic_name: str, clinic_location: str, hours_ago: float
    ) -> str:
        system = _RESCUE_SYSTEM_PROMPT.format(
            clinic_name=clinic_name,
            clinic_location=clinic_location,
            hours_since_contact=hours_ago,
            service_interest=lead.get("service", "our services"),
            language=lead.get("language", "English"),
            calendly_link=CALENDLY_LINK,
        )
        user = _RESCUE_USER_PROMPT.format(
            patient_name=lead.get("name") or "there",
            original_message=lead.get("message", "")[:300],
            service_interest=lead.get("service", "our services"),
            hours_since_contact=hours_ago,
        )
        response = self.client.messages.create(
            model=self.model,
            max_tokens=256,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        self._log_api_usage(response.usage, context="rescue_agent")
        for block in response.content:
            if block.type == "text":
                return block.text.strip()
        raise ValueError("RescueAgent: Claude returned no text block.")

    @retry(
        retry=retry_if_exception_type(httpx.HTTPStatusError),
        wait=wait_exponential(min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _send_whatsapp(self, phone: str, text: str, log) -> None:
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                f"{WABA_URL}/messages",
                json={"to": phone, "type": "text", "text": {"body": text}},
                headers={"D360-API-KEY": WABA_API_KEY, "Content-Type": "application/json"},
            )
        resp.raise_for_status()
        log.info("rescue_whatsapp_sent", phone=phone[:6] + "***")

    @retry(
        retry=retry_if_exception_type(httpx.HTTPStatusError),
        wait=wait_exponential(min=1, max=10),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _send_instagram(self, recipient_id: str, text: str, log) -> None:
        with httpx.Client(timeout=15) as client:
            resp = client.post(
                f"https://graph.facebook.com/v19.0/{IG_PAGE_ID}/messages",
                json={
                    "recipient": {"id": recipient_id},
                    "message": {"text": text},
                    "messaging_type": "RESPONSE",
                },
                params={"access_token": IG_ACCESS_TOKEN},
            )
        resp.raise_for_status()
        log.info("rescue_instagram_sent", recipient=recipient_id)

    def _mark_rescued(self, row_index: int, log) -> None:
        """Update status and rescue_sent_at columns in the sheet row."""
        service = _build_sheets_service()
        now = datetime.now(tz=timezone.utc).isoformat()
        # Write into column O (status) and P (rescue_sent_at) — extend sheet headers if needed
        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{SHEET_NAME}!O{row_index}:P{row_index}",
            valueInputOption="RAW",
            body={"values": [["rescued", now]]},
        ).execute()
        log.info("rescue_row_updated", row=row_index)

    @staticmethod
    def _hours_since(ts_str: str) -> float:
        try:
            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            delta = datetime.now(tz=timezone.utc) - ts
            return delta.total_seconds() / 3600
        except (ValueError, AttributeError):
            return 0.0
