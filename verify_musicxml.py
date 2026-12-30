#!/usr/bin/env python3
"""Thin entry point: python verify_musicxml.py <file> [--json].

Only the JSON summary is printed; raw XML is never written to the terminal.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf2score.verify import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
