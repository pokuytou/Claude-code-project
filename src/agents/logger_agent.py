"""
Agent 5 — Logger Agent
======================

Input  : ClassifiedLead + optional send_result dict from ResponseAgent
Output : Row appended to Google Sheets "Live Leads" tab

Columns (A→N):
  timestamp | source | name | contact | message | intent | score |
  language  | service | summary | next_step | response_sent |
  response_time_seconds | lead_id

Make.com scenario: utopyaai-agent5-logger.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

import structlog
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.agents.base_agent import BaseAgent
from src.schemas.lead import ClassifiedLead

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
SHEET_NAME = os.environ.get("GOOGLE_SHEETS_LIVE_LEADS_TAB", "Live Leads")
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# Header row — must match the append order in _build_row()
HEADERS = [
    "timestamp", "source", "name", "contact", "message",
    "intent", "score", "language", "service", "summary",
    "next_step", "response_sent", "response_time_seconds", "lead_id",
]


def _build_sheets_service():
    """Build authenticated Google Sheets service from service account JSON env var."""
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not raw:
        raise EnvironmentError("GOOGLE_SERVICE_ACCOUNT_JSON is not set.")
    info = json.loads(raw)
    creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


class LoggerAgent(BaseAgent):
    """
    Agent 5 — Logger Agent.

    No LLM call — writes a single structured row to the Google Sheets CRM.
    Idempotent per lead_id only when run once; duplicate calls append duplicates
    (acceptable — deduplication handled in the Dashboard Agent or Sheets formulas).
    """

    name = "LoggerAgent"

    def run(
        self,
        classified_lead: ClassifiedLead,
        *,
        send_result: Optional[dict] = None,
        response_time_seconds: Optional[float] = None,
    ) -> dict:
        """
        Append one row to the Live Leads Google Sheet.

        Args:
            classified_lead: Full classified lead object from Agent 2.
            send_result: Dict returned by ResponseAgent.run() (may be None for
                         unqualified leads that were not responded to).
            response_time_seconds: Wall-clock seconds from intake to send.

        Returns:
            dict with 'logged': True and Sheets API updatedRange.
        """
        lead = classified_lead.lead
        cls = classified_lead.classification
        log = self.log.bind(lead_id=lead.lead_id)

        row = self._build_row(classified_lead, send_result, response_time_seconds)
        log.info("logging_lead", intent=cls.intent, score=cls.score, sheet=SHEET_NAME)

        result = self._append_row(row, log)

        log.info("lead_logged", updated_range=result.get("updatedRange"))
        return {"logged": True, "updated_range": result.get("updatedRange"), "lead_id": lead.lead_id}

    def _build_row(
        self,
        classified_lead: ClassifiedLead,
        send_result: Optional[dict],
        response_time_seconds: Optional[float],
    ) -> list[Any]:
        lead = classified_lead.lead
        cls = classified_lead.classification
        response_sent = bool(send_result and send_result.get("sent"))
        rt = round(response_time_seconds, 1) if response_time_seconds is not None else ""

        return [
            datetime.now(tz=timezone.utc).isoformat(),   # timestamp
            lead.source,                                  # source
            lead.patient_name or "",                      # name
            lead.contact_identifier(),                    # contact (phone or ig_handle)
            lead.message_text[:500],                      # message (truncated for Sheets)
            cls.intent,                                   # intent
            cls.score,                                    # score
            cls.language,                                 # language
            cls.service_interest,                         # service
            cls.summary or "",                            # summary
            cls.recommended_next_step or "",              # next_step
            "yes" if response_sent else "no",             # response_sent
            rt,                                           # response_time_seconds
            lead.lead_id,                                 # lead_id
        ]

    @retry(
        retry=retry_if_exception_type(HttpError),
        wait=wait_exponential(min=2, max=20),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    def _append_row(self, row: list[Any], log) -> dict:
        """Append one row to the configured sheet. Retries on transient Google API errors."""
        service = _build_sheets_service()
        body = {"values": [row]}
        result = (
            service.spreadsheets()
            .values()
            .append(
                spreadsheetId=SPREADSHEET_ID,
                range=f"{SHEET_NAME}!A1",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body=body,
            )
            .execute()
        )
        return result.get("updates", {})

    def ensure_header_row(self) -> None:
        """
        Write the header row if the sheet is empty.
        Call once during setup — not in the hot path.
        """
        service = _build_sheets_service()
        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{SHEET_NAME}!A1:N1")
            .execute()
        )
        existing = resp.get("values", [])
        if not existing or existing[0] != HEADERS:
            service.spreadsheets().values().update(
                spreadsheetId=SPREADSHEET_ID,
                range=f"{SHEET_NAME}!A1",
                valueInputOption="RAW",
                body={"values": [HEADERS]},
            ).execute()
            logger.info("sheets_header_written", sheet=SHEET_NAME)
