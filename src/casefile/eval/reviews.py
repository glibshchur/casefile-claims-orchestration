"""Grade every reviewer decision against the answer key.

    uv run python -m casefile.eval.reviews results/<file>.json ...

Pass rates say how often a claim ends right. They don't say whether the reviewer helped: a
claim can pass because the investigator was right and the reviewer waved it through, or end
right after the reviewer sent back work that was already correct and cost a second try.

So each reviewer step is graded on the work it judged. A send-back of wrong work **caught**
an error; a send-back of correct work was **needless**. An approval of correct work was
**right**; an approval of wrong work **missed** an error. "Wrong" uses the scorer's own
tests (``work_correct``), so the reviewer is held to exactly what the eval grades.

The runs are rebuilt from their committed recordings (``restore_results``), in memory: no
model, no key and no database, so anyone with the repo gets the same numbers.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from itertools import pairwise
from pathlib import Path

from casefile.contracts import ReviewDecision
from casefile.eval.cases import Case, find_case
from casefile.eval.scoring import work_correct
from casefile.store import MemoryStore, Snapshot


class Grade(StrEnum):
    CAUGHT = "caught"  # sent back work that was wrong
    NEEDLESS = "needless"  # sent back work that was already right
    RIGHT = "right"  # approved work that was right
    MISSED = "missed"  # approved work that was wrong


@dataclass(frozen=True)
class ReviewGrade:
    case_id: str
    run_id: str
    review: int  # 1 for the first review of the run
    grade: Grade


def grade_run(case: Case, run_id: str, snapshots: list[Snapshot]) -> list[ReviewGrade]:
    """One grade per reviewer decision, judged on the work the reviewer was shown."""
    grades = []
    for before, after in pairwise(snapshots):
        if len(after.state.reviews) == len(before.state.reviews):
            continue
        verdict = after.state.reviews[-1]
        ok = work_correct(case, before.state)
        if verdict.decision is ReviewDecision.SEND_BACK:
            grade = Grade.NEEDLESS if ok else Grade.CAUGHT
        else:
            grade = Grade.RIGHT if ok else Grade.MISSED
        grades.append(ReviewGrade(case.case_id, run_id, len(after.state.reviews), grade))
    return grades


def grade_results(path: Path) -> list[ReviewGrade]:
    from casefile.runs import restore_results

    store = MemoryStore()
    restore_results(path, store)
    runs = json.loads(path.read_text())["runs"]
    return [
        g
        for case_id, run_id in runs.items()
        for g in grade_run(find_case(case_id), run_id, store.snapshots(run_id))
    ]


def _line(name: str, grades: list[ReviewGrade]) -> str:
    c = Counter(g.grade for g in grades)
    sent, errors = c[Grade.CAUGHT] + c[Grade.NEEDLESS], c[Grade.CAUGHT] + c[Grade.MISSED]
    precision = f"{c[Grade.CAUGHT] / sent:.0%}" if sent else "-"
    caught = f"{c[Grade.CAUGHT]} of {errors}" if errors else "-"
    return (
        f"| {name} | {len(grades)} | {c[Grade.CAUGHT]} | {c[Grade.NEEDLESS]} | "
        f"{c[Grade.RIGHT]} | {c[Grade.MISSED]} | {precision} | {caught} |"
    )


def render(rows: list[tuple[str, list[ReviewGrade]]]) -> str:
    lines = [
        "| Results | Reviews | Caught | Needless | Approved right | Missed | Precision | Caught "
        "of the errors it saw |",
        "|---|---|---|---|---|---|---|---|",
        *(_line(name, grades) for name, grades in rows),
    ]
    if len(rows) > 1:
        lines.append(_line("**all**", [g for _, grades in rows for g in grades]))
    detail = [
        f"- {g.case_id} ({g.run_id}), review {g.review}: {g.grade.value}"
        for _, grades in rows
        for g in grades
        if g.grade is not Grade.RIGHT
    ]
    return "\n".join(lines + ([""] + detail if detail else [])) + "\n"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m casefile.eval.reviews results/<file>.json ...")
    print(render([(Path(p).name, grade_results(Path(p))) for p in sys.argv[1:]]))


if __name__ == "__main__":
    main()
