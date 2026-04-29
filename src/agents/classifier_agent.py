"""
Agent 2 — Classifier Agent
===========================

Input    : NormalizedLead (from Agent 1)
Output   : ClassifiedLead  (NormalizedLead + ClassificationResult)

LLM call : Claude claude-opus-4-7 with:
  - Adaptive thinking (complex multi-signal classification)
  - Structured output (JSON schema enforced)
  - Prompt caching on system prompt (large, stable across all leads)
  - Exponential-backoff retry on transient errors

Make.com scenario: utopyaai-agent2-classifier.json
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

import anthropic
import structlog
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.agents.base_agent import BaseAgent
from src.prompts.classifier_prompts import (
    CLASSIFIER_SYSTEM_PROMPT,
    build_classifier_user_prompt,
)
from src.schemas.lead import (
    CLASSIFICATION_JSON_SCHEMA,
    ClassificationResult,
    ClassifiedLead,
    Intent,
    NormalizedLead,
    ServiceInterest,
)

logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Retry decorator — declared at module level so it can wrap the method.
# Handles rate-limit (429) and server errors (5xx) with exponential backoff.
# ---------------------------------------------------------------------------

_RETRY_POLICY = dict(
    retry=retry_if_exception_type(
        (anthropic.RateLimitError, anthropic.InternalServerError)
    ),
    wait=wait_exponential(multiplier=1, min=2, max=32),
    stop=stop_after_attempt(4),
    reraise=True,
    before_sleep=before_sleep_log(logger, "WARNING"),  # type: ignore[arg-type]
)


# ---------------------------------------------------------------------------
# Classifier Agent
# ---------------------------------------------------------------------------


class ClassifierAgent(BaseAgent):
    """
    Agent 2 — Classifier Agent.

    Calls Claude to analyse a normalised lead message and produce a structured
    ClassificationResult covering intent, lead score, language, and service
    interest.

    The system prompt is cached (cache_control: ephemeral) to reduce token
    cost on the ~1,100-token system prompt. Each classification call saves
    ~90% of system-prompt token cost after the first cache write.
    """

    name = "ClassifierAgent"

    # Cached system prompt breakpoint — set on the last content block of
    # the system prompt so tools + system are cached together.
    _CACHED_SYSTEM = [
        {
            "type": "text",
            "text": CLASSIFIER_SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }
    ]

    def run(self, lead: NormalizedLead) -> ClassifiedLead:
        """
        Classify a normalized lead.

        Args:
            lead: NormalizedLead produced by the Intake Agent.

        Returns:
            ClassifiedLead containing the original lead plus classification.

        Raises:
            ValueError: If Claude returns unparseable JSON.
            anthropic.APIError: If the API is unavailable after all retries.
        """
        log = self.log.bind(lead_id=lead.lead_id, source=lead.source)
        log.info("classification_started", message_len=len(lead.message_text))

        start = time.monotonic()

        user_prompt = build_classifier_user_prompt(
            message_text=lead.message_text,
            source_channel=lead.source,
            patient_name=lead.patient_name,
            timestamp=lead.received_at.isoformat(),
        )

        raw_json, usage = self._call_claude(user_prompt, log)
        elapsed = time.monotonic() - start

        classification = self._parse_classification(raw_json, lead, usage, elapsed)

        log.info(
            "classification_complete",
            intent=classification.intent,
            score=classification.score,
            language=classification.language_code,
            service=classification.service_interest,
            elapsed_s=round(elapsed, 2),
            prompt_tokens=classification.prompt_tokens,
            completion_tokens=classification.completion_tokens,
        )

        return ClassifiedLead(lead=lead, classification=classification)

    @retry(**_RETRY_POLICY)
    def _call_claude(
        self,
        user_prompt: str,
        log: structlog.BoundLogger,
    ) -> tuple[str, anthropic.types.Usage]:
        """
        Make the Claude API call with structured output + adaptive thinking.

        Returns:
            (raw_json_string, usage_object)
        """
        response = self.client.messages.create(
            model=self.model,
            max_tokens=1024,           # Classification output is compact
            thinking={"type": "adaptive"},
            output_config={
                "effort": "high",
                "format": {
                    "type": "json_schema",
                    "schema": CLASSIFICATION_JSON_SCHEMA,
                },
            },
            system=self._CACHED_SYSTEM,
            messages=[{"role": "user", "content": user_prompt}],
        )

        self._log_api_usage(response.usage, context="classifier")

        # Extract text block from response.
        raw = ""
        for block in response.content:
            if block.type == "text":
                raw = block.text
                break

        if not raw:
            raise ValueError(
                "Claude returned no text content in classifier response. "
                f"Stop reason: {response.stop_reason}"
            )

        return raw, response.usage

    def _parse_classification(
        self,
        raw_json: str,
        lead: NormalizedLead,
        usage: anthropic.types.Usage,
        elapsed_s: float,
    ) -> ClassificationResult:
        """
        Parse Claude's JSON response into a ClassificationResult.
        Applies fallback logic when structured output is partially malformed.
        """
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            self.log.error(
                "classification_json_parse_error",
                error=str(exc),
                raw_response=raw_json[:500],
            )
            raise ValueError(
                f"Classifier returned invalid JSON: {exc}. Raw: {raw_json[:200]}"
            ) from exc

        # Validate enum values — model occasionally returns slightly wrong casing.
        data["intent"] = _coerce_intent(data.get("intent", "wants_info"))
        data["service_interest"] = _coerce_service(data.get("service_interest", "unknown"))

        # Clamp score to valid range.
        raw_score = int(data.get("score", 50))
        data["score"] = max(0, min(100, raw_score))

        # Enforce score/intent consistency (guard against contradictions).
        data = _enforce_score_intent_consistency(data)

        # Trim summary to 150 chars.
        if data.get("summary"):
            data["summary"] = data["summary"][:150]

        return ClassificationResult(
            **data,
            model_used=self.model,
            classified_at=datetime.now(tz=timezone.utc),
            prompt_tokens=getattr(usage, "input_tokens", 0),
            completion_tokens=getattr(usage, "output_tokens", 0),
        )


# ---------------------------------------------------------------------------
# Post-processing helpers
# ---------------------------------------------------------------------------


def _coerce_intent(raw: str) -> str:
    """Map case-insensitive / slightly-wrong intent strings to valid enum values."""
    mapping = {
        "ready_to_book": Intent.ready_to_book,
        "readytobook": Intent.ready_to_book,
        "ready to book": Intent.ready_to_book,
        "book": Intent.ready_to_book,
        "booking": Intent.ready_to_book,
        "wants_info": Intent.wants_info,
        "wantsinfo": Intent.wants_info,
        "wants info": Intent.wants_info,
        "information": Intent.wants_info,
        "info": Intent.wants_info,
        "unqualified": Intent.unqualified,
        "spam": Intent.unqualified,
        "irrelevant": Intent.unqualified,
    }
    return mapping.get(raw.lower().strip(), Intent.wants_info)


def _coerce_service(raw: str) -> str:
    mapping = {
        "dental": ServiceInterest.dental,
        "teeth": ServiceInterest.dental,
        "tooth": ServiceInterest.dental,
        "hair": ServiceInterest.hair,
        "hair transplant": ServiceInterest.hair,
        "transplant": ServiceInterest.hair,
        "unknown": ServiceInterest.unknown,
        "none": ServiceInterest.unknown,
    }
    return mapping.get(raw.lower().strip(), ServiceInterest.unknown)


def _enforce_score_intent_consistency(data: dict) -> dict:
    """
    Ensure intent and score don't contradict each other.
    Claude rarely does this but it's a hard-to-debug production issue if it does.
    """
    intent = data["intent"]
    score = data["score"]

    if intent == Intent.ready_to_book and score < 70:
        logger.warning(
            "intent_score_mismatch_corrected",
            intent=intent,
            score=score,
            action="bumping_score_to_70",
        )
        data["score"] = 70

    elif intent == Intent.wants_info and (score < 40 or score > 69):
        corrected = max(40, min(69, score))
        logger.warning(
            "intent_score_mismatch_corrected",
            intent=intent,
            score=score,
            corrected=corrected,
        )
        data["score"] = corrected

    elif intent == Intent.unqualified and score > 39:
        logger.warning(
            "intent_score_mismatch_corrected",
            intent=intent,
            score=score,
            action="capping_score_to_39",
        )
        data["score"] = 39

    return data
