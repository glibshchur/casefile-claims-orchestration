"""What the review pages show, built from stored snapshots. No HTML and no web framework here.

Everything a page displays comes from the claim state as it was saved, so the person at the
gate reads exactly what the workers read and wrote. Nothing is summarised by a model on the
way to the screen.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from casefile.agents.prompts import computed_figures
from casefile.contracts import Action, ClaimState, HaltReason, ReviewDecision, RunStatus
from casefile.store import Run, Snapshot, SnapshotStore, latest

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


def claim_view(store: SnapshotStore, run_id: str) -> ClaimView:
    """The latest snapshot of one run. Raises ``UnknownRun`` if there is no such run."""
    run = store.run(run_id)
    return ClaimView(run, latest(store, run_id))
