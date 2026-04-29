"""
Integration tests for Agent 1 — IntakeAgent.

Tests cover:
  - WhatsApp hot lead parsing
  - WhatsApp info-seeking lead parsing
  - WhatsApp delivery receipt (returns None)
  - Instagram DM parsing
  - Phone normalization (E.164)
  - Channel detection
  - Unknown payload raises ValueError
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agents.intake_agent import IntakeAgent, _detect_channel, _normalize_phone
from src.schemas.lead import SourceChannel

PAYLOAD_DIR = Path(__file__).parent / "payloads"


def _load(filename: str) -> dict:
    return json.loads((PAYLOAD_DIR / filename).read_text())


@pytest.fixture
def agent() -> IntakeAgent:
    return IntakeAgent()


# ---------------------------------------------------------------------------
# _normalize_phone
# ---------------------------------------------------------------------------

def test_normalize_phone_adds_plus():
    assert _normalize_phone("971501234567") == "+971501234567"


def test_normalize_phone_already_has_plus():
    assert _normalize_phone("+971501234567") == "+971501234567"


def test_normalize_phone_strips_non_digits():
    assert _normalize_phone("971 50-123 4567") == "+97150 1234567".replace(" ", "")


# ---------------------------------------------------------------------------
# _detect_channel
# ---------------------------------------------------------------------------

def test_detect_channel_whatsapp_messages():
    assert _detect_channel({"messages": [], "contacts": []}) == "whatsapp"


def test_detect_channel_whatsapp_statuses():
    assert _detect_channel({"statuses": []}) == "whatsapp"


def test_detect_channel_instagram():
    assert _detect_channel({"object": "instagram", "entry": []}) == "instagram"


def test_detect_channel_unknown():
    assert _detect_channel({"foo": "bar"}) == "unknown"


# ---------------------------------------------------------------------------
# WhatsApp payloads
# ---------------------------------------------------------------------------

class TestWhatsAppIntake:
    def test_hot_lead_parsed(self, agent):
        payload = _load("whatsapp_payload.json")
        lead = agent.run(payload)

        assert lead is not None
        assert lead.source == SourceChannel.whatsapp
        assert lead.phone == "+971501234567"
        assert lead.patient_name == "James Mitchell"
        assert "hair" in lead.message_text.lower() or "transplant" in lead.message_text.lower()
        assert lead.ig_handle is None
        assert lead.lead_id  # non-empty UUID

    def test_info_lead_parsed(self, agent):
        payload = _load("whatsapp_payload_info.json")
        lead = agent.run(payload)

        assert lead is not None
        assert lead.phone == "+905321234567"
        assert lead.patient_name == "Ayşe Yıldız"
        assert "diş" in lead.message_text.lower() or "beyazlatma" in lead.message_text.lower()

    def test_delivery_receipt_returns_none(self, agent):
        payload = _load("whatsapp_delivery_receipt.json")
        lead = agent.run(payload)
        assert lead is None

    def test_unqualified_lead_parsed(self, agent):
        payload = _load("whatsapp_payload_unqualified.json")
        lead = agent.run(payload)
        assert lead is not None
        assert lead.source == SourceChannel.whatsapp

    def test_clinic_id_attached(self, agent):
        payload = _load("whatsapp_payload.json")
        lead = agent.run(payload, clinic_id="clinic_dubai_01")
        assert lead is not None
        assert lead.clinic_id == "clinic_dubai_01"

    def test_message_truncated_at_4000(self, agent):
        payload = _load("whatsapp_payload.json")
        payload["messages"][0]["text"]["body"] = "x" * 5000
        lead = agent.run(payload)
        assert lead is not None
        assert len(lead.message_text) <= 4000


# ---------------------------------------------------------------------------
# Instagram payloads
# ---------------------------------------------------------------------------

class TestInstagramIntake:
    def test_dm_parsed(self, agent):
        payload = _load("instagram_payload.json")
        lead = agent.run(payload)

        assert lead is not None
        assert lead.source == SourceChannel.instagram
        assert lead.ig_handle == "7654321098765432"
        assert lead.phone is None
        assert "implant" in lead.message_text.lower() or "dental" in lead.message_text.lower()

    def test_no_text_event_returns_none(self, agent):
        payload = {
            "object": "instagram",
            "entry": [
                {
                    "id": "17841400123456789",
                    "time": 1716384300,
                    "messaging": [
                        {
                            "sender": {"id": "111"},
                            "recipient": {"id": "222"},
                            "timestamp": 1716384300000,
                            "read": {"watermark": 1716384299000}
                        }
                    ]
                }
            ]
        }
        lead = agent.run(payload)
        assert lead is None


# ---------------------------------------------------------------------------
# Unknown payload
# ---------------------------------------------------------------------------

def test_unknown_payload_raises(agent):
    with pytest.raises(ValueError, match="Unrecognised webhook payload"):
        agent.run({"totally": "random", "keys": "here"})
