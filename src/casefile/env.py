"""Read ``.env`` into the environment, without a dependency for ten lines of work.

Only ``KEY=value`` lines; blank lines and ``#`` comments are skipped. Variables already set in
the real environment win, so CI or a shell export can always override the file.
"""

from __future__ import annotations

import os
from pathlib import Path


def load_env(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))
