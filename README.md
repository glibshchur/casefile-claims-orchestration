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

_Filled in at the ship gate._ Four real runs so far, all on 2026-12-21, on the 8 seed claims:
[8](results/2026-12-21-gemini.json), [7](results/2026-12-21-gemini-2.json),
[8](results/2026-12-21-gemini-3.json) and [7](results/2026-12-21-gemini-4.json) of 8, about
$0.003 per claim. Both failures were the reviewer writing an answer that broke the contract,
and both claims were stopped safely and sent to a person. These were smoke tests on 8 cases
written alongside the prompts, not the result. The eval now has
[30 cases](evals/cases/), the real runs on them are next, and
[the build plan](docs/BUILD-PLAN.md) says what was checked and what wasn't.

## How to run

```bash
uv sync
make test                  # no key, no network, no cost
cp .env.example .env       # then add your GEMINI_API_KEY
make live                  # checks the real Gemini API, about one cent
make db                    # Postgres in Docker, for snapshots (port 5433)
make test-db               # the suite again, store tests against that Postgres
make eval SYSTEM=gemini    # every eval claim through the graph, a few cents, stored as runs
make runs                  # stored runs and how each ended
uv run python -m casefile.runs show <run_id>             # one run, step by step
uv run python -m casefile.runs replay <run_id> --from 4  # re-run from a snapshot, no model
uv run python -m casefile.runs review <run_id>           # what a person decides on at the gate
uv run python -m casefile.runs decide <run_id> --seen <seq> --approver <id> --approve
make traces RESULTS=results/2026-12-21-gemini-4.json     # each run's path, rebuilt from its trace
make jaeger                # optional trace viewer at http://localhost:16686
```

## How it works

A supervisor routes each claim through three specialists (extractor, investigator, reviewer).
Every handoff is a typed object, never free text. Claim state lives in an external store with a
snapshot per step, so any run can be resumed or replayed. A budget in tokens and dollars and a
step limit terminate the graph in code, and a human approval gate sits in front of every payout
recommendation and every write back to the claims system: a claim parks at the gate as a stored
snapshot, a named person approves or rejects the exact snapshot they reviewed, and only an
approval can be written out, through one module that re-checks the claim before writing.

Every run leaves an OpenTelemetry trace: a span per step and per model call. Here is a claim the
reviewer's malformed answer stopped, in Jaeger:

![A Casefile run in Jaeger: supervisor, extractor, investigator and reviewer spans with their
Gemini calls; the reviewer's call is marked as an error and the run stops
there](docs/images/trace-clm-1005-halted.jpg)

## Ship gate

- [ ] 30 recorded claim runs, each with a trace showing the exact node path taken
- [x] One run replayed from a stored snapshot, reaching the same terminal state
  ([16 replays](results/replays/2026-12-21.txt), all identical)
- [ ] The reviewer sends work back at least once and the graph still terminates
- [ ] Cost per claim charted, with the ceiling enforced by code

## Tradeoffs

_Written at the ship gate in `docs/TRADEOFF.md`: where four agents beat one prompt, and where
they don't._

## What I'd do differently

_Written at the ship gate._
