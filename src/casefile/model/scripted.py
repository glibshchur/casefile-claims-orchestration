"""A fake model that answers from a script. For tests and CI: no key, no network, no cost.

It plays by the same rules as a real model where those rules matter to us: it bills tokens,
and if the scripted answer is longer than the output cap it gets cut off mid-JSON and reports
``MAX_TOKENS``, exactly as Gemini does. So the budget and the "incomplete answer" path are
tested against realistic behaviour, not a fake that always fits.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from casefile.bounds import Price
from casefile.contracts.base import Contract
from casefile.model.client import Finish, ModelReply, ModelRequest

CHARS_PER_TOKEN = 4  # rough, and the same on every run, which is all a fake needs
# Made-up, round numbers, so test arithmetic is easy to check by hand.
SCRIPTED_PRICE = Price(input_per_mtok=1.0, output_per_mtok=4.0)

Script = Contract | str | ModelReply


def tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


class ScriptExhausted(AssertionError):
    """The code under test asked the model more often than the test expected."""


class ScriptedClient:
    def __init__(
        self,
        answers: Iterable[Script],
        *,
        model: str = "scripted",
        price: Price = SCRIPTED_PRICE,
        reasoning: Mapping[str, str] | None = None,
    ):
        self._answers = list(answers)
        self._model = model
        self._price = price
        self._reasoning = dict(reasoning or {})
        self.requests: list[tuple[ModelRequest, int]] = []  # what was asked, with its cap

    @property
    def model(self) -> str:
        return self._model

    @property
    def price(self) -> Price:
        return self._price

    @property
    def reasoning(self) -> Mapping[str, str]:
        return self._reasoning

    @property
    def remaining(self) -> int:
        return len(self._answers)

    def count_input_tokens(self, request: ModelRequest) -> int:
        return tokens(request.system) + tokens(request.prompt)

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply:
        self.requests.append((request, max_output_tokens))
        if not self._answers:
            raise ScriptExhausted(f"no scripted answer left for node {request.node!r}")
        answer = self._answers.pop(0)
        if isinstance(answer, ModelReply):
            return answer  # a test that wants exact control over usage and finish
        text = answer.model_dump_json() if isinstance(answer, Contract) else answer
        used_in = self.count_input_tokens(request)
        if tokens(text) > max_output_tokens:
            cut = text[: max_output_tokens * CHARS_PER_TOKEN]
            return ModelReply(cut, used_in, max_output_tokens, Finish.MAX_TOKENS)
        return ModelReply(text, used_in, tokens(text), Finish.STOP)
