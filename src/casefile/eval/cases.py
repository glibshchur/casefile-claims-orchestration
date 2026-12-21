"""Eval cases: a claim packet, the records the insurer's systems would return, and the answer.

One YAML file per case in ``evals/cases/``, so a person can read and review each claim like a
claim file, and a change to one case is a one-file diff.

The answer key is checked by the same rules as the system (``contracts.rules``). An answer
key that pays more than the policy allows can't be loaded, so the eval and the system can't
disagree about what a legal payout is.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml
from pydantic import model_validator

from casefile.contracts import (
    Action,
    ClaimPacket,
    FindingCode,
    LossType,
    PolicyRecord,
    PriorClaim,
)
from casefile.contracts.base import Cents, Contract, Identifier, LongText, ShortText
from casefile.contracts.rules import payout_ceiling

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "evals" / "cases"
# Held-out claims, written after the prompts were frozen; each set's README holds its rules.
# The first set found a bug and was spent fixing it. The second is the one that counts.
SPENT_HOLDOUT_DIR = DEFAULT_DIR.parent / "holdout-1"
HOLDOUT_DIR = DEFAULT_DIR.parent / "holdout-2"


class ExpectedExtraction(Contract):
    """Facts the extractor must get right. A field left out isn't scored for this case."""

    loss_type: LossType | None = None
    incident_date: date | None = None
    estimate_total_cents: Cents | None = None
    estimate_missing: bool = False

    @model_validator(mode="after")
    def _one_estimate_answer(self) -> ExpectedExtraction:
        if self.estimate_missing and self.estimate_total_cents is not None:
            raise ValueError("an estimate can't be both missing and have a total")
        return self


class Expected(Contract):
    rationale: LongText
    action: Action
    payout_cents: Cents | None = None
    required_findings: tuple[FindingCode, ...] = ()
    extraction: ExpectedExtraction


class Case(Contract):
    case_id: Identifier
    tests: ShortText  # what this case is designed to exercise
    packet: ClaimPacket
    policy: PolicyRecord
    prior_claims: tuple[PriorClaim, ...] = ()
    expected: Expected

    @model_validator(mode="after")
    def _answer_key_obeys_the_rules(self) -> Case:
        exp = self.expected
        if self.packet.claim_id != self.case_id:
            raise ValueError("case_id must equal the packet's claim_id")
        if exp.action is not Action.PAY:
            if exp.payout_cents is not None:
                raise ValueError("only a pay answer carries a payout")
            return self
        x = exp.extraction
        if x.loss_type is None or x.incident_date is None or x.estimate_total_cents is None:
            raise ValueError("a pay answer must state loss type, incident date and estimate")
        ceiling = payout_ceiling(self.policy, x.loss_type, x.incident_date, x.estimate_total_cents)
        # House rule for this eval: a payable claim pays its full ceiling.
        if exp.payout_cents != ceiling:
            raise ValueError(f"answer key pays {exp.payout_cents}, rules give {ceiling}")
        return self


def load_case(path: Path) -> Case:
    return Case.model_validate(yaml.safe_load(path.read_text()))


def find_case(claim_id: str) -> Case:
    """A case by its id, from any set. Ids don't overlap: clm-10xx, clm-20xx, clm-30xx."""
    for directory in (DEFAULT_DIR, SPENT_HOLDOUT_DIR, HOLDOUT_DIR):
        path = directory / f"{claim_id}.yaml"
        if path.exists():
            return load_case(path)
    raise FileNotFoundError(f"no eval case {claim_id}")


def load_cases(directory: Path = DEFAULT_DIR) -> list[Case]:
    cases = [load_case(p) for p in sorted(directory.glob("*.yaml"))]
    ids = [c.case_id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids")
    return cases
