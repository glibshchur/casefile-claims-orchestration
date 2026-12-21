# Casefile: claims triage for a regional auto insurer

> A portfolio project. The insurer, its claims and its records are synthetic, and nothing here
> has run in production.

Multi-agent claims triage with typed handoffs, hard cost ceilings, replayable snapshots and a
person signing off every recommendation. Built with Python, LangGraph, Gemini, PostgreSQL,
OpenTelemetry and FastAPI.

**Problem.** A regional auto insurer receives 900 claims a day. Each one needs its documents
read, prior claims and policy limits checked, the repair estimate sanity-checked, and a
recommendation written, and no claim may be paid without a person signing off.

**Result.** A supervisor and three workers on Gemini 3.5 Flash-Lite got 29 of 30 test claims
right, at $0.0039 a claim and a median 3.5 seconds, never over its cost ceiling. Its one miss
held a payable claim for documents; across four runs of this design, no wrong payment
reached a person. A single prompt with the same rules scored about one claim lower at
$0.0025, and put a wrong payment in front of a person in every one of its three runs. On
twelve claims written after the prompts were frozen, all three setups scored 12 of 12.

**Recommendation.** Run the graph behind the human gate in shadow mode for a week, and keep it
only if its wrong-payment rate beats the single prompt's on real claims. On these claims the
two are close on accuracy, and the reviewer catches less than it costs. Why, and what to
measure, is in [docs/TRADEOFF.md](docs/TRADEOFF.md).

![The review UI: a claim waiting at the human gate, with the recommendation, its findings and
the decision form on the left, and the documents and policy record it cites on the
right](docs/images/review-ui.png)

## Try it in five minutes, no API key

