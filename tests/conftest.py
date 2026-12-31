import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "plugin"):
    if str(path) not in sys.path:
        sys.path.append(str(path))
