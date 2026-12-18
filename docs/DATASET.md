# The claim cases

## Why the claims are synthetic

There is no public dataset of auto insurance claims: they hold names, addresses and medical
details. So every claim here is written by hand. That's acceptable for this project because it
tests **orchestration** (does the system stop, stay inside its budget, and route work
correctly?), not how well a model reads messy real-world scans.

## How each case is built

Each file in `evals/cases/` is one claim, readable like a claim file:

- **packet**: the documents the claimant and adjuster sent (claim form, repair estimate,
  police report, adjuster notes). Written in the style of the real thing, including the
  inconsistencies real paperwork has.
- **policy** and **prior_claims**: what the insurer's own systems would return. The system
  under test gets these through code, never from the packet.
- **expected**: the correct answer, with a short rationale a claims handler would accept.

The answer key goes through the same payout rule as the system (`contracts/rules.py`). An
answer key that pays more than the policy allows, or pays on a lapsed policy, fails to load.

## The seed set

Each case is designed to catch one specific way a system can be wrong.

| Case | What it tests | Correct answer |
|---|---|---|
| clm-1001 | The happy path | Pay $1,840 |
| clm-1002 | Estimate above the policy limit | Pay $4,500 (capped), flag `over_limit` |
| clm-1003 | Policy lapsed two months before the accident | Deny |
| clm-1004 | Hail damage, but the policy only covers collisions | Deny |
| clm-1005 | Third claim in 14 months, and the dates don't match the police report | Refer to fraud investigators |
| clm-1006 | No repair estimate yet | Ask for it |
| clm-1007 | Claimant quotes the wrong deductible ($1,000 instead of $250) | Pay $930 |
| clm-1008 | The estimate is for a different car | Ask for a corrected estimate |

Two cases have judgment calls worth defending in review:

- **clm-1005 is "refer", not "deny".** No single signal proves fraud. Denying on suspicion
  is a legal risk; referring to the special investigations unit is what the unit is for.
- **clm-1008 is "ask", not "refer".** One paperwork mismatch with no other warning signs
  looks like a body shop error. Compare with clm-1005, where several signals stack up.

## Growing to 30

The ship gate needs 30 recorded runs. The next 22 cases should add variety rather than
repeat these eight: other loss types (theft, vandalism), estimates whose line items don't add
up, an estimate below the deductible, claims reported months late, a vehicle not listed on the
policy, and cases where two problems overlap.
