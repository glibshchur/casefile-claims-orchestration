"""The one door every agent uses to ask a model something.

``ask`` does three things, in this order, and agents can't skip any of them:

1. **Count** the input exactly, before the call.
2. **Budget**: go through ``call_within_budget``, so the answer's length is capped at what the
   claim can still pay for, and the provider's reported usage is charged.
3. **Check** the answer: it must be complete and must parse into the expected contract.
   Anything else stops the claim with ``invalid_output``.

Why stop instead of retrying? A retry at temperature 0 on the same input mostly buys the same
answer again, at full price. A claim that stops goes to a person, which is the safe default for
a claim the system couldn't handle. If retries earn their keep, they get added here, in one
place, inside the same budget.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from casefile.bounds import call_within_budget, halt
from casefile.contracts import ClaimState, HaltReason
from casefile.contracts.base import Contract
from casefile.model.client import Finish, ModelClient, ModelReply, ModelRequest

DEFAULT_OUTPUT_TOKENS = 2_048


@dataclass(frozen=True)
class Answer[T: Contract]:
    """What came back. ``value`` is set only when the answer is a valid contract.

    ``reply`` and ``error`` are kept for tracing: when a claim stops, the trace should say
    what the model actually wrote and why it was rejected.
    """

    state: ClaimState
    value: T | None
    reply: ModelReply | None = None
    error: str | None = None


def ask[T: Contract](
    state: ClaimState,
    client: ModelClient,
    *,
    node: str,
    system: str,
    prompt: str,
    output_type: type[T],
    wanted_output_tokens: int = DEFAULT_OUTPUT_TOKENS,
) -> Answer[T]:
    request = ModelRequest(
        node=node, system=system, prompt=prompt, schema=output_type.model_json_schema()
    )
    input_tokens = client.count_input_tokens(request)

    def call(cap: int) -> tuple[ModelReply, int, int]:
        reply = client.generate(request, cap)
        return reply, reply.input_tokens, reply.output_tokens

    state, reply = call_within_budget(
        state,
        price=client.price,
        input_tokens=input_tokens,
        wanted_output_tokens=wanted_output_tokens,
        call=call,
    )
    if reply is None:  # the budget couldn't cover a useful answer; the claim is halted
        return Answer(state=state, value=None, error=f"refused: {state.halt_reason}")

    if reply.finish is not Finish.STOP:
        error = f"incomplete answer: finish={reply.finish}"
        return Answer(halt(state, HaltReason.INVALID_OUTPUT), None, reply, error)
    try:
        value = output_type.model_validate_json(reply.text)
    except ValidationError as exc:
        error = f"answer does not match {output_type.__name__}: {exc.error_count()} errors"
        return Answer(halt(state, HaltReason.INVALID_OUTPUT), None, reply, error)
    return Answer(state=state, value=value, reply=reply)
