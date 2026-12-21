"""What every model client looks like, and what each model costs.

Agents never talk to a provider directly. They hand a ``ModelRequest`` to something that
satisfies ``ModelClient``: the Gemini adapter in production, a scripted fake in tests, a
recorder that saves real answers, or a replayer that plays them back. Swapping one for another
changes nothing else in the system, which is what makes the tests free and the replays exact.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from casefile.bounds import Price


class Finish(StrEnum):
    """Why the model stopped writing. Only ``STOP`` means a complete answer."""

    STOP = "stop"
    MAX_TOKENS = "max_tokens"  # cut off at the output cap: the JSON is unfinished
    BLOCKED = "blocked"  # refused by the provider's safety filters
    OTHER = "other"


@dataclass(frozen=True)
class ModelRequest:
    """One question to a model. ``schema`` is the JSON Schema the answer must follow."""

    node: str
    system: str
    prompt: str
    schema: dict[str, Any]

    def key(self, model: str) -> str:
        """A fingerprint of the request, used to find its recorded answer on replay.

        The node is included so two agents asking the same thing don't share an answer.
        """
        body = json.dumps(
            [model, self.node, self.system, self.prompt, self.schema],
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(body.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class ModelReply:
    """The answer, plus the usage the provider reports (what we are billed for)."""

    text: str
    input_tokens: int
    output_tokens: int  # includes any "thinking" tokens: they are billed as output
    finish: Finish


class ModelClient(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def price(self) -> Price: ...

    @property
    def reasoning(self) -> Mapping[str, str]:
        """Which nodes may reason before answering, and how hard: node name to level."""
        ...

    def count_input_tokens(self, request: ModelRequest) -> int:
        """Exact input size, known before the call, so the budget can be checked first."""
        ...

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply: ...


# USD per million tokens, Gemini Developer API paid tier, checked 2026-12-21 at
# https://aistudio.google.com/docs/pricing. Where a price rises on 2027-01-01 the new, higher
# price is used: overestimating cost makes the ceiling stricter, never looser.
PRICES: dict[str, Price] = {
    "gemini-3.5-flash-lite": Price(input_per_mtok=0.30, output_per_mtok=2.50),
    "gemini-3.1-flash-lite": Price(input_per_mtok=0.25, output_per_mtok=1.50),
    "gemini-3.8-flash": Price(input_per_mtok=1.50, output_per_mtok=7.50),
}

DEFAULT_MODEL = "gemini-3.5-flash-lite"


# Extra output tokens reserved for a node allowed to reason. Reasoning is billed as output and
# counts against the output cap (measured on 2026-12-21: with a 120-token cap the model thought
# for 112 tokens and was cut off four words into its answer), so the cap and the budget
# reservation grow by this much. Measured use at "low" on a short question: about 270 tokens.
REASONING_TOKENS: dict[str, int] = {"low": 2_048, "medium": 4_096, "high": 8_192}


def reasoning_allowance(client: ModelClient, node: str) -> int:
    level = client.reasoning.get(node)
    if level is None:
        return 0
    try:
        return REASONING_TOKENS[level]
    except KeyError:
        raise ValueError(f"unknown reasoning level {level!r} for {node}") from None


class UnknownModel(KeyError):
    pass


def price_for(model: str) -> Price:
    """A model with no known price can't be budgeted, so it can't be used at all."""
    try:
        return PRICES[model]
    except KeyError:
        known = ", ".join(sorted(PRICES))
        raise UnknownModel(f"no price for {model!r}; add it to PRICES (known: {known})") from None
