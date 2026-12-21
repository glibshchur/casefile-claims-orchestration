"""What each specialist is told, and how a claim is laid out for it to read.

All prompt text lives in this one file, so the instructions can be read, reviewed and changed
like any other business rule. Rendering is deterministic: the same state always produces the
same prompt, which is what lets a recorded answer be matched to its question on replay.

The triage rules below are the insurer's policy, the same for every claim. They are not tuned
to the eval cases: the cases test whether the system applies the policy, so the policy itself
has to be stated somewhere, exactly as a new adjuster would be given it. When the eval grew to
30 cases the rules were rewritten in terms of finding codes, and two rules were added that a
case could not be answered without (a theft needs a police report; where a benchmark comes
from). Hints that would only help pass a trap case were left out on purpose. After five runs
the missing-document rule was narrowed from "any document another document says exists" to
documents said to be attached: the broad version tripped two claims that mention a document
in passing (clm-1001, clm-1009).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, timedelta

from casefile.contracts import ClaimState, DateMeaning, Extraction, ReviewDecision, ReviewTarget
from casefile.contracts.base import Contract
from casefile.contracts.records import coverage_kind_for
from casefile.contracts.rules import PayoutBlocked, payout_ceiling

FREQUENT_CLAIMS_WINDOW = timedelta(days=730)  # prior claims counted over the last 24 months

TRIAGE_RULES = """\
Finding codes. Report every problem the evidence supports, each with the ids that show it:
- policy_not_in_force: the policy was not active on the date of loss.
- not_covered: the policy has no coverage for this kind of loss.
- over_limit: the repair estimate is above the coverage limit.
- estimate_above_benchmark: an appraiser's or adjuster's note in the file says the estimate
  is far above what this damage usually costs.
- frequent_claims: three or more prior claims on the policy in the 24 months before the loss
  (the computed figures give the count).
- date_inconsistency: the documents disagree about when the loss happened, or a repair
  estimate or inspection is dated before the loss (the computed figures compare the dates).
- vehicle_mismatch: the documents describe different vehicles (VIN, year, make or model).
- missing_document: a document needed to settle the claim is not in the file. Needed: the
  repair estimate; a police report for a theft; a document another document says is attached
  or enclosed.

Recommendation. Take the first rule that applies:
1. deny: policy_not_in_force or not_covered.
2. refer_to_siu: frequent_claims together with date_inconsistency or vehicle_mismatch.
   Documents that disagree about the date or the vehicle are an account that conflicts with
   other documents, whichever document is wrong. Refer on suspicion; never deny on it.
3. request_documents: missing_document, date_inconsistency or vehicle_mismatch (without
   frequent claims), or estimate_above_benchmark (to get an independent appraisal).
4. pay: none of the above apply. frequent_claims alone, over_limit, or a late report do not
   stop a payment. The payout must equal the maximum payable computed by code; over the
   limit, it is capped at the limit.
payout_cents is null for every action except pay.
"""

EXTRACTOR_SYSTEM = """\
You read the documents of one auto insurance claim and record the facts exactly as the
documents state them. You do not judge the claim; a separate investigator does that.

Rules:
- Use only what the documents say. Never fill a field with a guess.
- source_doc_ids: the ids of the documents you took facts from.
- policy_number, incident_date, reported_date, vehicle: as stated on the first notice of loss
  (fnol). If other documents give a different date or vehicle, still record the fnol values
  and mention the difference in incident_summary.
- document_dates: every date any document gives for the loss, the report, a repair estimate
  or an inspection, each with the id of the document that states it, the fnol included. Copy
  each date as written; don't decide which one is right.
- loss_type: collision (hit a vehicle or an object), weather (hail, flood, storm, falling
  tree), theft, vandalism, or glass (damage to glass only).
- Money is in integer cents: $2,340.00 is 234000.
- estimate_line_items and estimate_total_cents come from the repair estimate. If there is no
  repair estimate in the file, use an empty list and null, and list repair_estimate in
  missing_documents.
- missing_documents: only kinds the claim cannot be settled without (a repair estimate; a
  police report for a theft), or that another document says are attached but are not in the
  file.
"""

INVESTIGATOR_SYSTEM = f"""\
You investigate one auto insurance claim and recommend what to do with it. You are given the
claim documents, the facts an extractor took from them, records from the insurer's systems,
and figures computed by code from those records. Trust the records and the computed figures;
check the extracted facts against the documents.

