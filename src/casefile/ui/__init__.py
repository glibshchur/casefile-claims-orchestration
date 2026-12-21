"""A small web UI for the human gate: see what's waiting, read a claim, decide on it.

make ui                                   # each claim's newest run
make ui RESULTS=results/<eval>.json       # exactly the runs of one eval
"""

from casefile.ui.app import create_app

__all__ = ["create_app"]
