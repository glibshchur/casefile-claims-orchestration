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
| **Not in the repo: the two videos** | An explainer (91 s) and a how-to recorded from the review UI (91 s), both 1920×1080 MP4 with sound: `casefile-explainer.mp4` (33 MB) and `casefile-howto.mp4` (12 MB). Bring them over yourself. They show the first version: the UI now also shows the reviewer's notes and the date checks, so regenerate them if they matter for a listing. |

## 1. Set up on a new machine (about 10 minutes, no API key, no cost)

You need git, [uv](https://docs.astral.sh/uv/) and Docker.

```bash
git clone https://github.com/glibshchur/casefile-claims-orchestration.git
cd casefile-claims-orchestration
make install               # Python 3.12 venv and dependencies
make test                  # the offline suite: no key, no network
cp .env.example .env       # the local database URL; no Gemini key needed for any of this
make db                    # Postgres in Docker on port 5433
make restore RESULTS=results/2026-12-21-gemini-final.json
make ui RESULTS=results/2026-12-21-gemini-final.json
```

Open http://127.0.0.1:8000.

- **What `make restore` does.** The database isn't in git, but every model answer is
  (`results/recordings/`). Restore runs the 30 final claims again on those recorded
  answers, under their original run ids. The result is the same snapshots as the original
  runs, with no model calls. Each claim ends waiting at the gate, so all 30 are in the queue,
  ready to approve or reject. Running it twice skips runs already stored.
- **Halted claims:** to show claims that stopped on a limit, restore the run with the
  $0.003 ceiling too, and open the UI on it:
  `make restore RESULTS=results/2026-12-21-gemini-ceiling-0.003-final.json`,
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
| Claim page | `clm-1019`: the reviewer's send-back and its notes, and a date the code set aside |
| Rejected | `clm-1010` after Reject, with a note like "10/18 is the recovery date in the police report, not the loss. The dates agree: pay." |
| History and replay | `clm-1019` → History, replay and trace → Replay the whole run. The send-back is in rows 4 to 8. |
| Halted | `clm-1001` in the $0.003 ceiling run, cropped to the top 960 × 413 px |

## 3. Upwork portfolio item

**Title** (66 of 70 characters)
```
Multi-Agent Claims Triage | LangGraph, Gemini, Human Approval Gate
```

**Your role**
```
AI Engineer: Multi-Agent Orchestration (Python, LangGraph)
```

**Project description** (476 characters)
```
An open-source multi-agent system that triages auto-insurance claims. A supervisor routes each claim through extractor, investigator and reviewer agents on Gemini, with typed handoffs and code checking every figure and date. Every claim has hard dollar, token and step limits, a Postgres snapshot per step with model-free replay, OpenTelemetry traces, and a human approval gate before anything is paid. 29 of 30 test claims and 12 of 12 held-out right, under half a cent each.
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
   - Code, not the model, computes coverage, prior claims and the maximum payable, and compares the documents' dates. It counts a date only if its document actually writes it.
   - Each claim has a dollar, token and step ceiling. Every model call is capped up front at what the budget can still pay for, so the ceiling can't be overshot.
   - A Postgres snapshot after every step. Model answers are recorded, so any run replays from any snapshot without calling the model.
   - OpenTelemetry traces for every step and model call.
   - A human approval gate: only an approved claim is written to the claims system, and only once.
   ```
5. Image: `images/casefile-history.png`. *Every step is a stored snapshot. Replay re-runs the claim on the recorded answers, with no model calls, and reaches the same end.*
6. Image: `../images/cost-per-claim.png`. *Cost per claim: far under the $0.05 ceiling, and with the ceiling cut to $0.003 every claim stops at or under the line.*
7. Text: results.
   ```
   On 30 test claims the system got 29 right at $0.004 a claim and a median 3.5 seconds, and never went over its cost ceiling. On 12 claims written after the prompts were frozen it got all 12. All 30 runs replay to the identical result with no model calls, and the path of every run can be rebuilt from its trace alone.

   I also built the obvious alternative, a single prompt with the same rules, and ran every setup three times. On accuracy they're close, and the write-up in the repo says so. The difference is wrong payments: the single prompt put one in front of the adjuster in every run, the multi-agent version in none, because code checks every figure and date between reading and judging. I also graded every reviewer decision; it catches about one error in five, which the write-up reports as a weakness. The limits, replay, traces and approval gate are worth having either way.
   ```
8. Image: `../images/trace-clm-1005-halted.jpg`. *A run in Jaeger: a span per agent step and model call. This one stopped safely when the reviewer's answer broke its schema.*
9. Optional image: `images/casefile-rejected.png`. *The final run's one miss, rejected at the gate: nothing is written to the claims system.*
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
- Arithmetic belongs to code. Coverage, prior claims, the maximum payable and the documents' dates are checked between the reading and judging steps, and a date counts only if its document writes it.
- Budgets that can't be overshot. Every model call is capped up front at what the claim's dollar and token budget can still pay for.
- Snapshots in a plain Postgres table rather than a framework checkpointer, so they're queryable with SQL and survive library upgrades. Recorded model answers let any run replay from any step with no model calls.
- A blocking human gate. A named person approves the exact snapshot they reviewed, and only an approval is written to the claims system, once.

On 30 test claims: 29 correct at $0.004 per claim, and 12 of 12 on claims written after the prompts were frozen. Against a single-prompt baseline, run three times each, accuracy was close; the baseline put a wrong payment in front of the adjuster in every run, the agents in none. I graded every reviewer decision too, and documented that the reviewer catches little.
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
- Evaluated against a single-prompt baseline, three runs each plus 12 held-out claims: close on accuracy, but no wrong payment reached a person in any multi-agent run against one in every baseline run. Wrote up where multi-agent earns its cost and where it doesn't.
```

## 5. Numbers to quote, and claims to avoid

| Safe to quote | Source |
|---|---|
| 29 of 30 test claims right, $0.0039 a claim on average, median 3.5 s (max 5.4 s) | `results/2026-12-21-gemini-final.json`, traces |
| 12 of 12 held-out claims, every setup, three runs each | `results/*-holdout-2-v3*.json` |
| No wrong payment reached a person in 4 runs of the graph; the single prompt made one in each of 3 runs | `results/*-v2*.json`, the final run |
| Never over the $0.05 ceiling; all 30 stopped at or under a forced $0.003 ceiling | the cost chart and `results/2026-12-21-gemini-ceiling-0.003-final.json` |
| All 30 runs replay identically with no model calls | `results/replays/2026-12-21-gemini-final.txt` |
| Node paths rebuilt from traces alone match all 30 runs | `make traces RESULTS=results/2026-12-21-gemini-final.json` |
| The reviewer caught 3 errors, missed 12, sent back 6 needlessly over 258 reviews | `docs/BUILD-PLAN.md`, step 17 (graded before the date fix changed the prompts, so those recordings no longer replay on current code) |

Avoid: production use, a real insurer or real claims (the data is synthetic; 900 claims a
day is the scenario); "more accurate than a single prompt" (the runs can't show it); an
independent test set (the held-out claims were written after the prompts were frozen, but by
the same person); "the reviewer catches errors" as a selling point (measured, it mostly
doesn't); fraud detection as the product (referral to the fraud unit is one of four
recommendations).

## 6. Questions to expect in a Toptal technical interview

Be ready to show the code behind each answer:

- **Why is the supervisor code and not a model?** Determinism, and so replay. `src/casefile/supervisor.py`
- **How can't the budget be overshot?** `admit()` in `src/casefile/bounds.py` caps each call before it's made.
- **How is replay exact if the model isn't deterministic?** Recorded answers, served strictly in order. `src/casefile/model/cassette.py`
- **Why not LangGraph's checkpointer?** Plain JSON in our own table: SQL-queryable, versioned, outlives upgrades. `src/casefile/store.py`
- **What stops an agent paying out on its own?** Only `runs.py` may import `claims.py`, and a test enforces it; the write re-validates the whole claim. `src/casefile/claims.py`, `tests/test_gate.py`
- **How do you know the date check doesn't invent conflicts?** It only compares dates the document writes; `stated_in()` in `src/casefile/agents/prompts.py`, found by a held-out claim where an estimate number was read as a date.
- **Is the reviewer worth it?** Measured, barely: `src/casefile/eval/reviews.py` grades every decision. The honest answer is in `docs/TRADEOFF.md`.
- **What would you change?** "What changed after the first version" in the README: settle the business rules with an adjuster first, and have someone else write test claims.
