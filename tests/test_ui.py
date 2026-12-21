"""The review UI: the pages (step 10), the decision buttons (step 11), a run's history (step 12).

The runs here are real graph runs on the scripted model and the in-memory store, the same
ones the gate and replay tests use. The pages must show what the stored claim says, never
change it by being looked at, and never let claimant text act as HTML. The buttons must do
exactly what the command line does, and refuse everything the command line refuses.
"""

from __future__ import annotations

import json
import re

import pytest
from fakes import send_back
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from test_graph import RECORDS, extraction, investigation
from test_runs import arrived, script_with_send_back, start

from casefile import tracing
from casefile.claims import ClaimsConflict, MemoryClaimsSystem
from casefile.contracts import ReviewIssueCode, ReviewTarget, RunStatus
from casefile.runs import decide_run
from casefile.store import MemoryStore, latest
from casefile.tracing import RunFileExporter
from casefile.ui import create_app
from casefile.ui.views import build_queue, history, pick_runs, trace_view


def nag():
    return send_back(ReviewTarget.INVESTIGATOR, ReviewIssueCode.MISSED_FINDING, "findings")


@pytest.fixture
def runs(tmp_path):
    """One claim at the gate (after a send-back), one stopped, one decided."""
    store = MemoryStore()
    _, waiting, _ = start(tmp_path, script_with_send_back(), store=store)
    _, stopped, _ = start(
        tmp_path, [extraction(), investigation(), nag(), investigation(), nag()], store=store
    )
    _, decided, _ = start(tmp_path, script_with_send_back(), store=store)
    decide_run(
        decided,
        store=store,
        seen_seq=latest(store, decided).seq,
        approver="adj-mlopez",
        approved=False,
        note="Estimate predates the loss.",
    )
    return store, {"waiting": waiting, "stopped": stopped, "decided": decided}


def client(store, **kw):
    return TestClient(create_app(store, **kw))


def section(html: str, heading: str) -> str:
    """The HTML of one queue section, from its heading to the next one."""
    start = html.index(heading)
    end = html.find("<h2>", start + 1)
    return html[start : end if end != -1 else len(html)]


# --- the queue ---------------------------------------------------------------------------


def test_the_queue_puts_each_run_in_the_section_for_how_it_ended(runs):
    store, ids = runs
    html = client(store, run_ids=ids.values()).get("/").text
    assert ids["waiting"] in section(html, "Waiting for a decision")
    assert ids["stopped"] in section(html, "Stopped before a recommendation")
    assert ids["decided"] in section(html, "Decided")
    assert ids["stopped"] not in section(html, "Waiting for a decision")


def test_a_waiting_claim_shows_its_recommendation_findings_and_send_backs(runs):
    store, ids = runs
    waiting = section(client(store, run_ids=ids.values()).get("/").text, "Waiting for a decision")
    state = latest(store, ids["waiting"]).state
    rec = state.investigation.recommendation
    assert f"PAY ${rec.payout_cents / 100:,.2f}" in waiting
    assert "1 send-back" in waiting
    for f in state.investigation.findings:
        assert f.code.value in waiting


def test_a_stopped_run_says_why_in_plain_words(runs):
    store, ids = runs
    stopped = section(client(store, run_ids=ids.values()).get("/").text, "Stopped before")
    assert "the reviewer kept sending work back" in stopped


def test_a_decided_run_shows_who_decided(runs):
    store, ids = runs
    decided = section(client(store, run_ids=ids.values()).get("/").text, "Decided")
    assert "Rejected" in decided and "adj-mlopez" in decided


def test_without_a_results_file_each_claim_shows_its_newest_run_only(tmp_path):
    store = MemoryStore()
    _, older, _ = start(tmp_path, script_with_send_back(), store=store)
    _, newer, _ = start(tmp_path, script_with_send_back(), store=store)
    html = client(store).get("/").text
    assert newer in html and older not in html
    assert "1 other stored runs not shown" in html


def test_a_results_file_picks_exactly_its_runs_even_when_newer_ones_exist(tmp_path):
    store = MemoryStore()
    _, eval_run, _ = start(tmp_path, script_with_send_back(), store=store)
    _, later, _ = start(tmp_path, script_with_send_back(), store=store)
    chosen, hidden = pick_runs(store.runs(), [eval_run])
    assert [r.run_id for r in chosen] == [eval_run] and hidden == 1
    html = client(store, run_ids=[eval_run], scope="2026-12-21-final.json").get("/").text
    assert eval_run in html and later not in html
    assert "2026-12-21-final.json" in html


