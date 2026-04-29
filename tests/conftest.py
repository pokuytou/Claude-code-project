"""
Shared pytest fixtures and configuration for the UTOPYAAI test suite.

Environment variables are mocked at session scope so tests run without
real API keys or Google Sheets credentials.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True, scope="session")
def mock_env_vars():
    """Ensure all external API env vars have safe dummy values during tests."""
    env_patch = {
        "ANTHROPIC_API_KEY": "sk-ant-test-00000000000000000000000000000000",
        "WABA_API_KEY": "test-waba-key",
        "WABA_URL": "https://waba.360dialog.io/v1",
        "IG_ACCESS_TOKEN": "test-ig-token",
        "IG_PAGE_ID": "123456789",
        "GOOGLE_SERVICE_ACCOUNT_JSON": '{"type":"service_account","project_id":"test","private_key_id":"key","private_key":"-----BEGIN RSA PRIVATE KEY-----\\nMIIEowIBAAKCAQEA...\\n-----END RSA PRIVATE KEY-----\\n","client_email":"test@test.iam.gserviceaccount.com","client_id":"000","auth_uri":"https://accounts.google.com/o/oauth2/auth","token_uri":"https://oauth2.googleapis.com/token"}',
        "GOOGLE_SHEETS_SPREADSHEET_ID": "test-spreadsheet-id",
        "CALENDLY_EVENT_URL": "https://calendly.com/test/consultation",
        "GOOGLE_MAPS_REVIEW_URL": "https://g.page/r/test/review",
        "CLINIC_NAME": "Test Clinic",
        "CLINIC_LOCATION": "Dubai, UAE",
        "CRON_SECRET": "test-cron-secret-xyz",
    }
    with patch.dict(os.environ, env_patch):
        yield


@pytest.fixture(scope="session")
def mock_anthropic_client():
    """Mock Anthropic client that returns a valid classification response."""
    import json
    from unittest.mock import MagicMock

    client = MagicMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    mock_response.usage = MagicMock(
        input_tokens=150,
        output_tokens=80,
        cache_read_input_tokens=120,
        cache_creation_input_tokens=30,
    )

    mock_text_block = MagicMock()
    mock_text_block.type = "text"
    mock_text_block.text = json.dumps({
        "intent": "ready_to_book",
        "score": 85,
        "language": "English",
        "language_code": "en",
        "service_interest": "hair",
        "summary": "Patient ready to book hair transplant consultation this week.",
        "recommended_next_step": "Send Calendly booking link immediately.",
        "key_signals": ["wants to book this week", "ready to travel", "asked for dates"],
        "confidence": 0.95,
        "urgency_detected": True,
        "price_sensitive": False,
    })
    mock_response.content = [mock_text_block]
    client.messages.create.return_value = mock_response
    return client
