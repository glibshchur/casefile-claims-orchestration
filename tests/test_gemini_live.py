"""Checks only the real Gemini API can answer. Run with ``make live``; skipped otherwise.

These guard the assumptions the adapter is built on, so a change on Google's side fails a
test instead of quietly breaking runs:

- Gemini accepts each of our handoff schemas exactly as exported (``$ref``, ``anyOf``).
- Its answers parse into the real contracts.
- Our token count, made before the call, is never below what Gemini then bills, and only
  slightly above it.
- A real exchange, recorded, replays to the same state with no network.

Cost: a handful of short calls on the cheapest model, well under one US cent per run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from casefile.contracts import ClaimState, Extraction, Investigation, ReviewVerdict
from casefile.env import load_env
from casefile.eval.cases import DEFAULT_DIR, load_case
from casefile.model import ModelRequest, RecordingClient, ReplayClient, ask
from casefile.model.gemini import COUNT_MARGIN

ROOT = Path(__file__).resolve().parents[1]
load_env(ROOT / ".env")

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="needs GEMINI_API_KEY"),
]

CASE = load_case(DEFAULT_DIR / "clm-1001.yaml")
DOCS = "\n\n".join(
    f'<document id="{d.doc_id}" kind="{d.kind.value}">\n{d.text}\n</document>'
    for d in CASE.packet.documents
)
PROMPTS = {
    Extraction: (
        "You read auto insurance claim documents and fill in the claim fields. "
        "Cite the ids of the documents you used.",
        DOCS,
    ),
    Investigation: (
        "You investigate auto insurance claims against the policy record.",
        "Policy record rec-pol-1: active, collision limit 500000 cents, deductible 50000 cents. "
        "Repair estimate doc-1001-estimate: total 234000 cents. Collision loss. "
        "Evidence you may cite: doc-1001-estimate, rec-pol-1.",
    ),
    ReviewVerdict: (
        "You review a claims investigation and approve it or send it back.",
        "Investigation: pay 184000 cents, which is the 234000 estimate minus the 50000 "
        "deductible, within the 500000 limit. Evidence: doc-1001-estimate, rec-pol-1.",
    ),
}


@pytest.fixture(scope="module")
def gemini():
    from casefile.model.gemini import GeminiClient  # loads Google's SDK only for live runs

    return GeminiClient()


def fresh_state() -> ClaimState:
    return ClaimState(claim_id=CASE.case_id, packet=CASE.packet)


@pytest.mark.parametrize("contract", list(PROMPTS), ids=lambda c: c.__name__)
def test_gemini_accepts_our_schema_and_answers_in_it(gemini, contract):
    system, prompt = PROMPTS[contract]
    counted = gemini.count_input_tokens(
        ModelRequest("probe", system, prompt, contract.model_json_schema())
    )
    answer = ask(
        fresh_state(), gemini, node="probe", system=system, prompt=prompt, output_type=contract
    )

    assert answer.value is not None, f"{answer.error}\n{answer.reply}"
    billed = answer.reply.input_tokens
    # The budget check trusts the count made before the call. Under the bill would let a run
    # overspend; far over it would stop runs that could have afforded the call.
    assert billed <= counted <= billed + 2 * COUNT_MARGIN, (counted, billed)


def test_a_real_exchange_replays_without_the_network(gemini, tmp_path):
    path = tmp_path / "live.jsonl"
    system, prompt = PROMPTS[Extraction]

    def run(client):
        return ask(
            fresh_state(),
            client,
            node="extractor",
            system=system,
            prompt=prompt,
            output_type=Extraction,
        )

    recorded = run(RecordingClient(gemini, path))
    replayed = run(ReplayClient(path))
    assert recorded.value is not None
    assert replayed.state == recorded.state
    assert replayed.value == recorded.value