# --- one claim ---------------------------------------------------------------------------


def test_the_claim_page_shows_the_stored_claim(runs):
    store, ids = runs
    html = client(store).get(f"/claims/{ids['waiting']}").text
    snap = latest(store, ids["waiting"])
    state = snap.state
    assert f"Snapshot {snap.seq}" in html
    assert "Waiting for a person to decide" in html
    assert state.investigation.recommendation.rationale in html
    for doc in state.packet.documents:
        assert f'id="ev-{doc.doc_id}"' in html
    # the figures exactly as code gave them to the investigator
    assert "Maximum payable: 184000 cents ($1,840.00)." in html
    assert "Sent back to the investigator" in html and "Approved" in html  # both reviews
    assert all(r.notes in html for r in state.reviews)  # what the reviewer checked
    assert f'name="seen" value="{snap.seq}"' in html  # the form decides on exactly this snapshot


def test_every_evidence_link_on_a_claim_page_lands_on_something_on_the_page(runs):
    store, ids = runs
    html = client(store).get(f"/claims/{ids['waiting']}").text
    targets = set(re.findall(r'href="#(ev-[^"]+)"', html))
    assert targets  # the recommendation and findings cite something
    anchors = set(re.findall(r'id="(ev-[^"]+)"', html))
    assert targets <= anchors


def test_a_stopped_claim_says_it_needs_manual_handling(runs):
    store, ids = runs
    html = client(store).get(f"/claims/{ids['stopped']}").text
    assert "Stopped: the reviewer kept sending work back. Needs manual handling." in html
    # it got as far as a recommendation, but no reviewer passed it: never shown as if it had
    assert "Recommendation, never reviewed" in html and "never reached the gate" in html
    assert "/decision" not in html


def test_a_budget_under_a_cent_is_shown_as_it_is(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back(), max_usd=0.003)
    html = client(store).get(f"/claims/{run_id}").text
    assert "of $0.003<" in html and "of $0.00<" not in html


def test_a_decided_claim_shows_the_decision_and_note(runs):
    store, ids = runs
    html = client(store).get(f"/claims/{ids['decided']}").text
    assert "Rejected" in html and "Estimate predates the loss." in html
    assert "/decision" not in html  # no form: nothing left to decide


def test_an_unknown_run_is_a_404():
    assert client(MemoryStore()).get("/claims/clm-0000-deadbeef").status_code == 404


# --- what the pages must never do ----------------------------------------------------------


