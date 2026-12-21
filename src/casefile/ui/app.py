"""The review UI: the queue of claims at the human gate, one claim's page, and the decision.

Server-rendered HTML, no JavaScript. The pages read the snapshot store (step 10). The two
buttons (step 11) call ``decide_and_settle`` and ``settle_run`` in ``casefile.runs``, the same
code the command line uses, so the gate's checks live in one place. This module never touches
the claims system itself: it's handed one at start-up and passes it straight back to
``casefile.runs``.

What the buttons rely on:
- **The snapshot travels in the form.** The page puts the snapshot number the person read
  into a hidden field. If the claim moved on before they pressed a button (another tab,
  another person), ``decide_run`` refuses it, and the page says so.
- **Refusals are messages.** A stale form, a claim already decided, a write the claims system
  won't take: each is shown on the claim page with nothing changed, never as a crash.
- **Post, then redirect.** A decision answers with a redirect to the claim page, so reloading
  the page can't send the decision twice.
- **Same-site only.** There's no login, so a page on another site must not be able to make
  the browser press these buttons. A request whose ``Origin`` is another site is refused.

Claim documents are written by claimants, so they're untrusted. Templates are rendered with
autoescaping on: a document that contains HTML shows as text, it never runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from pydantic import ValidationError

from casefile.agents import RecordsSource
from casefile.contracts import ClaimState
from casefile.model import ReplayMismatch
from casefile.runs import REFUSALS, decide_and_settle, replay_run, settle_run
from casefile.store import SnapshotStore, UnknownRun
from casefile.ui.views import action_label, build_queue, claim_view, history, money, trace_view

HERE = Path(__file__).parent
APPROVER_COOKIE = "casefile_approver"  # a convenience, not a login: it only pre-fills the form

DONE = {
    "approved": "Approved and written to the claims system.",
    "rejected": "Rejected. Nothing was written to the claims system.",
    "settled": "Written to the claims system.",
}


def done_message(done: str | None, state: ClaimState) -> str | None:
    """The success banner, only when the claim really is in that state.

    ``?done=`` comes from the redirect after a decision, but anyone can type it into a link:
    the banner must never say "approved and written" about a claim that wasn't.
    """
    decision, written = state.human_decision, state.settlement is not None
    really = {
        "approved": decision is not None and decision.approved and written,
        "rejected": decision is not None and not decision.approved,
        "settled": written,
    }
    return DONE[done] if done in DONE and really[done] else None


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


def _same_site(request: Request) -> bool:
    """False when the browser says the request came from a page on another site."""
    origin = request.headers.get("origin")
    if origin is None:  # not sent by every client; browsers send it on cross-site posts
        return True
    return origin == f"{request.url.scheme}://{request.url.netloc}"


def _invalid(error: ValidationError) -> str:
    fields = {str(e["loc"][-1]) for e in error.errors()}
    if "approver" in fields:
        return "Your approver id must be lowercase letters, digits and dashes, like adj-mlopez."
    if "note" in fields:
        return "The note is too long: 600 characters at most."
    return "The decision didn't pass validation, so nothing was recorded."


def create_app(
    store: SnapshotStore,
    *,
    claims: Any = None,
    run_ids: Iterable[str] | None = None,
    scope: str | None = None,
    records_for: Callable[[str], RecordsSource] | None = None,
    traces_dir: Path | None = None,
    jaeger_url: str | None = None,
) -> FastAPI:
    """A review app over ``store``.

    ``claims`` is the claims system approvals are written to, opened by ``casefile.runs``.
    Without one, the app can reject but not approve. ``run_ids`` limits the queue to those
    runs (one eval's results file); ``scope`` is how the page names that choice. Without
    them, the queue shows each claim's newest run.

    For a run's history page: ``records_for`` gives the systems of record a replay reads
    (without it, no replay button); ``traces_dir`` holds the trace files; ``jaeger_url``, when
    traces are being exported to Jaeger, adds a link to the run's trace there.
    """
    app = FastAPI(title="Casefile review", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = _templates()
    chosen = list(run_ids) if run_ids is not None else None

    def view_or_404(run_id: str, seq: int | None = None):
        try:
            return claim_view(store, run_id, seq)
        except UnknownRun:
            raise HTTPException(status_code=404, detail=f"No run {run_id}") from None
        except LookupError as missing:
            raise HTTPException(status_code=404, detail=str(missing)) from None

    def claim_page(
        request: Request, run_id: str, *, seq: int | None = None, status: int = 200, **context: Any
    ):
        context.setdefault("approver", request.cookies.get(APPROVER_COOKIE, ""))
        context.setdefault("can_approve", claims is not None)
        return templates.TemplateResponse(
            request,
            "claim.html",
            {"c": view_or_404(run_id, seq), **context},
            status_code=status,
        )

    @app.get("/", response_class=HTMLResponse)
    def queue(request: Request):
        return templates.TemplateResponse(
            request, "queue.html", {"queue": build_queue(store, chosen), "scope": scope}
        )

    @app.get("/claims/{run_id}", response_class=HTMLResponse)
    def claim(request: Request, run_id: str, done: str | None = None, seq: int | None = None):
        view = view_or_404(run_id, seq)
        return claim_page(request, run_id, seq=seq, done=done_message(done, view.state))

    @app.get("/claims/{run_id}/history", response_class=HTMLResponse)
    def run_history(request: Request, run_id: str, replay_from: int | None = None):
        """Every snapshot of a run, its trace, and a replay on request.

        A replay re-runs the claim on its recorded answers: no model call, nothing written to
        the store. It's a GET because it changes nothing, so pressing it twice is harmless.
        """
        view = view_or_404(run_id)
        replay = replay_error = None
        if replay_from is not None:
            if records_for is None:
                replay_error = "This UI was started without the systems of record: no replay."
            else:
                try:
                    replay = replay_run(
                        run_id,
                        records=records_for(view.run.claim_id),
                        store=store,
                        from_seq=replay_from,
                    )
                except (ValueError, FileNotFoundError, ReplayMismatch) as failed:
                    replay_error = f"The replay couldn't run: {failed}"
        rows = history(store, run_id)
        machine = [r for r in rows if r.replayable]
        trace = None
        if traces_dir is not None:
            stored_path = tuple(n.value for n in machine[-1].state.path)
            trace = trace_view(traces_dir / f"{run_id}.jsonl", stored_path)
        return templates.TemplateResponse(
            request,
            "history.html",
            {
                "c": view,
                "rows": rows,
                "replay": replay,
                "replay_from": replay_from,
                "replay_error": replay_error,
                "can_replay": records_for is not None,
                "trace": trace,
                "jaeger_url": jaeger_url,
            },
        )

    @app.post("/claims/{run_id}/decision", response_class=HTMLResponse)
    async def decide(request: Request, run_id: str):
        if not _same_site(request):
            raise HTTPException(status_code=403, detail="Decisions come from this site only.")
        form = await request.form()
        view_or_404(run_id)
        approver = str(form.get("approver", "")).strip()
        note = str(form.get("note", "")).strip() or None
        choice = form.get("decision")
        kept = {"approver": approver, "note": note or ""}

        def refuse(message: str, status: int):
            return claim_page(request, run_id, status=status, error=message, **kept)

        if choice not in ("approve", "reject"):
            return refuse("Choose Approve or Reject.", 422)
        try:
            seen = int(str(form.get("seen", "")))
        except ValueError:
            return refuse("The form lost track of which snapshot you read. Reload it.", 422)
        if choice == "approve" and claims is None:
            return refuse("This UI was started without a claims system, so it can't approve.", 409)
        before = len(store.snapshots(run_id))
        try:
            decide_and_settle(
                run_id,
                store=store,
                claims=claims,
                seen_seq=seen,
                approver=approver,
                approved=choice == "approve",
                note=note,
            )
        except REFUSALS as refused:
            # Say "nothing changed" only when it's true: an approval can be recorded and its
            # write refused after, and then the page shows the recorded decision.
            unchanged = len(store.snapshots(run_id)) == before
            return refuse(
                f"Refused: {refused}." + (" Nothing was changed." if unchanged else ""), 409
            )
        except ValidationError as invalid:
            return refuse(_invalid(invalid), 422)
        done = "approved" if choice == "approve" else "rejected"
        response = RedirectResponse(f"/claims/{run_id}?done={done}", status_code=303)
        response.set_cookie(APPROVER_COOKIE, approver, httponly=True, samesite="strict")
        return response

    @app.post("/claims/{run_id}/settle", response_class=HTMLResponse)
    def settle(request: Request, run_id: str):
        """Finish writing an approval whose write was interrupted. Safe to press twice."""
        if not _same_site(request):
            raise HTTPException(status_code=403, detail="Decisions come from this site only.")
        view_or_404(run_id)
        if claims is None:
            return claim_page(
                request, run_id, status=409, error="This UI was started without a claims system."
            )
        try:
            settle_run(run_id, store=store, claims=claims)
        except REFUSALS as refused:
            return claim_page(request, run_id, status=409, error=f"Refused: {refused}.")
        return RedirectResponse(f"/claims/{run_id}?done=settled", status_code=303)

    return app
