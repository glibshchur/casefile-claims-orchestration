"""The Gemini adapter: the only file in the project that imports Google's SDK.

Everything provider-specific stays in here: how to send a schema, how to read usage, how to
name the reasons a model stops. If the provider changes, this file changes and nothing else.

Two things learned by probing the API on 2026-12-21 (``tests/test_gemini_live.py`` re-checks
both, so a change on Google's side shows up as a failing test, not a silent drift):

- Our exported schemas work as they are, ``$ref`` and ``anyOf`` included. No flattening.
  Gemini does not enforce every constraint (lengths, for one), which is fine: ``ask`` checks
  every answer against the real contract anyway.
- ``count_tokens`` on the Developer API rejects a separate system instruction, so the
  instruction is counted as part of the content. That count came out exactly one token under
  the bill on every probe, so a small margin is added: the budget check must never
  underestimate. The live test asserts the count is never below the bill.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from google import genai
from google.genai import types

from casefile.bounds import Price
from casefile.model.client import (
    DEFAULT_MODEL,
    REASONING_TOKENS,
    Finish,
    ModelReply,
    ModelRequest,
    price_for,
)

# Tokens added to every count. Measured gap: 1. Overcounting only makes the ceiling stricter.
COUNT_MARGIN = 8

_FINISH = {
    "STOP": Finish.STOP,
    "MAX_TOKENS": Finish.MAX_TOKENS,
    "SAFETY": Finish.BLOCKED,
    "PROHIBITED_CONTENT": Finish.BLOCKED,
    "BLOCKLIST": Finish.BLOCKED,
    "SPII": Finish.BLOCKED,
}


class MissingApiKey(RuntimeError):
    pass


class GeminiClient:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        temperature: float = 0.0,
        timeout_ms: int = 60_000,
        reasoning: Mapping[str, str] | None = None,
    ):
        self._model = model
        # By default this model answers without reasoning first (0 reasoning tokens, measured
        # 2026-12-21). ``reasoning`` turns it on for chosen nodes, e.g. {"reviewer": "low"}.
        self._reasoning = dict(reasoning or {})
        for level in self._reasoning.values():
            if level not in REASONING_TOKENS:
                raise ValueError(f"unknown reasoning level {level!r}")
        self._price = price_for(model)  # fails here, before any call, if we can't budget it
        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise MissingApiKey("GEMINI_API_KEY is not set: copy .env.example to .env and fill it")
        # Temperature 0: triage should give the same answer to the same claim.
        self.temperature = temperature
        self._client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                # Without a timeout a dropped connection hangs the run forever.
                timeout=timeout_ms,
                retry_options=types.HttpRetryOptions(attempts=3, initial_delay=2.0, max_delay=20.0),
            ),
        )

    @property
    def model(self) -> str:
        return self._model

    @property
    def price(self) -> Price:
        return self._price

    @property
    def reasoning(self) -> Mapping[str, str]:
        return self._reasoning

    def count_input_tokens(self, request: ModelRequest) -> int:
        result = self._client.models.count_tokens(
            model=self._model, contents=[request.system, request.prompt]
        )
        return (result.total_tokens or 0) + COUNT_MARGIN

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply:
        config = types.GenerateContentConfig(
            system_instruction=request.system,
            response_mime_type="application/json",
            response_json_schema=request.schema,
            max_output_tokens=max_output_tokens,
            temperature=self.temperature,
            # No tools are passed, so turn off the SDK's automatic function calling.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if level := self._reasoning.get(request.node):
            config.thinking_config = types.ThinkingConfig(thinking_level=level.upper())
        resp = self._client.models.generate_content(
            model=self._model, contents=request.prompt, config=config
        )
        usage = resp.usage_metadata
        input_tokens = (usage.prompt_token_count or 0) if usage else 0
        # Thinking tokens are billed at the output price, so they count as output.
        output_tokens = (
            (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0) if usage else 0
        )
        if not resp.candidates:  # the prompt itself was blocked
            return ModelReply("", input_tokens, output_tokens, Finish.BLOCKED)
        reason = resp.candidates[0].finish_reason
        finish = _FINISH.get(getattr(reason, "value", str(reason)), Finish.OTHER)
        return ModelReply(resp.text or "", input_tokens, output_tokens, finish)
