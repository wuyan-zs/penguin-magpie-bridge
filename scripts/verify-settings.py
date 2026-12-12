from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from settings_store import load_settings


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify-settings.py <settings path>")
    settings = load_settings(Path(sys.argv[1]))
    print("Existing DPAPI configuration validated. Accounts:", len(settings["accounts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
