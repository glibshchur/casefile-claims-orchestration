# Held-out claims, set 1 (spent)

> **Spent on 2026-12-21.** Three runs of every setup on this set (step 17) found a bug:
> the extractor read the estimate number `EST 2026-1187` in clm-2004 as a date before the
> loss. The fix (commit `442889e`) was made because of these results, so by the rule below
> this set no longer counts as held out. It stays as a regression set. The held-out set that
> counts is [`../holdout-2/`](../holdout-2/).


Twelve claims (clm-2001 to clm-2012) written on 2026-12-21, after the prompts and triage
rules were frozen at commit `6f752d7`. The first 30 claims in `../cases/` were written
alongside the rules, and the rules changed twice because of them, so they can't show how the
system does on claims nobody tuned for. These can.

The rules for this set:

- **No prompt or rule changes because of these results.** If a prompt changes after these
  claims have been run, the set is spent: it becomes a training set like the first 30, and a
  new held-out set has to be written.
- **Answer keys are checked like the first 30.** They load only if every payout equals what
  the payout code computes, and the tests in `tests/test_eval.py` check each key against the
  rule order and against every finding code can decide from the records.
- **Fixing a key is allowed, fixing the system isn't.** If a run shows an answer key is wrong
  (as happened with clm-1009), fix the key and say so in `docs/BUILD-PLAN.md`.

The mix follows the first set: 6 pay, 2 deny, 2 refer to the SIU, 2 request documents. The
situations are new (a stolen catalytic converter, a policy cancelled at the holder's request,
a model year that differs for the same VIN, a police report dated after the claim form), and
none was written to target a failure seen in the first 30.

One limit: the same person wrote these claims and the rules. A set written by someone else
would also test whether the rules hold up against another person's idea of a claim.

Run it with:

```bash
uv run python -m casefile.eval.run --system gemini-reviewer-reasons-medium --cases evals/holdout-1
```

Its results were written as `results/2026-12-21-<system>-holdout-v2*.json`, when this folder was still `evals/holdout/`.
