"""OpenTelemetry tracing: one span per step, one trace file per run.

What gets a span:

- ``claim.run`` / ``claim.resume`` / ``claim.replay``: one process working on one run.
- one span per node visit, named after the node (``supervisor``, ``extractor``, ...), with the
  step number, the status after it, and what it cost.
- ``chat <model>`` inside a worker: one model call, with the GenAI semantic-convention
  attributes (model, tokens, output cap, finish reason).
- ``human.decision`` and ``claims_system.write``: the gate.

Every span carries ``casefile.run_id`` and ``casefile.claim_id``. They're set once, as
baggage, when a run starts, and a span processor copies them onto every span started inside
it, so no function needs a run id passed down just for tracing.

Where spans go: ``results/traces/<run_id>.jsonl``, one span per line, appended across
processes (a crash and its resume, a decision taken the next day). ``path_from_trace`` reads
a run's node path back out of that file, which is how the ship gate's "trace showing the
exact node path" is checked: from the trace, not from logs or the database. Replays are traced
but never written to a run's file: a replay writes nothing. Spans also go to any OTLP
collector named in ``OTEL_EXPORTER_OTLP_ENDPOINT`` (``make jaeger`` starts one with a UI).

The project keeps its own ``TracerProvider`` rather than OpenTelemetry's global one, so tests
can swap where spans go without fighting the set-once global.
"""

from __future__ import annotations

import atexit
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import baggage, context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Span, StatusCode

from casefile.contracts import ClaimState, NodeName

TRACES_DIR = Path(__file__).resolve().parents[2] / "results" / "traces"

RUN_ID = "casefile.run_id"
CLAIM_ID = "casefile.claim_id"
REPLAY = "casefile.replay"
STEP = "casefile.step"
_CARRIED = (RUN_ID, CLAIM_ID, REPLAY)


class _RunAttributes(SpanProcessor):
    """Copies the run's baggage onto every span as it starts."""

    def on_start(self, span: Span, parent_context: context.Context | None = None) -> None:
        for key in _CARRIED:
            value = baggage.get_baggage(key, parent_context)
            if value is not None:
                span.set_attribute(key, str(value))


class _Router(SpanProcessor):
    """Forwards to a list of processors that can be replaced (``use``)."""

    def __init__(self) -> None:
        self.targets: list[SpanProcessor] = []

    def on_start(self, span: Span, parent_context: context.Context | None = None) -> None:
        for t in self.targets:
            t.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        for t in self.targets:
            t.on_end(span)

    def shutdown(self) -> None:
        for t in self.targets:
            t.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return all(t.force_flush(timeout_millis) for t in self.targets)


_router = _Router()
_provider = TracerProvider(resource=Resource.create({"service.name": "casefile"}))
_provider.add_span_processor(_RunAttributes())
_provider.add_span_processor(_router)
tracer = _provider.get_tracer("casefile")


def use(*processors: SpanProcessor) -> None:
    """Send spans to these processors (and only these) from now on."""
    _router.targets = list(processors)


def flush() -> None:
    _provider.force_flush()


class RunFileExporter(SpanExporter):
    """Appends each span to ``<dir>/<run_id>.jsonl``. Replays and run-less spans are skipped."""

    def __init__(self, directory: Path = TRACES_DIR):
        self.directory = directory

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        for span in spans:
            attrs = span.attributes or {}
            run_id = attrs.get(RUN_ID)
            if run_id is None or attrs.get(REPLAY) == "true":
                continue
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory / f"{run_id}.jsonl").open("a") as f:
                f.write(span.to_json(indent=None) + "\n")
        return SpanExportResult.SUCCESS


_configured = False


def configure(traces_dir: Path = TRACES_DIR) -> None:
    """For command-line runs: trace files, plus OTLP if an endpoint is configured."""
    global _configured
    if _configured:
        return
    processors: list[SpanProcessor] = [SimpleSpanProcessor(RunFileExporter(traces_dir))]
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        processors.append(BatchSpanProcessor(OTLPSpanExporter()))
    use(*processors)
    atexit.register(_provider.shutdown)
    _configured = True


@contextmanager
def run_span(name: str, run_id: str, claim_id: str, *, replay: bool = False) -> Iterator[Span]:
    """Open a run-level span; everything traced inside it carries the run's ids."""
    ctx = baggage.set_baggage(RUN_ID, run_id)
    ctx = baggage.set_baggage(CLAIM_ID, claim_id, ctx)
    if replay:
        ctx = baggage.set_baggage(REPLAY, "true", ctx)
    token = context.attach(ctx)
    try:
        with tracer.start_as_current_span(name) as span:
            yield span
    finally:
        context.detach(token)


