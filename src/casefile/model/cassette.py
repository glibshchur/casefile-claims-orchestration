"""Record real model answers once, play them back exactly later.

A model gives a slightly different answer each time, even at temperature 0. So "replay this
claim and get the same result" can't mean "ask the model again". It means: save every answer
the first time (``RecordingClient``) and serve the saved answers the second time
(``ReplayClient``), without touching the network.

The replayer is strict on purpose. Each answer is tied to the exact request it answered and the
output cap it was given. If the replayed run asks anything different, or in a different order,
or with a different budget left, that's a ``ReplayMismatch``: the run has diverged from the
recording, and pretending otherwise would make the replay test meaningless.

File format: JSON Lines. One header line (model and price, so the replay bills the same), then
one line per token count and one per answer, in the order they happened. Plain text on
purpose: a reviewer can open a recording and read what the model said.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import Path
from typing import Any

from casefile.bounds import Price
from casefile.model.client import Finish, ModelClient, ModelReply, ModelRequest

FORMAT = 1


class ReplayMismatch(RuntimeError):
    pass


class RecordingClient:
    """Passes every call to a real client and appends what happened to a file."""

    def __init__(self, inner: ModelClient, path: Path):
        self._inner = inner
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        header = {"kind": "header", "format": FORMAT, "model": inner.model, **asdict(inner.price)}
        path.write_text(json.dumps(header) + "\n")

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def price(self) -> Price:
        return self._inner.price

    def _append(self, line: dict[str, Any]) -> None:
        # Written as it happens, so a run that crashes halfway still leaves its answers behind.
        with self.path.open("a") as f:
            f.write(json.dumps(line) + "\n")

    def count_input_tokens(self, request: ModelRequest) -> int:
        n = self._inner.count_input_tokens(request)
        self._append({"kind": "count", "key": request.key(self.model), "tokens": n})
        return n

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply:
        reply = self._inner.generate(request, max_output_tokens)
        self._append(
            {
                "kind": "reply",
                "key": request.key(self.model),
                "node": request.node,
                "max_output_tokens": max_output_tokens,
                **asdict(reply),
            }
        )
        return reply


class ReplayClient:
    """Serves recorded answers in order. Never calls a model."""

    def __init__(self, path: Path):
        lines = [json.loads(s) for s in path.read_text().splitlines() if s.strip()]
        if not lines or lines[0].get("kind") != "header" or lines[0].get("format") != FORMAT:
            raise ReplayMismatch(f"{path} is not a format-{FORMAT} recording")
        header = lines[0]
        self._model = header["model"]
        self._price = Price(header["input_per_mtok"], header["output_per_mtok"])
        self._counts: dict[str, deque[int]] = defaultdict(deque)
        self._replies: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        for line in lines[1:]:
            if line["kind"] == "count":
                self._counts[line["key"]].append(line["tokens"])
            elif line["kind"] == "reply":
                self._replies[line["key"]].append(line)

    @property
    def model(self) -> str:
        return self._model

    @property
    def price(self) -> Price:
        return self._price

    @property
    def unused(self) -> int:
        """Answers recorded but never asked for. A faithful replay leaves none."""
        return sum(len(q) for q in self._replies.values())

    def count_input_tokens(self, request: ModelRequest) -> int:
        queue = self._counts[request.key(self.model)]
        if not queue:
            raise ReplayMismatch(f"no recorded token count for a {request.node!r} request")
        return queue.popleft()

    def generate(self, request: ModelRequest, max_output_tokens: int) -> ModelReply:
        queue = self._replies[request.key(self.model)]
        if not queue:
            raise ReplayMismatch(f"no recorded answer for a {request.node!r} request")
        line = queue.popleft()
        if line["max_output_tokens"] != max_output_tokens:
            raise ReplayMismatch(
                f"{request.node!r} was recorded with an output cap of "
                f"{line['max_output_tokens']}, replayed with {max_output_tokens}"
            )
        return ModelReply(
            text=line["text"],
            input_tokens=line["input_tokens"],
            output_tokens=line["output_tokens"],
            finish=Finish(line["finish"]),
        )
