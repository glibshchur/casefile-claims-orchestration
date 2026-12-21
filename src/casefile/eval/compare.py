"""Put results files side by side.

    uv run python -m casefile.eval.compare results/a.json results/b.json ...

Everything is recomputed from each file's per-case grades, so files written before a metric
existed (``wrong_payment`` came in step 9) compare on equal terms.
"""

from __future__ import annotations

import json
import sys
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


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m casefile.eval.compare results/<file>.json ...")
    print(render([row(Path(p)) for p in sys.argv[1:]]))


if __name__ == "__main__":
    main()