# --- what a step's span says -------------------------------------------------------------


def record_step(span: Span, before: ClaimState, after: ClaimState) -> None:
    """Describe one node visit on its span: which step, what changed, what it cost."""
    counted = len(after.path) > len(before.path)
    span.set_attribute("casefile.counted", counted)
    if counted:
        span.set_attribute(STEP, after.usage.steps)
    span.set_attribute("casefile.status", after.status.value)
    span.set_attribute("casefile.usd", after.usage.usd - before.usage.usd)
    span.set_attribute("casefile.usd_total", after.usage.usd)
    span.set_attribute(
        "casefile.tokens",
        after.usage.input_tokens
        + after.usage.output_tokens
        - before.usage.input_tokens
        - before.usage.output_tokens,
    )
    if after.last_review is not None and after.reviews != before.reviews:
        verdict = after.last_review
        span.set_attribute("casefile.review.decision", verdict.decision.value)
        if verdict.send_back_to is not None:
            span.set_attribute("casefile.review.send_back_to", verdict.send_back_to.value)
            span.set_attribute("casefile.review.issues", [i.code.value for i in verdict.issues])
    if after.investigation is not None and after.investigation != before.investigation:
        rec = after.investigation.recommendation
        span.set_attribute("casefile.recommendation.action", rec.action.value)
        if rec.payout_cents is not None:
            span.set_attribute("casefile.recommendation.payout_cents", rec.payout_cents)
        span.set_attribute(
            "casefile.findings", [f.code.value for f in after.investigation.findings]
        )
    if after.halt_reason is not None and before.halt_reason is None:
        span.set_attribute("casefile.halt_reason", after.halt_reason.value)
        span.set_status(StatusCode.ERROR, f"claim halted: {after.halt_reason.value}")


def record_outcome(span: Span, final: ClaimState) -> None:
    span.set_attribute("casefile.status", final.status.value)
    span.set_attribute("casefile.steps", final.usage.steps)
    span.set_attribute("casefile.usd_total", final.usage.usd)
    span.set_attribute("casefile.path", [n.value for n in final.path])
    if final.halt_reason is not None:
        span.set_attribute("casefile.halt_reason", final.halt_reason.value)


# --- reading a trace back ----------------------------------------------------------------


def read_trace(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def path_from_spans(spans: list[dict]) -> tuple[NodeName, ...]:
    """The node path, rebuilt only from spans: every counted step, in step order."""
    steps: dict[int, str] = {}
    for span in spans:
        attrs = span.get("attributes") or {}
        if STEP not in attrs:
            continue
        step = int(attrs[STEP])
        if step in steps:
            raise ValueError(
                f"step {step} appears twice in the trace ({steps[step]}, {span['name']})"
            )
        steps[step] = span["name"]
    if sorted(steps) != list(range(1, len(steps) + 1)):
        raise ValueError(f"the trace is missing steps: has {sorted(steps)}")
    return tuple(NodeName(steps[i]) for i in sorted(steps))


def path_from_trace(path: Path) -> tuple[NodeName, ...]:
    return path_from_spans(read_trace(path))


# --- checking a results file against its traces --------------------------------------------


def check_results(results_file: Path, traces_dir: Path = TRACES_DIR) -> list[str]:
    """For every run in an eval results file, compare its graded path with its trace.

    Returns one line per run; a line starting with ``MISMATCH`` or ``MISSING`` is a failure.
    """
    result = json.loads(results_file.read_text())
    paths = {s["case_id"]: tuple(s["path"]) for s in result["scores"]}
    lines = []
    for case_id, run_id in result.get("runs", {}).items():
        trace_file = traces_dir / f"{run_id}.jsonl"
        if not trace_file.exists():
            lines.append(f"MISSING  {run_id}: no trace file")
            continue
        traced = tuple(n.value for n in path_from_trace(trace_file))
        ok = traced == paths[case_id]
        label = "ok      " if ok else "MISMATCH"
        lines.append(f"{label} {run_id}: {len(traced)} steps, {' > '.join(traced)}")
    return lines


def main() -> None:
    import sys

    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m casefile.tracing results/<date>-<system>.json")
    lines = check_results(Path(sys.argv[1]))
    print("\n".join(lines))
    bad = [line for line in lines if not line.startswith("ok")]
    print(f"{len(lines) - len(bad)} of {len(lines)} runs: trace path matches the graded path")
    if bad or not lines:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
