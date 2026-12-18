# Build plan

The guiding rule: **bounds before agents.** The failure this project exists to prevent is
agents handing work around in a circle with no stop condition. So the contracts, the eval and
the termination conditions are written and tested before any agent makes a model call.

## Steps

| # | Step | What lands | Why it comes here |
|---|------|------------|-------------------|
| 0 | Scaffold | uv project, ruff, pytest, CI, this plan | CI is green from commit one, so every later step proves it didn't break the last one. |
| 1 | Contracts | Typed claim state and handoff schemas (Pydantic, exported as JSON Schema) | Every other piece reads or writes this object. Changing it late means rewriting every agent. |
| 2 | Eval first | Seed claim packets, the expected outcome per claim, a scorer for run records | If the outcome can't be scored, it can't be claimed. The scorer exists before the thing it scores. |
| 3 | Bounds | Token and dollar budget, max step count, reviewer loop guard, cost meter | Tested against a deliberately looping fake, with no model involved. The ceiling is code, not hope. |
| 4 | Model client | One interface: a Gemini adapter, a scripted fake, a recorder for replay | Tests and CI run with no key. Replay needs recorded model outputs, since models are not deterministic. |
| 5 | Agents and graph | Supervisor, extractor, investigator, reviewer in LangGraph, guards on the edges | Agents arrive only now, inside limits that already exist and are already tested. |
| 6 | State store | Postgres in Docker, a snapshot per step keyed by claim and step | Makes resume and replay real: a run is a sequence of stored states, not process memory. |
| 7 | Human gate | Hard interrupt before any payout recommendation or claims-system write | Blocking, not advisory. The graph cannot reach a payout without a recorded approval. |
| 8 | Tracing | OpenTelemetry span per node; node path exported per run | The ship gate wants the exact path of every run, read from the trace, not from logs. |
| 9 | Ship gate | 30 claims run and recorded, one replay, cost chart, single-prompt baseline, README and TRADEOFF | The numbers and the recommendation are what a reviewer actually reads. |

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

**Synthetic claim packets.** No public auto-claims corpus exists. That is acceptable here because
the claim being proved is orchestration (bounded, observable, replayable), not extraction
accuracy. The README says so.
