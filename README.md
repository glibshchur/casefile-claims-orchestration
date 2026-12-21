# Casefile: claims triage for a regional auto insurer

**Problem.** A regional auto insurer receives 900 claims a day. Each one needs its documents
read, prior claims and policy limits checked, the repair estimate sanity-checked, and a
recommendation written, and no claim may be paid without a person signing off.

**Result.** Not measured yet. The results table fills in at the ship gate, from committed run
records.

**Recommendation.** Pending the ship gate.

> Status: under construction. The build order and the reasoning behind each step are in
> [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).

## Results

_Filled in at the ship gate._

## How to run

```bash
uv sync
make test                  # no key, no network, no cost
cp .env.example .env       # then add your GEMINI_API_KEY
make live                  # checks the real Gemini API, well under one cent
```

## How it works

A supervisor routes each claim through three specialists (extractor, investigator, reviewer).
Every handoff is a typed object, never free text. Claim state lives in an external store with a
snapshot per step, so any run can be resumed or replayed. A budget in tokens and dollars and a
step limit terminate the graph in code, and a human approval gate sits in front of every payout
recommendation and every write back to the claims system.

## Ship gate

- [ ] 30 recorded claim runs, each with a trace showing the exact node path taken
- [ ] One run replayed from a stored snapshot, reaching the same terminal state
- [ ] The reviewer sends work back at least once and the graph still terminates
- [ ] Cost per claim charted, with the ceiling enforced by code

## Tradeoffs

_Written at the ship gate in `docs/TRADEOFF.md`: where four agents beat one prompt, and where
they don't._

## What I'd do differently

_Written at the ship gate._
