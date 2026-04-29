"""
UTOPYAAI Pipeline Orchestrator
================================

FastAPI application exposing webhook endpoints for all 10 agents.

Endpoints:
  POST /webhook/whatsapp          — WhatsApp inbound (Agent 1 → 2 → 3 → 4 + 5)
  POST /webhook/instagram         — Instagram DM inbound (same pipeline)
  POST /webhook/calendly          — Calendly booking (Agent 7 log_calendly_booking)
  POST /webhook/google-review     — Google review received (Agent 8 respond_to_review)
  POST /webhook/audit             — Trigger on-demand audit (Agent 9)
  POST /cron/rescue               — Daily rescue sweep (Agent 6)
  POST /cron/reminder             — Hourly reminder sweep (Agent 7)
  POST /cron/review-requests      — Daily review request sweep (Agent 8)
  POST /cron/dashboard            — Hourly dashboard update (Agent 10)
  GET  /health                    — Health check

All cron endpoints are protected by a shared secret header (X-Cron-Secret).
All webhook endpoints verify the platform's signature where supported.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from contextlib import asynccontextmanager
from typing import Any

import structlog
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from src.agents.audit_agent import AuditAgent
from src.agents.classifier_agent import ClassifierAgent
from src.agents.dashboard_agent import DashboardAgent
from src.agents.intake_agent import IntakeAgent
from src.agents.logger_agent import LoggerAgent
from src.agents.reminder_agent import ReminderAgent
from src.agents.rescue_agent import RescueAgent
from src.agents.response_agent import ResponseAgent
from src.agents.review_agent import ReviewAgent
from src.agents.router_agent import RouterAgent

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.JSONRenderer(),
    ]
)

logger = structlog.get_logger(__name__)

CRON_SECRET = os.environ.get("CRON_SECRET", "")
CLINIC_NAME = os.environ.get("CLINIC_NAME", "Our Clinic")
CLINIC_LOCATION = os.environ.get("CLINIC_LOCATION", "Dubai, UAE")
WABA_VERIFY_TOKEN = os.environ.get("WABA_VERIFY_TOKEN", "")
IG_APP_SECRET = os.environ.get("IG_APP_SECRET", "")


# ---------------------------------------------------------------------------
# Agent singletons — initialised once at startup
# ---------------------------------------------------------------------------

_agents: dict[str, Any] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    _agents["intake"] = IntakeAgent()
    _agents["classifier"] = ClassifierAgent()
    _agents["router"] = RouterAgent()
    _agents["response"] = ResponseAgent()
    _agents["logger"] = LoggerAgent()
    _agents["rescue"] = RescueAgent()
    _agents["reminder"] = ReminderAgent()
    _agents["review"] = ReviewAgent()
    _agents["audit"] = AuditAgent()
    _agents["dashboard"] = DashboardAgent()
    logger.info("agents_initialised", count=len(_agents))
    yield
    _agents.clear()


app = FastAPI(
    title="UTOPYAAI Pipeline",
    version="1.0.0",
    description="10-agent AI automation pipeline for dental & hair transplant clinics.",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _require_cron_secret(x_cron_secret: str | None) -> None:
    if not CRON_SECRET:
        return  # Not configured — skip check (dev mode)
    if x_cron_secret != CRON_SECRET:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid cron secret.")


def _verify_instagram_signature(body: bytes, x_hub_signature_256: str | None) -> bool:
    if not IG_APP_SECRET or not x_hub_signature_256:
        return True  # Skip verification if not configured
    expected = "sha256=" + hmac.new(
        IG_APP_SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, x_hub_signature_256)


# ---------------------------------------------------------------------------
# Core lead pipeline — shared by WhatsApp and Instagram webhooks
# ---------------------------------------------------------------------------

async def _run_lead_pipeline(raw_payload: dict, log) -> dict:
    """
    Execute Agents 1 → 2 → 3 → (4 + 5) for one inbound lead.

    Returns a summary dict for the HTTP response.
    """
    intake_start = time.monotonic()

    # Agent 1 — Intake
    lead = _agents["intake"].run(raw_payload)
    if lead is None:
        log.info("pipeline_skipped_non_patient_event")
        return {"status": "skipped", "reason": "non_patient_event"}

    log = log.bind(lead_id=lead.lead_id, source=lead.source)

    # Agent 2 — Classifier
    classified_lead = _agents["classifier"].run(lead)

    # Agent 3 — Router
    routing = _agents["router"].run(classified_lead)

    send_result = None
    response_time_seconds = None

    # Agent 4 — Response (only for qualified leads)
    if routing.should_respond:
        response_time_seconds = time.monotonic() - intake_start
        send_result = _agents["response"].run(
            classified_lead,
            clinic_name=CLINIC_NAME,
            clinic_location=CLINIC_LOCATION,
        )

    # Agent 5 — Logger (always)
    _agents["logger"].run(
        classified_lead,
        send_result=send_result,
        response_time_seconds=(
            round(time.monotonic() - intake_start, 2)
            if response_time_seconds is None
            else response_time_seconds
        ),
    )

    log.info(
        "pipeline_complete",
        intent=classified_lead.classification.intent,
        score=classified_lead.classification.score,
        responded=routing.should_respond,
        response_type=routing.response_type,
    )

    return {
        "status": "ok",
        "lead_id": lead.lead_id,
        "intent": classified_lead.classification.intent,
        "score": classified_lead.classification.score,
        "responded": routing.should_respond,
        "response_type": routing.response_type,
    }


# ---------------------------------------------------------------------------
# Webhook endpoints
# ---------------------------------------------------------------------------

@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "agents": list(_agents.keys())}


@app.get("/webhook/whatsapp")
async def whatsapp_verify(
    hub_mode: str | None = None,
    hub_challenge: str | None = None,
    hub_verify_token: str | None = None,
):
    """360Dialog / Meta webhook verification handshake."""
    if hub_mode == "subscribe" and hub_verify_token == WABA_VERIFY_TOKEN:
        return JSONResponse(content=int(hub_challenge) if hub_challenge else 0)
    raise HTTPException(status_code=403, detail="Verification failed.")


@app.post("/webhook/whatsapp")
async def whatsapp_webhook(request: Request) -> dict:
    log = logger.bind(endpoint="/webhook/whatsapp")
    try:
        raw_payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    log.info("whatsapp_webhook_received")
    return await _run_lead_pipeline(raw_payload, log)


@app.post("/webhook/instagram")
async def instagram_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    log = logger.bind(endpoint="/webhook/instagram")
    body = await request.body()

    if not _verify_instagram_signature(body, x_hub_signature_256):
        raise HTTPException(status_code=403, detail="Invalid Instagram signature.")

    try:
        raw_payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    # Instagram sends a challenge on initial subscription
    if raw_payload.get("hub.mode") == "subscribe":
        challenge = raw_payload.get("hub.challenge", "")
        return JSONResponse(content=challenge)

    log.info("instagram_webhook_received")
    return await _run_lead_pipeline(raw_payload, log)


@app.post("/webhook/calendly")
async def calendly_webhook(request: Request) -> dict:
    log = logger.bind(endpoint="/webhook/calendly")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    log.info("calendly_webhook_received", event_type=payload.get("event"))
    result = _agents["reminder"].log_calendly_booking(payload)
    return result


@app.post("/webhook/google-review")
async def google_review_webhook(request: Request) -> dict:
    log = logger.bind(endpoint="/webhook/google-review")
    try:
        review_data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    log.info("google_review_received", rating=review_data.get("rating"))
    result = _agents["review"].respond_to_review(
        review_data,
        clinic_name=CLINIC_NAME,
        clinic_location=CLINIC_LOCATION,
    )
    return result


@app.post("/webhook/audit")
async def audit_webhook(
    request: Request,
    x_cron_secret: str | None = Header(default=None),
) -> dict:
    _require_cron_secret(x_cron_secret)
    log = logger.bind(endpoint="/webhook/audit")
    try:
        clinic_profile = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    log.info("audit_requested", clinic=clinic_profile.get("name"))
    result = _agents["audit"].run(clinic_profile)
    return result


# ---------------------------------------------------------------------------
# Cron endpoints — triggered by Make.com scheduler modules
# ---------------------------------------------------------------------------

@app.post("/cron/rescue")
async def cron_rescue(
    x_cron_secret: str | None = Header(default=None),
) -> dict:
    _require_cron_secret(x_cron_secret)
    logger.info("cron_rescue_triggered")
    return _agents["rescue"].run(clinic_name=CLINIC_NAME, clinic_location=CLINIC_LOCATION)


@app.post("/cron/reminder")
async def cron_reminder(
    x_cron_secret: str | None = Header(default=None),
) -> dict:
    _require_cron_secret(x_cron_secret)
    logger.info("cron_reminder_triggered")
    return _agents["reminder"].run()


@app.post("/cron/review-requests")
async def cron_review_requests(
    x_cron_secret: str | None = Header(default=None),
) -> dict:
    _require_cron_secret(x_cron_secret)
    logger.info("cron_review_requests_triggered")
    return _agents["review"].request_reviews(
        clinic_name=CLINIC_NAME, clinic_location=CLINIC_LOCATION
    )


@app.post("/cron/dashboard")
async def cron_dashboard(
    x_cron_secret: str | None = Header(default=None),
) -> dict:
    _require_cron_secret(x_cron_secret)
    logger.info("cron_dashboard_triggered")
    return _agents["dashboard"].run()


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "unhandled_exception",
        path=str(request.url.path),
        error=str(exc),
        exc_type=type(exc).__name__,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "internal_server_error", "detail": str(exc)},
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    uvicorn.run(
        "src.pipeline:app",
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
        reload=os.environ.get("ENV", "production") == "development",
        log_level="info",
    )
