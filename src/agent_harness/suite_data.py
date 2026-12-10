"""Where the suite data lives: inside the package, so it ships in the wheel (amendment A18).

``SUITE_DIR`` holds the tasks, policies, freeze log and attack suite. It is found relative to the
imported package, so a checkout and an installed wheel resolve it the same way, whatever the
working directory. It is the only copy of these files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

SUITE_DIR: Final = Path(__file__).resolve().parent / "data" / "suite"
