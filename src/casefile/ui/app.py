"""The review UI: the queue of claims at the human gate, and one claim's page.

Server-rendered HTML, no JavaScript. The pages are a view of the snapshot store: they read
it and, so far, never write to it (step 10). Deciding arrives in step 11, through the same
``decide_run`` and ``settle_run`` the command line uses, so the gate's checks live in one
place.

Claim documents are written by claimants, so they're untrusted. Templates are rendered with
autoescaping on: a document that contains HTML shows as text, it never runs.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from casefile.store import SnapshotStore, UnknownRun
from casefile.ui.views import action_label, build_queue, claim_view, money

HERE = Path(__file__).parent


def _templates() -> Jinja2Templates:
    env = Environment(
        loader=FileSystemLoader(HERE / "templates"),
        autoescape=True,  # every value is escaped, whatever the file extension
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["money"] = money
    env.filters["action"] = action_label
    return Jinja2Templates(env=env)


def create_app(
    store: SnapshotStore,
    *,
    run_ids: Iterable[str] | None = None,
    scope: str | None = None,
) -> FastAPI:
    """A review app over ``store``.

    ``run_ids`` limits the queue to those runs (one eval's results file); ``scope`` is how
    the page names that choice. Without them, the queue shows each claim's newest run.
    """
    app = FastAPI(title="Casefile review", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = _templates()
    chosen = list(run_ids) if run_ids is not None else None

    @app.get("/", response_class=HTMLResponse)
    def queue(request: Request):
        return templates.TemplateResponse(
            request, "queue.html", {"queue": build_queue(store, chosen), "scope": scope}
        )

    @app.get("/claims/{run_id}", response_class=HTMLResponse)
    def claim(request: Request, run_id: str):
        try:
            view = claim_view(store, run_id)
        except UnknownRun:
            raise HTTPException(status_code=404, detail=f"No run {run_id}") from None
        return templates.TemplateResponse(request, "claim.html", {"c": view})

    return app
