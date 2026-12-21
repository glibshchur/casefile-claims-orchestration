# Portfolio handoff

Everything needed to set Casefile up on a new machine and list it on Upwork and Toptal: how
to get the review UI running with the real runs, which images to use, and the listing copy,
ready to paste. Every number here comes from the committed results files (2026-12-21).

## What's in this folder, and what isn't

| | Where |
|---|---|
| UI screenshots, 1440 px wide | [`images/`](images/): queue, claim page, history and replay, a halted claim, a rejected claim |
| Cost-per-claim chart | [`../images/cost-per-claim.png`](../images/cost-per-claim.png) |
| A run in Jaeger | [`../images/trace-clm-1005-halted.jpg`](../images/trace-clm-1005-halted.jpg) |
| The write-up: where multi-agent helps and where it doesn't | [`../TRADEOFF.md`](../TRADEOFF.md) |
| **Not in the repo: the two videos** | An explainer (91 s) and a how-to recorded from the review UI (91 s), both 1920×1080 MP4 with sound: `casefile-explainer.mp4` (33 MB) and `casefile-howto.mp4` (12 MB). Bring them over yourself. |

## 1. Set up on a new machine (about 10 minutes, no API key, no cost)

You need git, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
git clone https://github.com/glibshchur/casefile-claims-orchestration.git
cd casefile-claims-orchestration
make install               # Python 3.12 venv and dependencies
make test                  # the offline suite: no key, no network
cp .env.example .env       # the local database URL; no Gemini key needed for any of this
make db                    # Postgres in Docker on port 5433
make restore RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-2.json
make ui RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-2.json
```

Open http://127.0.0.1:8000.

- **What `make restore` does.** The database isn't in git, but every model answer is
  (`results/recordings/`). Restore runs the 30 final claims again on those recorded
  answers, under their original run ids. The result is the same snapshots as the original
  runs, with no model calls. Each claim ends waiting at the gate, so all 30 are in the queue,
  ready to approve or reject. Running it twice skips runs already stored.
- **Halted claims:** to show claims that stopped on a limit, restore the run with the
  $0.003 ceiling too, and open the UI on it:
  `make restore RESULTS=results/2026-12-21-gemini-reviewer-reasons-medium-ceiling-0.003-2.json`,
  then `make ui RESULTS=` with the same file.
- **Decisions are real, but local.** Approve and Reject write to your local Postgres only. To
  start clean: `docker compose down -v`, then `make db` and `make restore` again.
- **Trace viewer (optional):** `make jaeger`, set `OTEL_EXPORTER_OTLP_ENDPOINT` in `.env`
  (see `.env.example`), and restart the UI to get an "Open in Jaeger" link on history pages.
  Jaeger keeps traces in memory, so it only has runs exported since it started. The committed
  trace files show on each claim's history page either way.

## 2. Retaking screenshots

The committed ones are fine to use. To retake them (say, after a UI change), use a 1440 px
wide browser window and these pages:

| Image | Page |
|---|---|
| Queue | `/` |
| Claim page | `clm-1025`: the one wrong payment, the best claim to show the gate on |
| Rejected | `clm-1025` after Reject, with a note like "Estimate dated 10/02, before the 10/09 loss." |
| History and replay | `clm-1023` → History, replay and trace → Replay the whole run. The reviewer's send-back is in rows 6 to 8. |
| Halted | Any claim in the $0.003 ceiling run |

## 3. Upwork portfolio item

**Title** (66 of 70 characters)
```
Multi-Agent Claims Triage | LangGraph, Gemini, Human Approval Gate
```

**Your role**
```
AI Engineer: Multi-Agent Orchestration (Python, LangGraph)
```

**Project description** (490 characters)
```
An open-source multi-agent system that triages auto-insurance claims. A supervisor routes each claim through extractor, investigator and reviewer agents on Gemini, with typed handoffs and code doing the payout arithmetic. Every claim has hard dollar, token and step limits, a Postgres snapshot per step with model-free replay, OpenTelemetry traces, and a human approval gate before anything is paid. 29 of 30 test claims right at half a cent each, measured against a single-prompt baseline.
```

**Skills (5):** AI Agent Development · Python · Large Language Model · PostgreSQL · LangGraph
(if Upwork doesn't offer LangGraph, use Generative AI; don't tag LangChain, which isn't used).

**Project URL:** https://github.com/glibshchur/casefile-claims-orchestration

**Content blocks, in order**

1. Thumbnail: `images/casefile-queue.png`. *The review queue: every claim the agents finished, waiting for a person to decide.*
2. Text: the problem.
   ```
   A regional auto insurer gets 900 claims a day. Each needs its documents read, the policy and prior claims checked, the repair estimate sanity-checked, and a recommendation written, and no claim may be paid without a person signing off.

   I built Casefile to show how to put agents on that work safely: four bounded roles, limits enforced in code, a full audit trail, and a person in front of every payout. It runs on 30 hand-written test claims with synthetic records.
   ```
3. Image: `images/casefile-claim.png`. *One claim: the recommendation, the findings, the figures code computed, and the documents they cite, next to Approve and Reject.*
4. Text: how it works.
   ```
   - A supervisor written as plain code routes each claim: extractor (documents to facts), investigator (findings and a recommendation), reviewer (approve, or send work back with named issues).
   - Every handoff is a typed, frozen schema. An answer that cites a document that doesn't exist, or pays more than the policy allows, is refused before it's stored.
   - Code, not the model, computes coverage, prior claims and the maximum payable.
   - Each claim has a dollar, token and step ceiling. Every model call is capped up front at what the budget can still pay for, so the ceiling can't be overshot.
   - A Postgres snapshot after every step. Model answers are recorded, so any run replays from any snapshot without calling the model.
   - OpenTelemetry traces for every step and model call.
   - A human approval gate: only an approved claim is written to the claims system, and only once.
   ```
5. Image: `images/casefile-history.png`. *Every step is a stored snapshot. Replay re-runs the claim on the recorded answers, with no model calls, and reaches the same end.*
6. Image: `../images/cost-per-claim.png`. *Cost per claim: far under the $0.05 ceiling, and with the ceiling cut to $0.003 every claim stops at or under the line.*
7. Text: results.
   ```
   On 30 test claims the system got 29 right at about $0.005 a claim and 5 seconds, and never went over its cost ceiling. All 30 runs replay to the identical result with no model calls, and the path of every run can be rebuilt from its trace alone.

   I also built the obvious alternative, a single prompt with the same rules: 28 of 30 at $0.002. On 30 claims the two can't be told apart on accuracy, and the write-up in the repo says so. What the multi-agent version adds is a reviewer that caught three real errors and exact arithmetic on every payout, at 2.2 times the cost. The limits, replay, traces and approval gate are worth having either way.
   ```
8. Image: `../images/trace-clm-1005-halted.jpg`. *A run in Jaeger: a span per agent step and model call. This one stopped safely when the reviewer's answer broke its schema.*
9. Optional image: `images/casefile-rejected.png`. *The one wrong payment in the final run, rejected at the gate: nothing is written to the claims system.*
10. Optional: the two videos, if the form accepts video; otherwise the repo link carries it.

## 4. Toptal portfolio item

Toptal's forms change, so map these onto whatever fields it shows. Toptal's screeners read
for what you decided and why, so this copy leans on design decisions more than features.

**Title**
```
Casefile: Multi-Agent Claims Triage with Cost Ceilings and a Human Approval Gate
```

**One-line summary**
```
An open-source multi-agent LLM system that triages insurance claims under hard budget limits, with full replay, tracing and human sign-off before any payout.
```

**Description** (about 200 words)
```
Casefile shows how to put LLM agents on high-stakes back-office work safely. Each auto-insurance claim goes through three agents on Gemini, coordinated by a supervisor that is deliberately plain code: the same state always routes the same way, which is what makes exact replay possible.

