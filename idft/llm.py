"""Claude API helper: one structured-JSON call with a graceful fallback when no credentials are configured."""
from __future__ import annotations

import json
import logging

import anthropic

from .config import settings

log = logging.getLogger(__name__)
_disabled_reason: str | None = None
last_error: str | None = None  # most recent failure, shown in the report header


class LLMUnavailable(RuntimeError):
    pass


def enabled() -> bool:
    return bool(settings()["llm"].get("enabled", True)) and _disabled_reason is None


def ask_json(system: str, prompt: str, schema: dict, max_tokens: int = 16000, effort: str | None = None) -> dict:
    """Call Claude with a JSON-schema constrained answer. Raises LLMUnavailable if it cannot be used."""
    global last_error
    try:
        return _ask_json(system, prompt, schema, max_tokens, effort)
    except LLMUnavailable as e:
        last_error = str(e)
        raise


def check() -> str:
    """Tiny call to verify the key works (python -m idft check-llm)."""
    out = ask_json("Reply with ok=true.", "ping", obj({"ok": {"type": "boolean"}}), max_tokens=2000, effort="low")
    return f"Claude API OK ({settings()['llm'].get('model')}): {out}"


def _ask_json(system: str, prompt: str, schema: dict, max_tokens: int, effort: str | None) -> dict:
    global _disabled_reason
    if not enabled():
        raise LLMUnavailable(_disabled_reason or "LLM disabled in settings")
    cfg = settings()["llm"]
    try:
        client = anthropic.Anthropic()  # ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / `ant auth login` profile
        resp = client.beta.messages.create(
            model=cfg.get("model", "claude-opus-5-5"),
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # re-run on a fallback model if a safety classifier declines
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort or cfg.get("effort", "medium"),
                           "format": {"type": "json_schema", "schema": schema}},
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        _disabled_reason = f"Claude API credentials missing or invalid: {e}"
        raise LLMUnavailable(_disabled_reason) from e
    except anthropic.APIConnectionError as e:
        raise LLMUnavailable(f"Cannot reach Claude API: {e}") from e
    except anthropic.APIStatusError as e:  # rate limit after SDK retries, 5xx, bad request
        raise LLMUnavailable(f"Claude API error {e.status_code}: {e.message}") from e
    except TypeError as e:  # no credentials at all -> the SDK raises before sending
        _disabled_reason = f"Claude API not configured: {e}"
        raise LLMUnavailable(_disabled_reason) from e
    if resp.stop_reason == "refusal":
        raise LLMUnavailable("Claude declined the request")
    if resp.stop_reason == "max_tokens":
        raise LLMUnavailable("Claude response was cut off (max_tokens)")
    text = "".join(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def obj(properties: dict, required: list[str] | None = None) -> dict:
    """JSON-schema object helper (structured outputs require additionalProperties: false)."""
    return {"type": "object", "properties": properties, "required": required or list(properties),
            "additionalProperties": False}
