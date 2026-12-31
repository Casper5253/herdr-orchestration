"""Source checkout entry point for the packaged board."""
import runpy
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parents[2] / "hx" / "teamboard" / "collect.py"),
                   run_name="__main__")
