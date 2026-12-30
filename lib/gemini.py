"""
gemini.py: one Gemini call with free-tier safety, shared by extraction and the Ask box.

Free tier = ~20 requests/day PER MODEL. When a model's daily quota is used up, the
next model in the chain is used, and the used-up one is skipped for an hour (so a
long-running website tries it again later instead of forgetting it forever).
"Busy" errors (503, per-minute 429) and timeouts are retried with a short wait; if a
model is still busy after that, the next model is tried.

Callers choose the patience: extraction (offline) retries for up to ~2 minutes per model;
the Ask box (a person is waiting) passes budget_s, a hard limit on the WHOLE call across
every model and retry, so nobody is left staring at a spinner.
The SDK's own hidden retries are switched off, so the timeouts here are the real ones.

Two JSON modes. Normally we ask Gemini for structured output (response_schema), which
makes it return exactly the shape we want. That mode sometimes fails on the free tier
while plain prompts still work, so when a schema call fails we try the same model once
more asking for plain JSON, with the schema written into the prompt instead. Either way
the answer goes through parse(), and the caller's own checks still apply.
"""

import json
import os
import re
import time

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()

FALLBACK_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]
RETRY_WAITS = [10, 30, 60]       # seconds to wait after a busy error before trying again
SKIP_SECONDS = 3600              # how long to skip a model whose daily quota is used up
MIN_TIMEOUT_S = 10               # Gemini refuses a deadline shorter than this (400 error),
                                 # so a budget with less than this left simply stops

PLAIN_JSON_NOTE = """

Return ONLY a JSON object. No markdown fences, no commentary before or after it.
It must match this JSON Schema exactly:
{schema}
"""

_exhausted: dict[str, float] = {}   # model -> time its daily quota ran out
_client: genai.Client | None = None


class GeminiUnavailable(RuntimeError):
    """No model could answer right now (quota used up, or all busy)."""


class AllModelsExhausted(GeminiUnavailable):
    """Every model's daily free quota is used up."""


def models() -> list[str]:
    chain = [os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")] + FALLBACK_MODELS
    return list(dict.fromkeys(chain))          # keep order, drop duplicates


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def _is_daily_quota(e: Exception) -> bool:
    """A per-day limit says 'retry in 16h..'; a per-minute limit says 'retry in 30s'."""
    return isinstance(e, errors.APIError) and e.code == 429 and re.search(r"retry in \d+h", str(e)) is not None


# Codes that mean "try again", not "this request is wrong":
#   408 request timeout      429 rate limited        500 server error
#   502 bad gateway          503 overloaded          504 server-side deadline expired
# 504 is the one Gemini returns when it is slow but working; without it here, a slow
# spell reached the website as an unexpected error instead of a friendly fallback.
BUSY_CODES = (408, 429, 500, 502, 503, 504)


def _is_busy(e: Exception) -> bool:
    return isinstance(e, httpx.TimeoutException) or (
        isinstance(e, errors.APIError) and e.code in BUSY_CODES)


def _call_one(model: str, prompt: str, config: types.GenerateContentConfig, waits: list[int]):
    for attempt, wait in enumerate([0] + waits):
        time.sleep(wait)
        try:
            return _get_client().models.generate_content(model=model, contents=prompt, config=config)
        except Exception as e:
            if _is_daily_quota(e) or not _is_busy(e) or attempt == len(waits):
                raise
            print(f"    {model} busy ({getattr(e, 'code', 'timeout')}), retrying in {waits[attempt]}s")


def _config(schema, plain: bool, timeout_s: int) -> types.GenerateContentConfig:
    """plain=True: still ask for JSON, but without the structured-output schema."""
    return types.GenerateContentConfig(
        temperature=0,
        response_mime_type="application/json" if schema else None,
        response_schema=None if plain else schema,
        http_options=types.HttpOptions(
            timeout=timeout_s * 1000,                                   # milliseconds
            retry_options=types.HttpRetryOptions(attempts=1),           # no hidden SDK retries
        ),
    )


def parse(resp, schema):
    """Response -> a schema object, whichever JSON mode produced it."""
    if isinstance(getattr(resp, "parsed", None), schema):
        return resp.parsed                      # structured output: already the right class
    text = (resp.text or "").strip()
    if text.startswith("```"):                  # plain mode sometimes wraps it in a fence
        text = re.sub(r"^```[a-z]*\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start > 0 or (end != -1 and end < len(text) - 1):
        text = text[start:end + 1]              # drop any stray words around the object
    return schema.model_validate_json(text)


def generate(prompt: str, schema=None, waits: list[int] = RETRY_WAITS, timeout_s: int = 120,
             budget_s: int | None = None) -> tuple:
    """Returns (response, model_used). schema = a pydantic class for JSON output, or None.

    budget_s caps the whole call: every model, every retry, every JSON mode together.
    When the budget runs out we stop and raise GeminiUnavailable, so a waiting visitor
    gets something else to look at instead of a spinner.
    """
    deadline = time.monotonic() + budget_s if budget_s else None
    if deadline:
        waits = []                               # no room for long waits inside a budget
    # A schema call that fails is tried once more on the same model as plain JSON.
    modes = [False, True] if schema else [False]
    json_note = PLAIN_JSON_NOTE.format(schema=json.dumps(schema.model_json_schema())) if schema else ""

    busy = False
    for model in models():
        if time.time() - _exhausted.get(model, 0) < SKIP_SECONDS:
            continue
        for plain in modes:
            left = deadline - time.monotonic() if deadline else None
            if left is not None and left < MIN_TIMEOUT_S:   # too little left to start a call
                busy = True
                break
            this_timeout = max(MIN_TIMEOUT_S, min(timeout_s, int(left))) if left is not None else timeout_s
            try:
                resp = _call_one(model, prompt + (json_note if plain else ""),
                                 _config(schema, plain, this_timeout), waits)
                return resp, model
            except Exception as e:
                if _is_daily_quota(e):
                    _exhausted[model] = time.time()
                    print(f"    {model} daily quota used up, switching to next model")
                    break                        # no point trying the other JSON mode
                if not _is_busy(e):
                    raise
                busy = True
                if not plain and schema:
                    print(f"    {model} failed with a JSON schema, trying plain JSON")
                else:
                    print(f"    {model} still busy, switching to next model")
        if deadline and time.monotonic() >= deadline:
            break
    if busy:
        raise GeminiUnavailable("all Gemini models are busy or out of quota right now")
    raise AllModelsExhausted("all Gemini models have used up their daily free quota")
