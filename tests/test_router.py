"""
Unit tests for Agent 3 — RouterAgent.

Tests pure deterministic routing logic:
  - ready_to_book leads → should_respond=True, response_type="booking_link"
  - wants_info leads → should_respond=True, response_type="info_with_cta"
  - unqualified leads → should_respond=False, response_type="none"
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.agents.router_agent import RouterAgent, RoutingDecision
from src.schemas.lead import (
    ClassificationResult,
    ClassifiedLead,
    Intent,
    NormalizedLead,
    ServiceInterest,
    SourceChannel,
)


def _make_classified_lead(intent: Intent, score: int) -> ClassifiedLead:
    lead = NormalizedLead(
        lead_id="router-test-001",
        source=SourceChannel.whatsapp,
        patient_name="Test Patient",
        phone="+971500000000",
        ig_handle=None,
        message_text="Test message.",
        raw_payload={},
        received_at=datetime.now(tz=timezone.utc),
    )
    classification = ClassificationResult(
        intent=intent,
        score=score,
        language="English",
        language_code="en",
        service_interest=ServiceInterest.hair,
        summary="Test summary.",
        recommended_next_step="Test next step.",
        key_signals=["signal_a"],
        confidence=0.9,
        urgency_detected=False,
        price_sensitive=False,
        model_used="claude-opus-4-7",
        classified_at=datetime.now(tz=timezone.utc),
        prompt_tokens=100,
        completion_tokens=50,
    )
    return ClassifiedLead(lead=lead, classification=classification)


@pytest.fixture
def router() -> RouterAgent:
    with patch("src.agents.base_agent.get_client") as mock_client:
        mock_client.return_value = MagicMock()
        return RouterAgent()


class TestRouterAgent:
    def test_ready_to_book_routes_to_booking(self, router):
        cl = _make_classified_lead(Intent.ready_to_book, 85)
        decision = router.run(cl)
        assert isinstance(decision, RoutingDecision)
        assert decision.should_respond is True
        assert decision.response_type == "booking_link"
        assert decision.logger_triggered is True

    def test_wants_info_routes_to_info_cta(self, router):
        cl = _make_classified_lead(Intent.wants_info, 55)
        decision = router.run(cl)
        assert decision.should_respond is True
        assert decision.response_type == "info_with_cta"

    def test_unqualified_no_response(self, router):
        cl = _make_classified_lead(Intent.unqualified, 20)
        decision = router.run(cl)
        assert decision.should_respond is False
        assert decision.response_type == "none"

    def test_decision_includes_reason(self, router):
        cl = _make_classified_lead(Intent.ready_to_book, 80)
        decision = router.run(cl)
        assert decision.reason  # non-empty string

    def test_lead_id_preserved(self, router):
        cl = _make_classified_lead(Intent.wants_info, 60)
        decision = router.run(cl)
        assert decision.lead_id == cl.lead.lead_id
