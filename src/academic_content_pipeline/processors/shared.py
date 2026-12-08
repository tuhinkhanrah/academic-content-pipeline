"""Shared content processing."""

import json
import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import yaml

from ..ai_communicators import BaseAICommunicator, MultimodalBatch
from ..pipeline_utils import fix_and_inject_moodle_xml
from ..prompt_sections import prompt_fragment

logger = logging.getLogger("academic_content_pipeline")


def _xml_syntax_error(raw: Optional[str]) -> Optional[str]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    if not re.search(r"<(?:quiz|question)(?=[\s/>])", raw, flags=re.IGNORECASE):
        return None
    if "<quiz>" in raw and "</quiz>" not in raw:
        return "Moodle XML has an unclosed <quiz> element."
    try:
        ET.fromstring(fix_and_inject_moodle_xml(raw, {}))
    except ET.ParseError as exc:
        return str(exc)
    return None


def _question_signature(node: ET.Element) -> tuple:
    text = node.text or ""
    tail = node.tail or ""
    return (
        node.tag,
        tuple(sorted(node.attrib.items())),
        text if text.strip() else "",
        tail if tail.strip() else "",
        tuple(_question_signature(child) for child in node),
    )


def _check_preserved_questions(original: str, repaired: str) -> None:
    def question_tag_count(xml: str) -> int:
        without_data = re.sub(r"<!\[CDATA\[.*?\]\]>|<!--.*?-->", "", xml, flags=re.DOTALL)
        return len(re.findall(r"<question(?=[\s/>])", without_data, flags=re.IGNORECASE))

    original_count = question_tag_count(original)
    if original_count and question_tag_count(repaired) != original_count:
        raise ValueError("XML repair changed the number of question elements.")
    original_questions = []
    for match in re.finditer(r"<question\b[^>]*>.*?</question\s*>", original, re.DOTALL | re.IGNORECASE):
        try:
            ET.fromstring(match.group())
            question = ET.fromstring(fix_and_inject_moodle_xml(match.group(), {})).find("question")
            if question is not None:
                original_questions.append(_question_signature(question))
        except ET.ParseError:
            continue
    root = ET.fromstring(fix_and_inject_moodle_xml(repaired, {}))
    repaired_questions = iter(_question_signature(node) for node in root.iter("question"))
    for question in original_questions:
        if not any(candidate == question for candidate in repaired_questions):
            raise ValueError("XML repair changed or removed an originally parseable question.")


def _repair_malformed_xml(
    communicator: BaseAICommunicator,
    raw: str,
    error: str,
    artifact_dir: Path,
    stem: str,
) -> str:
    if artifact_dir.is_symlink():
        raise ValueError(f"Refusing to save XML repair artifacts through a symlink: {artifact_dir}")
    repair_id = uuid4().hex
    original_path = artifact_dir / f"{stem}_repair_{repair_id}_original.txt"
    repaired_path = artifact_dir / f"{stem}_repair_{repair_id}_response.txt"
    if original_path.is_symlink() or repaired_path.is_symlink():
        raise ValueError("Refusing to overwrite a symlink with an XML repair artifact.")
    write_text_atomically(original_path, raw)
    instruction = (
        prompt_fragment("shared/core/runtime_fragments.md", "xml-repair-system")
    )
    prompt = prompt_fragment(
        "shared/core/runtime_fragments.md",
        "xml-repair-request",
        error=f'{error}',
        raw=f'{raw}',
    )
    logger.warning("Attempting one AI XML syntax repair; original saved to %s.", original_path)
    repaired = communicator.generate(
        system_instruction=instruction,
        contents=MultimodalBatch(text=prompt),
        output_filename=f"{stem}_repair_{repair_id}.xml",
        purpose=f"repair malformed XML for {stem}",
    )
    if not isinstance(repaired, str):
        raise ValueError("AI returned a non-text XML repair response.")
    write_text_atomically(repaired_path, repaired)
    logger.info("Saved AI XML repair response to %s.", repaired_path)
    return repaired


def load_yaml_or_json_file(path: Path) -> Any:
    """Load a YAML or legacy JSON data file into Python objects."""
    candidate = Path(path)
    raw = candidate.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    try:
        if candidate.suffix.lower() in {".yaml", ".yml"}:
            return yaml.safe_load(raw)
        return json.loads(raw)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"Unable to parse config file: {candidate}") from exc


def resolve_output_layout(
    input_root: Optional[Path],
    file_path: Path,
    output_dir: Path,
    *,
    output_dir_is_work_dir: bool = False,
) -> tuple[Path, Path, Path, Path, Path]:
    """Resolve the mirrored final-output directory and the per-paper work folders.

    Final XML/PDF artifacts live beside the mirrored source path.
    Persistent OCR outputs live under the per-paper markdown/ and ocr/ folders.
    Temporary prompt snapshots live under a separate .tmp/prompts directory so they
    do not pollute the reusable artifact tree.
    """
    input_root = Path(input_root).resolve() if input_root is not None else None
    file_path = Path(file_path).resolve()
    output_root = Path(output_dir).resolve()

    if input_root is not None and file_path.is_relative_to(input_root):
        paper_dir = output_root / file_path.relative_to(input_root).parent
    else:
        paper_dir = output_root

    work_dir = paper_dir if output_dir_is_work_dir else paper_dir / file_path.stem
    markdown_dir = work_dir / "markdown"
    img_output_dir = work_dir / "ocr"
    temp_dir = img_output_dir / "temp_sliced"
    prompt_dir = work_dir / ".tmp" / "prompts"
    return paper_dir, markdown_dir, img_output_dir, temp_dir, prompt_dir


