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

from opentelemetry import trace
from opentelemetry.trace import StatusCode
from pydantic import ValidationError

from casefile.bounds import admit, call_within_budget, halt
from casefile.contracts import ClaimState, HaltReason
from casefile.contracts.base import Contract
from casefile.model.client import (
    Finish,
    ModelClient,
    ModelReply,
    ModelRequest,
    reasoning_allowance,
)
from casefile.tracing import tracer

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
    # One span per model call, named and described by the OpenTelemetry GenAI conventions.
    with tracer.start_as_current_span(f"chat {client.model}") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.request.model", client.model)
        span.set_attribute("casefile.contract", output_type.__name__)
        answer = _ask(state, client, node, system, prompt, output_type, wanted_output_tokens)
        if answer.reply is not None:
            r = answer.reply
            span.set_attribute("gen_ai.usage.input_tokens", r.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", r.output_tokens)
            span.set_attribute("gen_ai.response.finish_reasons", [r.finish.value])
        if answer.error is not None:
            span.set_attribute("casefile.error", answer.error)
            span.set_status(StatusCode.ERROR, answer.error)
        return answer


def _ask[T: Contract](
    state: ClaimState,
    client: ModelClient,
    node: str,
    system: str,
    prompt: str,
    output_type: type[T],
    wanted_output_tokens: int,
) -> Answer[T]:
    request = ModelRequest(
        node=node, system=system, prompt=prompt, schema=output_type.model_json_schema()
    )
    input_tokens = client.count_input_tokens(request)
    before = state
    # A node allowed to reason gets room for it, in the cap and in the budget reservation.
    if level := client.reasoning.get(node):
        trace.get_current_span().set_attribute("casefile.reasoning", level)
    wanted_output_tokens += reasoning_allowance(client, node)

    def call(cap: int) -> tuple[ModelReply, int, int]:
        span = trace.get_current_span()
        span.set_attribute("gen_ai.request.max_tokens", cap)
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
        reason = HaltReason.INVALID_OUTPUT
        if reply.finish is Finish.MAX_TOKENS:
            # Cut off at a cap the budget had shrunk: the budget stopped it, not the model.
            admission = admit(
                before,
                price=client.price,
                input_tokens=input_tokens,
                wanted_output_tokens=wanted_output_tokens,
            )
            reason = admission.limited_by or reason
        return Answer(halt(state, reason), None, reply, error)
    try:
        value = output_type.model_validate_json(reply.text)
    except ValidationError as exc:
        error = f"answer does not match {output_type.__name__}: {exc.error_count()} errors"
        return Answer(halt(state, HaltReason.INVALID_OUTPUT), None, reply, error)
    return Answer(state=state, value=value, reply=reply)
