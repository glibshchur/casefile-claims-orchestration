"""The single-prompt baseline: the whole claim in one model call, no team, no reviewer.

The question the baseline answers is whether the four-worker graph earns its extra calls.
So it's built the way a reasonable person would do the job in one prompt, not as a straw man:

- the same model, at the same settings, with the same budget per claim;
- the same documents, the same records (handed over up front, where the graph has to look
  them up by the policy number it extracted), and the same triage rules, word for word;
- one answer holding both contracts the graph produces: the extraction and the
  investigation, checked against the same schemas.

What it doesn't get is what the graph adds: figures computed by code from the extracted facts
(in force, coverage, maximum payable, prior-claim count), a reviewer, and a second try. Since
there's no extraction before the call, there's nothing for code to compute from, so the prompt
states the formulas and the model does the arithmetic itself. The comparison therefore
measures code arithmetic and review together, not each alone; the results say so.

Its answer is written into a ClaimState like any other, so the state's invariants still apply:
a baseline answer that overpays or cites a document that doesn't exist is refused and the
claim halts, exactly as in the graph. With no reviewer, a valid answer goes straight to the
human, so for grading it counts as reaching the gate.
"""

from __future__ import annotations

import logging

from pydantic import ValidationError

from casefile.agents import prompts
from casefile.bounds import halt
from casefile.contracts import (
    ClaimState,
    Extraction,
    HaltReason,
    Investigation,
    PolicyRecord,
    PriorClaim,
)
from casefile.contracts.base import Contract
from casefile.model import ModelClient, ask

log = logging.getLogger(__name__)

NODE = "single_prompt"


class SingleAnswer(Contract):
    extraction: Extraction
    investigation: Investigation


# The extractor's rules and the triage rules, unchanged. The one sentence that differs: the
# graph's investigator is told "the maximum payable computed by code"; here nobody computes it.
SINGLE_SYSTEM = f"""\
You handle one auto insurance claim from start to finish. Read the documents, record the
facts, check them against the insurer's records, and recommend what to do.

Part 1, the facts (the "extraction"):
{prompts.EXTRACTOR_SYSTEM.split("Rules:", 1)[1].strip()}

Part 2, the investigation. No figures are computed for you; work them out from the records:
- A policy is in force on the date of loss if its status is active and
  effective_from <= date of loss < effective_to.
- Collision losses use the collision coverage; every other loss type uses comprehensive.
- Maximum payable = min(coverage limit, estimate total) - deductible, in cents.
- Frequent claims counts prior claims dated in the 24 months before the date of loss.
- Compare the dates in document_dates: loss dates that differ, or an estimate or inspection
  dated before the date of loss.
Wherever the rules below say "computed by code", use your own computation instead.

{prompts.TRIAGE_RULES}
Cite only the document and record ids shown to you.
"""


def single_prompt(
    state: ClaimState, policy: PolicyRecord | None, prior_claims: tuple[PriorClaim, ...]
) -> str:
    records = prompts._json(policy) if policy is not None else "none found"
    return (
        f"Claim {state.claim_id}. Documents:\n\n{prompts.documents(state)}\n\n"
        f"Policy record:\n{records}\n\n"
        f"Prior claims on this policy:\n{prompts._json(prior_claims)}"
    )


def run_single_prompt(
    state: ClaimState,
    client: ModelClient,
    policy: PolicyRecord | None,
    prior_claims: tuple[PriorClaim, ...],
) -> ClaimState:
    answer = ask(
        state,
        client,
        node=NODE,
        system=SINGLE_SYSTEM,
        prompt=single_prompt(state, policy, prior_claims),
        output_type=SingleAnswer,
        wanted_output_tokens=4_096,  # both contracts in one answer
    )
    if answer.value is None:
        return answer.state
    try:
        return answer.state.evolve(
            extraction=answer.value.extraction,
            policy=policy,
            prior_claims=prior_claims,
            investigation=answer.value.investigation,
        )
    except ValidationError as exc:
        log.warning("%s single-prompt answer refused by the state: %s", state.claim_id, exc)
        return halt(answer.state, HaltReason.INVALID_OUTPUT)