def find_existing_output(
    output_dir: Path,
    stem: str,
    output_format: str,
    *,
    generated_prefix: Optional[str] = None,
    include_legacy: bool = True,
) -> Optional[Path]:
    """Return an existing non-empty generated artifact for the same source file, if any."""
    if output_format == "xml":
        extension = "xml"
    else:
        extension = "pdf"

    candidates = []
    if include_legacy:
        candidates.append(output_dir / f"{stem}.{extension}")
        if extension == "pdf":
            candidates.append(output_dir / f"{stem}_extracted.pdf")
    if generated_prefix:
        candidates.append(output_dir / f"{generated_prefix}.{extension}")
    for candidate in candidates:
        if candidate.exists() and candidate.stat().st_size > 0:
            return candidate
    return None


def build_generated_output_stem(
    stem: str,
    languages: Optional[List[str]] = None,
    *,
    qualifier: Optional[str] = None,
) -> str:
    """Create a stable output stem with an optional exam/standard before languages."""
    normalized = []
    for language in languages or ["english"]:
        token = str(language).strip().lower()
        token = re.sub(r"[^a-z0-9]+", "_", token).strip("_")
        if token:
            normalized.append(token)

    if not normalized:
        normalized = ["english"]

    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(stem)).strip("._-")
    if not safe_stem:
        safe_stem = "output"

    qualifier_token = ""
    if qualifier:
        candidate = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(qualifier)).strip("._-").lower()
        if candidate in {"neet", "neet-ug", "neet_ug"}:
            candidate = "neet_ug"
        if candidate and candidate not in {"general", "mock_exam"}:
            qualifier_token = f"_{candidate}"

    language_prefix = "_".join(dict.fromkeys(normalized))
    return f"{safe_stem}{qualifier_token}_{language_prefix}"


def instruction_profile_with_duration(
    profile: Dict[str, Any], duration_override: Optional[int]
) -> Dict[str, Any]:
    """Keep the structured instruction profile consistent with an explicit duration."""
    if duration_override is None or not isinstance(profile.get("exam"), dict):
        return profile
    return {**profile, "exam": {**profile["exam"], "duration_minutes": duration_override}}


def build_paper_metadata(
    spec_data: Dict[str, Any],
    subjects: List[Dict[str, Any]],
    duration_override: Optional[int],
) -> Dict[str, Any]:
    """Validate paper metadata and return the normalized prompt contract."""
    duration_minutes = duration_override
    if duration_minutes is None:
        duration_minutes = spec_data.get("duration_minutes")
    if duration_minutes is not None and duration_minutes <= 0:
        raise ValueError("duration_minutes must be greater than zero")

    if not subjects and spec_data.get("total_questions") is not None:
        subjects = [
            {
                "name": spec_data.get("paper_title", "Question Set"),
                "total_questions": spec_data["total_questions"],
                "marks_per_question": spec_data.get("marks_per_question", 1),
            }
        ]

    section_totals = []
    calculated_total_marks = 0.0
    sections = spec_data.get("sections", [])
    declared_total_marks = spec_data.get("total_marks")
    if sections:
        subject_count = len(subjects)
        for section in sections:
            scoring = section.get("scoring", {})
            question_count = int(section.get("question_count", section.get("total_questions", 0)))
            marks_per_question = float(scoring.get("correct", section.get("marks_per_question", 0)))
            multiplier = subject_count if section.get("subject", "all") == "all" else 1
            section_marks = question_count * marks_per_question * multiplier
            calculated_total_marks += section_marks
            section_totals.append(
                {
                    "name": section.get("name", section.get("id", "Section")),
                    "questions": question_count * multiplier,
                    "marks_per_question": marks_per_question,
                    "section_marks": section_marks,
                    "negative_marks": scoring.get("incorrect"),
                }
            )
    else:
        for subject in subjects:
            question_count = int(subject.get("total_questions", 0))
            marks_per_question = float(
                subject.get("marks_per_question", subject.get("default_grade", 0))
            )
            section_marks = question_count * marks_per_question
            calculated_total_marks += section_marks
            section_totals.append(
                {
                    "name": subject.get("name", "Subject"),
                    "questions": question_count,
                    "marks_per_question": marks_per_question,
                    "section_marks": section_marks,
                    "negative_marks": subject.get("negative_marks", subject.get("penalty")),
                }
            )
    if declared_total_marks is not None and abs(float(declared_total_marks) - calculated_total_marks) > 1e-9:
        raise ValueError(
            f"Spec total_marks ({declared_total_marks}) does not match calculated total "
            f"({calculated_total_marks:g})"
        )

    return {
        "duration_minutes": duration_minutes,
        "total_marks": declared_total_marks if declared_total_marks is not None else calculated_total_marks,
        "instructions": [
            str(item)
            for item in spec_data.get(
                "paper_instructions", spec_data.get("instructions", [])
            )
        ],
        "header_fields": spec_data.get(
            "header_fields",
            {"candidate_name": "", "roll_number": "", "date": ""},
        ),
        "section_totals": section_totals,
    }


def write_json_atomically(path: Path, payload: Dict[str, Any]) -> None:
    """Write JSON through a temporary sibling so readers never see partial data."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def write_text_atomically(path: Path, text: str) -> None:
    """Write text through a sibling temporary file so interrupted writes are ignored."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(text, encoding="utf-8")
    temporary_path.replace(path)
