# Held-out claims, set 2

Twelve claims (clm-3001 to clm-3012) written on 2026-12-21, after the prompts, triage rules
and date check were frozen at commit `442889e`. This is the held-out set that counts. The
first one ([`../holdout-1/`](../holdout-1/)) found a bug, and fixing it spent that set.

The rules are the same as for set 1:

- **No prompt, rule or code change because of these results.** If one is made after these
  claims have been run, this set is spent too, and its README must say so and why.
- **Answer keys are checked like every other set.** They load only if every payout equals
  what the payout code computes, and `tests/test_eval.py` checks each key against the rule
  order and against every finding code can decide from the records.
- **Fixing a key is allowed, fixing the system isn't.** A wrong key is fixed and recorded in
  `docs/BUILD-PLAN.md`.

The mix is the same: 6 pay, 2 deny, 2 refer to the SIU, 2 request documents. The situations
are new: a golf ball through a windshield, stolen wheels, an ice-storm tree, a policy that
lapsed with the renewal notice still on the fridge, damage an adjuster saw four days before
the claimed loss, a police report that records a different car, a missing estimate the claim
says is coming, and a loss date the claimant gave the adjuster differently.

Two edits were made while writing, before any run, so that the set doesn't aim at known
weaknesses: an estimate number that read like a date (`2026/1210-4`) was replaced, since the
bug fixed just before was dates read from numbers; and "overnight on Halloween" was removed
from a claim dated 11/01, since it would have put the loss on 10/31.

The same limit as set 1 applies: one person wrote these claims and the rules.

```bash
uv run python -m casefile.eval.run --system gemini --cases evals/holdout-2
```

Results are saved as `results/<date>-<system>-holdout-2-<tag>.json`.
