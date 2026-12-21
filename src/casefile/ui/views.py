"""What the review pages show, built from stored snapshots. No HTML and no web framework here.

Everything a page displays comes from the claim state as it was saved, so the person at the
gate reads exactly what the workers read and wrote. Nothing is summarised by a model on the
way to the screen.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from casefile.agents.prompts import computed_figures
from casefile.contracts import Action, ClaimState, HaltReason, ReviewDecision, RunStatus
from casefile.store import Run, Snapshot, SnapshotStore, UnknownRun, latest

HALT_REASONS = {
    HaltReason.MAX_STEPS: "hit the step limit",
    HaltReason.TOKEN_BUDGET: "ran out of its token budget",
    HaltReason.USD_BUDGET: "ran out of its dollar budget",
    HaltReason.REVIEW_LOOP: "the reviewer kept sending work back",
    HaltReason.INVALID_OUTPUT: "a worker's answer didn't fit its contract",
}


def money(cents: int | None) -> str:
    return "" if cents is None else f"${cents / 100:,.2f}"


def action_label(action: Action) -> str:
    return action.value.replace("_", " ").upper()


def send_backs(state: ClaimState) -> int:
    return sum(r.decision is ReviewDecision.SEND_BACK for r in state.reviews)


@dataclass(frozen=True)
class QueueRow:
    run_id: str
    seq: int
    state: ClaimState

    @property
    def claim_id(self) -> str:
        return self.state.claim_id

    @property
    def recommendation(self) -> str:
        if self.state.investigation is None:
            return ""
        rec = self.state.investigation.recommendation
        return " ".join(p for p in (action_label(rec.action), money(rec.payout_cents)) if p)

    @property
    def findings(self) -> list[str]:
        inv = self.state.investigation
        return [f.code.value for f in inv.findings] if inv else []

    @property
    def finding_badges(self) -> list[tuple[str, str]]:
        """(code, severity) of each finding, so the queue can colour them."""
        inv = self.state.investigation
        return [(f.code.value, f.severity.value) for f in inv.findings] if inv else []

    @property
    def send_backs(self) -> int:
        return send_backs(self.state)

    @property
    def why_stopped(self) -> str:
        reason = self.state.halt_reason
        return HALT_REASONS.get(reason, reason.value) if reason else ""


@dataclass
class Queue:
    waiting: list[QueueRow] = field(default_factory=list)
    stopped: list[QueueRow] = field(default_factory=list)
    decided: list[QueueRow] = field(default_factory=list)
    running: list[QueueRow] = field(default_factory=list)
    hidden_runs: int = 0  # older runs of the same claims, not shown

    @property
    def total(self) -> int:
        return len(self.waiting) + len(self.stopped) + len(self.decided) + len(self.running)


def pick_runs(runs: Iterable[Run], run_ids: Iterable[str] | None) -> tuple[list[Run], int]:
    """The runs a queue shows, and how many it leaves out.

    With ``run_ids`` (one eval's runs, from its results file), exactly those. Without, the
    newest run of each claim: the eval runs every claim many times, and a person should see
    one item per claim, not every rehearsal of it.
    """
    runs = list(runs)  # oldest first
    if run_ids is not None:
        wanted = set(run_ids)
        chosen = [r for r in runs if r.run_id in wanted]
    else:
        newest = {r.claim_id: r for r in runs}  # later runs overwrite earlier ones
        chosen = [r for r in runs if newest[r.claim_id] is r]
    return chosen, len(runs) - len(chosen)


def build_queue(store: SnapshotStore, run_ids: Iterable[str] | None = None) -> Queue:
    chosen, hidden = pick_runs(store.runs(), run_ids)
    queue = Queue(hidden_runs=hidden)
    sections = {
        RunStatus.AWAITING_HUMAN: queue.waiting,
        RunStatus.HALTED: queue.stopped,
        RunStatus.COMPLETED: queue.decided,
        RunStatus.RUNNING: queue.running,
    }
    for run in chosen:
        snap = latest(store, run.run_id)
        sections[snap.state.status].append(QueueRow(run.run_id, snap.seq, snap.state))
    for rows in sections.values():  # the claim that arrived first is dealt with first
        rows.sort(key=lambda r: (r.state.packet.received_at, r.claim_id))
    return queue


@dataclass(frozen=True)
class ClaimView:
    run: Run
    snapshot: Snapshot
    latest_seq: int

    @property
    def is_latest(self) -> bool:
        """Only the latest snapshot can be decided on; older ones are history."""
        return self.seq == self.latest_seq

    @property
    def state(self) -> ClaimState:
        return self.snapshot.state

    @property
    def seq(self) -> int:
        return self.snapshot.seq

    @property
    def status(self) -> str:
        s = self.state
        if s.status is RunStatus.HALTED:
            return f"Stopped: {HALT_REASONS.get(s.halt_reason, 'halted')}. Needs manual handling."
        return {
            RunStatus.AWAITING_HUMAN: "Waiting for a person to decide",
            RunStatus.COMPLETED: "Decided",
            RunStatus.RUNNING: "Still running",
        }[s.status]

    @property
    def figures(self) -> list[str]:
        """The facts code computed for the investigator, as it saw them."""
        if self.state.extraction is None:
            return []
        return [line.removeprefix("- ") for line in computed_figures(self.state).splitlines()]

    @property
    def send_backs(self) -> int:
        return send_backs(self.state)

    @property
    def cited(self) -> set[str]:
        """Every id the recommendation or a finding points at, to mark it in the documents."""
        inv = self.state.investigation
        if inv is None:
            return set()
        return set(inv.recommendation.evidence) | {i for f in inv.findings for i in f.evidence}

    @property
    def path(self) -> list[str]:
        return [node.value for node in self.state.path]


def claim_view(store: SnapshotStore, run_id: str, seq: int | None = None) -> ClaimView:
    """One run at snapshot ``seq``, the latest by default.

    Raises ``UnknownRun`` if there is no such run, ``LookupError`` if no such snapshot.
    """
    run = store.run(run_id)
    snaps = store.snapshots(run_id)
    if not snaps:
        raise UnknownRun(run_id)
    if seq is None:
        return ClaimView(run, snaps[-1], snaps[-1].seq)
    match = next((s for s in snaps if s.seq == seq), None)
    if match is None:
        raise LookupError(f"{run_id} has no snapshot {seq} (0 to {snaps[-1].seq})")
    return ClaimView(run, match, snaps[-1].seq)


# --- a run's history (step 12) ------------------------------------------------------------


@dataclass(frozen=True)
class HistoryRow:
    seq: int
    actor: str  # who wrote this snapshot: a node, the person, or the claims system
    change: str  # what's new in it, in words
    state: ClaimState
    step_usd: float  # what this snapshot's step cost
    replayable: bool  # the machine wrote it, so a replay can start here


def _actor(before: ClaimState | None, after: ClaimState) -> str:
    if before is None:
        return "arrived"
    if after.settlement is not None and before.settlement is None:
        return "claims system"
    if after.human_decision is not None and before.human_decision is None:
        return "person"
    return after.path[-1].value if after.path else "arrived"


def what_changed(before: ClaimState | None, after: ClaimState, routed_to: str | None) -> str:
    """One line on what a snapshot added to the one before it."""
    if before is None:
        return f"Claim arrived with {len(after.packet.documents)} documents."
    actor = _actor(before, after)
    if actor == "claims system":
        s = after.settlement
        assert s is not None
        return f"Written to the claims system as {s.reference}."
    if actor == "person":
        d = after.human_decision
        assert d is not None
        return f"{'Approved' if d.approved else 'Rejected'} by {d.approver}."
    if after.status is RunStatus.HALTED and before.status is not RunStatus.HALTED:
        return f"Stopped: {HALT_REASONS.get(after.halt_reason, 'halted')}."
    if actor == "supervisor":
        return f"Routed to the {routed_to.replace('_', ' ')}." if routed_to else "Routed."
    if actor == "extractor" and after.extraction is not None:
        x = after.extraction
        again = " again, after a send-back" if before.extraction is not None else ""
        total = money(x.estimate_total_cents) or "no estimate"
        return f"Read the documents{again}: {x.loss_type.value} on {x.incident_date}, {total}."
    if actor == "investigator" and after.investigation is not None:
        inv = after.investigation
        codes = ", ".join(f.code.value for f in inv.findings) or "no findings"
        rec = inv.recommendation
        what = " ".join(p for p in (action_label(rec.action), money(rec.payout_cents)) if p)
        return f"Recommended {what} ({codes})."
    if actor == "reviewer" and after.last_review is not None:
        r = after.last_review
        if r.decision is ReviewDecision.APPROVE:
            return "Approved the work."
        issues = ", ".join(i.code.value for i in r.issues)
        target = r.send_back_to.value if r.send_back_to else "?"
        return f"Sent back to the {target}: {issues}."
    if actor == "human_gate":
        return "Parked at the gate for a person to decide."
    return "Updated."


def history(store: SnapshotStore, run_id: str) -> list[HistoryRow]:
    snaps = store.snapshots(run_id)
    rows = []
    for i, snap in enumerate(snaps):
        before = snaps[i - 1].state if i else None
        nxt = snaps[i + 1].state if i + 1 < len(snaps) else None
        routed = (
            nxt.path[-1].value if nxt is not None and len(nxt.path) > len(snap.state.path) else None
        )
        rows.append(
            HistoryRow(
                seq=snap.seq,
                actor=_actor(before, snap.state),
                change=what_changed(before, snap.state, routed),
                state=snap.state,
                step_usd=snap.state.usage.usd - (before.usage.usd if before else 0.0),
                replayable=snap.state.human_decision is None,
            )
        )
    return rows


@dataclass(frozen=True)
class TraceStep:
    step: int
    node: str
    ms: float
    usd: float
    model_calls: list[dict]  # input/output tokens and finish reason of each call


@dataclass(frozen=True)
class TraceView:
    trace_id: str
    steps: list[TraceStep]
    path_matches: bool  # the path rebuilt from the trace alone equals the stored one
    total_ms: float


def _ms(span: dict) -> float:
    from datetime import datetime

    start, end = (
        datetime.fromisoformat(span[k].replace("Z", "+00:00")) for k in ("start_time", "end_time")
    )
    return (end - start).total_seconds() * 1000


def trace_view(trace_file: Path, stored_path: tuple[str, ...]) -> TraceView | None:
    """The run's trace, read from its file: one row per counted step, with its model calls."""
    from casefile.tracing import STEP, path_from_spans, read_trace

    if not trace_file.exists():
        return None
    spans = [
        s for s in read_trace(trace_file) if not (s.get("attributes") or {}).get("casefile.replay")
    ]
    calls: dict[str, list[dict]] = {}
    for s in spans:
        if s["name"].startswith("chat "):
            a = s["attributes"]
            calls.setdefault(s["parent_id"], []).append(
                {
                    "input": a.get("gen_ai.usage.input_tokens", 0),
                    "output": a.get("gen_ai.usage.output_tokens", 0),
                    "finish": ", ".join(a.get("gen_ai.response.finish_reasons", ())),
                    "contract": a.get("casefile.contract", ""),
                }
            )
    steps = sorted(
        (
            TraceStep(
                step=int(s["attributes"][STEP]),
                node=s["name"],
                ms=_ms(s),
                usd=float(s["attributes"].get("casefile.usd", 0.0)),
                model_calls=calls.get(s["context"]["span_id"], []),
            )
            for s in spans
            if STEP in (s.get("attributes") or {})
        ),
        key=lambda t: t.step,
    )
    try:
        traced = tuple(n.value for n in path_from_spans(spans))
    except ValueError:
        traced = ()
    roots = [s for s in spans if s["parent_id"] is None and s["name"] == "claim.run"]
    root = roots[0] if roots else (spans[0] if spans else None)
    return TraceView(
        trace_id=root["context"]["trace_id"].removeprefix("0x") if root else "",
        steps=steps,
        path_matches=traced == stored_path,
        total_ms=_ms(roots[0]) if roots else sum(t.ms for t in steps),
    )
