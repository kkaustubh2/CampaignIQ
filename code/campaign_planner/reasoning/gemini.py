"""Gemini Interactions client with usage accounting and credential-free traces."""

import hashlib
import json
import math
import os
import re
from threading import Lock
from time import monotonic, sleep


class GeminiRequestError(ValueError):
    def __init__(self, message, *, code=None, status=None):
        super().__init__(message)
        self.code = code
        self.status = status


class RequestPacing:
    def __init__(self, per_minute):
        self.interval = 60 / per_minute
        self.next_request = 0.0
        self.lock = Lock()

    def wait(self):
        with self.lock:
            sleep(max(0, self.next_request - monotonic()))
            self.next_request = monotonic() + self.interval


_pacing = None


def pace_collection(per_minute):
    global _pacing
    _pacing = RequestPacing(per_minute)


def model_name():
    name = (os.getenv("ORCHESTRATE_MODEL") or "gemini-3.5-flash-lite").removeprefix("models/")
    if not re.fullmatch(r"gemini-[a-zA-Z0-9._-]+", name):
        raise ValueError("Set ORCHESTRATE_MODEL to a Gemini model ID.")
    return name


def key_for(model, prompt, schema):
    envelope = json.dumps([model, prompt, schema], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(envelope.encode()).hexdigest()


def rates():
    names = ("GEMINI_INPUT_USD_PER_MILLION", "GEMINI_OUTPUT_USD_PER_MILLION")
    values = [os.getenv(name) for name in names]
    if values == [None, None]:
        return None
    if None in values:
        raise ValueError("Set both Gemini token rates, or omit both.")
    parsed = [float(value) for value in values]
    if not all(math.isfinite(value) and value >= 0 for value in parsed):
        raise ValueError("Gemini token rates must be finite and nonnegative.")
    return parsed


def load_sdk():
    try:
        from google import genai
        from google.genai import _interactions_errors, errors
    except ImportError:
        raise ValueError(
            "Install google-genai for this Python interpreter using code/requirements.txt."
        ) from None
    return genai, (errors.APIError, _interactions_errors.APIError)


def generate(model, prompt, schema):
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Set GEMINI_API_KEY in the environment before running live inference.")
    prices = rates()
    genai, api_errors = load_sdk()
    client_options = {"api_key": api_key}
    timeout = 120
    if _pacing is not None:
        client_options["http_options"] = genai.types.HttpOptions(
            retry_options=genai.types.HttpRetryOptions(attempts=1)
        )
        timeout = 45
        _pacing.wait()
    try:
        with genai.Client(**client_options) as client:
            result = client.interactions.create(
                model=model,
                input=prompt,
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                store=False,
                timeout=timeout,
            )
    except api_errors as exc:
        code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        status = " ".join(
            str(value) for value in (code, getattr(exc, "status", None)) if value is not None
        )
        detail = exc.message or str(exc.__cause__ or exc)
        message = f"Gemini Interactions request failed for {model} ({status or type(exc).__name__}). {detail}"
        body = getattr(exc, "body", None)
        error = body.get("error", {}) if isinstance(body, dict) else {}
        provider_code = error.get("code") if isinstance(error, dict) else None
        if not provider_code and "copyright/recitation" in detail.casefold():
            provider_code = "recitation"
        raise GeminiRequestError(
            " ".join(message.replace(api_key, "[redacted]").split())[:800],
            code=provider_code,
            status=code,
        ) from None

    usage = result.usage
    counts = [
        getattr(usage, field, None)
        for field in ("total_input_tokens", "total_output_tokens", "total_thought_tokens")
    ]
    if not all(value is None or type(value) is int and value >= 0 for value in counts):
        raise ValueError("Gemini returned invalid usage metadata.")
    prompt_tokens, answer, thoughts = (value or 0 for value in counts)
    text = result.output_text or ""
    cost = (prompt_tokens * prices[0] + (answer + thoughts) * prices[1]) / 1e6 if prices else None
    return {
        "provider": "Google Gemini",
        "model": model,
        "model_version": result.model,
        "finish_reason": "STOP" if result.status == "completed" else result.status,
        "text": text,
        "input_tokens": prompt_tokens,
        "output_tokens": answer + thoughts,
        "reasoning_tokens": thoughts,
        "cost_usd": cost,
    }
