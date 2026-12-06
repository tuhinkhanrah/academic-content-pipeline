#!/usr/bin/env python3
"""Generate or reuse paper grading profiles in a mirrored OCR tree."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from academic_content_pipeline.grading_profiles import main


if __name__ == "__main__":
    raise SystemExit(main())