Key decisions:
- Typed, frozen handoffs between agents. The claim state rejects any answer that cites a missing document or pays more than the policy allows, so a model's mistake is never stored.
- Arithmetic belongs to code. Coverage, prior claims and the maximum payable are computed between the reading and judging steps.
- Budgets that can't be overshot. Every model call is capped up front at what the claim's dollar and token budget can still pay for.
- Snapshots in a plain Postgres table rather than a framework checkpointer, so they're queryable with SQL and survive library upgrades. Recorded model answers let any run replay from any step with no model calls.
- A blocking human gate. A named person approves the exact snapshot they reviewed, and only an approval is written to the claims system, once.

On 30 test claims: 29 correct at $0.005 per claim. I also built a single-prompt baseline (28 of 30 at $0.002) and documented that 30 claims can't separate the two on accuracy.
```

**Role:** sole designer and developer.

**Technologies:** Python · LangGraph · Gemini API · Pydantic · PostgreSQL · OpenTelemetry · Jaeger · FastAPI · Jinja2 · Docker · pytest · GitHub Actions

**Link:** https://github.com/glibshchur/casefile-claims-orchestration

**Images:** the same as Upwork: queue (cover), claim page, history and replay, cost chart, Jaeger trace.

**If Toptal asks for bullet points** (an experience or project entry):
```
- Built a LangGraph multi-agent system (supervisor plus extractor, investigator and reviewer on Gemini) that triages insurance claims with typed Pydantic handoffs.
- Enforced per-claim dollar, token and step ceilings before every model call; in a forced test at a $0.003 ceiling, all 30 claims stopped at or under the line.
- Stored a Postgres snapshot per step and recorded every model answer, so all 30 evaluation runs replay to an identical end with no model calls.
- Added a blocking human approval gate and a FastAPI review UI; only an approved claim is written to the claims system, exactly once.
- Evaluated against a single-prompt baseline (29/30 vs 28/30, $0.0049 vs $0.0022 per claim) and wrote up where multi-agent earns its cost and where it doesn't.
```

## 5. Numbers to quote, and claims to avoid

| Safe to quote | Source |
|---|---|
| 29 of 30 test claims right, $0.0049 a claim on average, about 5 s (median 4.9 s) | `results/2026-12-21-gemini-reviewer-reasons-medium-2.json`, traces |
| Never over the $0.05 ceiling; all 30 stopped at or under a forced $0.003 ceiling | the cost chart and the ceiling results file |
| All 30 runs replay identically with no model calls | `results/replays/2026-12-21-final.txt` |
| Node paths rebuilt from traces alone match all 30 runs | `make traces RESULTS=...` |
| Single-prompt baseline: 28 of 30 at $0.0022 | `results/2026-12-21-single-prompt-2.json` |
| About $1.00 of model spend for the whole build | README |

Avoid: production use, a real insurer or real claims (the data is synthetic; 900 claims a
day is the scenario); "more accurate than a single prompt" (30 claims can't show it);
a held-out test set (the cases were written alongside the prompts); fraud detection as the
product (referral to the fraud unit is one of four recommendations).

## 6. Questions to expect in a Toptal technical interview

Be ready to show the code behind each answer:

- **Why is the supervisor code and not a model?** Determinism, and so replay. `src/casefile/supervisor.py`
- **How can't the budget be overshot?** `admit()` in `src/casefile/bounds.py` caps each call before it's made.
- **How is replay exact if the model isn't deterministic?** Recorded answers, served strictly in order. `src/casefile/model/cassette.py`
- **Why not LangGraph's checkpointer?** Plain JSON in our own table: SQL-queryable, versioned, outlives upgrades. `src/casefile/store.py`
- **What stops an agent paying out on its own?** Only `runs.py` may import `claims.py`, and a test enforces it; the write re-validates the whole claim. `src/casefile/claims.py`, `tests/test_gate.py`
- **What would you change?** The list at the end of the README: dates as code-computed facts, a notes field inside the reviewer's schema, and measuring the reviewer's precision.
