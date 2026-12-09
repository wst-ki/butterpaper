"""Allow running `python3 -m butterpaper` directly without installation."""
from __future__ import annotations

from butterpaper.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