Every model answer from the final run is committed, so the 30 claims can be rebuilt and
reviewed without calling Gemini. You need git, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
git clone https://github.com/glibshchur/casefile-claims-orchestration.git
cd casefile-claims-orchestration
make install               # Python 3.12 and dependencies
cp .env.example .env       # the local database URL; no key needed for this
make db                    # Postgres in Docker on port 5433
make restore RESULTS=results/2026-12-21-gemini-final.json   # rebuild the 30 runs from the recordings
make ui RESULTS=results/2026-12-21-gemini-final.json        # open http://127.0.0.1:8000
```

Approve or reject a claim, open its history, and replay it. Decisions go to your local
Postgres only.

## Results

On [30 claims](evals/cases/) and [12 held-out claims](evals/holdout-2/), 2026-12-21. Every
number comes from a committed results file; every graph run has its recording and its trace
in `results/`.

| Setup | Correct | Wrong payments to a person | Halted | Cost per claim, mean / max |
|---|---|---|---|---|
| **Graph, final** ([results](results/2026-12-21-gemini-final.json)) | **29 / 30** | **0** | **0** | **$0.0039 / $0.0057** |
| Graph, three runs\* ([1](results/2026-12-21-gemini-v2.json), [2](results/2026-12-21-gemini-v2-2.json), [3](results/2026-12-21-gemini-v2-3.json)) | 28, 29, 27 of 30 | 0, 0, 0 | 3 | $0.0038 |
| Graph with reviewer reasoning, three runs\* ([1](results/2026-12-21-gemini-reviewer-reasons-medium-v2.json), [2](results/2026-12-21-gemini-reviewer-reasons-medium-v2-2.json), [3](results/2026-12-21-gemini-reviewer-reasons-medium-v2-3.json)) | 29, 28, 29 of 30 | 0, 0, 0 | 0 | $0.0053 |
| Single prompt, same rules, three runs ([1](results/2026-12-21-single-prompt-v2.json), [2](results/2026-12-21-single-prompt-v2-2.json), [3](results/2026-12-21-single-prompt-v2-3.json)) | 28, 28, 26 of 30 | 1, 1, 1 | 0 | $0.0025 |
| Held-out claims, every setup, three runs each ([results](results/)) | 12 of 12, every run | 0 | 0 | $0.0025 to $0.0052 |
| Does nothing ([results](results/2026-12-21-null.json)) | 0 / 30 | 0 | 0 | $0 |

\* Run before the date check was added (see [the build plan](docs/BUILD-PLAN.md)). Three
runs of one setup differ by up to two claims, so read single-claim gaps as noise. The first
version's runs, and a first held-out set that found a bug, are in the build plan with what
each showed.

![Cost per claim in the final run, all far under the $0.05 ceiling, and the same 30 claims
with the ceiling cut to $0.003: every claim stops at or under the line](docs/images/cost-per-claim.png)

## All commands

```bash
make install
make test                  # no key, no network, no cost
cp .env.example .env       # then add your GEMINI_API_KEY
make live                  # checks the real Gemini API, about one cent
make db                    # Postgres in Docker, for snapshots (port 5433)
make test-db               # the suite again, store tests against that Postgres
make eval SYSTEM=gemini                 # the final setup, about 12 cents for 30
make eval SYSTEM=single-prompt          # the baseline, about 8 cents
make eval SYSTEM=gemini MAX_USD=0.003   # watch the ceiling hold
make runs                  # stored runs and how each ended
make restore RESULTS=results/2026-12-21-gemini-final.json  # a fresh clone: rebuild the runs from the recordings, no key
uv run python -m casefile.runs show <run_id>             # one run, step by step
uv run python -m casefile.runs replay <run_id> --from 4  # re-run from a snapshot, no model
uv run python -m casefile.runs review <run_id>           # what a person decides on at the gate
uv run python -m casefile.runs decide <run_id> --seen <seq> --approver <id> --approve
uv run python -m casefile.runs settle <run_id>           # write an approved claim out, once
make traces RESULTS=results/2026-12-21-gemini-final.json  # paths from traces
uv run python -m casefile.eval.compare --repeated results/*-v2*.json  # spread across repeated runs
uv run python -m casefile.eval.reviews results/2026-12-21-gemini-final.json  # grade every reviewer decision
make chart                 # redraw the cost chart from the results files
make ui RESULTS=results/2026-12-21-gemini-final.json  # review and decide in a browser, http://127.0.0.1:8000
make jaeger                # optional trace viewer at http://localhost:16686
```

## How it works

```mermaid
flowchart TD
    D["Claim documents"] --> E["Extractor<br/>documents to facts"]
    E --> C["Code<br/>coverage, limits, payout,<br/>prior claims, dates"]
    C --> I["Investigator<br/>findings and a recommendation"]
    I --> R["Reviewer<br/>notes, then a decision"]
    R -. "send back" .-> I
    R -. "send back" .-> E
    R -- approve --> G{"Human gate"}
    G -- "approve" --> W[("Claims system,<br/>written once")]
    G -- "reject" --> N["Nothing written"]
```

A supervisor routes each claim through three specialists (extractor, investigator, reviewer).
Every handoff is a typed object, never free text. Code, not a model, does every comparison
the outcome depends on: coverage, limits, the maximum payable, prior claims in the window, and
whether the documents' dates agree (counting only dates a document actually writes). Claim
state lives in an external store with a snapshot per step, so any run can be resumed or
replayed. A budget in tokens and dollars and a
step limit terminate the graph in code, and a human approval gate sits in front of every payout
recommendation and every write back to the claims system: a claim parks at the gate as a stored
snapshot, a named person approves or rejects the exact snapshot they reviewed, and only an
approval can be written out, through one module that re-checks the claim before writing.
The supervisor is plain code, not a model: the same state always routes the same way, which
is what makes exact replay possible.

The person decides in a small review UI (`make ui`): a queue of claims at the gate, and a
page per claim with the recommendation, the findings, the reviewer's notes, the figures and
date checks code computed, and the documents they cite, next to Approve and Reject. The buttons call the same code as the
command line. There's no login: it listens on 127.0.0.1 only, and a real deployment would put
single sign-on in front of it.

Every run leaves an OpenTelemetry trace: a span per step and per model call. Here is a claim the
reviewer's malformed answer stopped, in Jaeger:

![A Casefile run in Jaeger: supervisor, extractor, investigator and reviewer spans with their
Gemini calls; the reviewer's call is marked as an error and the run stops
there](docs/images/trace-clm-1005-halted.jpg)

## What's verified

- [x] 30 recorded claim runs, each with a trace showing the exact node path taken
  (`make traces` rebuilds all 30 paths of the final run from the traces alone; all match, as
  do all 252 runs of step 17)
- [x] One run replayed from a stored snapshot, reaching the same terminal state
  ([all 30 final runs replayed](results/replays/2026-12-21-gemini-final.txt), plus the
  send-back run from two midpoints; all identical, no model calls)
- [x] The reviewer sends work back at least once and the graph still terminates (clm-1019 in
  the final run: the investigator flagged a date conflict built on an estimate number read as
  a date; the reviewer sent it back as unsupported, the fixed recommendation paid the right
  amount, 12 steps)
- [x] Cost per claim charted, with the ceiling enforced by code (the chart above; the lower
  panel is a real run under a $0.003 ceiling, where all 30 claims stopped on the budget)

The human gate on real runs: [an adjuster rejects the final run's one miss and approves a
claim that is written out once](results/gate/2026-12-21-gemini-final.txt).

## Tradeoffs

[docs/TRADEOFF.md](docs/TRADEOFF.md): where four workers beat one prompt (code checking every
figure and date between reading and judging; no wrong payment reached a person in any graph
run), and where they don't (1.6 times the cost, a reviewer that caught about one error in five
when it was measured, and most of the safety comes from controls that would wrap a single
prompt just as well).

## License

MIT. See [LICENSE](LICENSE).
