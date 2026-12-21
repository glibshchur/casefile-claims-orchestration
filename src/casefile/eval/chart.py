"""Draw cost per claim, with the dollar ceiling the code enforces.

    uv run python -m casefile.eval.chart RUN.json CEILING_RUN.json docs/images/cost-per-claim.png

Two panels, one dollar axis each. The top is a normal run under the default ceiling. The
bottom is the same claims with the ceiling cut below what a claim normally costs: every bar
has to stop at the line, and every run has to halt on the budget. Each figure comes straight
from the results files; nothing is typed in. matplotlib is a dev dependency, used only here.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SERIES = "#257de0"  # categorical slot 1
SENT_BACK = "#f47230"  # categorical slot 2
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
DEFAULT_MAX_USD = 0.05  # BudgetLimits().max_usd; checked against the class below


def _panel(ax, result: dict, ceiling: float, title: str, note: str) -> None:
    scores = sorted(result["scores"], key=lambda s: s["case_id"])
    labels = [s["case_id"].removeprefix("clm-") for s in scores]
    costs = [s["usd"] for s in scores]
    colors = [SENT_BACK if s["send_backs"] else SERIES for s in scores]
    ax.bar(range(len(costs)), costs, width=0.72, color=colors, zorder=3)
    ax.axhline(ceiling, color=TEXT, linewidth=1.5, linestyle=(0, (4, 3)), zorder=4)
    ax.text(
        len(costs) - 0.5,
        ceiling,
        f"ceiling ${ceiling:.3f}, enforced in code",
        ha="right",
        va="bottom",
        fontsize=9,
        color=TEXT,
    )
    ax.set_ylim(0, ceiling * 1.12)
    ax.set_xlim(-0.7, len(costs) - 0.3)
    ax.set_xticks(range(len(costs)), labels, fontsize=7, color=TEXT_2, rotation=90)
    places = 3 if ceiling >= 0.01 else 4
    ax.yaxis.set_major_formatter(lambda v, _: f"${v:.{places}f}")
    ax.tick_params(axis="y", labelsize=8, colors=TEXT_2, length=0)
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.set_title(title, loc="left", fontsize=11, color=TEXT, fontweight="bold", pad=18)
    ax.text(0, 1.02, note, transform=ax.transAxes, fontsize=8.5, color=TEXT_2, va="bottom")


def draw(run_file: Path, ceiling_file: Path, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    matplotlib.rcParams["text.parse_math"] = False  # dollar signs are dollars here
    from matplotlib import pyplot as plt
    from matplotlib.patches import Patch

    from casefile.contracts import BudgetLimits

    assert BudgetLimits().max_usd == DEFAULT_MAX_USD
    run, capped = json.loads(run_file.read_text()), json.loads(ceiling_file.read_text())
    top_ceiling = run.get("max_usd") or DEFAULT_MAX_USD
    low_ceiling = capped["max_usd"]
    costs = [s["usd"] for s in run["scores"]]
    capped_costs = [s["usd"] for s in capped["scores"]]
    budget_halts = sum(s["halt_reason"] == "usd_budget" for s in capped["scores"])
    if max(capped_costs) > low_ceiling:
        raise SystemExit("a claim went over the ceiling; the chart would be a lie")

    fig, (top, bottom) = plt.subplots(2, 1, figsize=(10, 7.2), dpi=150)
    fig.patch.set_facecolor("white")
    _panel(
        top,
        run,
        top_ceiling,
        "Cost per claim, final run (30 claims, Gemini 3.5 Flash-Lite)",
        f"mean ${sum(costs) / len(costs):.4f}, highest ${max(costs):.4f}. "
        f"{run['summary']['passed']} of 30 correct.",
    )
    _panel(
        bottom,
        capped,
        low_ceiling,
        f"The same claims with the ceiling cut to ${low_ceiling:.3f}",
        f"highest ${max(capped_costs):.5f}; {budget_halts} of 30 stopped by the dollar "
        "budget before going over.",
    )
    top.legend(
        handles=[
            Patch(color=SERIES, label="one pass"),
            Patch(color=SENT_BACK, label="reviewer sent work back"),
        ],
        loc="lower right",
        bbox_to_anchor=(1, 1.0),
        ncol=2,
        frameon=False,
        fontsize=9,
        labelcolor=TEXT,
    )
    fig.text(0.01, 0.005, "claim (clm-1xxx)", fontsize=8, color=TEXT_2)
    fig.tight_layout(rect=(0, 0.01, 1, 0.97), h_pad=2.5)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, facecolor="white")
    print(f"wrote {out}")


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit(__doc__.splitlines()[2].strip())
    draw(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))


if __name__ == "__main__":
    main()
