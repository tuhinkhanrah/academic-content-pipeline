"""Paper content processing."""

import logging
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..ai_communicators import BaseAICommunicator, MultimodalBatch
from ..mistral_ocr import MistralOCREngine
from ..assessment_grading import finalize_generated_grading, generation_grading_contract, grading_policies
from ..output_renderers import OutputRenderer
from ..reference_paper import (
    prepare_reference, prepare_reference_storage, reference_fingerprint, reference_guidance,
)
from ..resource_paths import resource_path
from ..pipeline_utils import (
    assemble_prompt_files, build_language_instructions, load_prompt_template,
    load_file_content, fix_and_inject_moodle_xml, write_prompt_snapshot,
)
from ..prompt_sections import prompt_fragment
from ..prompt_paths import canonical_prompt_path
from .shared import (
    _check_preserved_questions, _repair_malformed_xml, _xml_syntax_error,
    build_generated_output_stem, build_paper_metadata, load_yaml_or_json_file,
    instruction_profile_with_duration, write_text_atomically,
)
from .difficulty import (
    build_global_difficulty_hint,
    build_subject_difficulty_contract,
    resolve_difficulty_mix,
)
from .question_types import build_question_type_contract

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")


class PaperGenerator:
    """Synthesizes complete mock exam papers or question banks from syllabi & specs."""

    @staticmethod
    def _format_paper_metadata(metadata: Dict[str, Any]) -> str:
        """Render normalized metadata using the shared paper contract template."""
        time_allowed = (
            f"{metadata['duration_minutes']} minutes"
            if metadata["duration_minutes"] is not None
            else "Not specified"
        )
        instructions = metadata["instructions"] or [
            "Answer each question according to the instructions printed in the paper.",
            "Select the best answer for every multiple-choice question.",
        ]
        instruction_lines = "\n".join(
            f"{index}. {instruction}" for index, instruction in enumerate(instructions, 1)
        )
        marking_lines = []
        for section in metadata["section_totals"]:
            line = (
                f"- {section['name']}: {section['questions']} questions x "
                f"{section['marks_per_question']:g} marks = {section['section_marks']:g} marks"
            )
            if section["negative_marks"] is not None:
                line += f"; negative marking: {section['negative_marks']}"
            marking_lines.append(line)
        return load_prompt_template(
            PROMPTS_DIR / "shared" / "assessment" / "paper_metadata_contract.md",
            time_allowed=time_allowed,
            total_marks=f"{metadata['total_marks']:g}",
            candidate_fields=", ".join(metadata["header_fields"].keys()),
            instructions=instruction_lines,
            marking_scheme="\n".join(marking_lines),
        )

    def __init__(
        self,
        communicator: BaseAICommunicator,
        ocr_engine: Optional[MistralOCREngine] = None,
        rules_dict: Optional[Dict[str, Any]] = None,
        languages: Optional[List[str]] = None,
        standards: str = "General",
        tags: str = "",
        difficulty_mix: Optional[str] = None,
        output_format: str = "xml",
        pdf_engine: str = "html",
        sample_pdf: Optional[Path] = None,
        staging_dir: Path = Path("output"),
        exam_duration_minutes: Optional[int] = None,
        question_types_path: Path = resource_path("catalogs/question-types.yaml"),
        watermark_text: str = "",
        header_text: str = "",
        footer_text: str = "",
        reference_paper: Optional[Path] = None,
        reference_analysis_mode: str = "batched",
        reference_papers: Optional[Dict[str, Path]] = None,
        analysis_communicator: Optional[BaseAICommunicator] = None,
        repair_invalid_xml: bool = False,
        allow_prompt_changes: bool = False,
    ):
        self.communicator = communicator
        self.repair_invalid_xml = repair_invalid_xml
        self.allow_prompt_changes = bool(allow_prompt_changes)
        self.analysis_communicator = analysis_communicator or communicator
        self.ocr_engine = ocr_engine or MistralOCREngine()
        self.rules_dict = rules_dict or {}
        self._base_rules_dict = dict(self.rules_dict)
        self.languages = languages or ["english"]
        self.standards = standards
        self.tags = tags
        self.difficulty_mix = difficulty_mix
        self.output_format = output_format.lower()
        if self.repair_invalid_xml and self.output_format != "xml":
            raise ValueError("--repair-invalid-xml requires --output-format xml.")
        self.pdf_engine = pdf_engine.lower()
        self.watermark_text = watermark_text or ""
        self.header_text = header_text or ""
        self.footer_text = footer_text or ""
        self.renderer = OutputRenderer(
            self.output_format,
            self.pdf_engine,
            watermark_text=self.watermark_text,
            header_text=self.header_text,
            footer_text=self.footer_text,
        )
        if sample_pdf is not None and reference_paper is not None:
            raise ValueError("Use only one of sample_pdf and reference_paper.")
        if sample_pdf is not None:
            logger.warning("sample_pdf is deprecated; use reference_paper instead.")
        self.reference_paper = Path(reference_paper or sample_pdf) if reference_paper or sample_pdf else None
        self.reference_papers = {key: Path(path) for key, path in (reference_papers or {}).items()}
        if self.reference_paper is not None and self.reference_papers:
            raise ValueError("A shared reference cannot be combined with paper-specific references.")
        if reference_analysis_mode not in {"batched", "full"}:
            raise ValueError("Invalid reference analysis mode.")
        self.reference_analysis_mode = reference_analysis_mode
        self.reference_profile: Optional[Dict[str, Any]] = None
        self.staging_dir = Path(staging_dir)
        self.exam_duration_minutes = exam_duration_minutes
        self.question_types_path = Path(question_types_path)

    def process_spec(
        self,
        spec_path: Path,
        output_dir: Path,
        *,
        output_stem: Optional[str] = None,
        additional_prompt: str = "",
        raw_response_path: Optional[Path] = None,
        raw_response_override: Optional[str] = None,
    ) -> Path:
        """Synthesizes a full calibrated mock exam from a spec JSON or syllabus."""
        spec_path = Path(spec_path).resolve()
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        item_start = time.perf_counter()

        if not spec_path.exists():
            raise FileNotFoundError(f"Spec file not found: {spec_path}")

        spec_data = {}
        if spec_path.suffix.lower() in {".yaml", ".yml", ".json"}:
            spec_data = load_yaml_or_json_file(spec_path)
        else:
            spec_data = {
                "exam_name": spec_path.stem.upper(),
                "subjects": [{"name": spec_path.stem, "syllabus_file": str(spec_path), "total_questions": 10}],
            }

        spec_difficulty_mix = spec_data.get("difficulty_mix")
        spec_data["difficulty_mix"] = resolve_difficulty_mix(
            self.difficulty_mix,
            str(spec_difficulty_mix) if spec_difficulty_mix is not None else None,
        )
        if self.difficulty_mix is not None:
            spec_data.pop("difficulty_by_subject", None)

        exam_name = spec_data.get("exam_name", "MOCK_EXAM")
        base_output_stem = "mock_bank" if self.output_format == "xml" else "mock_paper"
        generated_stem = build_generated_output_stem(
            base_output_stem,
            self.languages,
            qualifier=(
                exam_name
                if str(exam_name).strip().lower() not in {"", "mock_exam"}
                else self.standards
            ),
        )
        generation_stem = output_stem if output_stem is not None else generated_stem
        self.rules_dict = dict(self._base_rules_dict)
        subjects = spec_data.get("subjects", [])
        metadata = build_paper_metadata(
            spec_data,
            subjects,
            self.exam_duration_minutes,
        )
        if spec_data.get("instruction_profile"):
            self.rules_dict["instruction_profile"] = instruction_profile_with_duration(
                spec_data["instruction_profile"], self.exam_duration_minutes
            )
            self.rules_dict["instruction_file"] = None
        question_type_contract = build_question_type_contract(
            spec_data,
            self.question_types_path,
            sum(int(subject.get("total_questions", 0)) for subject in subjects),
        )
        difficulty_contract = build_subject_difficulty_contract(spec_data, subjects)
        global_difficulty_hint = build_global_difficulty_hint(spec_data)

        logger.info(f"\n{'='*60}\n🎓 [GENERATE-PAPER] Exam: {exam_name} ({self.output_format.upper()})\n{'='*60}")

        markdown_dir = output_dir / "markdown"
        prompt_dir = output_dir / ".tmp" / "prompts"
        markdown_dir.mkdir(parents=True, exist_ok=True)
        prompt_dir.mkdir(parents=True, exist_ok=True)

        # 1. Aggregate syllabi
        syllabus_blocks = []
        reference_chapters: Dict[str, List[str]] = {}
        for subj in subjects:
            subj_name = subj.get("name", "Subject")
            total_qs = subj.get("total_questions", 0)
            s_file = canonical_prompt_path(subj.get("syllabus_file", ""))
            syllabus_start = time.perf_counter()

            content = ""
            if s_file.exists():
                if s_file.suffix.lower() == ".pdf":
                    ocr_result = self.ocr_engine.process_pdf(
                        s_file,
                        self.staging_dir / "syllabus" / s_file.stem,
                    )
                    content = ocr_result.full_markdown
                else:
                    content = load_file_content(s_file)
                logger.info(f"  ✓ Loaded syllabus for {subj_name} ({s_file.name})")
            elif not s_file.is_absolute() and (spec_path.parent / s_file).is_file():
                s_file = (spec_path.parent / s_file).resolve()
                if s_file.suffix.lower() == ".pdf":
                    ocr_result = self.ocr_engine.process_pdf(
                        s_file,
                        self.staging_dir / "syllabus" / s_file.stem,
                    )
                    content = ocr_result.full_markdown
                else:
                    content = load_file_content(s_file)
                logger.info(f"  ✓ Loaded syllabus for {subj_name} ({s_file.name})")
            else:
                logger.warning(f"  ⚠️ Syllabus file '{s_file}' not found.")

            syllabus_blocks.append(
                load_prompt_template(
                    PROMPTS_DIR / "commands" / "generate-paper" / "subject_scope.md",
                    subject_name=subj_name.upper(),
                    question_count=str(total_qs),
                    syllabus_content=content,
                )
            )
            reference_chapters[subj_name] = [
                match.group(1).strip()
                for match in re.finditer(r"(?m)^\s*#{1,6}\s+(.+?)\s*#*\s*$", content)
            ]
            syllabus_elapsed = time.perf_counter() - syllabus_start
            logger.info("⏱️ [GENERATE-PAPER SYLLABUS] %s completed in %.2f seconds (%.2f minutes)", s_file.name or subj_name, syllabus_elapsed, syllabus_elapsed / 60.0)

        all_syllabi_text = ("\n" + "=" * 40 + "\n").join(syllabus_blocks)
        if self.reference_paper is not None or self.reference_profile is not None:
            subject_names = [str(subject["name"]) for subject in subjects]
            if self.reference_profile is None:
                if self.reference_paper is None:
                    raise ValueError("Reference profile requires a reference paper.")
                reference_dir = prepare_reference_storage(
                    output_dir, str(exam_name), "paper", reference_fingerprint(self.reference_paper)
                )
                self.reference_profile = prepare_reference(
                    self.reference_paper, subject_names, self.analysis_communicator,
                    self.ocr_engine, reference_dir,
                    reference_dir / "reference_style_profile.json", reference_chapters,
                    analysis_mode=self.reference_analysis_mode,
                    allow_prompt_changes=self.allow_prompt_changes,
                )
            additional_prompt += reference_guidance(
                self.reference_profile, subject_names, all_syllabi_text
            )

        # 2. Assemble system prompt rules
        system_instruction = assemble_prompt_files(
            self.rules_dict,
            mode="generate-paper",
            output_format=self.output_format,
            pdf_engine=self.pdf_engine,
        )
        if self.output_format == "xml":
            if self.rules_dict.get("instruction_file") and not grading_policies(spec_data):
                raise ValueError("Verified XML generation with an instruction file requires --spec with structured scoring policies.")
            system_instruction += "\n\n" + generation_grading_contract(spec_data)

        lang_instruction, lang_tags = build_language_instructions(
            self.languages, output_format=self.output_format, pdf_engine=self.pdf_engine
        )
        all_tags = [t.strip() for t in self.tags.split(",") if t.strip()] + lang_tags

        # 3. Build turn content
        paper_header = ""
        if self.output_format == "pdf":
            paper_header = f"- Paper Title: {spec_data.get('paper_title', exam_name)}\n\n{self._format_paper_metadata(metadata)}\n\n"
        prompt_text = load_prompt_template(
            PROMPTS_DIR / "commands" / "generate-paper" / "paper_request.md",
            syllabi_text=all_syllabi_text,
            paper_header=paper_header,
            question_type_contract=question_type_contract,
            exam_name=exam_name,
            standards=self.standards,
            languages=", ".join(self.languages),
            difficulty_mix=global_difficulty_hint,
            difficulty_contract=difficulty_contract,
            global_tags=", ".join(all_tags),
            output_format=self.output_format.upper(),
            pdf_engine=self.pdf_engine.upper(),
            language_instruction=lang_instruction,
        )
        if additional_prompt.strip():
            prompt_text += "\n\n" + additional_prompt.strip()

        multimodal_batch = MultimodalBatch(text=prompt_text)

        intermediate_ext = "tex" if self.pdf_engine == "tex" else "html"
        output_artifact_name = f"{generation_stem}.{intermediate_ext if self.output_format == 'pdf' else 'xml'}"

        # 4. Dispatch to communicator
        snapshot_stem = (
            build_generated_output_stem(generation_stem, self.languages)
            if output_stem is not None
            else generation_stem
        )
        snapshot_path = prompt_dir / f"{snapshot_stem}_prompt.md"
        write_prompt_snapshot(
            snapshot_path,
            system_instruction,
            multimodal_batch,
        )

        def validate_paper_response(response: Optional[str]) -> str:
            if not isinstance(response, str) or not response.strip():
                raise ValueError(f"AI returned an empty response for spec: {spec_path}")
            if self.output_format != "xml":
                return response
            if "<quiz>" in response and "</quiz>" not in response:
                raise ValueError("Moodle XML has an unclosed <quiz> element.")
            root = ET.fromstring(fix_and_inject_moodle_xml(response, {}))
            if root.tag != "quiz" or not any(
                node.tag == "question"
                and node.get("type")
                and node.get("type") != "category"
                for node in root
            ):
                raise ValueError("Generated paper contains no questions.")
            root = finalize_generated_grading(root, spec_data, enforce_counts=True)
            return ET.tostring(root, encoding="unicode")

        raw_output = raw_response_override
        attempts = 3 if self.output_format == "xml" and raw_response_override is None else 1
        for attempt in range(1, attempts + 1):
            if raw_response_override is None:
                raw_output = self.communicator.generate(
                    system_instruction=system_instruction,
                    contents=multimodal_batch,
                    output_filename=output_artifact_name,
                    prompt_snapshot_path=snapshot_path,
                    purpose=(
                        f"generate paper questions for {', '.join(str(subject.get('name', 'Subject')) for subject in subjects)} "
                        f"({generation_stem})"
                    ),
                )
            try:
                raw_output = validate_paper_response(raw_output)
                break
            except (ValueError, ET.ParseError) as exc:
                failed_path = output_dir / ".failed" / f"{generation_stem}_attempt_{attempt}.xml"
                if failed_path.parent.is_symlink() or failed_path.is_symlink():
                    raise ValueError(f"Refusing to save a failed artifact through a symlink: {failed_path}") from exc
                write_text_atomically(failed_path, str(raw_output))
                logger.warning("Paper XML validation failed (attempt %d/%d): %s; saved to %s",
                               attempt, attempts, exc, failed_path)
                syntax_error = (
                    _xml_syntax_error(raw_output)
                    if self.repair_invalid_xml and self.output_format == "xml"
                    else None
                )
                if syntax_error and isinstance(raw_output, str):
                    if raw_response_path is not None and raw_response_override is None:
                        write_text_atomically(raw_response_path, raw_output)
                    repaired = _repair_malformed_xml(
                        self.communicator, raw_output, syntax_error,
                        failed_path.parent, generation_stem,
                    )
                    try:
                        repair_error = _xml_syntax_error(repaired)
                        if repair_error:
                            raise ValueError(repair_error)
                        _check_preserved_questions(raw_output, repaired)
                        raw_output = validate_paper_response(repaired)
                    except (ValueError, ET.ParseError) as repair_exc:
                        logger.warning("AI XML repair failed for %s: %s", generation_stem, repair_exc)
                        if raw_response_path is not None and raw_response_override is None:
                            raw_response_path.unlink(missing_ok=True)
                    else:
                        break
                if attempt == attempts:
                    raise ValueError(f"Paper XML failed validation: {exc}; artifact saved to {failed_path}") from exc
                multimodal_batch = MultimodalBatch(
                    text=prompt_text + prompt_fragment(
                        "shared/assessment/runtime_fragments.md",
                        "paper-xml-retry",
                        exc=f'{exc}',
                    )
                )
        if raw_response_path is not None:
            write_text_atomically(raw_response_path, raw_output)

        # 5. Render the generated artifact
        if self.output_format == "pdf":
            final_pdf_path = self.renderer.render(
                raw_output,
                output_dir,
                generation_stem,
            )
            logger.info(f"✨ Compiled Mock Exam PDF to: {final_pdf_path}")
            elapsed = time.perf_counter() - item_start
            logger.info("⏱️ [GENERATE-PAPER] %s completed in %.2f seconds (%.2f minutes)", spec_path.name, elapsed, elapsed / 60.0)
            return final_pdf_path
        else:
            final_xml_path = self.renderer.render(
                raw_output,
                output_dir,
                generation_stem,
            )
            logger.info(f"✅ Saved Mock Exam Moodle XML to: {final_xml_path}")
            elapsed = time.perf_counter() - item_start
            logger.info("⏱️ [GENERATE-PAPER] %s completed in %.2f seconds (%.2f minutes)", spec_path.name, elapsed, elapsed / 60.0)
            return final_xml_path
