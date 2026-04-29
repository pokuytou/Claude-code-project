"""
Agent 7 — Reminder Agent
=========================

Trigger : Scheduled cron — runs every hour (Make.com)
Input   : Calendly webhook payload OR direct call with appointment data
Output  : Reminder messages at 48 h, 24 h, and 2 h before appointment

Logic:
  1. Read booked appointments from "Booked Appointments" Google Sheets tab
  2. For each appointment, compute hours_until_appointment
  3. Send reminder at 48 h, 24 h, 2 h windows (each only once per appointment)
  4. Mark reminder sent in sheet to prevent duplicates

Reminder tiers:
  48h — "Looking forward to seeing you" + prep instructions
  24h — "Just a reminder for tomorrow" + address/directions
  2h  — "See you soon" + parking/arrival tip

Make.com scenario: utopyaai-agent7-reminder.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from typing import Optional

import httpx
import structlog
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.agents.base_agent import BaseAgent

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
APPOINTMENTS_SHEET = os.environ.get("GOOGLE_SHEETS_APPOINTMENTS_TAB", "Booked Appointments")
WABA_API_KEY = os.environ.get("WABA_API_KEY", "")
WABA_URL = os.environ.get("WABA_URL", "https://waba.360dialog.io/v1")
IG_ACCESS_TOKEN = os.environ.get("IG_ACCESS_TOKEN", "")
IG_PAGE_ID = os.environ.get("IG_PAGE_ID", "")

# Reminder windows in hours — order matters (check widest window first)
REMINDER_WINDOWS = [
    ("reminder_48h_sent", 48, 47),  # (sheet_column, upper_bound_h, lower_bound_h)
    ("reminder_24h_sent", 24, 23),
    ("reminder_2h_sent", 2, 1),
]

# Appointments sheet expected headers
APPT_HEADERS = [
    "appointment_id", "lead_id", "patient_name", "contact", "channel",
    "appointment_at", "service", "language", "clinic_name", "clinic_address",
    "reminder_48h_sent", "reminder_24h_sent", "reminder_2h_sent",
]

_REMINDER_SYSTEM = """\
You are a friendly patient coordinator for {clinic_name}, a premium dental and \
hair transplant clinic.

Write a short, warm appointment reminder message in {language}.
The appointment is in approximately {hours_until:.0f} hours.

Reminder tier: {tier}

Guidelines per tier:
  48h — Express excitement to see them, mention any prep they should do (e.g., arrive hydrated).
  24h — Confirm the appointment for tomorrow, include the clinic address.
  2h  — Brief "see you soon" message with a parking or arrival tip.

Rules:
- Maximum 3 sentences.
- Tone: warm, professional, not overly casual.
- Output ONLY the message body — no greeting label, no sign-off label.
"""

_REMINDER_USER = """\
Patient name: {patient_name}
Appointment time (local): {appointment_at}
Service: {service}
Clinic address: {clinic_address}
Hours until appointment: {hours_until:.1f}
Tier: {tier}

Write the reminder now.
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