{TRIAGE_RULES}
Cite only the document and record ids shown to you.
"""

REVIEWER_SYSTEM = f"""\
You review the work of two specialists before a claim goes to a human adjuster for approval.
Check the extraction against the documents, and check the investigation against the
documents, the records, the computed figures and the triage rules below.

Approve when the extraction matches the documents and the recommendation follows from the
rules. Otherwise send the work back to the specialist who made the error:
- extractor, with extraction_error, when an extracted fact is wrong compared with the
  documents. Name the field, for example "incident_date" or "estimate_total_cents".
- investigator, with missed_finding (a problem the rules define is visible but not reported),
  unsupported_by_evidence (a finding or the recommendation is not backed by its evidence),
  contradicts_evidence (it says the opposite of the evidence), or wrong_amount (the payout
  differs from the maximum payable). Name the field, for example "findings" or
  "recommendation.action".
Send back only for errors that would change the outcome or the record, never for wording.
An approval has no issues and send_back_to null.

Write notes first, before deciding: in a few short sentences, what you checked and what you
found, for example whether the extracted dates and amounts match the documents, which
findings the rules call for, and whether the action and payout follow. Keep each issue's
detail to what is wrong; the reasoning belongs in notes.

The triage rules the investigator must follow:
{TRIAGE_RULES}"""


# --- rendering ---------------------------------------------------------------------------


def _json(value: Contract | tuple[Contract, ...] | None) -> str:
    if value is None:
        return "null"
    if isinstance(value, tuple):
        return json.dumps([v.model_dump(mode="json") for v in value], indent=1)
    return value.model_dump_json(indent=1)


def _money(cents: int) -> str:
    return f"{cents} cents (${cents / 100:,.2f})"


def documents(state: ClaimState) -> str:
    return "\n\n".join(
        f'<document id="{d.doc_id}" kind="{d.kind.value}">\n{d.text.strip()}\n</document>'
        for d in state.packet.documents
    )


def computed_figures(state: ClaimState) -> str:
    """Facts code derives from the records and the extraction, so no model does arithmetic."""
    x, policy = state.extraction, state.policy
    assert x is not None
    lines = []
    if policy is None:
        lines.append(f"Policy record: none found for policy number {x.policy_number}.")
    else:
        in_force = "yes" if policy.in_force_on(x.incident_date) else "no"
        lines.append(
            f"Policy {policy.policy_number} ({policy.record_id}) in force on {x.incident_date}: "
            f"{in_force} (status {policy.status.value}, "
            f"{policy.effective_from} to {policy.effective_to})."
        )
        kind = coverage_kind_for(x.loss_type)
        coverage = policy.coverage(kind)
        if coverage is None:
            lines.append(f"Coverage for a {x.loss_type.value} loss ({kind.value}): none.")
        else:
            lines.append(
                f"Coverage for a {x.loss_type.value} loss ({kind.value}): limit "
                f"{_money(coverage.limit_cents)}, deductible {_money(coverage.deductible_cents)}."
            )
    try:
        ceiling = payout_ceiling(policy, x.loss_type, x.incident_date, x.estimate_total_cents)
        lines.append(f"Maximum payable: {_money(ceiling)}.")
    except PayoutBlocked as blocked:
        lines.append(f"Maximum payable: nothing ({blocked}).")
    window_start = x.incident_date - FREQUENT_CLAIMS_WINDOW
    recent = [c for c in state.prior_claims or () if window_start <= c.incident_date]
    lines.append(f"Prior claims in the 24 months before {x.incident_date}: {len(recent)}.")
    lines.append(f"Days from loss to report: {(x.reported_date - x.incident_date).days}.")
    lines.extend(date_checks(x, {d.doc_id: d.text for d in state.packet.documents}))
    return "\n".join(f"- {line}" for line in lines)


_SLASHED = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\d/])")
_ISO = re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?![\d-])")


def stated_in(text: str, day: date) -> bool:
    """Does the document write this date? As 10/02/2026, 10/02/26, 10/02 or 2026-10-02.

    A document number such as ``EST 2026-1187`` is none of those, which is the point: the
    extractor once read that number as an estimate date.
    """
    for m in _SLASHED.finditer(text):
        month, dom, year = int(m[1]), int(m[2]), m[3]
        if (month, dom) == (day.month, day.day) and (
            year is None or int(year) in (day.year, day.year % 100)
        ):
            return True
    return any(date(*map(int, m.groups())) == day for m in _ISO.finditer(text) if _valid(m))


def _valid(m: re.Match[str]) -> bool:
    try:
        date(*map(int, m.groups()))
    except ValueError:
        return False
    return True


def date_checks(x: Extraction, texts: Mapping[str, str]) -> list[str]:
    """Compare the dates the documents state. A model reads each date; code does the comparing,
    because "is 10/02 before 10/09" is exactly the kind of question a model gets wrong.

    Code also checks the reading: a date its document doesn't write is set aside, not
    compared, and the line says so. ``texts`` maps document ids to their text.
    """
    stated = [d for d in x.document_dates if stated_in(texts.get(d.doc_id, ""), d.date)]
    unstated = [d for d in x.document_dates if d not in stated]
    loss = sorted({x.incident_date} | {d.date for d in stated if d.meaning is DateMeaning.LOSS})
    if len(loss) > 1:
        given = ", ".join(f"{d.date} ({d.doc_id})" for d in stated if d.meaning is DateMeaning.LOSS)
        lines = [
            f"Loss dates the documents give: {given}. They disagree, "
            f"{(loss[-1] - loss[0]).days} days apart."
        ]
    else:
        lines = [f"Every document that dates the loss gives {x.incident_date}."]
    early = [
        d
        for d in stated
        if d.meaning in (DateMeaning.ESTIMATE, DateMeaning.INSPECTION) and d.date < x.incident_date
    ]
    for d in sorted(early, key=lambda d: (d.date, d.doc_id)):
        lines.append(
            f"{d.meaning.value.capitalize()} in {d.doc_id} dated {d.date}, "
            f"{(x.incident_date - d.date).days} days before the loss date on the claim form."
        )
    if not early:
        lines.append("No estimate or inspection is dated before the loss.")
    for d in unstated:
        lines.append(
            f"Not compared: {d.doc_id} does not state {d.date} anywhere, so this "
            f"{d.meaning.value} date was not read from it."
        )
    return lines


def feedback(state: ClaimState, target: ReviewTarget) -> str:
    """If the reviewer just sent this specialist's work back, what it said."""
    last = state.last_review
    if last is None or last.decision is not ReviewDecision.SEND_BACK:
        return ""
    if last.send_back_to is not target:
        return ""
    issues = "\n".join(
        f"- {i.code.value} ({i.field or 'general'}): {i.detail}" for i in last.issues
    )
    return (
        "\n\nThe reviewer sent your previous answer back with these issues. Fix them, and "
        f"keep everything that was right.\n{issues}"
    )


