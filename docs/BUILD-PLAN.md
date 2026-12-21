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
| 5 | Agents and graph | Supervisor, extractor, investigator, reviewer in LangGraph, guards on the edges | Agents arrive only now, inside limits that already exist and are already tested. | done |
| 6 | State store | Postgres in Docker, a snapshot per step keyed by claim and step | Makes resume and replay real: a run is a sequence of stored states, not process memory. | done |
| 7 | Human gate | Hard interrupt before any payout recommendation or claims-system write | Blocking, not advisory. The graph cannot reach a payout without a recorded approval. | done |
| 8 | Tracing | OpenTelemetry span per node; node path exported per run | The ship gate wants the exact path of every run, read from the trace, not from logs. | done |
| 9 | Ship gate | 30 claims run and recorded, one replay, cost chart, single-prompt baseline, README and TRADEOFF | The numbers and the recommendation are what a reviewer actually reads. | done |
| 10 | Review UI: read | A small web app: the queue of claims waiting at the gate, and one claim's page (recommendation, findings, the documents they cite, cost and path) | A person can't approve what they can't read. Read-only first, so showing a claim is tested before anything can change one. | done |
| 11 | Review UI: decide | Approve or reject with a note, through the same `decide_run` and `settle_run` the CLI uses; refusals shown as messages | The UI gets no gate logic of its own: the checks that already hold on the command line hold here, including the stale-snapshot check. | done |
| 12 | Review UI: history | A run's snapshots step by step, a replay button (no model calls), a link to its trace in Jaeger | The audit trail in a browser, using what steps 6 and 8 already store. | done |
| 13 | How-to video | A walkthrough recorded from the real UI being used, and the explainer's gate scene redrawn to match it | Every screen in the videos is a screen that exists. | done |
| 14 | Dates as facts | The extractor reads every date with the document that states it; code compares them (loss dates that disagree, an estimate or inspection dated before the loss) | The claim the graph kept getting wrong turned on comparing two dates, left to a model. Same rule as the payout: the model reads, code computes. | done |
| 15 | Reviewer notes | A notes field at the top of the reviewer's verdict, written before the decision | Field order is generation order. The reviewer's thinking belongs in its contract, not in a provider setting that can be off. | done |
| 16 | Held-out claims | New test claims written after the prompts are frozen, never used to change a prompt | The first 30 were written alongside the rules, so they can't show how the system does on claims nobody tuned for. | done |
| 17 | Repeated runs | Every setup run three times, mean and spread reported; each reviewer send-back graded right or wrong | One run per setup can't separate 27 from 29, and the reviewer's precision has never been measured. | done |
| 18 | Refresh | New numbers in the README, TRADEOFF, chart and screenshots; `make restore` points at the new runs | Steps 14 and 15 change what the model is asked, so the old recordings no longer replay under the new code. They stay as the record of the first version. | done |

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
never need a key. `make live` checks the few things only the real API can answer, for about
one cent. Each check was switched off once to confirm a test fails without it.

**The graph is a star around the supervisor (step 5).** Every worker returns to the
supervisor, and only the supervisor can end a run. So "what next, and should we stop?" is
answered in one place, by the tested code from step 3; LangGraph carries the state and decides
nothing. A test runs 100 random scenarios through both the graph and the plain step 3 driver
and requires identical final states. LangGraph's own recursion limit is set just above
`max_steps` as a tripwire: our guards always stop a run first, so if it ever fires, a guard is
broken and the run fails loudly.

**The whole claim state is one value in the graph (step 5).** LangGraph usually keeps one
channel per field and merges updates field by field. That would bypass `evolve` and the
invariants that check the state as a whole, so the graph holds the entire `ClaimState` and
each node replaces it. Given up: LangGraph's partial updates and reducers. Would change if
two nodes ever needed to run in parallel on the same claim.

**Code does the lookups and the arithmetic; the model does the judgment (step 5).** The
policy and prior claims are fetched by code using the policy number the extractor read, never
written by a model. Code computes whether the policy was in force, which coverage applies,
the maximum payable and how many prior claims fall in the window, and puts those figures in
front of the investigator and reviewer. The model decides what the evidence means: which
findings apply and which action follows. A model misreading a document is caught by the
reviewer; a model doing subtraction wrong is a failure this design doesn't allow.

**An answer that breaks a rule is refused at the write (step 5).** When a worker stores an
answer, the state's invariants run. An answer that parses but cites a document that doesn't
exist or pays more than the policy allows is never stored; the claim stops with
`invalid_output` and goes to a person. The node's visit still shows in the path, so the trace
says where it stopped.

**A send-back to the extractor discards everything built on the old extraction (step 5).**
The records fetched for its policy number and the investigation that used its dates and
amounts are cleared, then rebuilt. Keeping them would leave, for one step, an investigation
paying out on figures that were just corrected, and the state would rightly refuse it. The
order rule in the state ("no review without an investigation") now allows exactly this one
case. A test plants a misread estimate and proves the corrected claim goes through.

**The triage rules are written once and shared (step 5).** The investigator and the reviewer
get the same rules text, in `agents/prompts.py`, so they can't disagree about the policy.
The rules are the insurer's policy, stated as a new adjuster would get it, and the same for
every claim; they aren't tuned to the eval cases. A test checks every finding code and action
in the contracts appears in the rules.

