"""
Agent 9 — Audit Agent
======================

Trigger : On-demand (clinic owner submits audit request via webhook or UI)
Input   : Clinic profile dict (name, location, services, website, social handles, etc.)
Output  : Structured digital audit report delivered via Gmail + stored in Drive

Audit sections:
  1. Online Presence Score (Google Maps, Instagram, website)
  2. Competitor Snapshot (top 3 local competitors)
  3. Lead Response Analysis (from Sheets data — avg response time, conversion rate)
  4. Content Recommendations (what to post next week)
  5. Priority Action Items (ranked 1–5)

Make.com scenario: utopyaai-agent9-audit.json
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

import structlog

from src.agents.base_agent import BaseAgent
from src.prompts.classifier_prompts import AUDIT_SYSTEM_PROMPT

logger = structlog.get_logger(__name__)

SPREADSHEET_ID = os.environ.get("GOOGLE_SHEETS_SPREADSHEET_ID", "")
SHEET_NAME = os.environ.get("GOOGLE_SHEETS_LIVE_LEADS_TAB", "Live Leads")

_AUDIT_USER_PROMPT = """\
Clinic Profile:
{clinic_profile_json}

Lead Analytics (last 30 days from CRM):
{analytics_json}

Today's date: {today}

Generate the complete digital audit report now. Use clear section headers. \
Be specific with numbers where available. Flag any critical gaps immediately. \
End with a numbered priority action list (1 = most urgent).
"""


class AuditAgent(BaseAgent):
    """
    Agent 9 — Audit Agent.

    On-demand only — not run on a schedule. Generates a comprehensive digital
    audit for a clinic based on their profile and 30-day CRM analytics.
    Returns the report as a structured dict for email delivery.
    """

    name = "AuditAgent"

    def run(
        self,
        clinic_profile: dict[str, Any],
        *,
        include_crm_analytics: bool = True,
    ) -> dict:
        """
        Run a full digital audit for the given clinic.

        Args:
            clinic_profile: Dict with keys: name, location, services (list),
                            website, instagram_handle, google_maps_url,
                            years_in_business, team_size, target_market.
            include_crm_analytics: Whether to pull 30-day stats from Sheets.

        Returns:
            dict with 'report_text', 'sections', 'priority_actions', 'generated_at'.
        """
        log = self.log.bind(clinic=clinic_profile.get("name", "unknown"))
        log.info("audit_started")

        analytics = {}
        if include_crm_analytics:
            try:
                analytics = self._fetch_crm_analytics(log)
            except Exception as exc:
                log.warning("audit_crm_fetch_failed", error=str(exc))
                analytics = {"error": "CRM data unavailable", "note": "Manual data required."}

        user_prompt = _AUDIT_USER_PROMPT.format(
            clinic_profile_json=json.dumps(clinic_profile, indent=2, ensure_ascii=False),
            analytics_json=json.dumps(analytics, indent=2, ensure_ascii=False),
            today=datetime.now(tz=timezone.utc).strftime("%Y-%m-%d"),
        )

        log.info("audit_generating_report")
        report_text, usage = self._call_claude(user_prompt)
        self._log_api_usage(usage, context="audit_agent")

        sections = self._parse_sections(report_text)
        priority_actions = self._extract_priority_actions(report_text)

        log.info(
            "audit_complete",
            report_len=len(report_text),
            sections_found=len(sections),
            priority_actions=len(priority_actions),
        )

        return {
            "report_text": report_text,
            "sections": sections,
            "priority_actions": priority_actions,
            "clinic_name": clinic_profile.get("name", ""),
            "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        }

    def _call_claude(self, user_prompt: str) -> tuple[str, Any]:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            system=AUDIT_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        text = ""
        for block in response.content:
            if block.type == "text":
                text = block.text.strip()
                break
        if not text:
            raise ValueError("AuditAgent: Claude returned no text block.")
        return text, response.usage

    def _fetch_crm_analytics(self, log) -> dict:
        """Pull 30-day lead metrics from the Live Leads Google Sheet."""
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build

        raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
        if not raw:
            raise EnvironmentError("GOOGLE_SERVICE_ACCOUNT_JSON is not set.")
        info = json.loads(raw)
        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"]
        )
        service = build("sheets", "v4", credentials=creds, cache_discovery=False)

        resp = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"{SHEET_NAME}!A:N")
            .execute()
        )
        rows = resp.get("values", [])
        if not rows:
            return {"total_leads": 0}

        headers = rows[0]
        col = {h: i for i, h in enumerate(headers)}
        cutoff = datetime.now(tz=timezone.utc).replace(day=1).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        # Simple 30-day window
        from datetime import timedelta
        cutoff_30d = datetime.now(tz=timezone.utc) - timedelta(days=30)

        stats: dict[str, Any] = {
            "total_leads_30d": 0,
            "ready_to_book": 0,
            "wants_info": 0,
            "unqualified": 0,
            "responded": 0,
            "avg_score": 0.0,
            "whatsapp_leads": 0,
            "instagram_leads": 0,
            "dental_leads": 0,
            "hair_leads": 0,
            "response_times": [],
        }

        scores = []
        for row in rows[1:]:
            def _get(key: str) -> str:
                idx = col.get(key)
                return row[idx].strip() if idx is not None and idx < len(row) else ""

            ts_str = _get("timestamp")
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if ts < cutoff_30d:
                    continue
            except (ValueError, AttributeError):
                continue

            stats["total_leads_30d"] += 1
            intent = _get("intent")
            if intent == "ready_to_book":
                stats["ready_to_book"] += 1
            elif intent == "wants_info":
                stats["wants_info"] += 1
            else:
                stats["unqualified"] += 1

            if _get("response_sent") == "yes":
                stats["responded"] += 1

            source = _get("source")
            if source == "whatsapp":
                stats["whatsapp_leads"] += 1
            elif source == "instagram":
                stats["instagram_leads"] += 1

            service = _get("service")
            if service == "dental":
                stats["dental_leads"] += 1
            elif service == "hair":
                stats["hair_leads"] += 1

            try:
                scores.append(int(_get("score")))
            except (ValueError, TypeError):
                pass

            rt_str = _get("response_time_seconds")
            try:
                stats["response_times"].append(float(rt_str))
            except (ValueError, TypeError):
                pass

        if scores:
            stats["avg_score"] = round(sum(scores) / len(scores), 1)
        if stats["response_times"]:
            rt_list = stats["response_times"]
            stats["avg_response_time_seconds"] = round(sum(rt_list) / len(rt_list), 1)
            stats.pop("response_times")
        else:
            stats.pop("response_times")

        if stats["total_leads_30d"] > 0:
            stats["conversion_rate_pct"] = round(
                stats["ready_to_book"] / stats["total_leads_30d"] * 100, 1
            )
            stats["response_rate_pct"] = round(
                stats["responded"] / stats["total_leads_30d"] * 100, 1
            )

        log.info("crm_analytics_fetched", total=stats["total_leads_30d"])
        return stats

    def _parse_sections(self, report_text: str) -> dict[str, str]:
        """Split report text into named sections by markdown headers."""
        sections: dict[str, str] = {}
        current_title = "overview"
        current_lines: list[str] = []

        for line in report_text.splitlines():
            if line.startswith("#"):
                if current_lines:
                    sections[current_title] = "\n".join(current_lines).strip()
                current_title = line.lstrip("#").strip().lower().replace(" ", "_")
                current_lines = []
            else:
                current_lines.append(line)

        if current_lines:
            sections[current_title] = "\n".join(current_lines).strip()

        return sections

    def _extract_priority_actions(self, report_text: str) -> list[str]:
        """Extract the numbered priority action list from the report."""
        actions: list[str] = []
        in_priority_section = False

        for line in report_text.splitlines():
            lower = line.lower()
            if "priority action" in lower or "action item" in lower:
                in_priority_section = True
                continue
            if in_priority_section:
                stripped = line.strip()
                if stripped and stripped[0].isdigit() and stripped[1:3] in (". ", ") "):
                    actions.append(stripped)
                elif stripped.startswith(("- ", "* ")):
                    actions.append(stripped[2:])
                elif not stripped:
                    continue
                elif stripped.startswith("#"):
                    break

        return actions[:10]  # Cap at 10 items
