"""Serve the review UI on this machine: ``uv run python -m casefile.ui [--results FILE]``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="The Casefile review UI")
    parser.add_argument("--results", type=Path, help="show only the runs of this eval")
    # Local by default: there's no login, so it shouldn't be reachable from the network.
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    import uvicorn

    from casefile.runs import _open_store
    from casefile.ui import create_app

    run_ids = scope = None
    if args.results:
        run_ids = list(json.loads(args.results.read_text())["runs"].values())
        scope = args.results.name
    app = create_app(_open_store(), run_ids=run_ids, scope=scope)
    print(f"Casefile review UI: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
