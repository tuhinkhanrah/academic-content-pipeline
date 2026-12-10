#!/usr/bin/env python3
"""Create standalone, AI-proposed marking profiles from mirrored OCR text."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any
from uuid import uuid4

from .ai_communicators import SingleShotBackend
from .grading_policy import discover_year_policy, load_policy, resolve_policy, validate_paper
from .prompt_sections import prompt_fragment


MAX_EVIDENCE_EXCERPTS = 5
MAX_EVIDENCE_EXCERPT_CHARS = 400
MAX_TOTAL_EVIDENCE_CHARS = 1000
DEFAULT_GRADING_PROFILE_MODEL = "gemini-3.5-flash-lite"
DEFAULT_SCHEME = "correct +1, incorrect 0, unanswered 0"
PROFILE_RESPONSE_ATTEMPTS = 4


def render_extraction_profile_prompt(profile_markdown: str) -> str:
    """Keep scoped scoring rules in the prompt, omitting all profile metadata."""
    lines = profile_markdown.splitlines()
    try:
        start = lines.index("## Scoped marking schemes") + 1
    except ValueError as exc:
        raise ValueError("Grading profile is missing scoped marking schemes.") from exc

    scheme_lines = []
    skipping_evidence = False
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if line.startswith("### Scheme "):
            skipping_evidence = False
        elif line == "- Evidence:":
            skipping_evidence = True
            continue
        if not skipping_evidence:
            scheme_lines.append(line)
    if not any(line.startswith("### Scheme ") for line in scheme_lines):
        raise ValueError("Grading profile contains no scoped marking schemes.")
    result = "\n".join(["## Scoped marking schemes", *scheme_lines]).strip()
    if "- Origin: `policy`" in result or "- Origin: `paper-policy`" in result:
        result += (
            "\nFor policy-origin schemes, emit the source question number as "
            "`source-question:NUMBER` and the source subject as `subject:NAME` "
            "using lowercase kebab-case. Do not invent either tag."
        )
    return result


def add_grading_profile_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--use-grading-profile", action="store_true",
        help="Generate/reuse the paper's Markdown grading profile and propose unreviewed XML grading from its scoped rules.",
    )
    parser.add_argument(
        "--grading-profile-model", default=DEFAULT_GRADING_PROFILE_MODEL,
        help="Independent Gemini model for grading-profile analysis (default: %(default)s).",
    )
    parser.add_argument(
        "--force-grading-profile", action="store_true",
        help="Regenerate the Markdown grading profile; requires --use-grading-profile.",
    )
    parser.add_argument(
        "--default-scheme", default=DEFAULT_SCHEME,
        help="Fallback marking rule if the whole paper has no scheme (default: %(default)s).",
    )
    parser.add_argument(
        "--grading-policy", type=Path,
        help="Reviewed YAML marking policy for this paper; requires --use-grading-profile.",
    )


INSTRUCTIONS = prompt_fragment("shared/grading/runtime_fragments.md", "profile-analysis")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _escape_non_json_backslashes(response: str) -> str:
    """Escape literal backslashes in strings without changing JSON escapes."""
    output = []
    in_string = False
    index = 0
    while index < len(response):
        char = response[index]
        if not in_string:
            output.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue
        if char == '"':
            output.append(char)
            in_string = False
            index += 1
            continue
        if char != "\\" or index + 1 == len(response):
            output.append(char)
            index += 1
            continue

        escaped = response[index + 1]
        if escaped in '"\\/':
            output.extend((char, escaped))
            index += 2
        elif escaped in "nrtbf":
            # LaTeX commands such as \times, \right and \begin are not JSON
            # escapes, although their first character can be one.
            if index + 2 < len(response) and response[index + 2].isalpha():
                output.extend(("\\\\", escaped))
            else:
                output.extend((char, escaped))
            index += 2
        elif escaped == "u" and (
            index + 5 < len(response)
            and all(value in "0123456789abcdefABCDEF" for value in response[index + 2:index + 6])
        ):
            output.extend(response[index:index + 6])
            index += 6
        else:
            output.extend(("\\\\", escaped))
            index += 2
    return "".join(output)


def parse_ai_response(response: str) -> tuple[dict[str, Any], bool]:
    try:
        return json.loads(response), False
    except json.JSONDecodeError as original_error:
        repaired_response = _escape_non_json_backslashes(response)
        if repaired_response == response:
            raise ValueError(f"AI response is not valid JSON: {original_error}") from original_error
        try:
            return json.loads(repaired_response), True
        except json.JSONDecodeError as repaired_error:
            raise ValueError(
                f"AI response is not valid JSON after escaping literal backslashes: {repaired_error}"
            ) from repaired_error


def _canonical_evidence(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\bcategory\s*-\s*(\d+)", r"category \1", text)
    text = re.sub(r"(?<!\w)\+\s*(?=\d)", " plus ", text)
    text = re.sub(r"(?<!\w)-\s*(?=\d)", " minus ", text)
    return "".join(character for character in text if character.isalnum())


def build_profile(response: str, default_scheme: str | None, markdown: str) -> dict[str, Any]:
    data, repaired_json = parse_ai_response(response)
    if not isinstance(data, dict) or set(data) != {"scheme_status", "schemes"}:
        raise ValueError("AI response must contain only scheme_status and schemes.")
    status = data["scheme_status"]
    if status not in ("found", "missing", "uncertain"):
        raise ValueError("AI response has an invalid scheme_status.")
    schemes = data["schemes"]
    if not isinstance(schemes, list):
        raise ValueError("AI response schemes must be a list.")
    if status == "missing" and schemes:
        raise ValueError("A missing paper-wide scheme must have an empty schemes list.")
    if status == "found" and not schemes:
        raise ValueError("A found paper scheme must contain at least one scoped rule.")
    result = []
    seen = set()
    for entry in schemes:
        if not isinstance(entry, dict) or set(entry) != {
            "subject", "section", "question_ranges", "scheme", "evidence"
        }:
            raise ValueError(
                "Each scheme entry must contain subject, section, question_ranges, scheme and evidence."
            )
        subject, section = entry["subject"], entry["section"]
        ranges, scheme, evidence = (
            entry["question_ranges"], entry["scheme"], entry["evidence"]
        )
        for label, value in (("subject", subject), ("section", section)):
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"Each scheme needs a nonempty {label}.")
        if not isinstance(ranges, list) or not ranges:
            raise ValueError("Each scheme needs a nonempty question_ranges list.")
        normalized_ranges = []
        for question_range in ranges:
            if not isinstance(question_range, str) or not question_range.strip():
                raise ValueError("Question ranges must be nonempty strings.")
            if question_range == "all":
                if len(ranges) != 1:
                    raise ValueError("'all' must be the only question range in a scheme entry.")
            else:
                match = re.fullmatch(r"(\d+)(?:-(\d+))?", question_range)
                if not match or (match.group(2) and int(match.group(2)) < int(match.group(1))):
                    raise ValueError(f"Invalid question range: {question_range!r}. Use 'N', 'N-M' or 'all'.")
            normalized_ranges.append(question_range)
        scope_key = (subject.casefold(), section.casefold(), tuple(normalized_ranges))
        if scope_key in seen:
            raise ValueError(f"Duplicate scheme scope: {subject}, {section}, {normalized_ranges}.")
        seen.add(scope_key)
        if scheme is not None and (not isinstance(scheme, str) or not scheme.strip()):
            raise ValueError(f"Invalid marking scheme for {subject} / {section}.")
        if evidence is not None:
            if not isinstance(evidence, list) or not evidence:
                raise ValueError(f"Evidence for {subject} / {section} must be a nonempty list of excerpts.")
            if len(evidence) > MAX_EVIDENCE_EXCERPTS:
                raise ValueError(f"Too many evidence excerpts for {subject} / {section}.")
            if any(not isinstance(excerpt, str) or not excerpt.strip() for excerpt in evidence):
                raise ValueError(f"Evidence excerpts for {subject} / {section} must be nonempty strings.")
            if any(len(excerpt) > MAX_EVIDENCE_EXCERPT_CHARS for excerpt in evidence):
                raise ValueError(
                    f"Evidence excerpt for {subject} / {section} exceeds "
                    f"{MAX_EVIDENCE_EXCERPT_CHARS} characters; quote only the relevant sentence or clause."
                )
            if sum(map(len, evidence)) > MAX_TOTAL_EVIDENCE_CHARS:
                raise ValueError(
                    f"Total evidence for {subject} / {section} exceeds "
                    f"{MAX_TOTAL_EVIDENCE_CHARS} characters; remove unrelated context."
                )
            for excerpt in evidence:
                canonical_evidence = _canonical_evidence(excerpt)
                if not canonical_evidence or canonical_evidence not in _canonical_evidence(markdown):
                    raise ValueError(
                        f"Evidence for {subject} / {section} was not found in the OCR text."
                    )
        if scheme is not None and evidence is None:
            raise ValueError(f"A sourced rule for {subject} / {section} requires evidence.")
        result.append({
            "subject": subject,
            "section": section,
            "question_ranges": normalized_ranges,
            "scheme": scheme,
            "origin": "unknown" if scheme is None else "paper",
            "evidence": evidence,
        })

    if status == "missing":
        if not default_scheme or not default_scheme.strip():
            raise ValueError("The paper has no marking scheme; supply --default-scheme explicitly.")
        result = [{
            "subject": "All",
            "section": "All questions",
            "question_ranges": ["all"],
            "scheme": default_scheme,
            "origin": "default",
            "evidence": None,
        }]
    elif status == "found" and not any(entry["origin"] == "paper" for entry in result):
        raise ValueError("A found scheme must include at least one sourced rule.")
    elif status == "uncertain" and not result:
        result = [{
            "subject": "Unspecified",
            "section": "Scheme unclear",
            "question_ranges": ["all"],
            "scheme": None,
            "origin": "unknown",
            "evidence": None,
        }]
    return {
        "scheme_status": status,
        "schemes": result,
        "response_json_repaired": repaired_json,
    }


def render_profile_markdown(
    profile: dict[str, Any],
) -> str:
    lines = ["# Grading scheme profile", "", "## Scoped marking schemes"]
    for index, entry in enumerate(profile["schemes"], start=1):
        lines.extend([
            "",
            f"### Scheme {index}: {entry['subject']} — {entry['section']}",
            f"- Questions: {', '.join(entry['question_ranges'])}",
            f"- Origin: `{entry['origin']}`",
            f"- Marking scheme: {entry['scheme'] if entry['scheme'] is not None else 'Unknown; review required.'}",
        ])
        if entry.get("defaultgrade") is not None:
            lines.append(f"- Moodle defaultgrade: {entry['defaultgrade']:g}")
        for conflict in entry.get("conflicts", []):
            action = "grading unsupported" if entry["origin"] == "unknown" else "reviewed policy applied"
            lines.append(f"- Review: {conflict}; {action}.")
        lines.append("- Evidence:")
        if entry["evidence"] is None:
            if entry["origin"] == "policy":
                lines.append("  - Reviewed policy; not present in OCR.")
            else:
                lines.append("  - Not present in OCR; default or review required.")
        else:
            for excerpt in entry["evidence"]:
                lines.extend(
                    f"  > {line}" if line else "  >"
                    for line in excerpt.splitlines()
                )
    return "\n".join(lines) + "\n"


def render_profile_metadata(
    profile: dict[str, Any],
    *,
    source_sha256: str,
    ocr_sha256: str,
    model_name: str,
    default_scheme: str | None,
    policy_path: Path | None = None,
    policy_hash: str | None = None,
    policy: dict[str, Any] | None = None,
) -> str:
    metadata = {
        "source_pdf_sha256": source_sha256,
        "ocr_markdown_sha256": ocr_sha256,
        "ai_model": model_name,
        "scheme_status": profile["scheme_status"],
        "review_status": "unreviewed",
        "ai_response_json_repaired": profile["response_json_repaired"],
    }
    if profile["scheme_status"] == "missing" and policy is None:
        metadata["applied_default_scheme"] = default_scheme
    if policy is not None:
        metadata["grading_policy"] = {
            "path": str(policy_path.resolve()),
            "sha256": policy_hash,
            "exam": policy["exam"],
            "paper": policy["paper"],
            "year": policy["year"],
            "source": policy["source"],
            "resolution": [
                {"subject": item["subject"], "section": item["section"],
                 "questions": item["question_ranges"], "origin": item["origin"],
                 "field_sources": item["field_sources"], "conflicts": item["conflicts"]}
                for item in profile["schemes"]
            ],
        }
    return json.dumps(metadata, indent=2, sort_keys=True) + "\n"


def _profile_metadata_path(profile_path: Path) -> Path:
    return profile_path.with_suffix(".meta.json")


def _write_text_atomically(path: Path, content: str) -> None:
    temporary_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary_path.write_text(content, encoding="utf-8")
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _legacy_profile_metadata(markdown: str) -> dict[str, Any]:
    fields = {
        "source_pdf_sha256": r"Source PDF SHA-256: `([a-f0-9]{64})`",
        "ocr_markdown_sha256": r"OCR Markdown SHA-256: `([a-f0-9]{64})`",
        "ai_model": r"AI model: `([^`]+)`",
        "scheme_status": r"Scheme status: `([^`]+)`",
        "review_status": r"Review status: `([^`]+)`",
        "ai_response_json_repaired": r"AI response JSON repaired: `(true|false)`",
        "applied_default_scheme": r"Applied default scheme: (.+)",
    }
    metadata: dict[str, Any] = {}
    for key, pattern in fields.items():
        match = re.search(rf"^- {pattern}$", markdown, re.MULTILINE)
        if match is not None:
            value = match.group(1)
            metadata[key] = (
                value == "true"
                if key == "ai_response_json_repaired"
                else value
            )
    manual_corrections = re.search(
        r"^- Manual corrections: (.+)$", markdown, re.MULTILINE,
    )
    if manual_corrections is not None:
        metadata["manual_corrections"] = manual_corrections.group(1)
    if "source_pdf_sha256" not in metadata or "ocr_markdown_sha256" not in metadata:
        raise ValueError("Legacy grading profile is missing source or OCR hashes.")
    metadata.setdefault("review_status", "unreviewed")
    return metadata


def _strip_legacy_profile_metadata(markdown: str) -> str:
    metadata_prefixes = (
        "- Source PDF SHA-256:",
        "- OCR Markdown SHA-256:",
        "- AI model:",
        "- Scheme status:",
        "- Review status:",
        "- AI response JSON repaired:",
        "- Applied default scheme:",
        "- Manual corrections:",
    )
    lines = []
    in_profile_header = True
    for line in markdown.splitlines():
        if line == "## Scoped marking schemes":
            in_profile_header = False
        if in_profile_header and line.startswith(metadata_prefixes):
            continue
        lines.append(line)
    return "\n".join(lines).strip() + "\n"


def create_profile(pdf: Path, source_root: Path, output_root: Path, default_scheme: str,
                   communicator: SingleShotBackend, force: bool = False) -> Path:
    paper_dir = output_root / pdf.relative_to(source_root).parent / pdf.stem
    return generate_profile(pdf, paper_dir, default_scheme, communicator, force)


def generate_profile(
    pdf: Path, paper_dir: Path, default_scheme: str | None,
    communicator: SingleShotBackend, force: bool = False,
    policy_path: Path | None = None,
) -> Path:
    markdown_path = paper_dir / "markdown" / f"{pdf.stem}.md"
    response_path = paper_dir / "grading-response.txt"
    profile_path = paper_dir / "grading-profile.md"
    if not force and (response_path.exists() or profile_path.exists()):
        raise FileExistsError(f"Grading output already exists for {pdf}; use --force to overwrite it.")
    if not markdown_path.is_file():
        raise FileNotFoundError(
            f"OCR Markdown not found at {markdown_path}. "
            f"Set --ocr-root to the mirrored output root corresponding to "
            f"--source-root, not to an individual paper folder."
        )
    markdown = markdown_path.read_text(encoding="utf-8")
    if not markdown.strip():
        raise ValueError(f"OCR text is empty: {markdown_path}")
    source_hash = sha256(pdf)
    ocr_hash = sha256(markdown_path)
    policy_hash = sha256(policy_path) if policy_path else None
    policy = load_policy(policy_path) if policy_path else None
    if policy_path is not None and sha256(policy_path) != policy_hash:
        raise ValueError(f"Grading policy changed while being read: {policy_path}")
    if policy is not None:
        validate_paper(policy, markdown)
    instructions = prompt_fragment("shared/grading/runtime_fragments.md", "profile-analysis")
    if policy is not None:
        instructions += (
            "\nFor simple scoring, format the scheme as comma-separated fields "
            "`correct N, incorrect N, unanswered N`, omitting any unstated field. "
            "Apply the stated Wrong Marks deduction convention, do not invent other "
            "signs or values, and cite the exact supporting text. "
            "For conditional or special rules preserve the full rule instead."
        )
    response = ""
    validation_error = None
    for attempt in range(PROFILE_RESPONSE_ATTEMPTS):
        if attempt:
            print(
                f"Invalid AI response for {pdf.name}: {validation_error} "
                f"Retrying ({attempt}/{PROFILE_RESPONSE_ATTEMPTS - 1}).",
                file=sys.stderr, flush=True,
            )
            instruction = (
                instructions
                + prompt_fragment("shared/grading/runtime_fragments.md", "profile-retry-error")
                + str(validation_error)
                + prompt_fragment("shared/grading/runtime_fragments.md", "profile-retry-instructions")
            )
            contents = prompt_fragment(
                "shared/grading/runtime_fragments.md",
                "profile-retry-data",
                markdown=f'{markdown}',
                response=f'{response}',
            )
        else:
            instruction = instructions
            contents = markdown
        response = communicator.generate(
            system_instruction=instruction,
            contents=contents,
            purpose=f"identify scoped marking schemes for {pdf.name} (attempt {attempt + 1})",
        )
        response_path.write_text(response, encoding="utf-8")
        if (sha256(pdf) != source_hash or sha256(markdown_path) != ocr_hash
                or (policy_path is not None and sha256(policy_path) != policy_hash)):
            raise ValueError(f"{pdf}: Source PDF or OCR text changed during the AI request. Raw response saved to {response_path}; any previous profile is unchanged.")
        try:
            profile = build_profile(response, default_scheme or ("policy" if policy else None), markdown)
            if policy is not None:
                profile = resolve_policy(profile, policy)
        except ValueError as exc:
            validation_error = exc
            if attempt == PROFILE_RESPONSE_ATTEMPTS - 1:
                raise ValueError(
                    f"{pdf}: Invalid AI response after {PROFILE_RESPONSE_ATTEMPTS} attempts: {exc} "
                    f"Raw response saved to {response_path}; any previous profile is unchanged."
                ) from exc
        else:
            break
    unknown_count = sum(entry["origin"] == "unknown" for entry in profile["schemes"])
    if unknown_count:
        print(f"Warning: {pdf.name} has {unknown_count} scope(s) with unknown marking rules; review the profile.", file=sys.stderr, flush=True)
    conflict_count = sum(
        bool(entry.get("conflicts")) and entry["origin"] != "unknown"
        for entry in profile["schemes"]
    )
    if conflict_count:
        print(
            f"Warning: {pdf.name} has {conflict_count} scope(s) where paper marks differ "
            "from or cannot be verified against the reviewed policy; policy marks applied, "
            "review required.",
            file=sys.stderr, flush=True,
        )
    profile_markdown = render_profile_markdown(profile)
    metadata_path = _profile_metadata_path(profile_path)
    _write_text_atomically(profile_path, profile_markdown)
    _write_text_atomically(
        metadata_path,
        render_profile_metadata(
            profile,
            source_sha256=source_hash,
            ocr_sha256=ocr_hash,
            model_name=communicator.model_name,
            default_scheme=default_scheme,
            policy_path=policy_path,
            policy_hash=policy_hash,
            policy=policy,
        ),
    )
    return profile_path


def ensure_profile(
    pdf: Path, paper_dir: Path, *, default_scheme: str | None = DEFAULT_SCHEME,
    model_name: str = DEFAULT_GRADING_PROFILE_MODEL, force: bool = False,
    policy_path: Path | None = None,
) -> Path:
    profile_path = paper_dir / "grading-profile.md"
    markdown_path = paper_dir / "markdown" / f"{pdf.stem}.md"
    if profile_path.exists() and not force:
        content = profile_path.read_text(encoding="utf-8")
        if "## Scoped marking schemes" not in content or "- Marking scheme:" not in content:
            raise ValueError(f"Invalid grading profile: {profile_path}; regenerate it.")
        if not markdown_path.is_file():
            raise FileNotFoundError(f"OCR Markdown not found: {markdown_path}")
        metadata_path = _profile_metadata_path(profile_path)
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid grading profile metadata: {metadata_path}"
                ) from exc
            if not isinstance(metadata, dict):
                raise ValueError(f"Invalid grading profile metadata: {metadata_path}")
            legacy_metadata = {}
            if re.search(r"^- Source PDF SHA-256:", content, re.MULTILINE):
                legacy_metadata = _legacy_profile_metadata(content)
        else:
            metadata = _legacy_profile_metadata(content)
            legacy_metadata = metadata

        source_hash = metadata.get("source_pdf_sha256")
        ocr_hash = metadata.get("ocr_markdown_sha256")
        if (
            not isinstance(source_hash, str)
            or not re.fullmatch(r"[a-f0-9]{64}", source_hash)
            or not isinstance(ocr_hash, str)
            or not re.fullmatch(r"[a-f0-9]{64}", ocr_hash)
            or source_hash != sha256(pdf)
            or ocr_hash != sha256(markdown_path)
        ):
            raise ValueError(
                f"Stale or invalid grading profile: {profile_path}. "
                "Use --force-grading-profile (standalone runner: --force) to regenerate."
            )
        for key, value in legacy_metadata.items():
            metadata.setdefault(key, value)
        cached_policy = metadata.get("grading_policy")
        if policy_path is not None:
            load_policy(policy_path)
            if not isinstance(cached_policy, dict) or cached_policy.get("sha256") != sha256(policy_path):
                raise ValueError(f"Stale grading policy for {profile_path}; regenerate the profile.")
        elif cached_policy is not None:
            raise ValueError(f"Grading profile {profile_path} requires its original policy or regeneration.")
        if not metadata_path.exists() or legacy_metadata:
            _write_text_atomically(
                metadata_path,
                json.dumps(metadata, indent=2, sort_keys=True) + "\n",
            )
        cleaned_content = _strip_legacy_profile_metadata(content)
        if cleaned_content != content:
            _write_text_atomically(profile_path, cleaned_content)
        print(f"Reusing {profile_path}", flush=True)
        return profile_path
    if not markdown_path.is_file():
        raise FileNotFoundError(f"OCR Markdown not found: {markdown_path}")
    communicator = SingleShotBackend(model_name=model_name)
    try:
        if communicator.client is None:
            raise RuntimeError("GEMINI_API_KEY must be set to create grading profiles.")
        profile_path = generate_profile(
            pdf, paper_dir, default_scheme, communicator, force=True, policy_path=policy_path,
        )
    finally:
        communicator.close()
    print(f"Created {profile_path}", flush=True)
    return profile_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True, help="Root containing the source PDFs.")
    parser.add_argument("--ocr-root", type=Path, required=True, help="Root of the mirrored OCR output.")
    parser.add_argument(
        "--default-scheme", default=DEFAULT_SCHEME,
        help="Fallback rule if the whole paper has no scheme (default: %(default)s).",
    )
    parser.add_argument("--model-name", default=DEFAULT_GRADING_PROFILE_MODEL, help="Gemini model name.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing grading outputs.")
    policy_options = parser.add_mutually_exclusive_group()
    policy_options.add_argument("--grading-policy", type=Path, help="Reviewed YAML marking policy.")
    policy_options.add_argument(
        "--discover-grading-policy", action="store_true",
        help="Discover grading-policy.yaml in each paper's year directory.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print planned profile outputs without generating them.")
    args = parser.parse_args(argv)
    default_scheme = args.default_scheme.strip() if args.default_scheme is not None else None
    if default_scheme == "":
        parser.error("--default-scheme must not be empty")
    source_root = args.source_root.resolve()
    output_root = args.ocr_root.resolve()
    if not source_root.is_dir() or not output_root.is_dir():
        parser.error("--source-root and --ocr-root must be existing directories")
    if source_root == output_root or source_root in output_root.parents or output_root in source_root.parents:
        parser.error("--source-root and --ocr-root must be separate, non-nested directories")
    pdfs = sorted(path for path in source_root.rglob("*.pdf")
                  if not path.name.startswith(("sliced_", "temp_")))
    if not pdfs:
        raise ValueError(f"No PDFs found under {source_root}.")
    if args.dry_run:
        print(f"Would process {len(pdfs)} PDF(s) from {source_root} into {output_root}")
        for pdf in pdfs:
            paper_dir = output_root / pdf.relative_to(source_root).parent / pdf.stem
            print(f"  - {pdf} -> {paper_dir / 'grading-profile.md'}")
            if args.discover_grading_policy:
                print(f"    grading policy: {discover_year_policy(pdf, source_root) or 'none'}")
        return 0

    failures = 0
    for pdf in pdfs:
        paper_dir = output_root / pdf.relative_to(source_root).parent / pdf.stem
        try:
            policy_path = (discover_year_policy(pdf, source_root)
                           if args.discover_grading_policy else args.grading_policy)
            ensure_profile(
                pdf, paper_dir, default_scheme=default_scheme,
                model_name=args.model_name, force=args.force, policy_path=policy_path,
            )
        except (ValueError, OSError, RuntimeError) as exc:
            failures += 1
            print(f"Failed {pdf}: {exc}", file=sys.stderr, flush=True)
    if failures:
        print(
            f"Grading profiles finished: {len(pdfs) - failures} succeeded/reused, "
            f"{failures} failed.",
            file=sys.stderr, flush=True,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
