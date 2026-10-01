"""Bound Windows rename retries without changing bundle publication semantics."""
from __future__ import annotations

import os
from pathlib import Path
import time

_IS_WINDOWS = os.name == "nt"


def rename_bundle(source: Path, destination: Path) -> None:
    # A short-lived directory handle can deny rename after all our files close.
    # Persistent access errors still fail; do not copy a partly published bundle.
    delays = (0.05, 0.1, 0.2)
    for attempt in range(len(delays)+1):
        try:
            source.rename(destination)
            return
        except OSError as error:
            if (not _IS_WINDOWS or getattr(error, "winerror", None) not in (5, 32)
                    or attempt == len(delays)):
                raise
            time.sleep(delays[attempt])
