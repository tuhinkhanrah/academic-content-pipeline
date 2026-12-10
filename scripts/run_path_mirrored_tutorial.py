#!/usr/bin/env python3
"""Generate tutorials in per-source folders while mirroring the source directory tree.

Example:
    python scripts/run_path_mirrored_tutorial.py \
        --source-root /data/chapters \
        --output-root /workspace/summaries \
        --languages english

Add --generate-pdf to also render each generated HTML tutorial as PDF.

Re-render PDFs from existing HTML files, saving each PDF beside its HTML:
    python scripts/run_path_mirrored_tutorial.py \
        --source-root /workspace/summaries \
        --render-pdf \
        --watermark-text "DRAFT" \
        --footer-text "Study resource"
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Iterable, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from academic_content_pipeline.chapter_sources import is_chapter_source


def normalize_standard(value: str) -> str:
    value = value.strip().lower()
    replacements = {
        "jee_main": "jee_main",
        "jee main": "jee_main",
        "jee-main": "jee_main",
        "jee advanced": "jee_advanced",
        "jee_advanced": "jee_advanced",
        "neet": "neet_ug",
        "neet ug": "neet_ug",
        "neet_ug": "neet_ug",
        "neet-ug": "neet_ug",
        "wbjee": "wbjee",
        "wb-jee": "wbjee",
    }
    return replacements.get(value, re.sub(r"[^a-z0-9]+", "_", value).strip("_"))


def infer_metadata_from_path(input_path: Path) -> tuple[str, List[str]]:
    """Infer exam standard and year tags from the input's relative path."""
    path_parts = [part for part in input_path.parts if part not in (".", "")]
    path_text = input_path.as_posix().lower()
    standard_aliases = {
        "jee_main": ("jee main", "jee-main", "jee_main"),
        "jee_advanced": ("jee advanced", "jee_advanced"),
        "neet_ug": ("neet", "neet ug", "neet_ug", "neet-ug"),
        "wbjee": ("wbjee", "wb-jee", "wb_jee"),
    }

    standard = "general"
    for canonical, aliases in standard_aliases.items():
        if any(alias in path_text for alias in aliases):
            standard = canonical
            break

    if standard == "general":
        for part in path_parts:
            normalized = normalize_standard(part)
            if normalized not in {"", "general"} and any(
                token in part.lower() for token in ("neet", "jee", "wbjee")
            ):
                standard = normalized
                break

    years = list(dict.fromkeys(re.findall(r"(?<!\d)\d{4}(?!\d)", input_path.as_posix())))
    return standard, [f"year:{year}" for year in years]


def iter_source_files(source_root: Path) -> Iterable[Path]:
    for path in sorted(source_root.rglob("*")):
        if is_chapter_source(path):
            yield path


def iter_html_files(source_root: Path) -> Iterable[Path]:
    for path in sorted(source_root.rglob("*")):
        if path.is_file() and path.suffix.lower() == ".html":
            yield path


def build_output_dir(source_root: Path, input_path: Path, output_root: Path) -> Path:
    return output_root / input_path.relative_to(source_root).parent


def language_tokens(languages: str) -> List[str]:
    tokens = [
        re.sub(r"[^a-z0-9]+", "_", item.strip().lower()).strip("_")
        for item in languages.split(",")
    ]
    return list(dict.fromkeys(token for token in tokens if token)) or ["english"]


def output_prefix(input_path: Path, standard: str, languages: str) -> str:
    parts = [re.sub(r"[^a-zA-Z0-9._-]+", "_", input_path.stem).strip("._-") or "output"]
    standard_token = re.sub(r"[^a-z0-9]+", "_", standard.strip().lower()).strip("_")
    if standard_token and standard_token not in {"general", "mock_exam"}:
        parts.append(standard_token)
    parts.extend(language_tokens(languages))
    return "_".join(parts)


def find_existing_tutorial(
    output_dir: Path,
    prefix: str,
    extension: str = "pdf",
) -> Path | None:
    """Find a non-empty generated tutorial artifact."""
    stable_output = output_dir / f"{prefix}.{extension.lstrip('.')}"
    return (
        stable_output
        if stable_output.is_file() and stable_output.stat().st_size > 0
        else None
    )


