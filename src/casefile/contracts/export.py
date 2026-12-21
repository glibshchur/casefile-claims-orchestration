"""Write the contracts out as JSON Schema files in ``schemas/``.

The committed files are the language-neutral version of the contracts: what a model is
asked to fill, and what another service (or reviewer) can read without Python. A test
regenerates them and fails if they differ from what's committed, so a contract can't
change without the change showing up in the diff.

    uv run python -m casefile.contracts.export
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import BaseModel

from casefile.contracts import (
    ClaimPacket,
    ClaimState,
    Extraction,
    HumanDecision,
    Investigation,
    PolicyRecord,
    PriorClaim,
    ReviewVerdict,
    Settlement,
)

SCHEMAS: dict[str, type[BaseModel]] = {
    "claim-packet": ClaimPacket,
    "policy-record": PolicyRecord,
    "prior-claim": PriorClaim,
    "extraction": Extraction,
    "investigation": Investigation,
    "review-verdict": ReviewVerdict,
    "human-decision": HumanDecision,
    "settlement": Settlement,
    "claim-state": ClaimState,
}

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "schemas"


def render(model: type[BaseModel]) -> str:
    # Keys keep field order on purpose: for a model filling the schema, order is writing order.
    return json.dumps(model.model_json_schema(), indent=2) + "\n"


def export(directory: Path = DEFAULT_DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in SCHEMAS.items():
        path = directory / f"{name}.schema.json"
        path.write_text(render(model))
        written.append(path)
    return written


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR
    for p in export(out):
        print(p)