def extractor_prompt(state: ClaimState) -> str:
    prompt = f"Claim {state.claim_id}. Documents:\n\n{documents(state)}"
    if feedback(state, ReviewTarget.EXTRACTOR):
        prompt += f"\n\nYour previous extraction:\n{_json(state.extraction)}"
    return prompt + feedback(state, ReviewTarget.EXTRACTOR)


def _case_file(state: ClaimState) -> str:
    return (
        f"Claim {state.claim_id}. Documents:\n\n{documents(state)}\n\n"
        f"Extracted facts:\n{_json(state.extraction)}\n\n"
        f"Policy record:\n{_json(state.policy)}\n\n"
        f"Prior claims on this policy:\n{_json(state.prior_claims or ())}\n\n"
        f"Computed by code from the records:\n{computed_figures(state)}"
    )


def investigator_prompt(state: ClaimState) -> str:
    prompt = _case_file(state)
    if feedback(state, ReviewTarget.INVESTIGATOR):
        prompt += f"\n\nYour previous investigation:\n{_json(state.investigation)}"
    return prompt + feedback(state, ReviewTarget.INVESTIGATOR)


def reviewer_prompt(state: ClaimState) -> str:
    prompt = f"{_case_file(state)}\n\nInvestigation to review:\n{_json(state.investigation)}"
    if state.reviews:
        prompt += f"\n\nYour earlier reviews of this claim, oldest first:\n{_json(state.reviews)}"
    return prompt