**First real run: 8 of 8, and why that isn't the result yet (step 5).** On 2026-12-21 the
graph on `gemini-3.5-flash-lite` passed all 8 seed claims at $0.0030 per claim on average
($0.0039 max), every run 8 steps, with no reviewer send-back
([results](../results/2026-12-21-gemini.json), with every model answer recorded in
`results/recordings/`). Two reasons not to trust that number yet. First, 8 cases written
alongside the prompts are a smoke test, not an eval; step 9 grows the set to 30 with harder
cases. Second, zero send-backs looks the same whether the specialists were right or the
reviewer approves everything. So the reviewer was tested directly: shown work with planted
mistakes (a wrong deductible, missed fraud signals, an ignored vehicle mismatch, a misread
estimate total), it sent back all four to the right specialist with the right issue code, and
it approved the correct control. Three of those checks are now permanent live tests, stable
over three runs. The ship gate's "a real run with a send-back" is not met yet.

**Our own snapshot table, not LangGraph's checkpointer (step 6).** LangGraph's Postgres
checkpointer stores opaque, framework-versioned blobs. Ours stores each step's whole
`ClaimState` as JSON of a versioned contract, plus a few copied-out columns (last node, status,
steps, cost), so "which claims stopped on the dollar ceiling?" is one SQL query and a snapshot
outlives an upgrade of the graph library. Given up: LangGraph's built-in time travel and
pending-write bookkeeping. Would change if we needed LangGraph features that only work with its
own checkpointer.

**Snapshots are append-only and checked on the way out (step 6).** A run is a numbered sequence;
`(run_id, seq)` is the primary key, so two processes driving the same run collide loudly
instead of interleaving. Every snapshot is re-validated when loaded: a test edits one by hand
in Postgres to pay far above the policy's ceiling, and it can't be loaded or resumed.

**Resume and replay need nothing but the state (step 6).** Where to go next is a function of
the state alone (step 3), so resuming is "run the graph from the last snapshot". The one
subtlety: a snapshot taken right after a supervisor visit already counts that visit, so the
graph goes straight to the node the supervisor chose. Replay starts from any snapshot and uses
the recorded model answers; each snapshot stores how far the recording had got, so a replay
from the middle is served the answers from that point on. Tests replay a run with a send-back
from every one of its snapshots, and crash runs during each model call and between a paid call
and its save; every resumed run ends where an uninterrupted one does and still replays.

**A known gap: a crash between a paid call and its save (step 6).** The call's answer is
recorded, but the snapshot that would have counted its cost never lands. On resume, the
recording is cut back to the last snapshot and the step is redone, so the record stays
consistent, but that one call's cost is missing from the claim's usage. At most one call per
crash. Closing it would mean writing the cost before the call returns. This happened for real,
below.

**Postgres runs in CI (step 6).** The store tests run against both stores, the in-memory one
and Postgres, as a GitHub Actions service container, so the two can't drift apart. Locally,
`make db` then `make test-db`.

**What happened on the real runs (step 6).** On 2026-12-21, Docker Desktop stopped in the middle
of an eval, taking Postgres with it, partway through claim clm-1003. The extractor's answer had
been recorded and paid for (about $0.0012) but not saved. After restarting Postgres,
`casefile.runs resume` cut the recording back, redid the extraction and finished the claim, and
a replay from its first snapshot reached the identical final state. That crashed batch wrote no
results file; its three runs are kept in `results/recordings/`.

