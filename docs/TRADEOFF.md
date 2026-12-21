# Where four workers beat one prompt, and where they don't

Written 2026-12-21, at the ship gate. The numbers come from the results files named below, all
in [`results/`](../results/), all on the same [30 claims](../evals/cases/) and the same model
(`gemini-3.5-flash-lite`). Syntheses go stale; this one is as of that date.

## The head-to-head, on the final rules

| | Graph: supervisor + 3 workers, reviewer reasoning at medium | Single prompt, same rules and records |
|---|---|---|
| Results file | [medium-2](../results/2026-12-21-gemini-reviewer-reasons-medium-2.json) | [single-prompt-2](../results/2026-12-21-single-prompt-2.json) |
| Correct | 29 / 30 | 28 / 30 |
| Wrong payments put in front of a person | 1 (clm-1025) | 1 (clm-1028) |
| Halted | 0 | 0 |
| Cost per claim, mean / max | $0.0049 / $0.0098 | $0.0022 / $0.0028 |
| Model calls per claim | 3 to 5 | 1 |
| Time per claim | median 4.9 s, max 9.1 s (traces) | one call; not traced |

On accuracy, these 30 claims can't tell the two apart. Two runs of the *same* graph setup on
near-identical claims scored 27 and 29 ([5](../results/2026-12-21-gemini-5.json),
[6](../results/2026-12-21-gemini-6.json)), so a one-claim gap is noise. Each made exactly one
wrong payment, on a different claim.

## Where the graph wins

**A second look that catches real errors.** Across all the runs, the reviewer sent work back
for a real error three times, and each time the claim ended right:
- **clm-1030:** the investigator flagged "over the limit" when it wasn't, and removed the
  finding when sent back.
- **clm-1025** (one of two medium runs): the estimate was dated before the loss. The reviewer
  turned "pay $3,100" into "refer to the fraud unit".
- **clm-1023** (the final run): the investigator left out frequent claims, and added them when
  sent back.

A single prompt has no second look. In its second run it made the same clm-1023 omission and
sent it straight to the adjuster.

**Code between reading and judging.** The graph extracts facts first, then code computes the
figures the judgment depends on: in force or not, which coverage applies, the maximum
payable, and prior claims in the window. The single prompt has nothing to compute from until
it has answered, so it does that arithmetic itself, and it slipped:
- It miscounted prior claims on clm-1025 in its first run.
- It called a break-in theft "vandalism" in both runs, so the police-report rule never
  applied, and it paid.

The graph's payouts were exact on every pay claim in the final run.

**Smaller units fail more legibly.** Every failure in the graph runs has a span that says
which worker, which answer and which rule. A single prompt's failure is one answer to re-read
end to end.

## Where it doesn't

**It costs 2.2 times as much and takes 3 to 5 calls.** At 900 claims a day that's about $4.40
against $2.00. Both are trivial next to a single wrong $3,100 payment, so cost isn't the
deciding factor here. Latency is a consideration, though, if a decision ever has to come back
while a claimant waits.

**The reviewer raises false alarms too.** It sent correct work back on clm-1028, twice, in
the plain setup: the run ended right, at double the cost. On clm-1001 the investigator gave
in to a false alarm and the claim ended wrong. That makes 3 real catches and 2 false alarms
across the runs. A reviewer that the investigator always obeys is only as good as its
precision.

**The reviewer has to be set up carefully, or it hurts.** Without reasoning first, it
reasoned inside its answers and broke the format: that was the most common failure in the
early runs, each stopped safely but useless. "Low" reasoning was effectively off, and "high"
argued itself into a wrong send-back in a probe. Only "medium" worked, and on clm-1025 it
caught the error once in two tries.

**Most of what makes the project safe isn't the graph.** These would wrap a single prompt
just as well:
- the state rules that refuse an overpayment;
- the budget ceiling;
- snapshots, replay and traces;
- the human gate.

They are worth building whichever way the triage is done. They shouldn't be credited to
"multi-agent".

## Recommendation

Ship the graph with the medium-reasoning reviewer, behind the human gate, **in shadow mode
first**, and make keeping it conditional on a measured result.

For a week (about 6,300 claims), run the graph and the single prompt side by side on real
claims. Adjusters decide every claim exactly as today and see the graph's recommendation.
Keep the graph if its wrong-payment rate is measurably lower than the single prompt's; the
extra $2.40 a day buys nothing otherwise. Either way, keep the state rules, the ceiling, the
gate and the traces.

Before that week, fix what these runs exposed:
1. **Dates on every document as code-extracted facts.** clm-1025 got past four of five graph
   runs because the estimate's own date is read by a model, not compared by code. Comparing
   dates is arithmetic: give it to code, like the payout.
2. **A place for the reviewer to think, inside its contract.** A short notes field before the
   decision, so the format doesn't depend on a provider's reasoning setting.
3. **Measure the reviewer's precision.** Log every send-back with the adjuster's eventual
   decision, and require the investigator to answer a send-back with evidence rather than
   simply comply.

## How much to trust this

- **30 claims, written by the same person who wrote the prompts, in the same week.** The
  answer keys are checked by code against the rules and the records, but this is not a
  held-out test. The rules were also rewritten twice while the cases were being written (see
  [the build plan](BUILD-PLAN.md)).
- **Mostly one run per configuration.** Temperature 0 does not make Gemini deterministic
  here: the same setup varied by two claims between runs.
- **One model, synthetic records,** an in-memory records system, and a claims system that's
  a Postgres table.
