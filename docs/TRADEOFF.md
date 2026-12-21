# Where four workers beat one prompt, and where they don't

Written 2026-12-21, after the second version. The numbers come from the results files named
below, all in [`results/`](../results/), on the same [30 claims](../evals/cases/), the
[12 held-out claims](../evals/holdout-2/) and the same model (`gemini-3.5-flash-lite`).
Syntheses go stale; this one is as of that date. The first version's analysis, written at
the ship gate, is in git history; where this one disagrees, this one has more runs behind it.

## The head-to-head

Three runs of each setup on the main 30 claims (step 17 of [the build plan](BUILD-PLAN.md)),
plus the final run of the graph after the date check:

| | Graph: supervisor + 3 workers | Single prompt, same rules and records |
|---|---|---|
| Correct, per run | 28, 29, 27 (final run: 29) | 28, 28, 26 |
| Wrong payments put in front of a person | 0 in 4 runs | 1 in each of 3 runs |
| Held-out claims, 3 runs | 12 of 12 every run | 12 of 12 every run |
| Cost per claim, mean | $0.0039 | $0.0025 |
| Model calls per claim | 3, more after a send-back | 1 |
| Time per claim | median 3.5 s, max 5.4 s (final run's traces) | one call; not traced |

On accuracy, the two are close: about one claim in 30 apart, and runs of the same setup vary
by two. On claims written after the prompts were frozen, both were perfect, so that set can't
separate them. The clearest difference is in the column an insurer cares about most: wrong
payments. The single prompt put one in front of an adjuster in every run on the main set:
clm-1028 each time, a break-in theft it called vandalism, so the rule requiring a police
report never applied and it paid. On the first held-out set it also paid clm-2011 $100 short,
doing the deductible arithmetic itself. No graph run put a wrong payment in front of anyone.

## Where the graph wins

**Code checks the reading before anything is judged.** The graph extracts facts first, then
code computes what the judgment depends on: in force or not, which coverage, the maximum
payable, prior claims in the window, and whether the documents' dates agree. The single
prompt has nothing to compute from until it has answered, so it does that work itself, and
that's where its wrong payments come from. The first version learned this the hard way: it
kept paying a claim whose repair estimate was dated a week before the loss, because comparing
two dates was left to a model. With code comparing them, no run pays it.

**Code can also check the model's reading, not just its arithmetic.** The extractor sometimes
reads a document number (`EST 2026-1187`) as a date. Code now counts a date only if its
document writes it, and tells the next worker which dates it set aside. That check is only
possible because reading and judging are separate steps.

**Smaller units fail more legibly.** Every failure in the graph runs has a span that says
which worker, which answer and which rule. A single prompt's failure is one answer to re-read
end to end.

## Where it doesn't

**The reviewer catches little.** Graded decision by decision against the answer key over
258 reviews in step 17 ([the build plan](BUILD-PLAN.md), graded with `python -m casefile.eval.reviews`), it caught 3 errors, missed 12,
and sent back 6 pieces of work that were already right: about one error caught in five, and
two of every three send-backs needless. A needless send-back costs a second investigation but
changes no outcome. Its best moment was real (clm-1019 in the final run, where it rejected a
date conflict built on an estimate number), but most claims end right because the
investigator, with code beside it, gets them right first time. The reviewer is cheap
insurance that rarely pays out, not the reason the graph works.

**Code is only as good as the reading it's given.** The date check compares the dates the
extractor labels as loss dates. On clm-1010 in the final run, the extractor labelled a police
report's recovery date as a loss date; code dutifully reported two loss dates that disagree,
and a payable claim was held for documents. Nothing was paid wrongly, but the check moved the
mistake rather than removing it. Code can confirm a date is written in its document; it
can't yet confirm what the date means.

**Reasoning doesn't fix the reviewer.** Letting it reason at "medium" before answering cost
40% more per claim and bought one more catch and two more needless send-backs. Notes inside
its contract fixed the format problem that reasoning was first added for, at a fraction of the
cost, so the final setup has no reasoning.

**It costs 1.6 times as much and takes 3 or more calls.** At 900 claims a day that's about
$3.50 against $2.25. Both are trivial next to one wrong $3,100 payment, so cost isn't the
deciding factor. Latency could be, if a decision ever has to come back while a claimant waits.

**Most of what makes the project safe isn't the graph.** These would wrap a single prompt
just as well:
- the state rules that refuse an overpayment;
- the budget ceiling;
- snapshots, replay and traces;
- the human gate.

They are worth building whichever way the triage is done. They shouldn't be credited to
"multi-agent".

## Recommendation

Ship the graph, notes-only reviewer, behind the human gate, **in shadow mode first**, and
make keeping it conditional on a measured result.

For a week (about 6,300 claims), run the graph and the single prompt side by side on real
claims. Adjusters decide every claim exactly as today and see the graph's recommendation.
Keep the graph if its wrong-payment rate is measurably lower than the single prompt's; the
extra $1.25 a day buys nothing otherwise. Either way, keep the state rules, the ceiling, the
gate and the traces.

During that week, measure the two things these runs couldn't:
1. **The reviewer, against adjusters.** Log every send-back and every approval next to the
   adjuster's decision. If it still catches one error in five, consider replacing it with
   more code checks between the workers, which is where the wins came from.
2. **Claims nobody here wrote.** Real claims are the held-out set a single author can't
   write. Anything the graph gets wrong there that the single prompt gets right is the
   strongest evidence against keeping it.

## How much to trust this

- **Claims and rules by one author.** The answer keys are checked by code against the rules
  and the records, and 24 claims were written after the prompts were frozen. But one person
  wrote all of them, and the second held-out set, written just after seeing which phrasings
  caused trouble, was probably easier than the main set.
- **Three runs per setup.** Enough to see the spread (two claims), not enough to separate
  setups that differ by less than that.
- **One model, synthetic records,** an in-memory records system, and a claims system that's
  a Postgres table.
