# Build plan

The guiding rule: **bounds before agents.** The failure this project exists to prevent is
agents handing work around in a circle with no stop condition. So the contracts, the eval and
the termination conditions are written and tested before any agent makes a model call.

## Steps

| # | Step | What lands | Why it comes here | Status |
|---|------|------------|-------------------|--------|
| 0 | Scaffold | uv project, ruff, pytest, CI, this plan | CI is green from commit one, so every later step proves it didn't break the last one. | done |
| 1 | Contracts | Typed claim state and handoff schemas (Pydantic, exported as JSON Schema) | Every other piece reads or writes this object. Changing it late means rewriting every agent. | done |
| 2 | Eval first | Seed claim packets, the expected outcome per claim, a scorer for run records | If the outcome can't be scored, it can't be claimed. The scorer exists before the thing it scores. | done |
| 3 | Bounds | Token and dollar budget, max step count, reviewer loop guard, cost meter | Tested against a deliberately looping fake, with no model involved. The ceiling is code, not hope. | done |
| 4 | Model client | One interface: a Gemini adapter, a scripted fake, a recorder for replay | Tests and CI run with no key. Replay needs recorded model outputs, since models are not deterministic. | done |
| 5 | Agents and graph | Supervisor, extractor, investigator, reviewer in LangGraph, guards on the edges | Agents arrive only now, inside limits that already exist and are already tested. | |
| 6 | State store | Postgres in Docker, a snapshot per step keyed by claim and step | Makes resume and replay real: a run is a sequence of stored states, not process memory. | |
| 7 | Human gate | Hard interrupt before any payout recommendation or claims-system write | Blocking, not advisory. The graph cannot reach a payout without a recorded approval. | |
| 8 | Tracing | OpenTelemetry span per node; node path exported per run | The ship gate wants the exact path of every run, read from the trace, not from logs. | |
| 9 | Ship gate | 30 claims run and recorded, one replay, cost chart, single-prompt baseline, README and TRADEOFF | The numbers and the recommendation are what a reviewer actually reads. | |

## Decisions

Each entry: what was chosen, what was given up, and what would change the decision.

**Python 3.12 with uv.** Same toolchain as the rest of the series, and LangGraph and the
OpenTelemetry SDK are Python-first. Given up: TypeScript, the stronger language on my CVs.
Would change if this had to live inside a Node claims platform.

**LangGraph for the graph; bounds in our own code.** LangGraph provides checkpoints, interrupts
for the human gate and a recursion limit. The budget ceiling, loop guard and snapshot format are
written and tested here, so the guarantees don't depend on framework defaults. Given up: a fully
hand-rolled state machine (about 200 lines, every transition visible). Would change if LangGraph's
checkpoint format blocked a replay we need.

**Gemini as the model provider, behind one interface.** Agents call a small client interface, not
the SDK directly. Swapping providers means one new adapter, and tests use a scripted fake.

**Postgres for claim state, not Redis.** Snapshots must survive restarts and be queryable per
claim and per step after the fact (replay, audit). That is durable, relational data. Given up:
Redis's lower latency, which doesn't matter at 900 claims a day.

**Contracts grouped by trust level (step 1).** `packet` is what the claimant submitted
(untrusted), `records` is what code fetched from systems of record (trusted), `handoffs` is what
agents produced (accepted only after validation), and `state` binds them. The numbers that bound
a payout (limit, deductible, policy period) come only from `records`, never retyped by a model.

**Invariants live in the state, not in prompts (step 1).** Citations must name documents or
records that exist in this claim; a payout can't exceed `min(limit, estimate) - deductible`;
nothing pays on a lapsed or non-covering policy; the human gate is unreachable without a
reviewer approval; nothing completes without a recorded human decision. Any model output that
would break one is refused when the state is built. Given up: some flexibility, e.g. a reviewer
can't approve an unusual payout the rules don't allow. That is the point.

**Immutable state, changed only through `evolve` (step 1).** Every step yields a new, fully
validated value, which is exactly what the store snapshots and a replay compares. Given up: the
convenience of mutating a dict in a node. LangGraph integration in step 5 has to respect this.

**Closed enums for findings and review issues (step 1).** The loop guard (step 3) and the eval
(step 2) match on codes, not prose. Given up: findings that don't fit a code. When one appears,
the enum grows in a reviewed commit, rather than the model writing free text.

**Integer cents for money owed; float USD for model cost (step 1).** A payout must add up to the
cent; a cost estimate is a measurement.

**Schemas go to Gemini unchanged (risk from step 1, resolved in step 4).** The exported
schemas use `$ref` and `anyOf` (for nullable fields). Probed on 2026-12-21: Gemini accepts all
three handoff schemas as they are, and its answers parse into the contracts. It doesn't enforce
every constraint (string lengths, for one), which costs nothing because every answer is checked
against the real contract anyway. `make live` re-checks this, so a change on Google's side
shows up as a failing test.

**Synthetic claim packets.** No public auto-claims corpus exists. That is acceptable here because
the claim being proved is orchestration (bounded, observable, replayable), not extraction
accuracy. The README says so. Details in [DATASET.md](DATASET.md).