def command_for_input(
    input_path: Path,
    output_dir: Path,
    mode: str,
    languages: str,
    standard: str,
    tags: List[str],
    model_name: str | None = None,
    ocr_model: str | None = None,
    pdf_engine: str = "html",
    page_range: List[int] | None = None,
    watermark_text: str = "",
    header_text: str = "",
    footer_text: str = "",
    bucket_name: str | None = None,
    disable_ocr_cache: bool = False,
    render_pdf: bool = False,
    generate_pdf: bool = False,
    review_tutorial: bool = False,
    fix_tutorial: bool = False,
    existing_html: Path | None = None,
    skip_html_mathjax_validation: bool = False,
    allow_prompt_changes: bool = False,
) -> List[str]:
    if render_pdf:
        command = [
            sys.executable,
            "-m",
            "academic_content_pipeline.unified_pipeline",
            mode,
            "generate-tutorial",
            "--render-pdf",
            "--input-file",
            str(input_path),
            "--pdf-engine",
            pdf_engine,
        ]
        if watermark_text:
            command.extend(["--watermark-text", watermark_text])
        if header_text:
            command.extend(["--header-text", header_text])
        if footer_text:
            command.extend(["--footer-text", footer_text])
        return command

    output_dir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "academic_content_pipeline.unified_pipeline",
        mode,
        "generate-tutorial",
        "--input-file",
        str(input_path),
        "--output-dir",
        str(output_dir),
        "--standards",
        standard,
        "--tags",
        ",".join(tags),
        "--languages",
        languages,
        "--pdf-engine",
        pdf_engine,
    ]
    if model_name:
        command.extend(["--model-name", model_name])
    if ocr_model:
        command.extend(["--ocr-model", ocr_model])
    if page_range:
        command.extend(["--page-range", str(page_range[0]), str(page_range[1])])
    if watermark_text:
        command.extend(["--watermark-text", watermark_text])
    if header_text:
        command.extend(["--header-text", header_text])
    if footer_text:
        command.extend(["--footer-text", footer_text])
    if generate_pdf:
        command.append("--generate-pdf")
    if review_tutorial:
        command.append("--review-tutorial")
    if fix_tutorial:
        command.append("--fix-tutorial")
    if skip_html_mathjax_validation:
        command.append("--skip-html-mathjax-validation")
    if existing_html is not None:
        command.extend(["--fix-existing-html", str(existing_html)])
    if allow_prompt_changes:
        command.append("--allow-prompt-changes")
    if disable_ocr_cache and input_path.suffix.lower() == ".pdf":
        command.append("--disable-ocr-cache")
    if mode == "remote":
        bucket_name = bucket_name or os.environ.get("GCS_BUCKET_NAME")
        if bucket_name:
            command.extend(["--bucket-name", bucket_name])
    return command


