"""Talking to models: one interface, several clients, one door (``ask``) for every agent.

The Gemini adapter lives in ``casefile.model.gemini`` and is imported only by code that
really calls Gemini, so tests and replays never load the provider's SDK.
"""

from casefile.model.ask import Answer, ask
from casefile.model.cassette import RecordingClient, ReplayClient, ReplayMismatch
from casefile.model.client import (
    DEFAULT_MODEL,
    PRICES,
    Finish,
    ModelClient,
    ModelReply,
    ModelRequest,
    UnknownModel,
    price_for,
)
from casefile.model.scripted import ScriptedClient, ScriptExhausted

__all__ = [
    "DEFAULT_MODEL",
    "PRICES",
    "Answer",
    "Finish",
    "ModelClient",
    "ModelReply",
    "ModelRequest",
    "RecordingClient",
    "ReplayClient",
    "ReplayMismatch",
    "ScriptExhausted",
    "ScriptedClient",
    "UnknownModel",
    "ask",
    "price_for",
]
