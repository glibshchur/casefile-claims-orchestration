"""The specialists: what they are told (``prompts``), where trusted records come from
(``records``), and the workers that put the two together with a model (``workers``)."""

from casefile.agents.records import InMemoryRecords, RecordsSource
from casefile.agents.workers import Worker, make_workers

__all__ = ["InMemoryRecords", "RecordsSource", "Worker", "make_workers"]
