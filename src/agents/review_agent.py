"""
Agent 8 — Review Agent
=======================

Trigger : Daily cron — scans "Booked Appointments" for appointments that
          ended > 2 hours ago with review_requested = 'no'
Output  : Google review request message sent via original channel
          + AI-generated response to any review that comes in via webhook

Two modes:
  1. request_reviews()  — daily sweep to solicit reviews from recent patients
  2. respond_to_review(review_data) — respond to a submitted Google review

Make.com scenario: utopyaai-agent8-review.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta

import httpx
import structlog
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.agents.base_agent import BaseAgent
from src.prompts.classifier_prompts import (
    REVIEW_REQUEST_PROMPT,
    REVIEW_RESPONSE_POSITIVE_PROMPT,
    REVIEW_RESPONSE_NEGATIVE_PROMPT,
)

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
APPOINTMENTS_SHEET = os.environ.get("GOOGLE_SHEETS_APPOINTMENTS_TAB", "Booked Appointments")
WABA_API_KEY = os.environ.get("WABA_API_KEY", "")
WABA_URL = os.environ.get("WABA_URL", "https://waba.360dialog.io/v1")
IG_ACCESS_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "")
IG_PAGE_ID = os.environ.get("IG_PAGE_ID", "")
GOOGLE_MAPS_REVIEW_URL = os.environ.get("GOOGLE_MAPS_REVIEW_URL", "")

POST_APPOINTMENT_HOURS = int(os.environ.get("REVIEW_REQUEST_HOURS_AFTER", "2"))


def _build_sheets_service():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not raw:
        raise EnvironmentError("GOOGLE_SERVICE_ACCOUNT_JSON is not set.")
    info = json.loads(raw)
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


class ReviewAgent(BaseAgent):
    """
    Agent 8 — Review Agent.

    Handles two flows:
      1. Post-appointment review solicitation (daily sweep).
      2. AI-generated responses to submitted reviews (webhook-triggered).
    """

    name = "ReviewAgent"

    # -----------------------------------------------------------------------
    # Flow 1: Request reviews from recent patients
    # -----------------------------------------------------------------------

    def request_reviews(
        self,
        *,
        clinic_name: str = "Our Clinic",
        clinic_location: str = "Dubai, UAE",
        dry_run: bool = False,
    ) -> dict:
        log = self.log.bind(clinic=clinic_name, dry_run=dry_run)
        log.info("review_request_sweep_started")

        eligible = self._fetch_eligible_appointments(log)
        log.info("eligible_appointments", count=len(eligible))

        sent = 0
        skipped = 0

        for row_idx, appt in eligible:
            try:
                msg = self._generate_review_request(appt, clinic_name, clinic_location)
                log.info("review_request_generated", appt_id=appt.get("appointment_id"))

                if not dry_run:
                    self._dispatch(appt, msg, log)
                    self._mark_review_requested(row_idx, log)

                sent += 1
            except Exception as exc:
                log.error("review_request_failed", appt_id=appt.get("appointment_id"), error=str(exc))
                skipped += 1

        log.info("review_request_sweep_complete", sent=sent, skipped=skipped)
        return {"sweep_complete": True, "sent": sent, "skipped": skipped}

    def _fetch_eligible_appointments(self, log) -> list[tuple[int, dict]]:
        service = _build_sheets_service()
        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{APPOINTMENTS_SHEET}!A:P")
            .execute()
        )
        rows = resp.get("values", [])
        if not rows:
            return []

        headers = rows[0]
        col = {h: i for i, h in enumerate(headers)}
        cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=POST_APPOINTMENT_HOURS)
        eligible = []

        for sheet_row_idx, row in enumerate(rows[1:], start=2):
            def _get(key: str) -> str:
                idx = col.get(key)
                return row[idx].strip() if idx is not None and idx < len(row) else ""

            appt_str = _get("appointment_at")
            review_requested = _get("review_requested")

            if review_requested == "yes":
                continue

            try:
                appt_dt = datetime.fromisoformat(appt_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue

            if appt_dt > cutoff:
                continue

            eligible.append((sheet_row_idx, {
                "appointment_id": _get("appointment_id"),
                "patient_name": _get("patient_name"),
                "contact": _get("contact"),
                "channel": _get("channel"),
                "service": _get("service"),
                "language": _get("language") or "English",
                "clinic_name": _get("clinic_name") or "Our Clinic",
                "clinic_address": _get("clinic_address"),
                "appointment_at": appt_str,
            }))

        return eligible

    def _generate_review_request(self, appt: dict, clinic_name: str, clinic_location: str) -> str:
        prompt = REVIEW_REQUEST_PROMPT.format(
            patient_name=appt.get("patient_name") or "there",
            service=appt.get("service", "your treatment"),
            clinic_name=clinic_name,
            clinic_location=clinic_location,
            google_maps_url=GOOGLE_MAPS_REVIEW_URL,
            language=appt.get("language", "English"),
        )
        response = self.client.messages.create(
            model=self.model,
            max_tokens=256,
            messages=[{"role": "user", "content": prompt}],
        )
        self._log_api_usage(response.usage, context="review_request")
        for block in response.content:
            if block.type == "text":
                return block.text.strip()
        raise ValueError("ReviewAgent: Claude returned no text for review request.")

    def _mark_review_requested(self, row_idx: int, log) -> None:
        service = _build_sheets_service()
        # Write "yes" into the review_requested column (N) and timestamp (O)
        now = datetime.now(tz=timezone.utc).isoformat()
        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{APPOINTMENTS_SHEET}!N{row_idx}:O{row_idx}",
            valueInputOption="RAW",
            body={"values": [["yes", now]]},
        ).execute()
        log.info("review_requested_marked", row=row_idx)

    # -----------------------------------------------------------------------
    # Flow 2: Respond to a submitted Google review
    # -----------------------------------------------------------------------

    def respond_to_review(
        self,
        review_data: dict,
        *,
        clinic_name: str = "Our Clinic",
        clinic_location: str = "Dubai, UAE",
    ) -> dict:
        """
        Generate and return an AI response to a submitted Google review.

        Args:
            review_data: Dict with keys: reviewer_name, rating (1–5), review_text, language.
            clinic_name / clinic_location: Prompt context.

        Returns:
            dict with 'response_text' for the clinic to post on Google Maps.
        """
        log = self.log.bind(rating=review_data.get("rating"))
        log.info("review_response_started")

        rating = int(review_data.get("rating", 5))
        is_positive = rating >= 4

        template = REVIEW_RESPONSE_POSITIVE_PROMPT if is_positive else REVIEW_RESPONSE_NEGATIVE_PROMPT
        prompt = template.format(
            reviewer_name=review_data.get("reviewer_name", "Valued Patient"),
            rating=rating,
            review_text=review_data.get("review_text", ""),
            clinic_name=clinic_name,
            clinic_location=clinic_location,
            language=review_data.get("language", "English"),
        )

        response = self.client.messages.create(
            model=self.model,
            max_tokens=300,
            messages=[{"role": "user", "content": prompt}],
        )
        self._log_api_usage(response.usage, context="review_response")

        response_text = ""
        for block in response.content:
            if block.type == "text":
                response_text = block.text.strip()
                break

        if not response_text:
            raise ValueError("ReviewAgent: Claude returned no text for review response.")

        log.info("review_response_generated", is_positive=is_positive, length=len(response_text))
        return {
            "response_text": response_text,
            "is_positive": is_positive,
            "rating": rating,
            "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        }

    # -----------------------------------------------------------------------
    # Shared dispatch helpers
    # -----------------------------------------------------------------------

    def _dispatch(self, appt: dict, text: str, log) -> None:
        channel = appt.get("channel", "")
        contact = appt.get("contact", "")
        if channel == "whatsapp" and contact:
            self._send_whatsapp(contact, text, log)
        elif channel == "instagram" and contact:
            self._send_instagram(contact, text, log)
        else:
            log.warning("review_dispatch_no_contact", channel=channel)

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
        log.info("review_request_whatsapp_sent")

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
        log.info("review_request_instagram_sent")
