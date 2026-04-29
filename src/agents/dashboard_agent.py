"""
Agent 10 — Dashboard Agent
===========================

Trigger : Hourly cron (Make.com scheduler)
Input   : Google Sheets data — Live Leads + Booked Appointments tabs
Output  : Updates "Dashboard" tab in the same spreadsheet with KPI metrics

Dashboard tab layout (row per metric, updated in-place):
  A: Metric Name
  B: Today's Value
  C: This Week
  D: This Month
  E: All Time
  F: Last Updated

Metrics computed:
  - total_leads
  - ready_to_book
  - wants_info
  - unqualified
  - responded
  - response_rate_pct
  - avg_lead_score
  - avg_response_time_s
  - appointments_booked
  - rescue_messages_sent
  - whatsapp_leads
  - instagram_leads
  - dental_leads
  - hair_leads
  - reviews_requested

Make.com scenario: utopyaai-agent10-dashboard.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from typing import Any

import structlog
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

from src.agents.base_agent import BaseAgent

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
LEADS_SHEET = os.environ.get("GOOGLE_SHEETS_LIVE_LEADS_TAB", "Live Leads")
APPOINTMENTS_SHEET = os.environ.get("GOOGLE_SHEETS_APPOINTMENTS_TAB", "Booked Appointments")
DASHBOARD_SHEET = os.environ.get("GOOGLE_SHEETS_DASHBOARD_TAB", "Dashboard")

DASHBOARD_METRICS = [
    "total_leads",
    "ready_to_book",
    "wants_info",
    "unqualified",
    "responded",
    "response_rate_pct",
    "avg_lead_score",
    "avg_response_time_s",
    "appointments_booked",
    "rescue_messages_sent",
    "whatsapp_leads",
    "instagram_leads",
    "dental_leads",
    "hair_leads",
    "reviews_requested",
]


def _build_sheets_service():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not raw:
        raise EnvironmentError("GOOGLE_SERVICE_ACCOUNT_JSON is not set.")
    info = json.loads(raw)
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _window_cutoffs() -> dict[str, datetime]:
    now = datetime.now(tz=timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=today_start.weekday())
    month_start = today_start.replace(day=1)
    return {
        "today": today_start,
        "week": week_start,
        "month": month_start,
    }


class DashboardAgent(BaseAgent):
    """
    Agent 10 — Dashboard Agent.

    No LLM call — pure analytics aggregation. Reads lead and appointment data,
    computes KPI metrics across four time windows (today / week / month / all-time),
    and writes results back into the Dashboard tab.
    """

    name = "DashboardAgent"

    def run(self) -> dict:
        log = self.log
        log.info("dashboard_update_started")

        leads_rows, leads_col = self._read_sheet(LEADS_SHEET, "A:P")
        appt_rows, appt_col = self._read_sheet(APPOINTMENTS_SHEET, "A:P")

        cutoffs = _window_cutoffs()
        now = datetime.now(tz=timezone.utc)

        lead_metrics = self._aggregate_leads(leads_rows, leads_col, cutoffs)
        appt_metrics = self._aggregate_appointments(appt_rows, appt_col, cutoffs)

        combined = {**lead_metrics, **appt_metrics}

        self._write_dashboard(combined, now, log)

        log.info("dashboard_update_complete", metrics_written=len(combined))
        return {"updated": True, "metrics": combined, "updated_at": now.isoformat()}

    def _read_sheet(self, sheet_name: str, range_: str) -> tuple[list, dict]:
        service = _build_sheets_service()
        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{sheet_name}!{range_}")
            .execute()
        )
        rows = resp.get("values", [])
        if not rows:
            return [], {}
        headers = rows[0]
        col = {h: i for i, h in enumerate(headers)}
        return rows[1:], col  # Data rows only (skip header)

    def _parse_ts(self, ts_str: str) -> datetime | None:
        try:
            return datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return None

    def _aggregate_leads(
        self, rows: list, col: dict, cutoffs: dict[str, datetime]
    ) -> dict[str, dict]:
        windows = ("today", "week", "month")
        acc: dict[str, dict[str, Any]] = {
            m: {w: 0 for w in [*windows, "all_time"]} for m in DASHBOARD_METRICS
        }
        # Accumulators for averages
        score_lists: dict[str, list] = {w: [] for w in [*windows, "all_time"]}
        rt_lists: dict[str, list] = {w: [] for w in [*windows, "all_time"]}

        def _get(row: list, key: str) -> str:
            idx = col.get(key)
            return row[idx].strip() if idx is not None and idx < len(row) else ""

        for row in rows:
            ts = self._parse_ts(_get(row, "timestamp"))
            if ts is None:
                continue

            active_windows = ["all_time"]
            for w in windows:
                if ts >= cutoffs[w]:
                    active_windows.append(w)

            def inc(metric: str) -> None:
                for w in active_windows:
                    acc[metric][w] += 1

            inc("total_leads")

            intent = _get(row, "intent")
            if intent == "ready_to_book":
                inc("ready_to_book")
            elif intent == "wants_info":
                inc("wants_info")
            else:
                inc("unqualified")

            if _get(row, "response_sent") == "yes":
                inc("responded")

            source = _get(row, "source")
            if source == "whatsapp":
                inc("whatsapp_leads")
            elif source == "instagram":
                inc("instagram_leads")

            service = _get(row, "service")
            if service == "dental":
                inc("dental_leads")
            elif service == "hair":
                inc("hair_leads")

            status = _get(row, "status")
            if status == "rescued":
                inc("rescue_messages_sent")

            try:
                score = int(_get(row, "score"))
                for w in active_windows:
                    score_lists[w].append(score)
            except (ValueError, TypeError):
                pass

            rt_str = _get(row, "response_time_seconds")
            try:
                rt = float(rt_str)
                for w in active_windows:
                    rt_lists[w].append(rt)
            except (ValueError, TypeError):
                pass

        # Compute derived metrics
        for w in [*windows, "all_time"]:
            total = acc["total_leads"][w]
            responded = acc["responded"][w]
            acc["response_rate_pct"][w] = (
                round(responded / total * 100, 1) if total > 0 else 0.0
            )
            scores = score_lists[w]
            acc["avg_lead_score"][w] = (
                round(sum(scores) / len(scores), 1) if scores else 0.0
            )
            rts = rt_lists[w]
            acc["avg_response_time_s"][w] = (
                round(sum(rts) / len(rts), 1) if rts else 0.0
            )

        return acc

    def _aggregate_appointments(
        self, rows: list, col: dict, cutoffs: dict[str, datetime]
    ) -> dict[str, dict]:
        windows = ("today", "week", "month")
        acc = {
            "appointments_booked": {w: 0 for w in [*windows, "all_time"]},
            "reviews_requested": {w: 0 for w in [*windows, "all_time"]},
        }

        def _get(row: list, key: str) -> str:
            idx = col.get(key)
            return row[idx].strip() if idx is not None and idx < len(row) else ""

        for row in rows:
            ts = self._parse_ts(_get(row, "appointment_at"))
            if ts is None:
                continue

            active_windows = ["all_time"]
            for w in windows:
                if ts >= cutoffs[w]:
                    active_windows.append(w)

            for w in active_windows:
                acc["appointments_booked"][w] += 1

            if _get(row, "review_requested") == "yes":
                for w in active_windows:
                    acc["reviews_requested"][w] += 1

        return acc

    def _write_dashboard(
        self,
        metrics: dict[str, dict],
        now: datetime,
        log,
    ) -> None:
        service = _build_sheets_service()

        # Build header + all metric rows
        header = ["Metric", "Today", "This Week", "This Month", "All Time", "Last Updated"]
        rows: list[list] = [header]
        ts_str = now.strftime("%Y-%m-%d %H:%M UTC")

        for metric_name in DASHBOARD_METRICS:
            data = metrics.get(metric_name, {})
            rows.append([
                metric_name,
                data.get("today", 0),
                data.get("week", 0),
                data.get("month", 0),
                data.get("all_time", 0),
                ts_str,
            ])

        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{DASHBOARD_SHEET}!A1",
            valueInputOption="USER_ENTERED",
            body={"values": rows},
        ).execute()

        log.info("dashboard_written", rows=len(rows) - 1, sheet=DASHBOARD_SHEET)
