"""支持以 `python -m pc.gui` 直接启动图形化控制台。"""

from __future__ import annotations

from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pc.gui.app import run_gui  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(run_gui())