**One file per case, in YAML (step 2).** A person can review a case like a claim file, and
changing one case is a one-file diff. Given up: a single JSONL file, which is easier to stream
but unreadable for multi-line documents.

**One payout rule, shared by the system and the answer key (step 2).** `contracts/rules.py`
computes the payout ceiling. The state uses it to refuse overpayment; the case loader uses it
to refuse an answer key that overpays. They can't drift apart.

**Grade the final state only (step 2).** The grader reads the same object the store
snapshots. Nothing outside the state can earn credit, so nothing outside it can fake a pass.

**"Bounded" and "right" are scored separately (step 2).** A run that halts on its budget is a
success for the bounds and a failure for the answer. Mixing them into one number would hide
which part of the system needs work.

**A recommendation counts only if it reached the human gate (step 2).** An answer sitting in
a halted run was never shown to anyone.

**The grader is tested at both ends (step 2).** A perfect run must score 100% and an empty run
0%, on every case. The empty run is committed as the first result: `results/2026-12-18-null.json`.

**The supervisor is plain code, not a model (step 3).** Its jobs are routing and enforcing
limits, and both must be predictable: the same state must always lead to the same next step,
or a replay can't reach the same end. Routing is a function of the typed state (a five-line
transition table in `supervisor.py`), so a model there adds cost and a new way to loop while
deciding nothing code can't. The three specialists are the model-backed agents. Given up: a
literal reading of "four agents". Would change if routing ever needed judgment the state can't
express, such as choosing between several specialists for an unusual claim.

**Budget is checked before each model call, not only after (step 3).** A limit checked only
after the fact can always be overshot by the last call. So each call's output is capped at
what the remaining budget can pay for, and a call that can't afford a useful answer (256
tokens) is never made. Whatever the provider then reports is charged, even past the cap, and
the next check halts the run: trust the cap, verify the bill. The cap rounds down, never up.

**The loop guard matches complaints, not wording (step 3).** A send-back's fingerprint is its
target, issue codes and fields. The same fingerprint twice halts the run at once: the
specialist was told what was wrong and couldn't fix it, so a third try buys the same answer.
More than `max_send_backs` send-backs halts it too, even if each complaint was new. This is
where the closed enums from step 1 pay off: comparing prose complaints would need a model.

**`max_steps = 20`, derived, not guessed (step 3).** A run is 8 steps plus 6 per send-back
(the extractor case is the longest), so two send-backs take exactly 20. The step limit is a
backstop that never binds in a correct run; a test proves the longest legal run still fits.
The state also refuses to hold a path longer than `max_steps`, so even a buggy driver can't
build an over-long run.

**Limits are tested by trying to break them (step 3).** Fake workers that loop forever, repeat
complaints, invent new ones, overspend, and ignore the output cap; plus 300 random runs with
random limits and costs, each of which must stop within every limit. Each guard was switched
off once to confirm the tests fail without it (99 to 153 failures each).

**`gemini-3.5-flash-lite` by default, picked on cost (step 4).** $0.30 / $2.50 per million
tokens. One real extraction cost about $0.0014, so a full claim should land far under the
$0.05 ceiling. Given up: `gemini-3.8-flash`, a stronger model at five times the price from
2027-01-01, which would put a claim with two send-backs close to the ceiling. Would change if
the step 9 eval shows the cheaper model missing findings the stronger one catches.

**Prices live in code, and an unknown model is refused (step 4).** The budget is only as good
as the price it multiplies by. Where a price rises on 2027-01-01, the higher one is used:
overestimating cost makes the ceiling stricter, never looser. A model with no price can't be
budgeted, so the client refuses to start.

**One door for every model call: `ask` (step 4).** Count the input, check the budget, cap the
answer, charge the bill, check the answer. Agents can't skip a stage because there's no other
way to reach a model. Only a complete answer that parses into the contract is accepted.
Anything else (cut off at the cap, blocked, wrong shape) stops the claim with
`invalid_output`. Given up: automatic retries. At temperature 0 a retry mostly buys the same
answer at full price, and a stopped claim goes to a person. Would change if the step 9 runs
show retries rescuing claims often enough to pay for themselves.

**The token count may overestimate, never under (step 4).** Gemini's count came out exactly one
token under its bill on every probe (its count API won't take the system instruction
separately). So the adapter adds 8 tokens, and the live test asserts the count is never below
the bill.

**Replay is strict (step 4).** Each recorded answer is tied to its exact request and to the
output cap it was given. A replayed run that asks anything different, in a different order or
with a different budget left fails with `ReplayMismatch`, rather than being served the closest
answer. A lenient replay would let the step 6 replay test pass on a run that had in fact
diverged. Recordings are JSON Lines, so a reviewer can read what the model said.

**Tests that cost money are opt-in (step 4).** `make test` and CI use the scripted fake and
never need a key. `make live` checks the few things only the real API can answer, for well
under a cent. Each check was switched off once to confirm a test fails without it.
