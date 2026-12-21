# Casefile: claims triage for a regional auto insurer

**Problem.** A regional auto insurer receives 900 claims a day. Each one needs its documents
read, prior claims and policy limits checked, the repair estimate sanity-checked, and a
recommendation written, and no claim may be paid without a person signing off.

**Result.** A supervisor and three workers on Gemini 3.5 Flash-Lite got 29 of 30 test claims
right, at $0.0049 a claim and about 5 seconds, never over its cost ceiling. Its one miss was a
wrong payment, which like every recommendation waits at a human gate before anything is paid.
A single prompt with the same rules got 28 of 30 at $0.0022.

**Recommendation.** Run the graph behind the human gate in shadow mode for a week. Keep it
only if its wrong-payment rate beats the single prompt's: on 30 claims the two can't be told
apart on accuracy. Why, and what to fix first, is in [docs/TRADEOFF.md](docs/TRADEOFF.md).

## Results

All on [30 claims](evals/cases/), 2026-12-21. Every number comes from a committed results
file; every graph run has its recording and its trace in `results/`.

| Setup | Correct | Wrong payments to a person | Halted | Cost per claim, mean / max |
|---|---|---|---|---|
| **Graph, reviewer reasons (medium)**, final ([results](results/2026-12-21-gemini-reviewer-reasons-medium-2.json)) | **29 / 30** | **1** | **0** | **$0.0049 / $0.0098** |
| Single prompt, same rules ([results](results/2026-12-21-single-prompt-2.json)) | 28 / 30 | 1 | 0 | $0.0022 / $0.0028 |
| Graph, reviewer reasons (medium)\* ([results](results/2026-12-21-gemini-reviewer-reasons-medium.json)) | 29 / 30 | 0 | 0 | $0.0050 / $0.0155 |
| Graph, no reasoning\* ([results](results/2026-12-21-gemini-6.json)) | 29 / 30 | 1 | 0 | $0.0032 / $0.0068 |
| Graph, reviewer reasons (low)\* ([results](results/2026-12-21-gemini-reviewer-reasons.json)) | 27 / 30 | 1 | 1 | $0.0031 / $0.0053 |
| Does nothing ([results](results/2026-12-21-null.json)) | 0 / 30 | 0 | 0 | $0 |

\* Run before the missing-document rule was narrowed. Two runs of the same setup differ by up to two claims, so read single-claim gaps as noise.
Every run, including the bad ones, is in [the build plan](docs/BUILD-PLAN.md) with what it
showed.

![Cost per claim in the final run, all far under the $0.05 ceiling, and the same 30 claims
with the ceiling cut to $0.003: every claim stops at or under the line](docs/images/cost-per-claim.png)

## How to run

```bash
uv sync
make test                  # no key, no network, no cost
cp .env.example .env       # then add your GEMINI_API_KEY
make live                  # checks the real Gemini API, about one cent
make db                    # Postgres in Docker, for snapshots (port 5433)
make test-db               # the suite again, store tests against that Postgres
make eval SYSTEM=gemini-reviewer-reasons-medium   # the final setup, about 15 cents for 30
make eval SYSTEM=single-prompt                    # the baseline, about 7 cents
make eval SYSTEM=gemini-reviewer-reasons-medium MAX_USD=0.003   # watch the ceiling hold
make runs                  # stored runs and how each ended
make restore RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-2.json  # a fresh clone: rebuild the runs from the recordings, no key
uv run python -m casefile.runs show <run_id>             # one run, step by step
uv run python -m casefile.runs replay <run_id> --from 4  # re-run from a snapshot, no model
uv run python -m casefile.runs review <run_id>           # what a person decides on at the gate
uv run python -m casefile.runs decide <run_id> --seen <seq> --approver <id> --approve
uv run python -m casefile.runs settle <run_id>           # write an approved claim out, once
make traces RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-2.json  # paths from traces
uv run python -m casefile.eval.compare results/*.json   # any runs side by side
make chart                 # redraw the cost chart from the results files
make ui RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-2.json  # review and decide in a browser, http://127.0.0.1:8000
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

The person decides in a small review UI (`make ui`): a queue of claims at the gate, and a
page per claim with the recommendation, the findings, the figures code computed and the
documents they cite, next to Approve and Reject. The buttons call the same code as the
command line. There's no login: it listens on 127.0.0.1 only, and a real deployment would put
single sign-on in front of it.

Every run leaves an OpenTelemetry trace: a span per step and per model call. Here is a claim the
reviewer's malformed answer stopped, in Jaeger:

![A Casefile run in Jaeger: supervisor, extractor, investigator and reviewer spans with their
Gemini calls; the reviewer's call is marked as an error and the run stops
there](docs/images/trace-clm-1005-halted.jpg)

## Ship gate

- [x] 30 recorded claim runs, each with a trace showing the exact node path taken
  (`make traces` rebuilds all 30 paths from the traces alone; all match)
- [x] One run replayed from a stored snapshot, reaching the same terminal state
  ([all 30 final runs replayed](results/replays/2026-12-21-final.txt), plus the send-back run
  from two midpoints; all identical, no model calls)
- [x] The reviewer sends work back at least once and the graph still terminates (clm-1023 in
  the final run: missed finding sent back, fixed, approved, 12 steps)
- [x] Cost per claim charted, with the ceiling enforced by code (the chart above; the lower
  panel is a real run under a $0.003 ceiling, where all 30 claims stopped on the budget)

The human gate on real runs: [an adjuster rejects the one wrong payment and approves a claim
that is written out once](results/gate/2026-12-21-final.txt).

## Tradeoffs

[docs/TRADEOFF.md](docs/TRADEOFF.md): where four workers beat one prompt (a second look that
caught three real errors; code doing the arithmetic between reading and judging), and where
they don't (2.2 times the cost, false alarms from the reviewer, and most of the safety comes
from controls that would wrap a single prompt just as well).

## What I'd do differently

- **Write the test claims before the prompts, and have someone else write half.** Mine were
  written alongside the rules, and the rules changed twice because of them. The answer keys
  are checked by code, but nothing checks how a sentence will be read.
- **Run every setup three to five times from the start.** A single run per configuration
  can't separate 27 from 29, and I spent the first comparisons learning that.
- **Give code every date, not just the payout.** The one claim the graph kept missing turns on
  a repair estimate dated before the loss: a comparison of two dates, left to a model.
- **Put the reviewer's thinking inside its contract.** A notes field before the decision would
  have prevented the most common early failure, instead of relying on a provider setting that
  turned out to be off at "low".
- **Settle the business rules with an adjuster before building.** "A missing document" meant
  three different things over a week; each change cost a rerun.

## Cost of building it

About $1.00 of Gemini calls in total, every run included. The live API tests cost about a
cent per run.