class ReminderAgent(BaseAgent):
    """
    Agent 7 — Reminder Agent.

    Runs hourly. Checks the Booked Appointments sheet for upcoming appointments
    and sends the appropriate reminder tier if not already sent.
    """

    name = "ReminderAgent"

    def run(self, *, dry_run: bool = False) -> dict:
        """
        Execute one hourly reminder sweep.

        Returns:
            Summary dict with counts per reminder tier.
        """
        log = self.log.bind(dry_run=dry_run)
        log.info("reminder_sweep_started")

        appointments = self._fetch_upcoming_appointments(log)
        log.info("appointments_loaded", count=len(appointments))

        counts = {"48h": 0, "24h": 0, "2h": 0, "skipped": 0}

        for row_idx, appt in appointments:
            try:
                tier = self._determine_tier(appt)
                if tier is None:
                    counts["skipped"] += 1
                    continue

                msg = self._generate_reminder(appt, tier)
                log.info("reminder_generated", appt_id=appt.get("appointment_id"), tier=tier)

                if not dry_run:
                    self._dispatch(appt, msg, log)
                    self._mark_sent(row_idx, tier, log)

                counts[tier] += 1
            except Exception as exc:
                log.error("reminder_failed", appt_id=appt.get("appointment_id"), error=str(exc))
                counts["skipped"] += 1

        log.info("reminder_sweep_complete", **counts)
        return {"sweep_complete": True, **counts}

    def _fetch_upcoming_appointments(self, log) -> list[tuple[int, dict]]:
        service = _build_sheets_service()
        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{APPOINTMENTS_SHEET}!A:M")
            .execute()
        )
        rows = resp.get("values", [])
        if not rows:
            return []

        headers = rows[0]
        col = {h: i for i, h in enumerate(headers)}
        now = datetime.now(tz=timezone.utc)
        upcoming = []

        for sheet_row_idx, row in enumerate(rows[1:], start=2):
            def _get(key: str) -> str:
                idx = col.get(key)
                return row[idx].strip() if idx is not None and idx < len(row) else ""

            appt_str = _get("appointment_at")
            if not appt_str:
                continue

            try:
                appt_dt = datetime.fromisoformat(appt_str.replace("Z", "+00:00"))
            except ValueError:
                log.warning("reminder_bad_appt_dt", ts=appt_str)
                continue

            hours_until = (appt_dt - now).total_seconds() / 3600

            # Only consider appointments within the next 50 hours (covers 48h tier)
            if hours_until < 0 or hours_until > 50:
                continue

            upcoming.append((sheet_row_idx, {
                "appointment_id": _get("appointment_id"),
                "lead_id": _get("lead_id"),
                "patient_name": _get("patient_name"),
                "contact": _get("contact"),
                "channel": _get("channel"),
                "appointment_at": appt_str,
                "service": _get("service"),
                "language": _get("language") or "English",
                "clinic_name": _get("clinic_name") or "Our Clinic",
                "clinic_address": _get("clinic_address") or "Please contact us for address.",
                "reminder_48h_sent": _get("reminder_48h_sent"),
                "reminder_24h_sent": _get("reminder_24h_sent"),
                "reminder_2h_sent": _get("reminder_2h_sent"),
                "hours_until": hours_until,
            }))

        return upcoming

    def _determine_tier(self, appt: dict) -> Optional[str]:
        hours_until = appt["hours_until"]
        for col_key, upper, lower in REMINDER_WINDOWS:
            if lower <= hours_until <= upper:
                if appt.get(col_key) == "yes":
                    return None  # Already sent this tier
                tier = col_key.replace("reminder_", "").replace("_sent", "")
                return tier
        return None

    def _generate_reminder(self, appt: dict, tier: str) -> str:
        system = _REMINDER_SYSTEM.format(
            clinic_name=appt["clinic_name"],
            language=appt["language"],
            hours_until=appt["hours_until"],
            tier=tier,
        )
        user = _REMINDER_USER.format(
            patient_name=appt.get("patient_name") or "there",
            appointment_at=appt["appointment_at"],
            service=appt.get("service", "your appointment"),
            clinic_address=appt["clinic_address"],
            hours_until=appt["hours_until"],
            tier=tier,
        )
        response = self.client.messages.create(
            model=self.model,
            max_tokens=200,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        self._log_api_usage(response.usage, context="reminder_agent")
        for block in response.content:
            if block.type == "text":
                return block.text.strip()
        raise ValueError("ReminderAgent: Claude returned no text block.")

    def _dispatch(self, appt: dict, text: str, log) -> None:
        channel = appt.get("channel", "")
        contact = appt.get("contact", "")
        if channel == "whatsapp" and contact:
            self._send_whatsapp(contact, text, log)
        elif channel == "instagram" and contact:
            self._send_instagram(contact, text, log)
        else:
            log.warning("reminder_dispatch_no_contact", channel=channel)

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
        log.info("reminder_whatsapp_sent")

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
        log.info("reminder_instagram_sent")

    def _mark_sent(self, row_idx: int, tier: str, log) -> None:
        col_key = f"reminder_{tier}_sent"
        col_map = {
            "reminder_48h_sent": "K",
            "reminder_24h_sent": "L",
            "reminder_2h_sent": "M",
        }
        col_letter = col_map.get(col_key, "K")
        service = _build_sheets_service()
        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{APPOINTMENTS_SHEET}!{col_letter}{row_idx}",
            valueInputOption="RAW",
            body={"values": [["yes"]]},
        ).execute()
        log.info("reminder_marked_sent", tier=tier, row=row_idx)

    def log_calendly_booking(self, calendly_payload: dict) -> dict:
        """
        Parse a Calendly webhook payload and append to Booked Appointments sheet.

        Call this from the FastAPI webhook endpoint that receives Calendly events.
        """
        event = calendly_payload.get("payload", {}).get("event", {})
        invitee = calendly_payload.get("payload", {}).get("invitee", {})

        appointment_id = event.get("uri", "").split("/")[-1] or "unknown"
        patient_name = invitee.get("name", "")
        email = invitee.get("email", "")
        start_time = event.get("start_time", "")

        service = _build_sheets_service()
        row = [
            appointment_id,   # appointment_id
            "",               # lead_id (to be joined manually or via sheet formula)
            patient_name,     # patient_name
            email,            # contact (email from Calendly — may need phone enrichment)
            "calendly",       # channel
            start_time,       # appointment_at
            "",               # service
            "English",        # language (default; update from lead data)
            "",               # clinic_name
            "",               # clinic_address
            "no",             # reminder_48h_sent
            "no",             # reminder_24h_sent
            "no",             # reminder_2h_sent
        ]
        service.spreadsheets().values().append(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{APPOINTMENTS_SHEET}!A1",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": [row]},
        ).execute()
        logger.info("calendly_booking_logged", appointment_id=appointment_id)
        return {"logged": True, "appointment_id": appointment_id}
