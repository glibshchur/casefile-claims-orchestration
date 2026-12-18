"""Shared building blocks for every contract.

Two settings carry most of the weight:

- ``extra="forbid"``: an object with a field the contract doesn't name is rejected. A model
  cannot smuggle a free-text memo to the next agent in an extra key.
- ``frozen=True``: once an object is handed off, nobody downstream can edit it in place.
  A change is a new object, which is what makes every step a snapshot.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


# Lowercase ids such as "doc-fnol-0142" or "pol-77310". One shape everywhere, so an
# evidence reference can be checked against the set of ids that actually exist.
Identifier = Annotated[
    str,
    StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$"),
]

# Money that is owed or paid is an integer number of US cents. Floats cannot represent
# 0.10 exactly, and a payout must add up to the cent. (Model *cost* is a measurement,
# not money owed, so it is a float in USD; see state.Usage.)
Cents = Annotated[int, Field(ge=0, le=100_000_000, description="Amount in US cents")]

# Human-readable text is allowed, but bounded. A cap keeps one agent from passing a
# page of prose forward, and keeps the next agent's prompt size predictable.
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=300)]
LongText = Annotated[str, StringConstraints(min_length=1, max_length=600)]
