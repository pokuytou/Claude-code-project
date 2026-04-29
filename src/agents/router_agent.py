"""
Agent 3 — Router Agent
=======================

Input  : ClassifiedLead (from Agent 2)
Output : Routing decision + triggers Response Agent and Logger Agent simultaneously

Logic:
  ready_to_book  (score ≥70) → ResponseAgent (send booking link)
  wants_info     (score 40-69) → ResponseAgent (send info + soft CTA)
  unqualified    (score 0-39)  → Logger Agent only (no response sent)
  ALL leads → Logger Agent simultaneously
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional

import structlog

from src.agents.base_agent import BaseAgent
from src.schemas.lead import ClassifiedLead, Intent

logger = structlog.get_logger(__name__)


@dataclass
class RoutingDecision:
    lead_id: str
    should_respond: bool
    response_type: str      # "booking_link" | "info_with_cta" | "none"
    logger_triggered: bool = True
    reason: str = ""


class RouterAgent(BaseAgent):
    """
    Agent 3 — Router Agent.

    Pure deterministic logic — no LLM call. Decides which downstream agents
    to trigger based on the classification result and kicks them off.

    In the Make.com implementation this is a Router module with three filter
    paths. In the Python implementation it returns a RoutingDecision that the
    pipeline orchestrator acts upon.
    """

    name = "RouterAgent"

    def run(self, classified_lead: ClassifiedLead) -> RoutingDecision:
        intent = classified_lead.classification.intent
        score = classified_lead.classification.score
        lead_id = classified_lead.lead.lead_id

        log = self.log.bind(lead_id=lead_id, intent=intent, score=score)

        if intent == Intent.ready_to_book:
            decision = RoutingDecision(
                lead_id=lead_id,
                should_respond=True,
                response_type="booking_link",
                reason=f"Score {score} ≥70 — hot lead, send Calendly link immediately.",
            )
        elif intent == Intent.wants_info:
            decision = RoutingDecision(
                lead_id=lead_id,
                should_respond=True,
                response_type="info_with_cta",
                reason=f"Score {score} — warm lead, send info + soft booking CTA.",
            )
        else:  # unqualified
            decision = RoutingDecision(
                lead_id=lead_id,
                should_respond=False,
                response_type="none",
                reason=f"Score {score} <40 — unqualified, log only, no response.",
            )

        log.info(
            "routing_decision",
            should_respond=decision.should_respond,
            response_type=decision.response_type,
            reason=decision.reason,
        )
        return decision
