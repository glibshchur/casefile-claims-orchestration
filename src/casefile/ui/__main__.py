"""Serve the review UI on this machine: ``uv run python -m casefile.ui [--results FILE]``."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="The Casefile review UI")
    parser.add_argument("--results", type=Path, help="show only the runs of this eval")
    # Local by default: there's no login, so it shouldn't be reachable from the network.
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--jaeger-url", default="http://localhost:16686")
    args = parser.parse_args()

    import uvicorn

    from casefile.runs import open_claims_system, open_store, records_for
    from casefile.tracing import TRACES_DIR
    from casefile.tracing import configure as configure_tracing
    from casefile.ui import create_app

    run_ids = scope = None
    if args.results:
        run_ids = list(json.loads(args.results.read_text())["runs"].values())
        scope = args.results.name
    store = open_store()  # also loads .env
    configure_tracing()  # decisions and writes get spans, as on the command line
    # Link to Jaeger only when spans are being sent there: otherwise every link is a 404.
    exporting = bool(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
    app = create_app(
        store,
        claims=open_claims_system(),
        run_ids=run_ids,
        scope=scope,
        records_for=records_for,
        traces_dir=TRACES_DIR,
        jaeger_url=args.jaeger_url if exporting else None,
    )
    print(f"Casefile review UI: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
