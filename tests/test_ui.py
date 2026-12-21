"""The review UI (step 10): read-only pages over the snapshot store.

The runs here are real graph runs on the scripted model and the in-memory store, the same
ones the gate and replay tests use. The pages must show what the stored claim says, never
change it, and never let claimant text act as HTML.
"""

from __future__ import annotations

import re

import pytest
from fakes import send_back
from fastapi.testclient import TestClient
from test_graph import extraction, investigation
from test_runs import arrived, script_with_send_back, start

from casefile.contracts import ReviewIssueCode, ReviewTarget, RunStatus
from casefile.runs import decide_run
from casefile.store import MemoryStore, latest
from casefile.ui import create_app
from casefile.ui.views import build_queue, pick_runs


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
    assert f"--seen {snap.seq}" in html  # the command to decide on exactly this snapshot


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


def test_a_decided_claim_shows_the_decision_and_note(runs):
    store, ids = runs
    html = client(store).get(f"/claims/{ids['decided']}").text
    assert "Rejected" in html and "Estimate predates the loss." in html
    assert "casefile.runs decide" not in html  # nothing left to decide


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
