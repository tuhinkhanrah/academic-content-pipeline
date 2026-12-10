#!/usr/bin/env python3
"""Create a test-only syllabus chapter proposal from vault sources."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from academic_content_pipeline.syllabus_proposal import (
    CHAPTER_GRANULARITIES,
    SUBJECTS,
    SUPPORTING_BOARDS,
    create_proposal_run,
)


def parse_markdown_overrides(values: list[str]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for value in values:
        if "=" not in value:
            raise ValueError(f"Expected SOURCE_ID=PATH for --source-markdown: {value}")
        source_id, raw_path = value.split("=", 1)
        if not source_id or not raw_path or source_id in result:
            raise ValueError(f"Invalid or duplicate --source-markdown value: {value}")
        result[source_id] = Path(raw_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create an isolated, review-only syllabus chapter proposal."
    )
    parser.add_argument("--vault-root", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True, help="Target-year YAML inside the vault.")
    parser.add_argument("--exam", choices=tuple(SUPPORTING_BOARDS), required=True)
    parser.add_argument("--subject", choices=SUBJECTS, required=True)
    parser.add_argument(
        "--chapter-root",
        type=Path,
        help="Optional current chapter repository; enables comparison and split recommendations.",
    )
    parser.add_argument(
        "--chapter-granularity",
        choices=CHAPTER_GRANULARITIES,
        help="Chapter splitting preference: minimum, balanced, or maximum (default: existing behavior).",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        required=True,
        help="Organized cache/run root; must be separate from source roots and outside Git worktrees.",
    )
    parser.add_argument(
        "--source-markdown",
        action="append",
        default=[],
        metavar="SOURCE_ID=PATH",
        help="Use and cache supplied Markdown for a selected source instead of PDF OCR.",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Prepare cached source inputs and hidden prompt artifacts without an AI call.",
    )
    parser.add_argument(
        "--refresh-ocr",
        action="store_true",
        help="Ignore local OCR cache and force OCR again; Mistral still avoids duplicate PDF uploads.",
    )
    parser.add_argument("--model-name", default="gemini-flash-latest")
    parser.add_argument("--ocr-model", default=os.environ.get("MISTRAL_OCR_MODEL", "mistral-ocr-latest"))
    args = parser.parse_args(argv)

    logger = logging.getLogger("academic_content_pipeline")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    run_root = create_proposal_run(
        vault_root=args.vault_root,
        target_path=args.target,
        exam=args.exam,
        subject=args.subject,
        chapter_root=args.chapter_root,
        output_root=args.output_root,
        markdown_overrides=parse_markdown_overrides(args.source_markdown),
        prepare_only=args.prepare_only,
        refresh_ocr=args.refresh_ocr,
        chapter_granularity=args.chapter_granularity,
        model_name=args.model_name,
        ocr_model=args.ocr_model,
    )
    print(f"{'Prepared test inputs' if args.prepare_only else 'Created draft proposal'}: {run_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