A clean second run of all 8 claims scored 7 of 8
([results](../results/2026-12-21-gemini-2.json)). clm-1007, which passed on the first run,
stopped with `invalid_output`: the reviewer "thought out loud" inside an issue's detail
("...wait, the investigator payout is 93000 which is correct, but let me check... Wait, let me
re-evaluate."), then approved while still listing an issue. That broke two rules: the detail
ran past 300 characters (Gemini doesn't enforce lengths, as step 4 found) and an approval
can't carry issues. The claim stopped and goes to a person, which is the intended outcome for an
answer the system can't trust. Two lessons: the same claim at temperature 0 can go differently
on different runs, and the reviewer may need room to reason. Step 9 measures how often this
happens over 30 claims and tries a thinking budget for the reviewer, at a measured cost.

All 8 stored runs were then replayed from Postgres, each from snapshot 0 and from snapshot 4,
with no model called: 16 of 16 reached the identical final state, the halted clm-1007 included
([output](../results/replays/2026-12-21.txt)).

**Records are not recorded (step 6).** A replay that starts before the investigator looks the
policy up again, from the same case files. In production the policy system can change between
a run and its replay, so lookups would be recorded like model answers. Not done here, because
the case files never change.

**The gate is a stored pause, not a waiting process (step 7).** A claim at the gate is a
snapshot with status `awaiting_human`; the run's process ends there. A person may take hours or
days, so nothing should sit in memory waiting, and the decision can come from any process,
later. Given up: LangGraph's `interrupt()` and `Command(resume=...)`, which need LangGraph's own
checkpointer (step 6 chose our own store instead), so the step 0 note about using LangGraph's
interrupts no longer holds. Would change if decisions had to arrive within one live session, such
as a chat with an adjuster.

**A person approves exactly what they saw (step 7).** `decide` takes the snapshot number the
person reviewed and is refused if the claim has moved on since, the same compare-and-set idea as
the snapshot keys. A claim can be decided once, and only while it waits at the gate: a halted
claim has no reviewed recommendation to approve, so it goes to manual handling instead. The
person approves or rejects; they can't change the amount. Given up: amending in place. An
adjuster who wants a different outcome rejects and handles the claim by hand, which keeps "what
was approved" identical to "what the system recommended and the reviewer checked".

**One door out, and it checks for itself (step 7).** Everything that leaves Casefile (a payout,
a denial, a referral, a request for documents) is one write to the claims system, through
`casefile.claims`. Before writing, it rebuilds the claim state from plain data, so every
invariant runs again: a state built with `model_construct` (which skips validation) or edited
after the fact can't carry an unapproved or oversized payout through. A test checks that no
module but `runs.py` imports `casefile.claims`, so the agents, graph and supervisor have no way
to write out. Each switched-off check was caught by the tests (1 to 4 failures each).

**One write per claim, safe to retry (step 7).** The claims system keys writes by claim: the
same write again returns the first receipt, a different one is refused. So if the process dies
after the write but before the receipt is saved, `settle` can simply run again; a test does
exactly that. The receipt goes into the state as `settlement`, and the state refuses a
settlement that lacks an approval or differs from the approved action and amount.

**Replay stops at the gate (step 7).** A replay re-runs what the machine did. The person's
decision and the settlement are inputs from outside, recorded in the snapshots after the gate,
so a replay of a decided run is compared with the gate snapshot, and replaying from after the
decision is refused rather than faked.

**The gate on real runs (step 7).** On 2026-12-21, on runs from the second Gemini eval
([transcript](../results/gate/2026-12-21.txt)): an approval on an out-of-date snapshot was
refused; the approval of clm-1002 ($4,500, capped at the limit) was recorded and written; a
second decision on it was refused; clm-1005 (refer to SIU) was rejected and nothing was
written; the halted clm-1007 could not be approved. The claims system ended with exactly one
row. The decided run still replays to its gate snapshot.

**A span per step, a trace file per run (step 8).** Every node visit is a span named after the
node, carrying its step number, the status after it and what it cost; every model call is a
`chat <model>` span inside its worker, described with the OpenTelemetry GenAI conventions
(model, tokens, output cap, finish reason); the gate's decision and the claims-system write are
spans too. Spans go to `results/traces/<run_id>.jsonl`, appended across processes, so a run
that crashed, resumed and was approved the next day is still one file. `make traces` rebuilds
each run's node path from its trace alone and compares it with the graded path. Spans also go to
any OTLP collector; `make jaeger` starts one with a UI.

**Run ids ride along as baggage (step 8).** The run and claim ids are set once, when a run
starts, and a span processor copies them onto every span started inside it, model calls
included. No function takes a run id just to pass it to tracing. The project keeps its own
`TracerProvider` rather than OpenTelemetry's set-once global, so tests can redirect spans freely.

**A step counts in the trace only once it's saved (step 8).** A step's number is written onto
its span after its snapshot lands. If the process dies between the work and the save, the
resumed run redoes that step under the same number; counting the lost attempt too would put the
step in the trace twice. A test crashes a save and checks the trace path; moving the line one
statement earlier makes it fail. The supervisor check that ends a run is a span (it's where a
halt is decided, so it's marked as an error with the reason) but not a step, because it adds
nothing to the path.

**Replays are traced but never written to a run's file (step 8).** A replay writes nothing, and
that includes the trace: its spans are marked `casefile.replay` and the file exporter skips
them. They still reach a collector, so a replay can be inspected.

**Only model calls carry GenAI attributes (step 8).** Found by looking, not by a test: the first
trace in Jaeger reported 4 model calls for a claim that made 3, because the run's top-level span
carried `gen_ai.request.model`. It's now `casefile.model`, and a test checks only `chat` spans
carry `gen_ai.*` attributes.

**Real traced runs (step 8).** Two more full runs on 2026-12-21, with traces:
[8 of 8](../results/2026-12-21-gemini-3.json) and [7 of 8](../results/2026-12-21-gemini-4.json).
All 16 traces rebuild the exact graded path. The failure is clm-1005, and it's the same one as in
step 6: the reviewer reasoned inside an issue's detail, ran past 300 characters, and was
refused ([trace](images/trace-clm-1005-halted.jpg)). This time its reasoning was also wrong: it
argued that a date conflict between the claim form and the police report isn't "an account that
conflicts with other documents". That's a wording problem in the triage rules, not only a model
problem. Across the four full runs so far: 30 of 32 claims passed, and both failures are this
reviewer behaviour, each stopped safely. Step 9 tries a reasoning budget for the reviewer and
plainer rule wording, measured on the larger set.

**Thirty cases, written for coverage, not for a score (step 9).** The 22 new claims
(clm-1009 to clm-1030) were picked so that every action, every finding code and every loss
type appears, at roughly the mix a regional book would see: 15 pay, 6 deny, 6 request
documents, 3 refer. About a third are traps aimed at one specialist:
- a supplement that changes the estimate total (clm-1014)
- a loss on the policy's expiry date, which the record still shows as active (clm-1015)
- frequent claims with nothing else wrong, which should still pay (clm-1017)
- prior claims mostly outside the 24-month window (clm-1018)
- the claimant's own guess at the cost (clm-1020)
- fraud signals on a lapsed policy, where the rule order says deny (clm-1023)
- a second car's VIN in a two-car accident (clm-1030)

Traps are where a reviewer send-back should happen on its own, if it's going to.

**The answer keys are checked by code (step 9).** Three tests run over every case. A payout
must equal what the rules give (already true since step 2). The expected action must follow
from the key's own findings by the rule order. And every finding code can decide on its own,
from the records (not in force, not covered, frequent claims, over limit), must be in the key
exactly when it's true. Writing these caught two keys that left out the loss date
(clm-1005, clm-1023) and one that left out findings the rules say to report (clm-1023).
Breaking a key on purpose (referring clm-1017, or moving clm-1018's prior claims into the
window) fails the tests.

**The rules were rewritten in terms of finding codes (step 9).** The failure in step 8 came
from a vague phrase: "frequent claims together with an account that conflicts with other
documents". The reviewer argued a date conflict wasn't "an account". Each action now names
the findings that lead to it. Two rules were added because a case couldn't be answered
without them: a theft needs a police report, and a benchmark comes from an appraiser's note.
Two hints that would only have helped pass a trap were written and then removed: "use the
supplement's total" and "another party's car isn't a mismatch".

These cases were still written by the same person who wrote the prompts, in the same week, so
the score on them is not a held-out result. TRADEOFF.md has to say so.

Because the prompts changed, the recordings from earlier runs only replay with the code from
before this change (commit `a32a3b4`). The new runs will be recorded against the new prompts.

**Reasoning is a per-worker setting, remembered by the recording (step 9).** By default
`gemini-3.5-flash-lite` answers without reasoning first (0 reasoning tokens, measured
2026-12-21). That's why the reviewer kept reasoning inside its answer ("Wait, ...") and
breaking the 300-character limit. A client can now be told which nodes may reason, and how
hard (`{"reviewer": "low"}`). Two things had to come with it, both measured before writing
code:
- **Reasoning counts against the output cap.** With a 120-token cap the model thought for 112
  tokens and was cut off four words into its answer. So a node allowed to reason gets extra
  room: 2,048 tokens at "low". That room is reserved in the budget before the call, like any
  other output.
- **A replay must ask with the same caps,** or it's refused. So the setting goes in the
  recording's header, and the replay reads it from there. A recording without the setting
  keeps its old header, so earlier recordings are unaffected. Resuming a run with a different
  setting is refused, and `runs resume` takes the setting from the header.

**A wrong payment is its own number (step 9).** Pass/fail treats every miss alike. For an
insurer they aren't alike. A halted claim or a wrong referral costs an adjuster's time. A
payment that shouldn't happen (wrong action, or the right action at the wrong amount), put in
front of a person who may approve it, costs money. The scorecard now counts those separately.
`casefile.eval.compare` recomputes every number from the per-case grades, so older results
files compare on equal terms.

**The single-prompt baseline (step 9).** It's built to be fair, not as a straw man:
- The same model, settings and budget.
- The same documents, the same records (handed over up front, which the graph has to look up
  itself), and the same rules word for word.
- One answer holding both contracts, written into a ClaimState, so the state's rules still
  refuse an overpayment or a made-up citation.

What it doesn't get is what the graph adds: figures computed by code, a reviewer, and a second
try. With no extraction before the call, there is nothing for code to compute from, so the
prompt states the formulas and the model does the arithmetic. The comparison therefore
measures code arithmetic and review together, not each one alone.

**clm-1009 was fixed after the first 30-claim run (step 9).** The claimant mentioned a report
filed with building security. Under the rule "a document another document says exists", that
makes the report a missing document, so the investigator's request for it was a fair reading
and my answer key was wrong. The sentence is gone from the claim; the rule stays. The run on
the old text is kept ([27 of 30](../results/2026-12-21-gemini-5.json)), and both
configurations were rerun on the fixed set so they compare like for like.

**Five runs of the 30 claims (step 9, 2026-12-21).** The first run used the clm-1009 text
before the fix; the rest are on the fixed set. All 150 traces rebuild their graded paths.

| Results | System | Passed | Wrong payments to the human | Halted | Runs with a send-back | Cost per claim, mean / max | Tokens per claim | Failed |
|---|---|---|---|---|---|---|---|---|
| [2026-12-21-gemini-5.json](../results/2026-12-21-gemini-5.json) | `gemini` | 27 / 30 | 1 | 2 | 0 | $0.0031 / $0.0042 | 5,209 | clm-1009, clm-1025, clm-1028 |
| [2026-12-21-gemini-6.json](../results/2026-12-21-gemini-6.json) | `gemini` | 29 / 30 | 1 | 0 | 1 | $0.0032 / $0.0068 | 5,484 | clm-1025 |
| [2026-12-21-gemini-reviewer-reasons.json](../results/2026-12-21-gemini-reviewer-reasons.json) | `gemini-reviewer-reasons` | 27 / 30 | 1 | 1 | 1 | $0.0031 / $0.0053 | 5,354 | clm-1023, clm-1025, clm-1026 |
| [2026-12-21-gemini-reviewer-reasons-medium.json](../results/2026-12-21-gemini-reviewer-reasons-medium.json) | `gemini-reviewer-reasons-medium` | 29 / 30 | 0 | 0 | 2 | $0.0050 / $0.0155 | 6,221 | clm-1001 |
| [2026-12-21-single-prompt.json](../results/2026-12-21-single-prompt.json) | `single-prompt` | 27 / 30 | 1 | 1 | 0 | $0.0021 / $0.0027 | 2,142 | clm-1015, clm-1025, clm-1028 |
What the runs show:
- **Low reasoning was effectively off.** The reviewer reasoned for more than 100 tokens on
  none of its 31 calls, and kept reasoning inside its answers. Its 27 against the plain
  setup's 29 is noise, not an effect. The two plain runs show how big the noise is (27 and 29
  on near-identical sets), even at temperature 0. One probe on a real review settled which
  setting does something: at low, no reasoning and a refused answer; at medium, about 500
  tokens of reasoning and a clean, correct approval; at high, about 2,600 tokens and a wrong
  send-back.
- **At medium, review earned its cost for the first time.** On clm-1025 the repair estimate
  is dated a week before the claimed loss. Every other configuration missed it, and both plain
  runs paid it. The medium reviewer caught the date, sent the claim back, and the
  investigator changed "pay $3,100" to "refer to the SIU". That's the ship gate's reviewer
  send-back, and the run still ended normally. Medium had no wrong payments and no halts in
  this run. It cost $0.0050 per claim on average against $0.0032, and the clm-1025 run, with
  its extra round, was the most expensive claim of the day at $0.0155. That is still under a
  third of the $0.05 ceiling.
- **Send-backs aren't free, and they aren't always right.** On clm-1028 (plain), the reviewer
  sent correct work back twice. The run stopped at exactly the two-send-back limit, approved,
  and right, at twice the usual cost. On clm-1001 (medium), the reviewer asked for the "police
  exchange form" the claimant mentioned, and the investigator gave in. That is the
  same rule that tripped clm-1009: "any document another document says exists" is too broad.
  Twice means the rule is wrong, not the cases, so part 3 narrows it to documents said to be
  attached or enclosed. The answer-key tests can't catch this kind of error: it's a question
  of how text is read, not of arithmetic.
- **The single prompt is a real competitor.** It matched the plain graph's score (27) and its
  one wrong payment, at two thirds of the cost ($0.0021 per claim). Its failures were the
  kind code removes from the graph:
  - It miscounted prior claims (clm-1025), so it saw no fraud pattern.
  - It called a break-in theft "vandalism" and paid without the police report a theft
    needs (clm-1028).
  - It reasoned inside a finding and broke the format (clm-1015).

  The case for the graph on these 30 claims rests on the medium reviewer catching what a
  single pass misses, and on everything around the answer (a bounded run, a stored state,
  replay, the gate, the trace), not on raw accuracy.
- **No claim came near the dollar ceiling.** The ceiling is set by code and was never hit;
  the step and send-back limits ended one run (clm-1028) exactly as designed.

Spend for part 2, from the results files: $0.50 for the five runs and the baseline, plus about
$0.01 of probes. About $0.65 for the whole project so far, live tests included.

**The missing-document rule was narrowed (step 9, part 3).** "Any document another document
says exists" became "a document another document says is attached or enclosed". A first
version added examples taken from the two claims the old rule tripped (an exchange form, a
report to building security). Those were removed before any run: they would have been hints
aimed at the test. clm-1009 keeps its earlier fix, which is harmless under either wording.

**An answer cut off by a budget-shrunk cap is a budget halt (step 9, part 3).** Found on real
calls with the ceiling cut to $0.003. When money runs low, the admission check shrinks the
answer's cap; an answer that then runs into the cap is cut off and refused. It had been
labelled `invalid_output`, which blames the model. Now the admission records which ceiling
cut the cap (dollars or tokens), and an answer cut off at that cap halts with that reason. An
answer cut off at the full cap is still `invalid_output`. Two tests cover the two ceilings;
switching the fix off fails both. The run with the old labels is kept
([results](../results/2026-12-21-gemini-reviewer-reasons-medium-ceiling-0.003.json)): 25
budget halts and 5 mislabelled. The rerun has all 30 as budget halts.

**The final run (step 9, part 3).** Reviewer reasoning at medium, the narrowed rule, all 30
claims: [29 of 30](../results/2026-12-21-gemini-reviewer-reasons-medium-2.json), every claim
at the human gate, no halts, $0.0049 per claim on average, $0.0098 at most. The run took a
median of 4.9 s per claim (9.1 s at most, from the traces).
- **The send-back:** clm-1023. The investigator denied correctly but left out frequent claims.
  The reviewer named the missing finding, the investigator added it, and the run ended at the
  gate in 12 steps.
- **The miss:** clm-1025 again, the estimate dated before the loss. The reviewer caught it in
  the previous medium run and missed it in this one: once in two tries. It reached the human
  as "pay $3,100", and [the gate walkthrough](../results/gate/2026-12-21-final.txt) shows an
  adjuster rejecting it. That's the gate doing its job, but it's also the claim a tired
  adjuster might approve. It's the first thing to fix (see TRADEOFF.md).

The ship-gate evidence for this run:
- All 30 traces rebuild their graded paths.
- All 30 runs replay from their first snapshot to an identical final state, at no model cost,
  and the send-back claim also replays from two midpoints
  ([transcript](../results/replays/2026-12-21-final.txt)).
- The [cost chart](images/cost-per-claim.png) shows the run under its $0.05 ceiling, and the
  same claims under a $0.003 ceiling: the highest spend was $0.00295, and all 30 stopped on
  the dollar budget. The chart refuses to draw if any claim went over.

**A review UI, after the ship gate (steps 10 to 13).** The explainer video drew a review
screen with Approve and Reject buttons that didn't exist: the gate was command-line only. So
the UI gets built, and the video re-recorded from it. The choices, and why:
- **Server-rendered pages (FastAPI and Jinja templates), not a JavaScript app.** Three
  screens and two buttons don't need a frontend build. Everything stays in Python, the gate
  logic stays on the server, and plain HTML forms work without scripts.
- **Not Streamlit or Gradio.** They're quick for demos, but they re-run the whole script on
  every click. That makes "decide on the snapshot you looked at" awkward, which is the one
  thing this screen must get right.
- **The page shows the snapshot, not a summary of it.** Documents, findings and figures come
  from the stored claim state, so the person sees exactly what the workers saw. The snapshot
  number travels in the form, and `decide_run` refuses it if the claim moved on.
- **Claim documents are untrusted text.** Claimants write them, so every value is escaped,
  never rendered as HTML. A test puts a script tag in a document and checks it shows as text.
- **No login.** The approver types their id, as on the command line. A real deployment needs
  single sign-on in front of this, and it binds to 127.0.0.1 by default. That's written down
  here rather than half-built.

**What the queue shows (step 10).** The database holds 237 runs of the same 30 claims: the
eval ran every claim many times. One item per run would bury a person in rehearsals, and
"the newest run of each claim" turned out to mean the $0.003 ceiling test, where every claim
stopped. So the queue takes a results file and shows exactly that eval's runs (`make ui
RESULTS=...`); without one it falls back to each claim's newest run and says how many it
left out. A real deployment has one run per claim and needs neither.

**The page shows what the investigator saw.** The "computed by code" figures are the same
function that writes them into the investigator's prompt, so the cents-then-dollars wording
is on screen as the model got it. Tests:
- Every evidence link lands on a document or record on the page.
- Looking at the pages never adds a snapshot.
- A document with a script tag in it renders as text. Switching autoescaping off fails that
  test.

**The buttons are the command line's `decide` (step 11).** `runs.py` gained
`decide_and_settle`, used by both the CLI and the UI, and one list of the gate's refusals. The
UI holds no gate logic and never imports the claims system: the old test that only `runs.py`
may touch it still passes with the UI in the tree. What the page adds is plumbing, each part
with a test:
- The snapshot number the person read travels in a hidden field. A form from an older
  snapshot is refused, with "you reviewed 8" in the message. Making the UI trust the latest
  snapshot instead fails that test.
- A second press, from Back or another tab, is refused, and the claims system is written once.
- A request with another site's `Origin` is refused (403). There's no login, so otherwise any
  web page could make the reviewer's browser press Approve. Switching the check off fails its
  test.
- After a decision the page redirects, so reloading can't send it twice.
- A refusal says "nothing was changed" only when no snapshot was added. If the approval is
  recorded and the claims system then refuses the write, the page says so, and offers a
  button to finish the write (as `runs settle` does).
- The approver id is kept in a cookie to pre-fill the next form. It's a convenience, not a
  login, and the README says so.

Tried in a browser, on an in-memory replay of the final eval's 30 runs:
- clm-1025 rejected with a note.
- clm-1014 approved and written once.
- Back and Approve again was refused: "at snapshot 10; you reviewed 8".

Deciding on the real database would append decision spans to the final eval's committed
trace files, so step 13 records the video on a replay too.

**A run's history (step 12).** Each claim page links to its history:
- Every snapshot, with who wrote it and what it added, in one line each ("Sent back to the
  investigator: missed_finding."). Each one opens as the claim stood then. An old snapshot
  says so at the top and has no buttons, because decisions are made only on the latest.
- A Replay button for the whole run, and one per snapshot, that calls the same `replay_run`
  as `runs replay`. It calls no model and saves nothing, so it's a plain link (GET): pressing
  it twice is harmless. A replay that can't run, such as one from after the person's
  decision, is shown as a message.
- The trace, read from `results/traces/<run>.jsonl`: one row per step with its time, cost
  and model call (tokens in and out, finish reason), and whether the path rebuilt from the
  trace alone matches the snapshots.

**The Jaeger link only shows when it would work.** Jaeger keeps traces in memory, and spans
reach it only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. The committed runs were traced to
files and are not in it (checked: 404). So the page always reads the trace file, and adds the
Jaeger link only when spans are being exported.

Tried on the real database, viewing only: clm-1023's 13 snapshots; replaying from 0 and from
7 both gave an identical final state; the database still holds 13 snapshots and no trace
file changed.

**Videos from the real UI (step 13).** Both videos live outside this repo, in
`../casefile-explainer`:
- The how-to (91 s) was recorded from the UI itself: a script drives a browser through the
  queue, rejects clm-1025, approves clm-1014, presses Approve again from a stale page
  (refused), and shows clm-1023's history, replay and trace.
- The explainer's gate scene now shows the UI's own HTML and CSS for clm-1025, before and
  after Reject, instead of a drawing.

Both run on an in-memory copy of the final eval's runs, cut back to the gate. Deciding in the
videos writes nothing to Postgres and appends nothing to the committed trace files.

Making the video found a bug from step 11. The success banner came from `?done=` in the link
alone, so a typed link like `?done=approved` showed "Approved and written to the claims
system" on a claim nobody had decided. Now the banner shows only when the claim's state
agrees, with a test that fails without the fix.

**Dates are compared by code (step 14).** The lesson from step 9: clm-1025 turns on a repair
estimate dated a week before the loss, and the graph paid it in most runs. Deciding that
10/02 comes before 10/09 is arithmetic, and arithmetic already had a rule in this project:
the model reads, code computes. So the extraction now carries `document_dates`, every date a
document gives for the loss, the report, an estimate or an inspection, each with the id of
the document that states it. Code compares them and adds two kinds of line to the computed
figures: loss dates that disagree (with the gap in days), and an estimate or inspection
dated before the loss. The `date_inconsistency` rule now names the second case, which it only
implied before.

Given up: one more field for the extractor to fill, on every claim. Considered: a free-text
"dates" note, or asking the investigator to compare dates more carefully. Both leave the
comparison to a model. A report date is never compared, since a police report and the claim
form can be filed on different days for honest reasons. The state refuses a date that cites
a document not in the claim, like any other citation. The single-prompt baseline fills the
same field and is told to compare the dates itself, as it already does for the payout.

**The reviewer writes notes before it decides (step 15).** In steps 6 to 8 the reviewer's
most common failure was thinking inside an issue's `detail`, running past its 300-character
limit, and being refused. Step 9 fixed it with a provider setting: let the reviewer reason
before answering. That worked at "medium" and did nothing at "low", which was only found by
measuring. The contracts already had a rule for this, field order is generation order, and
the reviewer's contract broke it: it had no place to think before `decision`. Now
`ReviewVerdict` starts with `notes`, up to 600 characters on what was checked and found, and
the prompt asks for them first. The issue `detail` stays short and names only what is wrong.

The notes are for people and for the reviewer's own later passes (it sees its earlier
reviews). They are not passed to the investigator on a send-back: that stays the closed list
of issue codes, so what a worker is told to fix can still be matched by code. The claim page
shows the notes under each review.

Given up: about 150 output tokens per review. Kept: the reasoning setting. Step 17 measures
whether notes alone are enough, which would make the reviewer cheaper, or whether reasoning
still earns its cost.

**The stored state is now version 2.** Steps 14 and 15 each added a required field, so a
snapshot stored earlier would no longer open. Rather than delete old runs, version 1
snapshots are upgraded as they're read: an extraction gets an empty list of document dates,
since none were recorded, and each review a note saying it predates notes. Nothing is made up,
and the decisions are untouched. All 2,019 snapshots in the local database open this way
(checked 2026-12-21). Replaying one still needs the code it was recorded with, since the
model was asked different questions.

**Twelve held-out claims (step 16).** Written after the prompts were frozen at `6f752d7`, in
[`evals/holdout-1/`](../evals/holdout-1/) (since spent; see below), whose README holds the rule: no prompt changes because
of their results, or the set is spent. Same mix as the first 30 (6 pay, 2 deny, 2 refer,
2 request documents), new situations, and every answer key passes the same checks: payouts
computed by the payout code, the rule order, and every finding code can decide from the
records.

Reading each claim as an adjuster would found three accidental ambiguities before any run:
two repair shops named after the insured (a fraud signal the rules don't mention), and a
shopping cart blown into a car, which could be read as collision or as weather. All three
were rewritten. That's the check a second author would do better; the README says this set
has one author.

Restore, the review UI and replay find a claim in either set by its id (`find_case`), and an
eval run on the held-out set is saved with `-holdout` in its name.

**Three runs of every setup, on both sets (step 17, 2026-12-21).** The code after steps 14 to
16, results tagged `v2`. 18 eval runs, 378 claims; all 252 graph runs rebuild their graded
path from the trace alone, and every one rebuilds from its recording (the reviewer grading
below does exactly that). Summary from `python -m casefile.eval.compare --repeated`:

| System | Claims | Runs | Passed per run | Mean | Wrong payments per run | Halted | Cost per claim, mean | Failed every run | Failed some runs |
|---|---|---|---|---|---|---|---|---|---|
| `gemini` | main (30) | 3 | 28, 29, 27 | 28.0 | 0, 0, 0 | 3 | $0.0038 | - | clm-1010, clm-1015, clm-1017, clm-1023 |
| `gemini-reviewer-reasons-medium` | main (30) | 3 | 29, 28, 29 | 28.7 | 0, 0, 0 | 0 | $0.0053 | clm-1019 | clm-1010 |
| `single-prompt` | main (30) | 3 | 28, 28, 26 | 27.3 | 1, 1, 1 | 0 | $0.0025 | clm-1028 | clm-1019, clm-1023, clm-1025 |
| `gemini` | held-out (12) | 3 | 11, 11, 11 | 11.0 | 0, 0, 0 | 0 | $0.0038 | clm-2004 | - |
| `gemini-reviewer-reasons-medium` | held-out (12) | 3 | 12, 11, 11 | 11.3 | 0, 0, 0 | 0 | $0.0054 | - | clm-2004 |
| `single-prompt` | held-out (12) | 3 | 10, 9, 11 | 10.0 | 1, 0, 0 | 1 | $0.0026 | clm-2008 | clm-2007, clm-2011 |

What the runs show:
- **No wrong payment reached a person in any of the 252 graph runs.** Before steps 14 and 15,
  every plain run paid clm-1025 (the estimate dated before the loss). Now no run does, with
  or without reviewer reasoning. The single prompt still puts one wrong payment in front of a
  person in four of its six runs.
- **On accuracy, the three setups still overlap.** Plain and reasoning differ by less than one
  claim in 30, inside the spread of either. The graph does better than the single prompt on
  the held-out set (11.0 and 11.3 of 12, against 10.0), but on 12 claims that's two claims.
- **Held out versus main:** the graph scores about the same on claims it was never tuned for
  (92 to 94%) as on the ones it was (93 to 96%). One failure on each side is the same new
  bug, below.
- **Notes cost money:** the plain graph went from $0.0031 to $0.0038 a claim, mostly the
  reviewer's notes and the dates.

**The reviewer, graded decision by decision (`python -m casefile.eval.reviews`).** Each
reviewer step is judged on the work it was shown, by the scorer's own tests:

| Setup | Reviews | Caught an error | Needless send-back | Approved right | Missed an error | Precision | Errors caught |
|---|---|---|---|---|---|---|---|
| `gemini` (notes only) | 126 | 1 | 2 | 117 | 6 | 33% | 1 of 7 |
| `gemini-reviewer-reasons-medium` | 132 | 2 | 4 | 120 | 6 | 33% | 2 of 8 |

Measured for the first time, the reviewer is weak: it catches about one error in five it
sees (3 of 15), and two of every three send-backs were for work that was already right. A needless
send-back costs a second investigation but changes no outcome, since the fixed work is
approved. The reasoning setting buys one more catch and two more needless send-backs for 40%
more cost. The claims still end right because the investigator, with code doing the
arithmetic and now the dates, gets most of them right the first time. That moves the case for
the reviewer from "it catches errors" to "it's cheap insurance that rarely fires", and the
TRADEOFF has to say so.

**A new bug from step 14: dates read from estimate numbers.** clm-2004 failed in five of six
graph runs. Its repair estimate has no date, only the number `EST 2026-1187`. Asked for every
date, the extractor turned that number into one (2026-11-18 in four runs, 2026-11-01 and
2026-11-23 once each). Code then saw an estimate dated before the loss, the rules said
`date_inconsistency`, and the claim was held for documents instead of paid. The answer key is
right; the system is wrong. The same thing explains clm-1019 in the main set (`EST 2026-412`
read as 2026-04-12), which the reasoning setup failed in all three runs. Across all graph
runs, 23 of 656 extracted dates aren't stated in their document. Six are fair readings of a
date without a year ("Field inspection 11/06"); the rest are invented, and only these two
claims put the invented date before the loss.

The reviewer approved every one of them: its notes say the extraction matches the
documents. The lesson is the one step 14 was built on, applied one level down: the model read
the date, but nothing checked that the document says it. A fix is a code check that a date
appears in its document before it's compared. That would be a change made because of the
held-out results, and the held-out README says such a change spends the set. So it isn't made
in this step; whether to make it, and write a new held-out set, is a decision for after.

Step 17 cost about $1.47 in model calls.

**Fixed: a date counts only if its document writes it (after step 17).** Code now checks each
date the extractor read against its document's text, as `10/02/2026`, `10/02/26`, `10/02`
or `2026-10-02`, before comparing it. A date the document doesn't write is set aside, and the
computed figures say so ("Not compared: doc-2004-estimate does not state 2026-11-18
anywhere"), so the investigator and the reviewer see what was dropped and why. Run over every
extraction recorded in step 17, the check sets aside exactly the 17 invented dates and keeps
all 639 others, including the six year-less readings of "11/06".

This was found through held-out claim clm-2004, so the first held-out set is spent (see
`evals/holdout-1/README.md`) and a second one is written after this commit.

**Held-out set 2, three runs of every setup (2026-12-21).** The code at `442889e`, results
tagged `v3`, about $0.41:

| System | Claims | Runs | Passed per run | Wrong payments | Halted | Cost per claim, mean |
|---|---|---|---|---|---|---|
| `gemini` | held-out 2 (12) | 3 | 12, 12, 12 | 0 | 0 | $0.0037 |
| `gemini-reviewer-reasons-medium` | held-out 2 (12) | 3 | 12, 12, 12 | 0 | 0 | $0.0052 |
| `single-prompt` | held-out 2 (12) | 3 | 12, 12, 12 | 0 | 0 | $0.0025 |

All 108 claims right, all 72 graph traces rebuild their path, and the reviewer approved all
72 times, every time correctly. The date check set aside two invented estimate dates
(clm-3003, clm-3008), both on or after the loss, so neither would have changed an outcome.

What this does and doesn't show. It shows the system, as frozen, handles twelve claims
written after the freeze without a miss. It doesn't separate the setups: a set every setup
gets fully right can't say which is better, and the single prompt does as well as the graph
here for half the cost. Set 2 is also likely easier than the main 30: its author had just
seen which phrasings caused trouble and removed two ambiguities while writing. That's the
limit both held-out READMEs name, and the reason a second author would make a better set.
For telling the setups apart, the main set's three runs (step 17) remain the evidence: the
graph never put a wrong payment in front of a person, and the single prompt did in four of
six runs.

## Step 18: refresh (2026-12-21)

**The final setup is `gemini`: notes only, no reasoning setting.** In step 17 the medium
reasoning setting cost 40% more and bought one more reviewer catch and two more needless
send-backs. The notes field fixed the format failures reasoning was first added for.

**The final run, on the main 30** (`results/2026-12-21-gemini-final.json`): 29 of 30, no
wrong payment, none halted, $0.0039 a claim on average and $0.0057 at most, median 3.5 s and
at most 5.4 s per claim from the traces. All 30 trace paths match, all 30 runs replay
identically, and so does the send-back run from two midpoints
(`results/replays/2026-12-21-gemini-final.txt`). The same 30 under a $0.003 ceiling all
stopped on the dollar budget, the highest at $0.00291.

- **The send-back:** clm-1019. The investigator raised a date conflict built on an estimate
  number read as a date. The reviewer called it unsupported, the investigator dropped it, and
  the claim paid the right $700. The code's own check had already set that date aside; the
  investigator raised the conflict anyway.
- **The miss:** clm-1010. The extractor labelled the police report's recovery date (10/18) as
  a loss date. Code, comparing loss dates as designed, reported two that disagree, and the
  investigator asked for documents instead of paying $1,700. The answer key doesn't score
  `document_dates`, so the extraction still counted as correct. The date check trusts the
  extractor's label for what each date means; that's its next weakness, recorded in
  TRADEOFF and left unfixed here, because a fix written after seeing this run would be tuned
  to it.

**The human gate on the final run** (`results/gate/2026-12-21-gemini-final.txt`): the
adjuster rejects clm-1010 with a note, and approves clm-1001, which is written to the claims
system once; a second settle writes nothing new.

README, TRADEOFF, the handoff, the cost chart and the screenshots now use these runs, and
`make restore` points at them. The first version's results, replays and gate record stay in
`results/` as its record.
