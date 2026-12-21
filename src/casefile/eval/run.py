"""Run a system over every case, grade each run, and record the result.

    uv run python -m casefile.eval.run --system null

A "system" is anything that takes a case and returns the final ClaimState of a run:

- ``null`` does nothing. It proves the grader fails an empty run.
- ``gemini`` is the real graph: four workers on Gemini. ``gemini-reviewer-reasons`` is the
  same graph with the reviewer allowed to reason before it answers, at "low"
  (``-medium``: at "medium"). Step 9's experiment.
  Each claim is a stored run: a snapshot per step in Postgres (when
  ``CASEFILE_DATABASE_URL`` is set; in memory otherwise) and every answer recorded to
  ``results/recordings/<run_id>.jsonl``, so any run can be replayed exactly. The run ids
  go in the results file.

- ``single-prompt`` is the baseline: the whole claim in one Gemini call, no reviewer
  (``casefile.baseline``). Its answers are recorded to
  ``results/recordings/single-prompt-<date>/<case_id>.jsonl``.

Every run writes ``results/<date>-<system>.json``, and those files are committed, including
the bad ones. A results folder with only winning numbers in it looks curated.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path

from casefile.agents import InMemoryRecords
from casefile.contracts import BudgetLimits, ClaimState
from casefile.env import load_env
from casefile.eval.cases import DEFAULT_DIR, Case, load_cases
from casefile.eval.scoring import render_markdown, score, summarize

System = Callable[[Case], ClaimState]

RESULTS_DIR = Path(__file__).resolve().parents[3] / "results"


def null_system(case: Case) -> ClaimState:
    """Builds the starting state and stops. No step is ever taken."""
    return ClaimState(claim_id=case.case_id, packet=case.packet)


class GeminiSystem:
    """The real graph on Gemini. Records come from the case: the eval's 'systems of record'."""

    def __init__(self, reasoning: dict[str, str] | None = None) -> None:
        self.reasoning = reasoning or {}
        self.limits = BudgetLimits()  # --max-usd lowers the dollar ceiling for every claim
        self.run_ids: dict[str, str] = {}
        self._client = None
        self._store = None

    def __call__(self, case: Case) -> ClaimState:
        from casefile.model.gemini import GeminiClient  # only this system needs Google's SDK
        from casefile.runs import start_run
        from casefile.store import MemoryStore, PostgresStore

        if self._client is None:
            self._client = GeminiClient(reasoning=self.reasoning)
            self._store = PostgresStore.from_env() or MemoryStore()
        run_id, final = start_run(
            ClaimState(claim_id=case.case_id, packet=case.packet, limits=self.limits),
            client=self._client,
            records=InMemoryRecords([case.policy], case.prior_claims),
            store=self._store,
        )
        self.run_ids[case.case_id] = run_id
        return final


class SinglePromptSystem:
    """The baseline. Graded with ``no_reviewer``: its answer goes straight to the human."""

    no_reviewer = True

    def __init__(self) -> None:
        self._client = None

    def __call__(self, case: Case) -> ClaimState:
        from casefile.baseline import run_single_prompt
        from casefile.model import RecordingClient
        from casefile.model.gemini import GeminiClient

        if self._client is None:
            self._client = GeminiClient()
        folder = RESULTS_DIR / "recordings" / f"single-prompt-{date.today().isoformat()}"
        path = folder / f"{case.case_id}.jsonl"
        n = 2
        while path.exists():  # never overwrite an earlier recording
            path = folder / f"{case.case_id}-{n}.jsonl"
            n += 1
        return run_single_prompt(
            ClaimState(claim_id=case.case_id, packet=case.packet),
            RecordingClient(self._client, path),
            case.policy,
            case.prior_claims,
        )


SYSTEMS: dict[str, System] = {
    "null": null_system,
    "gemini": GeminiSystem(),
    "gemini-reviewer-reasons": GeminiSystem(reasoning={"reviewer": "low"}),
    "gemini-reviewer-reasons-medium": GeminiSystem(reasoning={"reviewer": "medium"}),
    "single-prompt": SinglePromptSystem(),
}


def evaluate(system_name: str, cases: list[Case]) -> dict:
    system = SYSTEMS[system_name]
    no_reviewer = getattr(system, "no_reviewer", False)
    scores = [score(case, system(case), no_reviewer=no_reviewer) for case in cases]
    summary = summarize(scores)
    run_ids = getattr(system, "run_ids", {})
    return {
        "system": system_name,
        "date": date.today().isoformat(),
        "cases": [c.case_id for c in cases],
        "summary": summary.model_dump(mode="json"),
        "scores": [s.model_dump(mode="json") for s in scores],
        "markdown": render_markdown(system_name, summary, scores),
        "runs": {c.case_id: run_ids[c.case_id] for c in cases if c.case_id in run_ids},
        "reasoning": getattr(system, "reasoning", {}),
        "max_usd": getattr(getattr(system, "limits", None), "max_usd", None),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="null")
    parser.add_argument("--cases", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    parser.add_argument(
        "--max-usd", type=float, help="dollar ceiling per claim (graph systems only)"
    )
    parser.add_argument(
        "--tag", help="added to the results file name, e.g. v2 for a new code version"
    )
    args = parser.parse_args()
    if args.max_usd is not None:
        system = SYSTEMS[args.system]
        if not isinstance(system, GeminiSystem):
            parser.error("--max-usd applies to the graph systems only")
        system.limits = BudgetLimits(max_usd=args.max_usd)
    load_env(RESULTS_DIR.parent / ".env")
    if args.system != "null":
        from casefile.tracing import configure

        configure()  # every real run leaves a trace in results/traces/<run_id>.jsonl
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    result = evaluate(args.system, load_cases(args.cases))
    args.out.mkdir(parents=True, exist_ok=True)
    # Never overwrite an earlier result from the same day: bad runs stay on record too.
    name = args.system + (f"-ceiling-{args.max_usd}" if args.max_usd is not None else "")
    if args.cases.resolve() != DEFAULT_DIR.resolve():
        name += f"-{args.cases.name}"  # e.g. ...-holdout.json, so the two sets never mix
    if args.tag:
        name += f"-{args.tag}"
    path = args.out / f"{result['date']}-{name}.json"
    n = 2
    while path.exists():
        path = args.out / f"{result['date']}-{name}-{n}.json"
        n += 1
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(result["markdown"])
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
