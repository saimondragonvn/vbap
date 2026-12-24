"""Zero-terminal double-click entry point for VBAP Studio (Windows runs .pyw via pythonw.exe)."""

from __future__ import annotations

import os
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)

from gui import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
