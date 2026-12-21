"""Put results files side by side.

    uv run python -m casefile.eval.compare results/a.json results/b.json ...
    uv run python -m casefile.eval.compare --repeated results/*-v2*.json

``--repeated`` groups repeated runs of the same system on the same claims and reports what
one run can't: the spread, and which claims fail every time versus only sometimes.

Everything is recomputed from each file's per-case grades, so files written before a metric
existed (``wrong_payment`` came in step 9) compare on equal terms.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean


def _wrong_payment(s: dict) -> bool:
    return s["action"] == "pay" and not (s["action_correct"] and s["payout_correct"])


def row(path: Path) -> dict:
    result = json.loads(path.read_text())
    scores = result["scores"]
    return {
        "file": path.name,
        "system": result["system"],
        "passed": sum(s["passed"] for s in scores),
        "cases": len(scores),
        "wrong_payments": sum(_wrong_payment(s) for s in scores),
        "halted": sum(s["status"] == "halted" for s in scores),
        "send_backs": sum(s["send_backs"] > 0 for s in scores),
        "mean_usd": mean(s["usd"] for s in scores),
        "max_usd": max(s["usd"] for s in scores),
        "mean_tokens": mean(s["tokens"] for s in scores),
        "failed": [s["case_id"] for s in scores if not s["passed"]],
    }


def render(rows: list[dict]) -> str:
    lines = [
        "| Results | System | Passed | Wrong payments to the human | Halted | Runs with a "
        "send-back | Cost per claim, mean / max | Tokens per claim | Failed |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['file']} | `{r['system']}` | {r['passed']} / {r['cases']} | "
            f"{r['wrong_payments']} | {r['halted']} | {r['send_backs']} | "
            f"${r['mean_usd']:.4f} / ${r['max_usd']:.4f} | {r['mean_tokens']:,.0f} | "
            f"{', '.join(r['failed']) or '-'} |"
        )
    return "\n".join(lines) + "\n"


def claim_set(result: dict) -> str:
    sets = {"clm-10": "main", "clm-20": "held-out 1 (spent)", "clm-30": "held-out 2"}
    return next(name for prefix, name in sets.items() if result["cases"][0].startswith(prefix))


def repeated(paths: list[Path]) -> str:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for path in paths:
        result = json.loads(path.read_text())
        groups[(result["system"], claim_set(result))].append(result)
    lines = [
        "| System | Claims | Runs | Passed per run | Mean | Wrong payments per run | Halted "
        "| Cost per claim, mean | Failed every run | Failed some runs |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (system, claims), results in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        scores = [r["scores"] for r in results]
        passed = [sum(s["passed"] for s in run) for run in scores]
        failures = [{s["case_id"] for s in run if not s["passed"]} for run in scores]
        always = set.intersection(*failures)
        sometimes = set.union(*failures) - always
        every = [s for run in scores for s in run]
        lines.append(
            f"| `{system}` | {claims} ({len(scores[0])}) | {len(results)} | "
            f"{', '.join(map(str, passed))} | {mean(passed):.1f} | "
            f"{', '.join(str(sum(_wrong_payment(s) for s in run)) for run in scores)} | "
            f"{sum(s['status'] == 'halted' for s in every)} | "
            f"${mean(s['usd'] for s in every):.4f} | {', '.join(sorted(always)) or '-'} | "
            f"{', '.join(sorted(sometimes)) or '-'} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    if sys.argv[1:2] == ["--repeated"]:
        print(repeated([Path(p) for p in sys.argv[2:]]))
        return
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m casefile.eval.compare results/<file>.json ...")
    print(render([row(Path(p)) for p in sys.argv[1:]]))


if __name__ == "__main__":
    main()
