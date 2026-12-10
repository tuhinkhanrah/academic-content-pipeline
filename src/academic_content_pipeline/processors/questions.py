"""Questions content processing."""

import json
import hashlib
import logging
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from ..ai_communicators import BaseAICommunicator, ImageAttachment
from ..artifact_translator import translate_assessment_artifact
from ..mistral_ocr import MistralOCREngine
from ..chapter_sources import (
    is_chapter_source, load_chapter_text, question_output_stem, record_chapter_outputs,
)
from ..tutorial_quality import exam_level_guidance
from ..moodle_categories import build_category_path, remove_moodle_categories
from ..grading_rules import moodle_grading_instructions, validate_single_choice_xml
from ..assessment_grading import finalize_generated_grading, generation_grading_contract, grading_policies
from ..output_renderers import OutputRenderer
from ..resource_paths import resource_path
from ..pipeline_utils import assemble_prompt_files, fix_and_inject_moodle_xml, unique_image_items
from ..prompt_sections import prompt_fingerprints, prompt_fragment
from .shared import (
    build_generated_output_stem, build_paper_metadata, instruction_profile_with_duration, load_yaml_or_json_file,
    resolve_output_layout,
)
from .question_types import (
    _validate_chapter_grading_support, build_question_type_contract,
    resolve_adaptive_question_type_profile, resolve_separate_question_type_allocations,
)
from .question_requests import QuestionRequestSession
from .question_types_workflow import _SeparateTypeRun, is_valid_moodle_xml_question_file
from .paper import PaperGenerator
from .difficulty import resolve_difficulty_mix

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")