def execute_command(command: List[str], input_path: Path) -> int:
    environment = os.environ.copy()
    source_root = Path(__file__).resolve().parents[1]
    source_path = str(source_root / "src")
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        source_path
        if not existing_pythonpath
        else source_path + os.pathsep + existing_pythonpath
    )
    result = subprocess.run(command, env=environment, check=False)
    if result.returncode != 0:
        print(f"Failed for {input_path}: exit code {result.returncode}", file=sys.stderr)
    return result.returncode


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or re-render mirrored tutorials.")
    parser.add_argument("--source-root", type=Path, required=True, help="Root containing PDF/Markdown/YAML chapter sources, or HTML files with --render-pdf.")
    parser.add_argument("--output-root", type=Path, default=None, help="Root for mirrored tutorials, stored in per-source folders.")
    parser.add_argument(
        "--mode",
        choices=["context", "agent", "remote", "batch", "sequential"],
        default="context",
        help="AI communication mode.",
    )
    parser.add_argument("--languages", default="english", help="Comma-separated target languages.")
    parser.add_argument("--model-name", default=None, help="Gemini model override.")
    parser.add_argument(
        "--ocr-model",
        default=os.environ.get("MISTRAL_OCR_MODEL", "mistral-ocr-latest"),
        help="Mistral OCR model for PDF inputs.",
    )
    parser.add_argument("--pdf-engine", choices=["html", "tex"], default="html", help="PDF rendering engine.")
    parser.add_argument("--page-range", type=int, nargs=2, metavar=("START", "END"), help="Optional 1-based PDF page range.")
    parser.add_argument("--parallel-workers", type=int, default=1, help="Maximum concurrent source files; use 1 to limit OCR load.")
    parser.add_argument("--bucket-name", default=None, help="GCS bucket for remote mode.")
    parser.add_argument("--watermark-text", default="", help="Optional watermark for generated tutorials.")
    parser.add_argument("--header-text", default="", help="Optional repeating header on HTML-rendered PDFs.")
    parser.add_argument("--footer-text", default="", help="Optional repeating footer on HTML-rendered PDFs.")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without running them.")
    parser.add_argument("--force", action="store_true", help="Regenerate even if a matching tutorial already exists.")
    parser.add_argument(
        "--allow-prompt-changes",
        action="store_true",
        help="Opt in to prompt-only saved tutorial-review reuse and record mixed prompt provenance.",
    )
    parser.add_argument(
        "--generate-pdf",
        action="store_true",
        help="Render the generated tutorial to PDF; without this option, HTML is generated (HTML engine only).",
    )
    parser.add_argument(
        "--render-pdf",
        action="store_true",
        help="Re-render existing HTML files to PDFs beside them; do not generate tutorials.",
    )
    parser.add_argument(
        "--review-tutorial",
        action="store_true",
        help="Run an additional AI review of each generated draft (an extra model request).",
    )
    parser.add_argument(
        "--fix-tutorial",
        action="store_true",
        help="Agent HTML generation: review, correct findings once, and re-review before rendering.",
    )
    parser.add_argument(
        "--fix-existing-tutorial",
        action="store_true",
        help="Review and correct matching existing HTML files using their mirrored chapter sources.",
    )
    parser.add_argument(
        "--skip-html-mathjax-validation",
        action="store_true",
        help="Skip translated-text MathJax validation and automatic math repair for tutorial HTML.",
    )
    parser.add_argument("--disable-ocr-cache", action="store_true", help="Force fresh Mistral OCR for PDF inputs.")
    parser.add_argument("--verbose", action="store_true", help="Print per-file inferred metadata.")
    args = parser.parse_args(argv)

    if not args.render_pdf and args.output_root is None:
        parser.error("--output-root is required unless --render-pdf is used.")
    if args.render_pdf and args.pdf_engine != "html":
        parser.error("--render-pdf requires --pdf-engine html.")
    if args.render_pdf and args.generate_pdf:
        parser.error("--generate-pdf cannot be combined with --render-pdf.")
    if args.render_pdf and args.review_tutorial:
        parser.error("--review-tutorial cannot be combined with --render-pdf.")
    if (args.fix_tutorial or args.fix_existing_tutorial) and (
        args.render_pdf or args.mode != "agent" or args.pdf_engine != "html"
    ):
        parser.error("Tutorial correction requires agent mode and HTML, not --render-pdf.")
    if args.fix_existing_tutorial and (args.generate_pdf or args.force):
        parser.error("--fix-existing-tutorial cannot be combined with --generate-pdf or --force.")
    if args.pdf_engine == "tex" and not args.generate_pdf:
        parser.error("--pdf-engine tex requires --generate-pdf; HTML-only generation uses --pdf-engine html.")

    if args.mode == "sequential":
        args.mode = "context"
    max_workers = max(1, args.parallel_workers)
    source_root = args.source_root.resolve()
    if not source_root.is_dir():
        raise NotADirectoryError(f"Source root does not exist or is not a directory: {source_root}")
    output_root = args.output_root.resolve() if args.output_root else None
    if output_root:
        output_root.mkdir(parents=True, exist_ok=True)

    skipped_files: List[tuple[Path, Path]] = []
    jobs: List[tuple[Path, List[str]]] = []
    seen_html: set[Path] = set()
    source_files = list(iter_html_files(source_root) if args.render_pdf else iter_source_files(source_root))
    if args.render_pdf and not source_files:
        parser.error(f"No HTML files found under: {source_root}")
    for input_path in source_files:
        output_dir = input_path.parent if args.render_pdf else build_output_dir(source_root, input_path, output_root)
        standard, tags = infer_metadata_from_path(input_path)
        if args.verbose:
            print(f"{input_path.relative_to(source_root)} -> standard={standard}, tags={tags}")
        prefix = output_prefix(input_path, standard, args.languages)
        existing_tutorial = (
            find_existing_tutorial(
                output_dir / input_path.stem,
                prefix,
                extension="pdf" if args.generate_pdf else "html",
            )
            if not args.render_pdf and output_dir.exists()
            else None
        )
        if args.fix_existing_tutorial and existing_tutorial is None:
            print(f"Skipping {input_path}: matching HTML tutorial not found.")
            continue
        if args.fix_existing_tutorial:
            resolved_html = existing_tutorial.resolve()
            if resolved_html in seen_html:
                parser.error(f"Multiple sources map to the same tutorial: {resolved_html}")
            seen_html.add(resolved_html)
        if not args.fix_existing_tutorial and existing_tutorial is not None and not args.force:
            print(f"Skipping {input_path}: tutorial already exists at {existing_tutorial}")
            skipped_files.append((input_path, existing_tutorial))
            continue

        command = command_for_input(
            input_path=input_path,
            output_dir=output_dir,
            mode=args.mode,
            languages=args.languages,
            standard=standard,
            tags=tags,
            model_name=args.model_name,
            ocr_model=args.ocr_model if input_path.suffix.lower() == ".pdf" else None,
            pdf_engine=args.pdf_engine,
            page_range=args.page_range if input_path.suffix.lower() == ".pdf" else None,
            watermark_text=args.watermark_text,
            header_text=args.header_text,
            footer_text=args.footer_text,
            bucket_name=args.bucket_name,
            disable_ocr_cache=args.disable_ocr_cache,
            render_pdf=args.render_pdf,
            generate_pdf=args.generate_pdf,
            review_tutorial=args.review_tutorial,
            fix_tutorial=args.fix_tutorial,
            existing_html=existing_tutorial if args.fix_existing_tutorial else None,
            skip_html_mathjax_validation=args.skip_html_mathjax_validation,
            allow_prompt_changes=args.allow_prompt_changes,
        )
        if args.dry_run:
            print(subprocess.list2cmdline(command))
        else:
            jobs.append((input_path, command))

    if args.dry_run:
        if args.render_pdf:
            print(f"Prepared {len(source_files)} HTML file(s) for PDF rendering.")
        elif args.fix_existing_tutorial:
            print(f"Prepared {len(seen_html)} existing tutorial(s) for review and correction.")
        else:
            output_type = (
                "PDF" if args.pdf_engine == "tex"
                else "HTML/PDF" if args.generate_pdf
                else "HTML"
            )
            print(f"Prepared {len(source_files)} tutorial(s) for {output_type} generation.")
        return 0
    if not jobs:
        if args.fix_existing_tutorial:
            print("No matching existing tutorials to review and correct.")
        else:
            print(f"No tutorials to generate. Skipped {len(skipped_files)} existing tutorial file(s).")
        return 0

    failures = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_path = {
            executor.submit(execute_command, command, input_path): input_path
            for input_path, command in jobs
        }
        for future in as_completed(future_to_path):
            input_path = future_to_path[future]
            try:
                result_code = future.result()
            except OSError as exc:
                print(f"Failed for {input_path}: {exc}", file=sys.stderr)
                failures += 1
                continue
            if result_code != 0:
                failures += 1

    print(
        f"{'Rendered PDFs for' if args.render_pdf else 'Reviewed existing tutorials for' if args.fix_existing_tutorial else 'Generated tutorials for'} {len(jobs) - failures} file(s); "
        f"skipped {len(skipped_files)} existing tutorial file(s); "
        f"failed {failures} file(s)."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
