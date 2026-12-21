"""Run a system over every case, grade each run, and record the result.

    uv run python -m casefile.eval.run --system null

A "system" is anything that takes a case and returns the final ClaimState of a run:

- ``null`` does nothing. It proves the grader fails an empty run.
- ``gemini`` is the real graph: four workers on Gemini. Each claim is a stored run: a
  snapshot per step in Postgres (when ``CASEFILE_DATABASE_URL`` is set; in memory
  otherwise) and every answer recorded to ``results/recordings/<run_id>.jsonl``, so any
  run can be replayed exactly. The run ids go in the results file.

A single-prompt baseline joins in step 9, graded the same way on the same cases.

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
from casefile.contracts import ClaimState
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

    def __init__(self) -> None:
        self.run_ids: dict[str, str] = {}
        self._client = None
        self._store = None

    def __call__(self, case: Case) -> ClaimState:
        from casefile.model.gemini import GeminiClient  # only this system needs Google's SDK
        from casefile.runs import start_run
        from casefile.store import MemoryStore, PostgresStore

        if self._client is None:
            self._client = GeminiClient()
            self._store = PostgresStore.from_env() or MemoryStore()
        run_id, final = start_run(
            ClaimState(claim_id=case.case_id, packet=case.packet),
            client=self._client,
            records=InMemoryRecords([case.policy], case.prior_claims),
            store=self._store,
        )
        self.run_ids[case.case_id] = run_id
        return final


SYSTEMS: dict[str, System] = {
    "null": null_system,
    "gemini": GeminiSystem(),
}


def evaluate(system_name: str, cases: list[Case]) -> dict:
    system = SYSTEMS[system_name]
    scores = [score(case, system(case)) for case in cases]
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
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="null")
    parser.add_argument("--cases", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()
    load_env(RESULTS_DIR.parent / ".env")
    if args.system != "null":
        from casefile.tracing import configure

        configure()  # every real run leaves a trace in results/traces/<run_id>.jsonl
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    result = evaluate(args.system, load_cases(args.cases))
    args.out.mkdir(parents=True, exist_ok=True)
    # Never overwrite an earlier result from the same day: bad runs stay on record too.
    path = args.out / f"{result['date']}-{args.system}.json"
    n = 2
    while path.exists():
        path = args.out / f"{result['date']}-{args.system}-{n}.json"
        n += 1
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(result["markdown"])
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
