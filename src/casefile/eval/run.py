"""Run a system over every case, grade each run, and record the result.

    uv run python -m casefile.eval.run --system null

A "system" is anything that takes a case and returns the final ClaimState of a run:

- ``null`` does nothing. It proves the grader fails an empty run.
- ``gemini`` is the real graph: four workers on Gemini, every answer recorded to
  ``results/recordings/<date>-gemini/<case>.jsonl`` so the run can be replayed exactly.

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

from casefile.agents import InMemoryRecords, make_workers
from casefile.contracts import ClaimState
from casefile.env import load_env
from casefile.eval.cases import DEFAULT_DIR, Case, load_cases
from casefile.eval.scoring import render_markdown, score, summarize
from casefile.graph import run_claim
from casefile.model import RecordingClient

System = Callable[[Case], ClaimState]

RESULTS_DIR = Path(__file__).resolve().parents[3] / "results"


def null_system(case: Case) -> ClaimState:
    """Builds the starting state and stops. No step is ever taken."""
    return ClaimState(claim_id=case.case_id, packet=case.packet)


def gemini_system(case: Case) -> ClaimState:
    """The real graph on Gemini. Records come from the case: the eval's 'systems of record'."""
    from casefile.model.gemini import GeminiClient  # only this system needs Google's SDK

    folder = RESULTS_DIR / "recordings" / f"{date.today().isoformat()}-gemini"
    client = RecordingClient(GeminiClient(), folder / f"{case.case_id}.jsonl")
    records = InMemoryRecords([case.policy], case.prior_claims)
    start = ClaimState(claim_id=case.case_id, packet=case.packet)
    return run_claim(start, make_workers(client, records))


SYSTEMS: dict[str, System] = {
    "null": null_system,
    "gemini": gemini_system,
}


def evaluate(system_name: str, cases: list[Case]) -> dict:
    system = SYSTEMS[system_name]
    scores = [score(case, system(case)) for case in cases]
    summary = summarize(scores)
    return {
        "system": system_name,
        "date": date.today().isoformat(),
        "cases": [c.case_id for c in cases],
        "summary": summary.model_dump(mode="json"),
        "scores": [s.model_dump(mode="json") for s in scores],
        "markdown": render_markdown(system_name, summary, scores),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="null")
    parser.add_argument("--cases", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()
    load_env(RESULTS_DIR.parent / ".env")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    result = evaluate(args.system, load_cases(args.cases))
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{result['date']}-{args.system}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(result["markdown"])
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