def test_claimant_text_is_shown_as_text_never_run_as_html(tmp_path):
    store = MemoryStore()
    state = arrived()
    doc = state.packet.documents[0]
    hostile = doc.text + '\n<script>alert("pay me")</script><img src=x onerror=alert(1)>'
    packet = state.packet.model_copy(
        update={
            "documents": (doc.model_copy(update={"text": hostile}), *state.packet.documents[1:])
        }
    )
    from test_graph import RECORDS

    from casefile.model import ScriptedClient
    from casefile.runs import start_run

    run_id, _ = start_run(
        state.evolve(packet=packet),
        client=ScriptedClient(script_with_send_back()),
        records=RECORDS,
        store=store,
        recordings_dir=tmp_path,
    )
    html = client(store).get(f"/claims/{run_id}").text
    assert "<script>alert" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(&#34;pay me&#34;)&lt;/script&gt;" in html


def test_looking_at_the_pages_never_changes_a_claim(runs):
    store, ids = runs
    before = {i: len(store.snapshots(i)) for i in ids.values()}
    c = client(store, run_ids=ids.values())
    c.get("/")
    for run_id in ids.values():
        c.get(f"/claims/{run_id}")
    assert {i: len(store.snapshots(i)) for i in ids.values()} == before
    assert latest(store, ids["waiting"]).state.status is RunStatus.AWAITING_HUMAN


def test_the_queue_view_matches_the_page(runs):
    store, ids = runs
    queue = build_queue(store, ids.values())
    assert [r.run_id for r in queue.waiting] == [ids["waiting"]]
    assert queue.total == 3


# --- deciding (step 11) -------------------------------------------------------------------


@pytest.fixture
def gate(tmp_path):
    """One claim at the gate, an app with a claims system, and the snapshot a person read."""
    store = MemoryStore()
    _, run_id, _ = start(tmp_path, script_with_send_back(), store=store)
    claims = MemoryClaimsSystem()
    app = TestClient(create_app(store, claims=claims), follow_redirects=False)
    return store, claims, app, run_id, latest(store, run_id).seq


def decision(app, run_id, seen, choice="approve", approver="adj-mlopez", note="", **headers):
    form = {"seen": str(seen), "approver": approver, "note": note, "decision": choice}
    return app.post(f"/claims/{run_id}/decision", data=form, headers=headers)


def test_approve_records_the_decision_and_writes_the_recommendation_once(gate):
    store, claims, app, run_id, seen = gate
    reply = decision(app, run_id, seen, "approve", note="Checked the estimate.")
    assert reply.status_code == 303
    assert reply.headers["location"] == f"/claims/{run_id}?done=approved"

    state = latest(store, run_id).state
    rec = state.investigation.recommendation
    assert state.status is RunStatus.COMPLETED and state.human_decision.approved
    assert state.human_decision.approver == "adj-mlopez"
    assert [(w.action, w.payout_cents) for w in claims.writes()] == [(rec.action, rec.payout_cents)]

    page = app.get(reply.headers["location"]).text
    assert "Approved and written to the claims system." in page
    assert state.settlement.reference in page


def test_reject_records_the_decision_and_writes_nothing(gate):
    store, claims, app, run_id, seen = gate
    reply = decision(app, run_id, seen, "reject", note="Estimate predates the loss.")
    assert reply.status_code == 303
    state = latest(store, run_id).state
    assert state.status is RunStatus.COMPLETED and not state.human_decision.approved
    assert state.human_decision.note == "Estimate predates the loss."
    assert state.settlement is None and claims.writes() == []
    assert "Nothing was written to the claims system." in app.get(reply.headers["location"]).text


def test_a_form_for_an_older_snapshot_is_refused_and_changes_nothing(gate):
    store, claims, app, run_id, seen = gate
    reply = decision(app, run_id, seen - 1, "approve")
    assert reply.status_code == 409
    assert "Refused:" in reply.text and "Nothing was changed." in reply.text
    assert len(store.snapshots(run_id)) == seen + 1  # snapshots 0..seen, nothing added
    assert latest(store, run_id).state.status is RunStatus.AWAITING_HUMAN
    assert claims.writes() == []


def test_pressing_twice_or_from_two_tabs_decides_once(gate):
    store, claims, app, run_id, seen = gate
    assert decision(app, run_id, seen, "approve").status_code == 303
    second = decision(app, run_id, seen, "approve", approver="adj-other")
    assert second.status_code == 409 and "Refused:" in second.text
    assert len(claims.writes()) == 1
    assert latest(store, run_id).state.human_decision.approver == "adj-mlopez"


def test_a_button_pressed_from_another_site_is_refused(gate):
    store, claims, app, run_id, seen = gate
    hostile = decision(app, run_id, seen, "approve", origin="https://evil.example")
    assert hostile.status_code == 403
    assert latest(store, run_id).state.status is RunStatus.AWAITING_HUMAN
    assert claims.writes() == []
    same_site = decision(app, run_id, seen, "approve", origin="http://testserver")
    assert same_site.status_code == 303


def test_a_bad_approver_id_is_explained_and_the_note_is_kept(gate):
    store, claims, app, run_id, seen = gate
    reply = decision(app, run_id, seen, "approve", approver="Maria Lopez", note="Looks fine.")
    assert reply.status_code == 422
    assert "lowercase letters, digits and dashes" in reply.text
    assert "Looks fine." in reply.text  # what they typed isn't lost
    assert latest(store, run_id).state.status is RunStatus.AWAITING_HUMAN
    assert claims.writes() == []


def test_a_stopped_claim_cannot_be_approved_from_the_page(runs):
    store, ids = runs
    claims = MemoryClaimsSystem()
    app = TestClient(create_app(store, claims=claims), follow_redirects=False)
    seen = latest(store, ids["stopped"]).seq
    reply = decision(app, ids["stopped"], seen, "approve")
    assert reply.status_code == 409 and "Refused:" in reply.text
    assert claims.writes() == []
    assert latest(store, ids["stopped"]).state.status is RunStatus.HALTED


def test_without_a_claims_system_the_page_can_reject_but_not_approve(tmp_path):
    store = MemoryStore()
    _, run_id, _ = start(tmp_path, script_with_send_back(), store=store)
    seen = latest(store, run_id).seq
    app = TestClient(create_app(store), follow_redirects=False)
    assert "disabled>Approve" in app.get(f"/claims/{run_id}").text
    assert decision(app, run_id, seen, "approve").status_code == 409
    assert latest(store, run_id).state.status is RunStatus.AWAITING_HUMAN
    assert decision(app, run_id, seen, "reject").status_code == 303


class RefusingClaimsSystem(MemoryClaimsSystem):
    """A claims system that won't take the write, to see what the page says after."""

    def write(self, state, run_id):
        raise ClaimsConflict(f"{state.claim_id} is locked in the claims system")


def test_when_the_write_is_refused_the_page_says_what_did_happen(tmp_path):
    store = MemoryStore()
    _, run_id, _ = start(tmp_path, script_with_send_back(), store=store)
    seen = latest(store, run_id).seq
    app = TestClient(create_app(store, claims=RefusingClaimsSystem()), follow_redirects=False)
    reply = decision(app, run_id, seen, "approve")
    assert reply.status_code == 409
    assert "is locked in the claims system" in reply.text
    assert "Nothing was changed." not in reply.text  # the approval itself was recorded
    assert "the write to the claims system didn't finish" in reply.text


def test_an_interrupted_write_can_be_finished_from_the_page_once(gate):
    store, claims, app, run_id, seen = gate
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-mlopez", approved=True)
    page = app.get(f"/claims/{run_id}").text
    assert "Write it to the claims system" in page
    for _ in range(2):  # pressing it again is safe
        assert app.post(f"/claims/{run_id}/settle").status_code == 303
    assert len(claims.writes()) == 1
    assert latest(store, run_id).state.settlement is not None


def test_the_approver_id_is_remembered_for_the_next_claim(gate, tmp_path):
    store, claims, app, run_id, seen = gate
    _, other, _ = start(tmp_path, script_with_send_back(), store=store)
    decision(app, run_id, seen, "reject", approver="adj-mlopez")
    assert 'value="adj-mlopez"' in app.get(f"/claims/{other}").text


# --- a run's history (step 12) --------------------------------------------------------------


@pytest.fixture
def traced(tmp_path):
    """Runs started here leave real trace files in a temporary folder."""
    directory = tmp_path / "traces"
    tracing.use(SimpleSpanProcessor(RunFileExporter(directory)))
    yield directory
    tracing.use()


def history_app(store, traces_dir=None, **kw):
    app = create_app(
        store,
        claims=MemoryClaimsSystem(),
        records_for=lambda claim_id: RECORDS,
        traces_dir=traces_dir,
        **kw,
    )
    return TestClient(app, follow_redirects=False)


def test_the_history_says_what_each_snapshot_added(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    rows = history(store, run_id)
    assert [r.seq for r in rows] == [s.seq for s in store.snapshots(run_id)]
    changes = [r.change for r in rows]
    assert changes[0].startswith("Claim arrived with")
    assert changes[1] == "Routed to the extractor."
    assert any(c.startswith("Read the documents: collision on") for c in changes)
    assert "Sent back to the investigator: wrong_amount." in changes
    assert "Recommended PAY $1,840.00 (no findings)." in changes
    assert changes[-2:] == [
        "Routed to the human gate.",
        "Parked at the gate for a person to decide.",
    ]
    assert [r.actor for r in rows if r.actor == "reviewer"] == ["reviewer", "reviewer"]
    assert sum(r.step_usd for r in rows) == pytest.approx(latest(store, run_id).state.usage.usd)


def test_the_person_and_the_claims_system_appear_in_the_history(gate):
    store, claims, app, run_id, seen = gate
    decision(app, run_id, seen, "approve")
    rows = history(store, run_id)
    assert [r.actor for r in rows[-2:]] == ["person", "claims system"]
    assert rows[-2].change == "Approved by adj-mlopez."
    assert rows[-1].change.startswith("Written to the claims system as ")
    assert not rows[-1].replayable and not rows[-2].replayable


def test_replay_from_the_page_ends_where_the_stored_run_ended_and_saves_nothing(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    before = len(store.snapshots(run_id))
    app = history_app(store)
    page = app.get(f"/claims/{run_id}/history?replay_from=0").text
    assert "Identical final state." in page
    assert "Replayed from snapshot 0 without calling the model." in page
    middle = next(r.seq for r in history(store, run_id) if r.actor == "reviewer")
    assert (
        "Identical final state." in app.get(f"/claims/{run_id}/history?replay_from={middle}").text
    )
    assert len(store.snapshots(run_id)) == before


def test_a_replay_that_cannot_run_is_explained_not_crashed(gate):
    store, claims, _, run_id, seen = gate
    decide_run(run_id, store=store, seen_seq=seen, approver="adj-mlopez", approved=False)
    after_decision = latest(store, run_id).seq
    page = history_app(store).get(f"/claims/{run_id}/history?replay_from={after_decision}")
    assert page.status_code == 200
    assert (
        "The replay couldn&#39;t run: snapshot" in page.text
        and "after the human decision" in page.text
    )


def test_without_the_systems_of_record_there_is_no_replay_button(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    page = TestClient(create_app(store)).get(f"/claims/{run_id}/history").text
    assert "Replay the whole run" not in page and "Replay from here" not in page
    assert "started without the systems of record" in page


def test_an_old_snapshot_is_shown_as_history_and_cannot_be_decided(tmp_path):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    app = TestClient(create_app(store, claims=MemoryClaimsSystem()))
    last = latest(store, run_id).seq
    old = app.get(f"/claims/{run_id}?seq=3").text
    assert (
        f"You're looking at snapshot 3, from the run's history. The claim is now at snapshot {last}"
        in old
    )
    assert "/decision" not in old
    assert f'name="seen" value="{last}"' in app.get(f"/claims/{run_id}").text
    assert app.get(f"/claims/{run_id}?seq=99").status_code == 404


def test_the_trace_is_read_from_its_file_and_matches_the_snapshots(tmp_path, traced):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    tracing.flush()
    page = history_app(store, traced).get(f"/claims/{run_id}/history").text
    view = trace_view(
        traced / f"{run_id}.jsonl", tuple(n.value for n in latest(store, run_id).state.path)
    )
    assert view is not None and view.path_matches
    assert [t.node for t in view.steps] == [n.value for n in latest(store, run_id).state.path]
    assert sum(len(t.model_calls) for t in view.steps) == 5  # the five scripted answers
    assert "Matches" in page and view.trace_id in page
    assert "Open in Jaeger" not in page  # no Jaeger address: no link that would 404


def test_a_trace_that_disagrees_with_the_snapshots_says_so(tmp_path, traced):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    tracing.flush()
    trace_file = traced / f"{run_id}.jsonl"
    lines = [json.loads(line) for line in trace_file.read_text().splitlines()]
    for span in lines:  # rename the reviewer's spans: the trace now tells a different story
        if span["name"] == "reviewer":
            span["name"] = "investigator"
    trace_file.write_text("\n".join(json.dumps(s) for s in lines))
    page = history_app(store, traced).get(f"/claims/{run_id}/history").text
    assert "Differs" in page


def test_the_jaeger_link_appears_only_when_given_an_address(tmp_path, traced):
    store, run_id, _ = start(tmp_path, script_with_send_back())
    tracing.flush()
    page = (
        history_app(store, traced, jaeger_url="http://localhost:16686")
        .get(f"/claims/{run_id}/history")
        .text
    )
    view = trace_view(traced / f"{run_id}.jsonl", ())
    assert f'href="http://localhost:16686/trace/{view.trace_id}"' in page


def test_a_typed_done_link_cannot_claim_a_decision_that_never_happened(gate):
    store, claims, app, run_id, seen = gate
    for done in ("approved", "rejected", "settled"):
        page = app.get(f"/claims/{run_id}?done={done}").text
        assert 'class="banner ok"' not in page  # nobody has decided yet
    decision(app, run_id, seen, "reject")
    assert "Rejected. Nothing was written" in app.get(f"/claims/{run_id}?done=rejected").text
    assert 'class="banner ok"' not in app.get(f"/claims/{run_id}?done=approved").text
