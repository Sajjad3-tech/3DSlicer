#!/usr/bin/env python3
"""Small helper script to inspect generated outputs after a Slicer run.

This script runs in standard Python and does not require 3D Slicer.
"""

from __future__ import annotations

import json
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    output_dir = root / "outputs" / "default_run"
    metadata_path = output_dir / "run_metadata.json"

    if not metadata_path.exists():
        print(f"No metadata file found at: {metadata_path}")
        print("Run the Slicer pipeline first.")
        return

    with metadata_path.open("r", encoding="utf-8") as f:
        metadata = json.load(f)

    print("Run summary")
    print("-----------")
    for key, value in metadata.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
