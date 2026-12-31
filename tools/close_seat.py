"""Source checkout entry point for the packaged close gate."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hx.close_seat import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
