"""
Unit tests for Agent 2 — ClassifierAgent post-processing helpers.

These tests exercise the deterministic post-processing logic WITHOUT making
real Claude API calls. Claude API integration is tested separately via
end-to-end tests that require ANTHROPIC_API_KEY.

Covers:
  - _coerce_intent: handles all synonym spellings
  - _coerce_service: handles dental/hair/unknown variants
  - _enforce_score_intent_consistency: corrects score↔intent mismatches
  - _parse_classification: full parse from raw JSON
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.agents.classifier_agent import (
    ClassifierAgent,
    _coerce_intent,
    _coerce_service,
    _enforce_score_intent_consistency,
)
from src.schemas.lead import Intent, NormalizedLead, ServiceInterest, SourceChannel


# ---------------------------------------------------------------------------
# _coerce_intent
# ---------------------------------------------------------------------------

class TestCoerceIntent:
    @pytest.mark.parametrize("raw,expected", [
        ("ready_to_book", Intent.ready_to_book),
        ("READY_TO_BOOK", Intent.ready_to_book),
        ("ReadyToBook", Intent.ready_to_book),
        ("ready to book", Intent.ready_to_book),
        ("booking", Intent.ready_to_book),
        ("book", Intent.ready_to_book),
        ("wants_info", Intent.wants_info),
        ("WANTS_INFO", Intent.wants_info),
        ("info", Intent.wants_info),
        ("information", Intent.wants_info),
        ("wants info", Intent.wants_info),
        ("unqualified", Intent.unqualified),
        ("UNQUALIFIED", Intent.unqualified),
        ("spam", Intent.unqualified),
        ("irrelevant", Intent.unqualified),
        ("some_unknown_value", Intent.wants_info),  # default fallback
    ])
    def test_coerce(self, raw, expected):
        assert _coerce_intent(raw) == expected


# ---------------------------------------------------------------------------
# _coerce_service
# ---------------------------------------------------------------------------

class TestCoerceService:
    @pytest.mark.parametrize("raw,expected", [
        ("dental", ServiceInterest.dental),
        ("DENTAL", ServiceInterest.dental),
        ("teeth", ServiceInterest.dental),
        ("tooth", ServiceInterest.dental),
        ("hair", ServiceInterest.hair),
        ("HAIR", ServiceInterest.hair),
        ("hair transplant", ServiceInterest.hair),
        ("transplant", ServiceInterest.hair),
        ("unknown", ServiceInterest.unknown),
        ("none", ServiceInterest.unknown),
        ("something_else", ServiceInterest.unknown),
    ])
    def test_coerce(self, raw, expected):
        assert _coerce_service(raw) == expected


# ---------------------------------------------------------------------------
# _enforce_score_intent_consistency
# ---------------------------------------------------------------------------

class TestEnforceConsistency:
    def test_ready_to_book_score_too_low_bumped(self):
        data = {"intent": Intent.ready_to_book, "score": 50}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 70

    def test_ready_to_book_score_already_valid(self):
        data = {"intent": Intent.ready_to_book, "score": 85}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 85

    def test_wants_info_score_too_high_clamped(self):
        data = {"intent": Intent.wants_info, "score": 80}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 69

    def test_wants_info_score_too_low_bumped(self):
        data = {"intent": Intent.wants_info, "score": 20}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 40

    def test_wants_info_score_in_range(self):
        data = {"intent": Intent.wants_info, "score": 55}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 55

    def test_unqualified_score_too_high_capped(self):
        data = {"intent": Intent.unqualified, "score": 60}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 39

    def test_unqualified_score_already_valid(self):
        data = {"intent": Intent.unqualified, "score": 15}
        result = _enforce_score_intent_consistency(data)
        assert result["score"] == 15


# ---------------------------------------------------------------------------
# _parse_classification (unit — no API call)
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_lead() -> NormalizedLead:
    return NormalizedLead(
        lead_id="test-lead-001",
        source=SourceChannel.whatsapp,
        patient_name="James Mitchell",
        phone="+971501234567",
        ig_handle=None,
        message_text="I want to book a hair transplant consultation this week.",
        raw_payload={},
        received_at=datetime.now(tz=timezone.utc),
    )


@pytest.fixture
def classifier() -> ClassifierAgent:
    with patch("src.agents.base_agent.get_client") as mock_client:
        mock_client.return_value = MagicMock()
        return ClassifierAgent()


def _make_usage(input_tokens: int = 100, output_tokens: int = 50) -> MagicMock:
    usage = MagicMock()
    usage.input_tokens = input_tokens
    usage.output_tokens = output_tokens
    usage.cache_read_input_tokens = 90
    usage.cache_creation_input_tokens = 10
    return usage


class TestParseClassification:
    def test_valid_ready_to_book(self, classifier, mock_lead):
        raw = json.dumps({
            "intent": "ready_to_book",
            "score": 88,
            "language": "English",
            "language_code": "en",
            "service_interest": "hair",
            "summary": "Patient ready to book hair transplant consultation.",
            "recommended_next_step": "Send Calendly link immediately.",
            "key_signals": ["wants to book this week", "specific service named"],
            "confidence": 0.95,
            "urgency_detected": True,
            "price_sensitive": False,
        })
        result = classifier._parse_classification(raw, mock_lead, _make_usage(), 0.5)
        assert result.intent == Intent.ready_to_book
        assert result.score == 88
        assert result.service_interest == ServiceInterest.hair
        assert result.urgency_detected is True

    def test_valid_wants_info(self, classifier, mock_lead):
        raw = json.dumps({
            "intent": "wants_info",
            "score": 55,
            "language": "Turkish",
            "language_code": "tr",
            "service_interest": "dental",
            "summary": "Patient asking about dental whitening costs.",
            "recommended_next_step": "Send info brochure and soft CTA.",
            "key_signals": ["asking about price", "dental interest"],
            "confidence": 0.80,
            "urgency_detected": False,
            "price_sensitive": True,
        })
        result = classifier._parse_classification(raw, mock_lead, _make_usage(), 0.3)
        assert result.intent == Intent.wants_info
        assert 40 <= result.score <= 69

    def test_summary_trimmed_to_150(self, classifier, mock_lead):
        raw = json.dumps({
            "intent": "wants_info",
            "score": 55,
            "language": "English",
            "language_code": "en",
            "service_interest": "unknown",
            "summary": "x" * 300,
            "recommended_next_step": "Follow up.",
            "key_signals": [],
            "confidence": 0.7,
            "urgency_detected": False,
            "price_sensitive": False,
        })
        result = classifier._parse_classification(raw, mock_lead, _make_usage(), 0.2)
        assert len(result.summary) <= 150

    def test_score_clamped_to_0_100(self, classifier, mock_lead):
        raw = json.dumps({
            "intent": "ready_to_book",
            "score": 150,  # Out of range
            "language": "English",
            "language_code": "en",
            "service_interest": "hair",
            "summary": "Hot lead.",
            "recommended_next_step": "Book.",
            "key_signals": [],
            "confidence": 0.99,
            "urgency_detected": True,
            "price_sensitive": False,
        })
        result = classifier._parse_classification(raw, mock_lead, _make_usage(), 0.1)
        assert result.score == 100

    def test_invalid_json_raises_value_error(self, classifier, mock_lead):
        with pytest.raises(ValueError, match="invalid JSON"):
            classifier._parse_classification(
                "this is not json", mock_lead, _make_usage(), 0.1
            )

    def test_case_insensitive_intent_coercion(self, classifier, mock_lead):
        raw = json.dumps({
            "intent": "READY_TO_BOOK",
            "score": 90,
            "language": "English",
            "language_code": "en",
            "service_interest": "HAIR",
            "summary": "Ready.",
            "recommended_next_step": "Book.",
            "key_signals": [],
            "confidence": 0.9,
            "urgency_detected": False,
            "price_sensitive": False,
        })
        result = classifier._parse_classification(raw, mock_lead, _make_usage(), 0.1)
        assert result.intent == Intent.ready_to_book
        assert result.service_interest == ServiceInterest.hair