class QuestionGenerator:
    """Synthesizes questions from source PDFs or Markdown files."""

    @staticmethod
    def split_xml_papers(raw_output: str, question_count: int, num_papers: int) -> List[str]:
        if num_papers < 1 or question_count < num_papers:
            raise ValueError("Number of papers must be positive and cannot exceed the requested question count")
        quiz = ET.fromstring(fix_and_inject_moodle_xml(raw_output, {}))
        questions = [node for node in quiz if node.tag == "question" and node.get("type") != "category"]
        if len(questions) < question_count:
            raise ValueError(f"Requested {question_count} questions, but AI returned only {len(questions)} parseable questions")
        papers = []
        offset = 0
        base_size, extra = divmod(question_count, num_papers)
        for index in range(num_papers):
            size = base_size + (index < extra)
            paper = ET.Element("quiz")
            paper.extend(questions[offset:offset + size])
            papers.append(ET.tostring(paper, encoding="unicode"))
            offset += size
        return papers

    def __init__(
        self,
        communicator: BaseAICommunicator,
        ocr_engine: Optional[MistralOCREngine] = None,
        rules_dict: Optional[Dict[str, Any]] = None,
        languages: Optional[List[str]] = None,
        standards: str = "General",
        tags: str = "",
        difficulty_mix: Optional[str] = None,
        num_questions: int = 5,
        output_format: str = "xml",
        pdf_engine: str = "html",
        page_range: Optional[List[int]] = None,
        staging_dir: Path = Path("output"),
        exam_duration_minutes: Optional[int] = None,
        spec_path: Optional[Path] = None,
        adaptive_spec_manifest_path: Optional[Path] = None,
        question_types_path: Path = resource_path("catalogs/question-types.yaml"),
        watermark_text: str = "",
        num_papers: int = 1,
        header_text: str = "",
        footer_text: str = "",
        translate_to: Optional[List[str]] = None,
        force_overwrite: bool = False,
        separate_by_question_type: bool = False,
        split_large_question_types: bool = False,
        question_type_chunk_size: int = 40,
        top_category: Optional[str] = None,
        source_root: Optional[Path] = None,
        repair_invalid_xml: bool = False,
        allow_prompt_changes: bool = False,
    ):
        self.communicator = communicator
        self.repair_invalid_xml = repair_invalid_xml
        self.allow_prompt_changes = bool(allow_prompt_changes)
        self.ocr_engine = ocr_engine or MistralOCREngine()
        self.rules_dict = rules_dict or {}
        self.top_category = top_category
        self.source_root = source_root
        self.languages = languages or ["english"]
        unique_targets = {}
        for language in translate_to or []:
            target = language.strip()
            if target:
                unique_targets.setdefault(target.casefold(), target)
        self.translate_to = list(unique_targets.values())
        self.force_overwrite = bool(force_overwrite)
        if any(language.lower() == "english" for language in self.translate_to):
            raise ValueError("--translate-to must contain non-English languages only.")
        requested_languages = {language.lower() for language in self.languages}
        duplicate_targets = [
            language
            for language in self.translate_to
            if language.lower() in requested_languages and language.lower() != "english"
        ]
        if duplicate_targets:
            raise ValueError(
                "Do not request the same non-English language in both --languages "
                f"and --translate-to: {', '.join(duplicate_targets)}"
            )
        self.standards = standards
        self.tags = tags
        self.difficulty_mix = difficulty_mix
        self.num_questions = num_questions
        self.num_papers = num_papers
        self.separate_by_question_type = bool(separate_by_question_type)
        self.split_large_question_types = bool(split_large_question_types)
        self.question_type_chunk_size = int(question_type_chunk_size)
        if self.question_type_chunk_size < 1:
            raise ValueError("--question-type-chunk-size must be at least 1.")
        if self.split_large_question_types and not self.separate_by_question_type:
            raise ValueError(
                "--split-large-question-types requires --separate-by-question-type."
            )
        self.output_format = output_format.lower()
        if self.repair_invalid_xml and self.output_format != "xml":
            raise ValueError("--repair-invalid-xml requires --output-format xml.")
        if self.num_papers < 1:
            raise ValueError("--num-papers must be at least 1")
        if self.num_papers > 1 and self.output_format != "xml":
            raise ValueError("--num-papers greater than 1 currently requires --output-format xml")
        if self.separate_by_question_type and self.output_format != "xml":
            raise ValueError("--separate-by-question-type requires --output-format xml.")
        if self.separate_by_question_type and self.num_papers != 1:
            raise ValueError(
                "--separate-by-question-type cannot be combined with --num-papers."
            )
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
        self.page_range = page_range
        self.staging_dir = Path(staging_dir)
        self.exam_duration_minutes = exam_duration_minutes
        self.spec_path = Path(spec_path).resolve() if spec_path else None
        self.adaptive_spec_manifest_path = (
            Path(adaptive_spec_manifest_path).resolve()
            if adaptive_spec_manifest_path
            else None
        )
        self.question_types_path = Path(question_types_path)

    def _load_paper_spec(self) -> tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        if (
            self.adaptive_spec_manifest_path is not None
            and (not self.force_overwrite or self.spec_path is None)
        ):
            try:
                manifest = json.loads(
                    self.adaptive_spec_manifest_path.read_text(encoding="utf-8")
                )
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "Adaptive checkpoint is not valid JSON: "
                    f"{self.adaptive_spec_manifest_path}"
                ) from exc
            embedded_spec = manifest.get("spec") if isinstance(manifest, dict) else None
            if not isinstance(embedded_spec, dict):
                raise ValueError(
                    "Adaptive checkpoint does not contain an embedded spec: "
                    f"{self.adaptive_spec_manifest_path}"
                )
            spec_format = embedded_spec.get("format")
            spec_content = embedded_spec.get("content")
            if (
                not isinstance(spec_format, str)
                or not isinstance(spec_content, str)
                or spec_format.casefold() not in {"yaml", "yml", "json"}
            ):
                raise ValueError(
                    "Adaptive checkpoint contains an invalid embedded spec: "
                    f"{self.adaptive_spec_manifest_path}"
                )
            try:
                spec = (
                    json.loads(spec_content)
                    if spec_format.casefold() == "json"
                    else yaml.safe_load(spec_content) or {}
                )
            except (json.JSONDecodeError, yaml.YAMLError) as exc:
                raise ValueError(
                    "Adaptive checkpoint contains an invalid embedded spec: "
                    f"{self.adaptive_spec_manifest_path}"
                ) from exc
            if not isinstance(spec, dict):
                raise ValueError(
                    "Adaptive checkpoint embedded spec must contain a mapping: "
                    f"{self.adaptive_spec_manifest_path}"
                )
            return spec, manifest
        if self.spec_path is None:
            return {}, None
        if not self.spec_path.exists():
            raise FileNotFoundError(f"Paper spec file not found: {self.spec_path}")
        if self.spec_path.suffix.lower() not in {".yaml", ".yml", ".json"}:
            raise ValueError("generate-questions --spec must point to a YAML paper spec")
        return load_yaml_or_json_file(self.spec_path), None

    def _validate_generated_xml(
        self,
        artifact: str,
        expected_count: Optional[int],
        image_map: Dict[str, str],
        generation_question_count: int,
        exact_question_count_required: bool,
        chapter_grading: Optional[Dict[str, Any]],
        paper_spec: Dict[str, Any],
    ) -> str:
        if not isinstance(artifact, str) or not artifact.strip():
            raise ValueError("AI returned an empty XML response.")
        if "<quiz>" in artifact and "</quiz>" not in artifact:
            raise ValueError("Moodle XML has an unclosed <quiz> element.")
        candidate = fix_and_inject_moodle_xml(artifact, image_map)
        try:
            root = ET.fromstring(candidate)
        except ET.ParseError as exc:
            raise ValueError(f"Malformed Moodle XML: {exc}") from exc
        if root.tag != "quiz" or any(
            node.tag != "question" or not node.get("type") for node in root
        ):
            raise ValueError("Moodle XML must contain only typed questions under <quiz>.")
        count = sum(node.get("type") != "category" for node in root)
        if expected_count is not None and count != expected_count:
            raise ValueError(f"Generated {count} questions, expected exactly {expected_count}.")
        if self.num_papers > 1 and count < generation_question_count:
            raise ValueError(f"Generated {count} questions, expected at least {generation_question_count}.")
        empty_output_allowed = expected_count == 0 or (
            expected_count is None
            and self.num_papers == 1
            and not exact_question_count_required
        )
        if not count and not empty_output_allowed:
            raise ValueError("Moodle XML contains no questions.")
        if count and chapter_grading is not None:
            validate_single_choice_xml(root, chapter_grading)
        elif count and grading_policies(paper_spec):
            root = finalize_generated_grading(root, paper_spec)
            candidate = ET.tostring(root, encoding="unicode")
        return candidate

    def process_file(
        self,
        input_file: Path,
        output_dir: Path,
        input_root: Optional[Path] = None,
        *,
        output_dir_is_work_dir: bool = False,
    ) -> Path | List[Path]:
        """Synthesize questions from a PDF, Markdown, or structured YAML chapter."""
        input_file = Path(input_file).resolve()
        rules_dict = dict(self.rules_dict)
        if not input_file.is_file():
            raise FileNotFoundError(f"Chapter input file not found: {input_file}")

        def category_for(languages: List[str]) -> Optional[str]:
            if self.source_root is None:
                return None
            return build_category_path(
                self.top_category, self.source_root, input_file, languages
            )

        self.renderer.category_path = category_for(self.languages)
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        item_start = time.perf_counter()

        paper_dir, markdown_dir, img_output_dir, temp_dir, prompt_dir = resolve_output_layout(
            input_root=input_root,
            file_path=input_file,
            output_dir=output_dir,
            output_dir_is_work_dir=output_dir_is_work_dir,
        )
        paper_dir.mkdir(parents=True, exist_ok=True)
        markdown_dir.mkdir(parents=True, exist_ok=True)
        prompt_dir.mkdir(parents=True, exist_ok=True)

        paper_spec, adaptive_checkpoint_manifest = self._load_paper_spec()
        chapter_grading = None
        if paper_spec:
            chapter_grading = _validate_chapter_grading_support(paper_spec, self.output_format)
            spec_subjects = paper_spec.get("subjects") or [
                {
                    "name": paper_spec.get("paper_title", input_file.stem),
                    "total_questions": paper_spec.get("total_questions", self.num_questions),
                    "marks_per_question": paper_spec.get("marks_per_question", 1),
                }
            ]
            paper_metadata = build_paper_metadata(
                paper_spec,
                spec_subjects,
                self.exam_duration_minutes,
            )
            profile = instruction_profile_with_duration(
                paper_spec.get("instruction_profile") or {}, self.exam_duration_minutes
            )
            if profile:
                rules_dict["instruction_profile"] = profile
                rules_dict["instruction_file"] = None
            if chapter_grading is not None:
                profile = dict(profile)
                key = "generation_instructions" if "generation_instructions" in profile else "global_instructions"
                profile[key] = [
                    *profile.get(key, []),
                    *moodle_grading_instructions(chapter_grading),
                ]
                rules_dict["instruction_profile"] = profile
            elif self.output_format.lower() == "pdf" and paper_spec.get("grading_profiles"):
                profile = dict(profile)
                key = "generation_instructions" if "generation_instructions" in profile else "global_instructions"
                profile[key] = [
                    *profile.get(key, []),
                    "Configured chapter grading profiles: "
                    + json.dumps(paper_spec["grading_profiles"], ensure_ascii=False, sort_keys=True),
                ]
                rules_dict["instruction_profile"] = profile
        else:
            paper_metadata = None
        standard_guidance = exam_level_guidance(PROMPTS_DIR, self.standards)
        spec_standard = str(paper_spec.get("exam_name") or "")
        spec_guidance = exam_level_guidance(PROMPTS_DIR, spec_standard)
        if standard_guidance and spec_guidance and standard_guidance != spec_guidance:
            raise ValueError("Chapter question standard conflicts with the exam named in its spec.")
        effective_standard = self.standards if standard_guidance or not spec_guidance else spec_standard
        level_guidance = standard_guidance or spec_guidance
        generation_stem = question_output_stem(build_generated_output_stem(
            input_file.stem,
            self.languages,
            qualifier=(
                paper_spec.get("exam_name")
                if str(paper_spec.get("exam_name", "")).strip().lower() not in {"", "mock_exam"}
                else self.standards
            ),
        ), self.output_format)
        logger.info(f"\n{'='*60}\n📚 [GENERATE-QUESTIONS] Processing: {input_file.name} ({self.output_format.upper()}) -> {generation_stem}\n{'='*60}")
        generation_question_count = (
            int(paper_spec.get("total_questions", self.num_questions))
            if paper_spec
            else self.num_questions
        )
        if self.num_papers > 1 and generation_question_count < self.num_papers:
            raise ValueError("Number of papers cannot exceed the requested question count")
        question_count_contract = ""
        if self.num_papers > 1:
            question_count_contract = (
                prompt_fragment(
                    "shared/assessment/runtime_fragments.md",
                    "exact-question-count",
                    generation_question_count=f'{generation_question_count}',
                )
            )
        spec_difficulty_mix = paper_spec.get("difficulty_mix")
        effective_difficulty_mix = resolve_difficulty_mix(
            self.difficulty_mix,
            str(spec_difficulty_mix) if spec_difficulty_mix is not None else None,
        )
        question_type_contract = build_question_type_contract(
            paper_spec,
            self.question_types_path,
            generation_question_count,
        )
        question_type_config = paper_spec.get("question_types")
        question_type_mode = (
            question_type_config.get("mode", "exact")
            if isinstance(question_type_config, dict)
            else "exact" if isinstance(question_type_config, list) else None
        )
        adaptive_type_profile = (
            resolve_adaptive_question_type_profile(
                paper_spec,
                self.question_types_path,
            )
            if self.separate_by_question_type
            and question_type_mode == "adaptive"
            else []
        )
        separate_type_allocations = (
            resolve_separate_question_type_allocations(
                paper_spec,
                self.question_types_path,
                generation_question_count,
            )
            if self.separate_by_question_type
            and question_type_mode != "adaptive"
            else []
        )
        generation_policy = paper_spec.get("generation_policy", {})
        if not isinstance(generation_policy, dict):
            generation_policy = {}
        exact_question_count_required = (
            str(generation_policy.get("question_count_mode", "")).lower() == "exact"
            or question_type_mode == "exact"
            or (
                question_type_mode is None
                and any(
                    section.get("question_types")
                    for section in paper_spec.get("sections", [])
                )
            )
        )

        # 1. Read or OCR source content
        image_map: Dict[str, str] = {}
        if input_file.suffix.lower() == ".pdf":
            ocr_result = self.ocr_engine.process_pdf(
                pdf_path=input_file,
                img_output_dir=img_output_dir,
                page_range=self.page_range,
                temp_dir=temp_dir,
            )
            markdown_text = ocr_result.full_markdown
            image_map = ocr_result.all_images
        else:
            markdown_text = load_chapter_text(input_file)
        if not markdown_text.strip():
            raise ValueError(f"Chapter input has no readable content: {input_file}")

        # 2. Assemble system prompt rules
        system_instruction = assemble_prompt_files(
            rules_dict,
            mode="generate-questions",
            output_format=self.output_format,
            pdf_engine=self.pdf_engine,
        )
        if level_guidance:
            system_instruction += (
                prompt_fragment("shared/assessment/runtime_fragments.md", "chapter-exam-calibration")
                + level_guidance
            )
        if self.output_format == "xml":
            if rules_dict.get("instruction_file") and not grading_policies(paper_spec):
                raise ValueError("Verified XML generation with an instruction file requires --spec with structured scoring policies.")
            system_instruction += "\n\n" + generation_grading_contract(paper_spec)

        duration_line = ""
        if paper_metadata is None and self.output_format == "pdf" and self.exam_duration_minutes is not None:
            duration_line = f"- Exam Duration: {self.exam_duration_minutes} minutes\n"

        paper_header = ""
        if paper_metadata is not None and self.output_format == "pdf":
            paper_header = (
                f"- Paper Title: {paper_spec.get('paper_title', input_file.stem)}\n\n"
                f"{PaperGenerator._format_paper_metadata(paper_metadata)}\n\n"
            )
        batch_images = [
            ImageAttachment(reference_id=img_name, source=filepath)
            for img_name, filepath in unique_image_items(image_map)
        ]
        intermediate_ext = "tex" if self.pdf_engine == "tex" else "html"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        master_cache_dir = prompt_dir.parent / "masters"

        def validate_generated_xml(artifact: str, expected_count: Optional[int]) -> str:
            return self._validate_generated_xml(
                artifact, expected_count, image_map, generation_question_count,
                exact_question_count_required, chapter_grading, paper_spec,
            )

        request_session = QuestionRequestSession(
            generator=self,
            input_file=input_file,
            paper_dir=paper_dir,
            prompt_dir=prompt_dir,
            master_cache_dir=master_cache_dir,
            generation_question_count=generation_question_count,
            markdown_text=markdown_text,
            paper_header=paper_header,
            question_type_contract=question_type_contract,
            question_count_contract=question_count_contract,
            effective_standard=effective_standard,
            duration_line=duration_line,
            system_instruction=system_instruction,
            batch_images=batch_images,
            intermediate_ext=intermediate_ext,
            validate_generated_xml=validate_generated_xml,
            exact_question_count_required=exact_question_count_required,
            effective_difficulty_mix=effective_difficulty_mix,
            prompt_sha256={
                **prompt_fingerprints({
                    "generation_request": PROMPTS_DIR
                    / "commands/generate-questions/generation_request.md",
                    "assessment_runtime": PROMPTS_DIR
                    / "shared/assessment/runtime_fragments.md",
                    "assessment_question_types": PROMPTS_DIR
                    / "shared/assessment/question_type_contract.md",
                    "grading_runtime": PROMPTS_DIR
                    / "shared/grading/runtime_fragments.md",
                }),
                "assembled_system_instruction": hashlib.sha256(
                    (
                        system_instruction.removesuffix(
                            "\n\n" + generation_grading_contract(paper_spec)
                        )
                        if self.output_format == "xml"
                        else system_instruction
                    ).encode("utf-8")
                ).hexdigest(),
            },
            request_context={
                "paper_spec_sha256": hashlib.sha256(
                    json.dumps(
                        paper_spec,
                        sort_keys=True,
                        ensure_ascii=False,
                        default=str,
                    ).encode("utf-8")
                ).hexdigest(),
                "grading_contract_sha256": hashlib.sha256(
                    generation_grading_contract(paper_spec).encode("utf-8")
                ).hexdigest(),
                "question_types_sha256": hashlib.sha256(
                    self.question_types_path.read_bytes()
                ).hexdigest()
                if self.question_types_path.is_file()
                else None,
                "settings": {
                    "output_format": self.output_format,
                    "pdf_engine": self.pdf_engine,
                    "standards": self.standards,
                    "tags": self.tags,
                    "difficulty_mix": effective_difficulty_mix,
                    "num_papers": self.num_papers,
                    "exact_question_count_required": exact_question_count_required,
                    "separate_by_question_type": self.separate_by_question_type,
                    "translate_to": self.translate_to,
                },
            },
        )
        generate_for_languages = request_session.generate

        configured_languages = [
            language.strip().lower()
            for language in self.languages
            if language and language.strip()
        ] or ["english"]
        english_master_stem = question_output_stem(build_generated_output_stem(
            input_file.stem,
            ["english"],
            qualifier=(
                paper_spec.get("exam_name")
                if str(paper_spec.get("exam_name", "")).strip().lower() not in {"", "mock_exam"}
                else self.standards
            ),
        ), self.output_format)
        separate_english_master = bool(
            self.translate_to and configured_languages != ["english"]
        )
        if self.separate_by_question_type:
            return _SeparateTypeRun(
                input_file=input_file,
                paper_dir=paper_dir,
                prompt_dir=prompt_dir,
                master_cache_dir=master_cache_dir,
                paper_spec=paper_spec,
                adaptive_checkpoint_manifest=adaptive_checkpoint_manifest,
                adaptive_type_profile=adaptive_type_profile,
                separate_type_allocations=separate_type_allocations,
                chapter_grading=chapter_grading,
                generation_question_count=generation_question_count,
                generation_stem=generation_stem,
                english_master_stem=english_master_stem,
                effective_standard=effective_standard,
                markdown_text=markdown_text,
                image_map=image_map,
                batch_images=batch_images,
                configured_languages=configured_languages,
                separate_english_master=separate_english_master,
                item_start=item_start,
                category_for=category_for,
                request_session=request_session,
            ).execute(self)

        english_master = (
            generate_for_languages(["english"], english_master_stem, "english_master")
            if separate_english_master
            else None
        )
        raw_output = generate_for_languages(
            self.languages, generation_stem, "generation"
        )
        if english_master is None and self.translate_to:
            english_master_stem = generation_stem
            english_master = raw_output

        def render_artifact(
            artifact: str, output_stem: str, languages: List[str]
        ) -> List[Path]:
            if self.output_format == "pdf":
                return [
                    self.renderer.render(
                        artifact,
                        paper_dir,
                        output_stem,
                        image_map,
                    )
                ]
            if chapter_grading is not None or grading_policies(paper_spec):
                artifact_root = ET.fromstring(fix_and_inject_moodle_xml(artifact, image_map))
                artifact_questions = [
                    node for node in artifact_root
                    if node.tag == "question" and node.get("type") != "category"
                ]
                if artifact_questions and chapter_grading is not None:
                    validate_single_choice_xml(artifact_root, chapter_grading)
                elif artifact_questions and grading_policies(paper_spec):
                    artifact = ET.tostring(
                        finalize_generated_grading(artifact_root, paper_spec),
                        encoding="unicode",
                    )
            if self.num_papers > 1:
                split_artifacts = self.split_xml_papers(
                    artifact, generation_question_count, self.num_papers
                )
                return [
                    self.renderer.render(
                        xml,
                        paper_dir,
                        f"{output_stem}_paper_{index:02d}",
                        image_map,
                        category_path=category_for(languages),
                    )
                    for index, xml in enumerate(split_artifacts, start=1)
                ]
            return [
                self.renderer.render(
                    artifact,
                    paper_dir,
                    output_stem,
                    image_map,
                    category_path=category_for(languages),
                )
            ]

        primary_paths = render_artifact(raw_output, generation_stem, self.languages)
        all_output_paths = list(primary_paths)
        if separate_english_master and english_master is not None:
            english_paths = render_artifact(english_master, english_master_stem, ["english"])
            all_output_paths.extend(english_paths)
            logger.info("Saved canonical English question artifact(s): %s", english_paths)

        for target_language in self.translate_to:
            translated_stem = question_output_stem(build_generated_output_stem(
                input_file.stem,
                ["english", target_language],
                qualifier=(
                    paper_spec.get("exam_name")
                    if str(paper_spec.get("exam_name", "")).strip().lower() not in {"", "mock_exam"}
                    else self.standards
                ),
            ), self.output_format)
            translated_extension = (
                intermediate_ext if self.output_format == "pdf" else "xml"
            )
            translated_final_extension = (
                "pdf" if self.output_format == "pdf" else "xml"
            )
            expected_translated_paths = (
                [
                    paper_dir / f"{translated_stem}_paper_{index:02d}.xml"
                    for index in range(1, self.num_papers + 1)
                ]
                if self.output_format == "xml" and self.num_papers > 1
                else [
                    paper_dir / f"{translated_stem}.{translated_final_extension}"
                ]
            )
            translation_metadata_path = (
                master_cache_dir / f"{translated_stem}.translation.json"
            )
            cached_translation = False
            cached_translation_prompt_change = False
            if (
                self.translate_to
                and not self.force_overwrite
                and request_session.master_cache_key is not None
                and translation_metadata_path.is_file()
                and all(
                    path.is_file() and path.stat().st_size > 0
                    for path in expected_translated_paths
                )
            ):
                translation_metadata = json.loads(
                    translation_metadata_path.read_text(encoding="utf-8")
                )
                cached_translation = (
                    translation_metadata.get("master_cache_key") == request_session.master_cache_key
                    and translation_metadata.get("target_language")
                    == target_language.casefold()
                )
                cached_translation_prompt_change = bool(
                    not cached_translation
                    and self.allow_prompt_changes
                    and request_session.master_request_provenance is not None
                    and translation_metadata.get("request_identity_sha256")
                    == request_session.master_request_provenance.get(
                        "request_identity_sha256"
                    )
                    and isinstance(
                        translation_metadata.get("result_prompt_sha256"), dict
                    )
                    and translation_metadata.get("result_prompt_sha256")
                    != request_session.master_request_provenance.get(
                        "prompt_sha256"
                    )
                    and translation_metadata.get(
                        "result_prompt_sha256", {}
                    ).keys()
                    == request_session.master_request_provenance.get(
                        "prompt_sha256", {}
                    ).keys()
                )
                cached_translation = (
                    cached_translation or cached_translation_prompt_change
                )
            if cached_translation:
                translated_paths = expected_translated_paths
                if cached_translation_prompt_change:
                    from ..prompt_change_provenance import prompt_change_event

                    translation_metadata.setdefault(
                        "prompt_change_history", []
                    ).append(
                        prompt_change_event(
                            "question-translation-cache-reuse",
                            {
                                "prompt_sha256": translation_metadata.get(
                                    "result_prompt_sha256"
                                )
                            },
                            {
                                "prompt_sha256": request_session
                                .master_request_provenance["prompt_sha256"]
                            },
                        )
                    )
                    translation_metadata_path.write_text(
                        json.dumps(
                            translation_metadata, ensure_ascii=False
                        ),
                        encoding="utf-8",
                    )
                    logger.warning(
                        "Reusing an existing translation from an older question prompt; "
                        "provenance retained in %s.",
                        translation_metadata_path,
                    )
                logger.info(
                    "Reusing %s translation generated from the current English master.",
                    target_language,
                )
            else:
                translated = translate_assessment_artifact(
                    self.communicator,
                    (
                        remove_moodle_categories(english_master or raw_output)
                        if self.output_format == "xml"
                        else english_master or raw_output
                    ),
                    target_language,
                    self.output_format,
                    self.pdf_engine,
                    output_filename=f"{translated_stem}.{translated_extension}",
                    prompt_snapshot_path=prompt_dir
                    / f"{translated_stem}_translation_prompt.md",
                    force=self.force_overwrite,
                    allow_prompt_changes=self.allow_prompt_changes,
                )
                translated_paths = render_artifact(
                    translated, translated_stem, ["english", target_language]
                )
                if request_session.master_cache_key is not None:
                    master_cache_dir.mkdir(parents=True, exist_ok=True)
                    temporary_metadata_path = translation_metadata_path.with_suffix(
                        ".json.tmp"
                    )
                    temporary_metadata_path.write_text(
                        json.dumps(
                            {
                                "master_cache_key": request_session.master_cache_key,
                                "target_language": target_language.casefold(),
                                **(
                                    request_session.master_request_provenance or {}
                                ),
                                "result_prompt_sha256": (
                                    request_session.master_request_provenance.get(
                                        "prompt_sha256"
                                    )
                                    if request_session.master_request_provenance
                                    else None
                                ),
                                "prompt_change_history": [],
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    temporary_metadata_path.replace(translation_metadata_path)
            all_output_paths.extend(translated_paths)
            logger.info(
                "Saved English + %s question artifact(s): %s",
                target_language,
                translated_paths,
            )

        elapsed = time.perf_counter() - item_start
        logger.info(
            "⏱️ [GENERATE-QUESTIONS] %s completed in %.2f seconds (%.2f minutes)",
            input_file.name,
            elapsed,
            elapsed / 60.0,
        )
        if self.translate_to:
            record_chapter_outputs(input_file, markdown_text, all_output_paths)
            return all_output_paths
        record_chapter_outputs(input_file, markdown_text, primary_paths)
        if self.output_format == "pdf":
            return primary_paths[0]
        if self.num_papers > 1:
            return primary_paths
        return primary_paths[0]



    def process_directory(self, input_dir: Path, output_dir: Path) -> List[Path]:
        """Processes chapter PDF, Markdown and YAML syllabus inputs."""
        input_dir = Path(input_dir).resolve()
        source_files = [
            f for f in input_dir.rglob("*")
            if is_chapter_source(f)
        ]
        if not source_files:
            logger.warning(f"No valid chapter files (.pdf, .md, .yaml, .yml) found in {input_dir}")
            return []

        directory_start = time.perf_counter()
        results = []
        for file_path in source_files:
            out_path = self.process_file(file_path, output_dir, input_root=input_dir)
            if isinstance(out_path, list):
                results.extend(out_path)
            else:
                results.append(out_path)
        directory_elapsed = time.perf_counter() - directory_start
        logger.info("⏱️ [GENERATE-QUESTIONS DIRECTORY] Processed %d file(s) in %.2f seconds (%.2f minutes)", len(source_files), directory_elapsed, directory_elapsed / 60.0)
        self.ocr_engine.log_cache_summary()
        return results
