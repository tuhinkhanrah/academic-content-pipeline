"""Generate and checkpoint separate chapter question-type artifacts."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ..ai_communicators import ImageAttachment, MultimodalBatch
from ..artifact_translator import translate_assessment_artifact
from ..assessment_grading import finalize_generated_grading, grading_policies
from ..chapter_output_integrity import check_chapter_records
from ..chapter_sources import record_chapter_outputs
from ..grading_rules import validate_single_choice_xml
from ..moodle_categories import remove_moodle_categories
from ..pipeline_utils import (
    fix_and_inject_moodle_xml, format_moodle_xml, load_prompt_template, write_prompt_snapshot,
)
from ..prompt_change_provenance import prompt_change_event
from ..prompt_sections import prompt_fingerprints, prompt_fragment
from .question_requests import QuestionRequestSession
from .question_types import build_question_type_contract, parse_adaptive_question_type_plan
from .shared import build_generated_output_stem, write_json_atomically, write_text_atomically

if TYPE_CHECKING:
    from .questions import QuestionGenerator

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")


@dataclass
class _TypePlan:
    bilingual_stem: str
    allocations: List[tuple[Dict[str, Any], int]]
    manifest_path: Optional[Path]
    manifest: Optional[Dict[str, Any]]
    output_names: List[str]
    expected_outputs: Dict[str, tuple[Optional[str], int]]


@dataclass
class _SeparateTypeRun:
    input_file: Path
    paper_dir: Path
    prompt_dir: Path
    master_cache_dir: Path
    paper_spec: Dict[str, Any]
    adaptive_checkpoint_manifest: Optional[Dict[str, Any]]
    adaptive_type_profile: List[tuple[Dict[str, Any], float]]
    separate_type_allocations: List[tuple[Dict[str, Any], int]]
    chapter_grading: Optional[Dict[str, Any]]
    generation_question_count: int
    generation_stem: str
    english_master_stem: str
    effective_standard: str
    markdown_text: str
    image_map: Dict[str, str]
    batch_images: List[ImageAttachment]
    configured_languages: List[str]
    separate_english_master: bool
    item_start: float
    category_for: Callable[[List[str]], Optional[str]]
    request_session: QuestionRequestSession

    def _plan(self, generator: QuestionGenerator) -> _TypePlan:
        """Resolve type allocations and prepare their resumable manifest."""
        input_file = self.input_file
        paper_dir = self.paper_dir
        prompt_dir = self.prompt_dir
        paper_spec = self.paper_spec
        adaptive_checkpoint_manifest = self.adaptive_checkpoint_manifest
        adaptive_type_profile = self.adaptive_type_profile
        separate_type_allocations = self.separate_type_allocations
        generation_question_count = self.generation_question_count
        generation_stem = self.generation_stem
        english_master_stem = self.english_master_stem
        effective_standard = self.effective_standard
        markdown_text = self.markdown_text
        batch_images = self.batch_images
        separate_english_master = self.separate_english_master
        category_for = self.category_for
        planned_output_names: List[str] = []
        expected_outputs: Dict[str, tuple[Optional[str], int]] = {}
        bilingual_stem = build_generated_output_stem(
            input_file.stem,
            ["english"],
            qualifier=(
                paper_spec.get("exam_name")
                if str(paper_spec.get("exam_name", "")).strip().lower()
                not in {"", "mock_exam"}
                else generator.standards
            ),
        )
        adaptive_manifest_path: Optional[Path] = None
        if adaptive_type_profile:
            adaptive_manifest_path = (
                generator.adaptive_spec_manifest_path
                if adaptive_checkpoint_manifest is not None
                else paper_dir / f"{generation_stem}_question_types.json"
            )
            if adaptive_manifest_path.parent.resolve() != paper_dir.resolve():
                raise ValueError(
                    "Adaptive checkpoint must be in the chapter output directory: "
                    f"{adaptive_manifest_path}"
                )
        reused_adaptive_manifest = False
        previous_adaptive_manifest: Dict[str, Any] = {}
        allocation_prompt_sha256 = prompt_fingerprints({
            "question_type_allocation": PROMPTS_DIR
            / "commands/generate-questions/question_type_allocation.md",
            "assessment_runtime": PROMPTS_DIR
            / "shared/assessment/runtime_fragments.md",
        })
        allocation_prompt_changed = False
        if (
            adaptive_type_profile
            and adaptive_manifest_path is not None
            and adaptive_manifest_path.is_file()
            and not generator.force_overwrite
        ):
            try:
                saved_manifest = json.loads(
                    adaptive_manifest_path.read_text(encoding="utf-8")
                )
            except json.JSONDecodeError:
                saved_manifest = None
                logger.warning(
                    "Ignoring invalid adaptive manifest: %s",
                    adaptive_manifest_path,
                )
            if isinstance(saved_manifest, dict):
                source_digest = hashlib.sha256(
                    markdown_text.encode("utf-8")
                ).hexdigest()
                saved_source_digest = saved_manifest.get("source_sha256")
                mismatches = []
                if saved_manifest.get("status") not in {"in_progress", "completed"}:
                    mismatches.append(f"status: checkpoint={saved_manifest.get('status')!r}")
                if saved_manifest.get("target_questions") != generation_question_count:
                    mismatches.append(
                        f"target questions: checkpoint={saved_manifest.get('target_questions')!r}, "
                        f"current={generation_question_count}"
                    )
                if not (
                    generator.adaptive_spec_manifest_path is not None
                    and isinstance(saved_manifest.get("spec"), dict)
                ):
                    if generator.spec_path is None:
                        mismatches.append("no matching embedded or current spec")
                    else:
                        spec_digest = hashlib.sha256(generator.spec_path.read_bytes()).hexdigest()
                        if saved_manifest.get("spec_sha256") != spec_digest:
                            mismatches.append(
                                f"spec file SHA-256 ({generator.spec_path}): "
                                f"checkpoint={saved_manifest.get('spec_sha256')!r}, current={spec_digest}"
                            )
                languages = [
                    language.strip().casefold()
                    for language in generator.languages if language.strip()
                ]
                translations = [
                    language.strip().casefold() for language in generator.translate_to
                ]
                if saved_manifest.get("languages") != languages:
                    mismatches.append(
                        f"languages: checkpoint={saved_manifest.get('languages')!r}, current={languages!r}"
                    )
                if saved_manifest.get("translate_to") != translations:
                    mismatches.append(
                        f"translations: checkpoint={saved_manifest.get('translate_to')!r}, current={translations!r}"
                    )
                saved_allocation_prompts = saved_manifest.get(
                    "active_allocation_prompt_sha256",
                    saved_manifest.get("allocation_prompt_sha256"),
                )
                if saved_allocation_prompts is not None:
                    allocation_prompt_changed = (
                        saved_allocation_prompts != allocation_prompt_sha256
                    )
                    can_allow_prompt_change = (
                        generator.allow_prompt_changes
                        and isinstance(saved_allocation_prompts, dict)
                        and saved_allocation_prompts.keys()
                        == allocation_prompt_sha256.keys()
                        and allocation_prompt_changed
                        and not mismatches
                    )
                    if allocation_prompt_changed and not can_allow_prompt_change:
                        mismatches.append(
                            "adaptive question-type allocation prompt fingerprint"
                        )
                elif "output_integrity" in saved_manifest:
                    logger.warning(
                        "Adaptive checkpoint has no allocation prompt fingerprint; "
                        "its original prompt cannot be verified."
                    )
                if saved_source_digest is not None and saved_source_digest != source_digest:
                    mismatches.append(
                        f"chapter content SHA-256 ({input_file}; UTF-8 text after YAML conversion "
                        f"or PDF OCR): checkpoint={saved_source_digest}, current={source_digest}"
                    )
                if "output_integrity" in saved_manifest and mismatches:
                    raise ValueError(
                        f"Chapter checkpoint settings differ: {adaptive_manifest_path}.\n"
                        + "\n".join(f"- {mismatch}" for mismatch in mismatches)
                        + "\nUse the original settings, a fresh output directory, "
                        "or --force to regenerate after reviewing existing outputs."
                    )
                if not mismatches:
                    try:
                        separate_type_allocations = (
                            parse_adaptive_question_type_plan(
                                json.dumps(
                                    {
                                        "allocations": saved_manifest.get(
                                            "question_types"
                                        )
                                    }
                                ),
                                adaptive_type_profile,
                                generation_question_count,
                            )
                        )
                    except ValueError as exc:
                        if "output_integrity" in saved_manifest:
                            raise ValueError(
                                f"Invalid chapter checkpoint allocation: {adaptive_manifest_path}"
                            ) from exc
                        logger.warning(
                            "Ignoring invalid adaptive allocation in %s: %s",
                            adaptive_manifest_path,
                            exc,
                        )
                    else:
                        reused_adaptive_manifest = True
                        previous_adaptive_manifest = saved_manifest
                        logger.info(
                            "Reusing saved adaptive question-type allocation "
                            "from %s.",
                            adaptive_manifest_path,
                        )
        if adaptive_type_profile:
            allocation_prompt = load_prompt_template(
                PROMPTS_DIR
                / "commands"
                / "generate-questions"
                / "question_type_allocation.md",
                chapter_content=markdown_text,
                source_filename=input_file.name,
                target_questions=str(generation_question_count),
                standards=effective_standard,
                type_profile=json.dumps(
                    [
                        {
                            "type": entry["name"],
                            "id": entry["id"],
                            "description": entry["description"],
                            "weight": weight,
                        }
                        for entry, weight in adaptive_type_profile
                    ],
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            allocation_snapshot = prompt_dir / (
                f"{generation_stem}_question_type_allocation_prompt.md"
            )
            allocation_batch = MultimodalBatch(
                text=allocation_prompt,
                images=batch_images,
            )
            allocation_system_instruction = (
                prompt_fragment(
                    "shared/assessment/runtime_fragments.md",
                    "question-type-planner-system",
                )
            )
            write_prompt_snapshot(
                allocation_snapshot,
                allocation_system_instruction,
                allocation_batch,
            )
            if not reused_adaptive_manifest:
                raw_plan = generator.communicator.generate(
                    system_instruction=allocation_system_instruction,
                    contents=allocation_batch,
                    output_filename=(
                        f"{generation_stem}_question_type_allocation.json"
                    ),
                    prompt_snapshot_path=allocation_snapshot,
                    purpose=f"plan question types for chapter {input_file.name}",
                )
                separate_type_allocations = (
                    parse_adaptive_question_type_plan(
                        raw_plan,
                        adaptive_type_profile,
                        generation_question_count,
                    )
                )
            allocated_count = sum(
                count for _, count in separate_type_allocations
            )
            if allocated_count < generation_question_count:
                logger.info(
                    "Adaptive question-type allocation selected %s of %s "
                    "target questions for this chapter.",
                    allocated_count,
                    generation_question_count,
                )

        adaptive_manifest: Optional[Dict[str, Any]] = None
        if adaptive_type_profile:
            assert adaptive_manifest_path is not None
            planned_output_counts: Dict[str, int] = {}
            planned_categories: Dict[str, Optional[str]] = {}
            for entry, _ in separate_type_allocations:
                suffix = re.sub(
                    r"[^a-z0-9]+", "_", entry["name"].casefold()
                ).strip("_")
                if not suffix:
                    raise ValueError(
                        "Question type has no usable filename characters: "
                        f"{entry['name']!r}"
                    )
                expected_type_count = next(
                    count
                    for allocated_entry, count in separate_type_allocations
                    if allocated_entry["name"] == entry["name"]
                )
                primary_name = f"{generation_stem}_{suffix}.xml"
                planned_output_names.append(primary_name)
                planned_output_counts[primary_name] = expected_type_count
                planned_categories[primary_name] = category_for(generator.languages)
                if separate_english_master:
                    english_name = f"{english_master_stem}_{suffix}.xml"
                    planned_output_names.append(english_name)
                    planned_output_counts[english_name] = expected_type_count
                    planned_categories[english_name] = category_for(["english"])
                for target_language in generator.translate_to:
                    target_suffix = re.sub(
                        r"[^a-z0-9]+",
                        "_",
                        target_language.strip().casefold(),
                    ).strip("_")
                    translated_name = (
                        f"{bilingual_stem}_{target_suffix}_{suffix}.xml"
                    )
                    planned_output_names.append(translated_name)
                    planned_output_counts[translated_name] = expected_type_count
                    planned_categories[translated_name] = category_for(
                        ["english", target_language]
                    )
            expected_outputs = {
                name: (planned_categories[name], count)
                for name, count in planned_output_counts.items()
            }
            existing_records = {} if generator.force_overwrite else check_chapter_records(
                paper_dir, previous_adaptive_manifest, expected_outputs,
            )
            output_prompt_provenance = (
                previous_adaptive_manifest.get(
                    "output_prompt_provenance", {}
                )
                if reused_adaptive_manifest
                else {}
            )
            for name in existing_records:
                output_prompt_provenance.setdefault(
                    name,
                    {
                        "allocation_prompt_sha256": previous_adaptive_manifest.get(
                            "allocation_prompt_sha256"
                        ),
                        "generation_prompt_sha256": previous_adaptive_manifest.get(
                            "generation_prompt_sha256"
                        ),
                        "source": "reused-existing-output",
                    },
                )
            adaptive_manifest = {
                "status": "in_progress",
                "target_questions": generation_question_count,
                "allocated_questions": sum(
                    count for _, count in separate_type_allocations
                ),
                "question_types": [
                    {"type": entry["name"], "count": count}
                    for entry, count in separate_type_allocations
                ],
                "files": planned_output_names,
                "completed_files": list(existing_records),
                "output_integrity": existing_records,
                "languages": [
                    language.strip().casefold()
                    for language in generator.languages
                    if language.strip()
                ],
                "translate_to": [
                    language.strip().casefold()
                    for language in generator.translate_to
                ],
                "spec": (
                    adaptive_checkpoint_manifest.get("spec")
                    if adaptive_checkpoint_manifest is not None
                    else {
                        "format": generator.spec_path.suffix.lower().lstrip("."),
                        "content": generator.spec_path.read_text(encoding="utf-8"),
                    }
                    if generator.spec_path is not None
                    else None
                ),
                "spec_sha256": (
                    adaptive_checkpoint_manifest.get("spec_sha256")
                    if adaptive_checkpoint_manifest is not None
                    else hashlib.sha256(generator.spec_path.read_bytes()).hexdigest()
                    if generator.spec_path is not None
                    else None
                ),
                "source_sha256": hashlib.sha256(
                    markdown_text.encode("utf-8")
                ).hexdigest(),
                "allocation_prompt_sha256": (
                    previous_adaptive_manifest.get(
                        "allocation_prompt_sha256",
                        allocation_prompt_sha256,
                    )
                    if reused_adaptive_manifest
                    else allocation_prompt_sha256
                ),
                "active_allocation_prompt_sha256": allocation_prompt_sha256,
                "generation_prompt_sha256": self.request_session.prompt_sha256,
                "output_prompt_provenance": output_prompt_provenance,
                "prompt_change_history": (
                    previous_adaptive_manifest.get(
                        "prompt_change_history", []
                    )
                    if reused_adaptive_manifest
                    else []
                ),
            }
            if allocation_prompt_changed and reused_adaptive_manifest:
                adaptive_manifest["prompt_change_history"].append(
                    prompt_change_event(
                        "adaptive-question-plan-reuse",
                        {
                            "prompt_sha256": previous_adaptive_manifest.get(
                                "active_allocation_prompt_sha256",
                                previous_adaptive_manifest.get(
                                    "allocation_prompt_sha256"
                                ),
                            )
                        },
                        {"prompt_sha256": allocation_prompt_sha256},
                    )
                )
            write_json_atomically(
                adaptive_manifest_path,
                adaptive_manifest,
            )

        return _TypePlan(
            bilingual_stem, separate_type_allocations, adaptive_manifest_path,
            adaptive_manifest, planned_output_names, expected_outputs,
        )

    def execute(self, generator: QuestionGenerator) -> List[Path]:
        """Generate, validate, and checkpoint per-type chapter artifacts."""
        input_file = self.input_file
        paper_dir = self.paper_dir
        prompt_dir = self.prompt_dir
        master_cache_dir = self.master_cache_dir
        paper_spec = self.paper_spec
        chapter_grading = self.chapter_grading
        generation_stem = self.generation_stem
        english_master_stem = self.english_master_stem
        markdown_text = self.markdown_text
        image_map = self.image_map
        configured_languages = self.configured_languages
        separate_english_master = self.separate_english_master
        item_start = self.item_start
        category_for = self.category_for
        request_session = self.request_session
        plan = self._plan(generator)
        bilingual_stem = plan.bilingual_stem
        separate_type_allocations = plan.allocations
        adaptive_manifest_path = plan.manifest_path
        adaptive_manifest = plan.manifest
        planned_output_names = plan.output_names
        expected_outputs = plan.expected_outputs
        all_output_paths: List[Path] = []

        def persist_adaptive_progress() -> None:
            if adaptive_manifest is None or adaptive_manifest_path is None:
                return
            records = check_chapter_records(
                paper_dir, adaptive_manifest, {
                    name: expected for name, expected in expected_outputs.items()
                    if not generator.force_overwrite or name in rendered_names
                },
            )
            adaptive_manifest["completed_files"] = list(records)
            adaptive_manifest["output_integrity"] = records
            provenance = adaptive_manifest.setdefault(
                "output_prompt_provenance", {}
            )
            for name in records:
                if name in rendered_names:
                    provenance[name] = {
                        "allocation_prompt_sha256": adaptive_manifest.get(
                            "allocation_prompt_sha256"
                        ),
                        "generation_prompt_sha256": request_session.prompt_sha256,
                        "source": "generated-output",
                    }
            write_json_atomically(
                adaptive_manifest_path,
                adaptive_manifest,
            )

        rendered_names: set[str] = set()
        for type_entry, type_question_count in separate_type_allocations:
            type_name = type_entry["name"]
            type_suffix = re.sub(
                r"[^a-z0-9]+", "_", type_name.casefold()
            ).strip("_")
            if not type_suffix:
                raise ValueError(
                    f"Question type has no usable filename characters: {type_name!r}"
                )
            type_contract = build_question_type_contract(
                {
                    "question_types": {
                        "mode": "exact",
                        "types": [
                            {"type": type_name, "count": type_question_count}
                        ],
                    }
                },
                generator.question_types_path,
                type_question_count,
            )
            type_generation_stem = f"{generation_stem}_{type_suffix}"
            type_english_stem = f"{english_master_stem}_{type_suffix}"
            primary_path = paper_dir / f"{type_generation_stem}.xml"
            english_master_path = paper_dir / f"{type_english_stem}.xml"


            handler = _TypeArtifactHandler(
                generator=generator,
                type_question_count=type_question_count,
                chapter_grading=chapter_grading,
                paper_spec=paper_spec,
                paper_dir=paper_dir,
                type_generation_stem=type_generation_stem,
                image_map=image_map,
                type_name=type_name,
                type_entry=type_entry,
                request_session=request_session,
            )
            primary_is_valid = handler.output_is_valid(primary_path)
            english_master_is_valid = (
                handler.output_is_valid(english_master_path)
                if separate_english_master
                else False
            )




            translation_outputs = [
                (
                    target_language,
                    paper_dir
                    / (
                        f"{bilingual_stem}_"
                        f"{re.sub('[^a-z0-9]+', '_', target_language.strip().casefold()).strip('_')}_"
                        f"{type_suffix}.xml"
                    ),
                )
                for target_language in generator.translate_to
            ]
            needs_translation = any(
                not handler.output_is_valid(path)
                for _, path in translation_outputs
            )
            type_english_master = (
                handler.generate_question_type_artifact(
                    ["english"],
                    type_english_stem,
                    "english_master",
                    request_question_count=type_question_count,
                    request_question_type_contract=type_contract,
                )
                if separate_english_master
                and (not english_master_is_valid or needs_translation)
                else None
            )
            if primary_is_valid:
                type_raw_output = None
                all_output_paths.append(primary_path)
            else:
                type_raw_output = handler.generate_question_type_artifact(
                    generator.languages,
                    type_generation_stem,
                    "generation",
                    request_question_count=type_question_count,
                    request_question_type_contract=type_contract,
                )
                handler.require_type_count(type_raw_output, "generation output")
                primary_path = generator.renderer.render(
                    type_raw_output,
                    paper_dir,
                    type_generation_stem,
                    image_map,
                )
                all_output_paths.append(primary_path)

            if type_english_master is None and english_master_is_valid:
                all_output_paths.append(english_master_path)

            if type_english_master is not None:
                handler.require_type_count(type_english_master, "English master")
                english_master_path = generator.renderer.render(
                    type_english_master,
                    paper_dir,
                    type_english_stem,
                    image_map,
                    category_path=category_for(["english"]),
                )
                all_output_paths.append(english_master_path)

            if separate_english_master and (type_english_master is not None or english_master_is_valid):
                translation_source = (
                    type_english_master
                    if type_english_master is not None
                    else english_master_path.read_text(encoding="utf-8")
                )
            elif generator.translate_to:
                translation_source = (
                    type_raw_output
                    if type_raw_output is not None
                    else primary_path.read_text(encoding="utf-8")
                )
            else:
                translation_source = ""

            if (
                generator.translate_to
                and not separate_english_master
                and configured_languages != ["english"]
            ):
                raise ValueError(
                    "Separate-by-type translations require English in --languages "
                    "or a separate English-master generation."
                )

            for target_language in generator.translate_to:
                target_suffix = re.sub(
                    r"[^a-z0-9]+",
                    "_",
                    target_language.strip().casefold(),
                ).strip("_")
                translated_stem = (
                    f"{bilingual_stem}_{target_suffix}"
                    f"_{type_suffix}"
                )
                translated_path = paper_dir / f"{translated_stem}.xml"
                metadata_path = (
                    master_cache_dir
                    / f"{translated_stem}.translation.json"
                )
                existing_translation_valid = handler.output_is_valid(
                    translated_path
                )
                if existing_translation_valid and (
                    not generator.allow_prompt_changes
                    or not metadata_path.is_file()
                ):
                    all_output_paths.append(translated_path)
                    continue
                cached_translation = False
                cached_translation_prompt_change = False
                translation_metadata = None
                if (
                    not generator.force_overwrite
                    and request_session.master_cache_key is not None
                    and translated_path.is_file()
                    and translated_path.stat().st_size > 0
                    and metadata_path.is_file()
                ):
                    metadata = json.loads(
                        metadata_path.read_text(encoding="utf-8")
                    )
                    translation_metadata = metadata
                    if (
                        metadata.get("master_cache_key") == request_session.master_cache_key
                        and metadata.get("target_language")
                        == target_language.casefold()
                    ):
                        try:
                            translated_root = ET.parse(translated_path).getroot()
                            cached_count = sum(
                                node.tag == "question"
                                and node.get("type") != "category"
                                for node in translated_root
                            )
                            cached_translation = (
                                translated_root.tag == "quiz"
                                and cached_count == type_question_count
                            )
                        except ET.ParseError:
                            cached_translation = False
                    cached_translation_prompt_change = bool(
                        not cached_translation
                        and generator.allow_prompt_changes
                        and request_session.master_request_provenance is not None
                        and metadata.get("request_identity_sha256")
                        == request_session.master_request_provenance.get(
                            "request_identity_sha256"
                        )
                        and isinstance(
                            metadata.get("result_prompt_sha256"), dict
                        )
                        and metadata.get("result_prompt_sha256")
                        != request_session.master_request_provenance.get(
                            "prompt_sha256"
                        )
                        and metadata.get("result_prompt_sha256", {}).keys()
                        == request_session.master_request_provenance.get(
                            "prompt_sha256", {}
                        ).keys()
                    )
                    cached_translation = (
                        cached_translation or cached_translation_prompt_change
                    )
                if cached_translation:
                    if cached_translation_prompt_change and translation_metadata:
                        translation_metadata.setdefault(
                            "prompt_change_history", []
                        ).append(
                            prompt_change_event(
                                "adaptive-question-translation-cache-reuse",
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
                        write_json_atomically(metadata_path, translation_metadata)
                        logger.warning(
                            "Reusing an adaptive question translation from an older prompt; "
                            "provenance retained in %s.",
                            metadata_path,
                        )
                    all_output_paths.append(translated_path)
                    continue
                if existing_translation_valid:
                    all_output_paths.append(translated_path)
                    continue

                translated = translate_assessment_artifact(
                    generator.communicator,
                    remove_moodle_categories(translation_source),
                    target_language,
                    "xml",
                    output_filename=translated_path.name,
                    prompt_snapshot_path=prompt_dir
                    / f"{translated_stem}_translation_prompt.md",
                    force=generator.force_overwrite,
                    allow_prompt_changes=generator.allow_prompt_changes,
                )
                handler.require_type_count(translated, "translated output")
                all_output_paths.append(
                    generator.renderer.render(
                        translated,
                        paper_dir,
                        translated_stem,
                        image_map,
                        category_path=category_for(["english", target_language]),
                    )
                )
                if request_session.master_cache_key is not None:
                    metadata_path.parent.mkdir(parents=True, exist_ok=True)
                    temporary_metadata_path = metadata_path.with_suffix(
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
                    temporary_metadata_path.replace(metadata_path)

            rendered_names.update(path.name for path in all_output_paths)
            persist_adaptive_progress()
            _cleanup_type_chunk_artifacts(paper_dir, type_generation_stem)
            _cleanup_type_chunk_artifacts(paper_dir, type_english_stem)

            logger.info(
                "Saved separate question-type output for %s (%s questions).",
                type_name,
                type_question_count,
            )

        if adaptive_manifest is not None and adaptive_manifest_path is not None:
            persist_adaptive_progress()
            if adaptive_manifest["completed_files"] != planned_output_names:
                missing_outputs = sorted(
                    set(planned_output_names)
                    - set(adaptive_manifest["completed_files"])
                )
                raise ValueError(
                    "Adaptive generation did not produce all valid outputs: "
                    + ", ".join(missing_outputs)
                )
            adaptive_manifest["status"] = "completed"
            write_json_atomically(
                adaptive_manifest_path,
                adaptive_manifest,
            )
            all_output_paths.append(adaptive_manifest_path)

        elapsed = time.perf_counter() - item_start
        logger.info(
            "⏱️ [GENERATE-QUESTIONS] %s completed in %.2f seconds "
            "(%.2f minutes)",
            input_file.name,
            elapsed,
            elapsed / 60.0,
        )
        record_chapter_outputs(input_file, markdown_text, all_output_paths)
        return all_output_paths



@dataclass
class _TypeArtifactHandler:
    generator: QuestionGenerator
    type_question_count: int
    chapter_grading: Optional[Dict[str, Any]]
    paper_spec: Dict[str, Any]
    paper_dir: Path
    type_generation_stem: str
    image_map: Dict[str, str]
    type_name: str
    type_entry: Dict[str, Any]
    request_session: QuestionRequestSession

    def output_is_valid(self, path: Path) -> bool:
        generator = self.generator
        type_question_count = self.type_question_count
        chapter_grading = self.chapter_grading
        paper_spec = self.paper_spec
        valid = (
            not generator.force_overwrite
            and is_valid_moodle_xml_question_file(
                path,
                type_question_count,
            )
        )
        if valid and chapter_grading is not None:
            validate_single_choice_xml(ET.parse(path).getroot(), chapter_grading)
        elif valid and grading_policies(paper_spec):
            root = ET.parse(path).getroot()
            finalized = finalize_generated_grading(root, paper_spec)
            valid = format_moodle_xml(ET.tostring(root, encoding="unicode")) == format_moodle_xml(
                ET.tostring(finalized, encoding="unicode")
            )
        return valid

    def save_failed_type_artifact(
        self,
        artifact: str,
        output_stem: str,
    ) -> Path:
        paper_dir = self.paper_dir
        digest = hashlib.sha256(
            artifact.encode("utf-8")
        ).hexdigest()[:12]
        failed_directory = paper_dir / ".failed"
        if failed_directory.is_symlink():
            raise ValueError(
                "Refusing to save a failed XML artifact through a "
                f"symlink: {failed_directory}"
            )
        failed_path = failed_directory / (
            f"{output_stem}_failed_{digest}.xml"
        )
        write_text_atomically(failed_path, artifact)
        return failed_path

    def require_type_count(
        self,
        artifact: str,
        label: str,
        expected_count: Optional[int] = None,
        output_stem: Optional[str] = None,
    ) -> str:
        type_question_count = self.type_question_count
        type_generation_stem = self.type_generation_stem
        image_map = self.image_map
        type_name = self.type_name
        chapter_grading = self.chapter_grading
        paper_spec = self.paper_spec
        expected = (
            type_question_count
            if expected_count is None
            else expected_count
        )
        diagnostic_stem = output_stem or type_generation_stem
        candidate = fix_and_inject_moodle_xml(artifact, image_map)
        try:
            root = ET.fromstring(candidate)
        except ET.ParseError as exc:
            failed_path = self.save_failed_type_artifact(
                candidate, diagnostic_stem
            )
            raise ValueError(
                f"Generated {label} for question type '{type_name}' "
                "is not valid Moodle XML. Failed artifact saved to "
                f"{failed_path}."
            ) from exc
        actual_count = sum(
            node.tag == "question" and node.get("type") != "category"
            for node in root
        )
        if root.tag != "quiz" or actual_count != expected:
            failed_path = self.save_failed_type_artifact(
                candidate, diagnostic_stem
            )
            raise ValueError(
                f"Generated {actual_count} questions for type "
                f"'{type_name}', expected exactly {expected}, or the "
                f"document root was not <quiz>. Failed artifact saved "
                f"to {failed_path}."
            )
        if chapter_grading is not None:
            validate_single_choice_xml(root, chapter_grading)
        elif grading_policies(paper_spec):
            candidate = ET.tostring(finalize_generated_grading(root, paper_spec), encoding="unicode")
        return candidate

    def generate_question_type_artifact(
        self,
        languages: List[str],
        output_stem: str,
        label: str,
        *,
        request_question_count: int,
        request_question_type_contract: str,
    ) -> str:
        generator = self.generator
        generate_for_languages = self.request_session.generate
        paper_dir = self.paper_dir
        type_entry = self.type_entry
        type_name = self.type_name
        chunk_request_keys = self.request_session.chunk_request_keys
        if (
            not generator.split_large_question_types
            or request_question_count <= generator.question_type_chunk_size
        ):
            return generate_for_languages(
                languages,
                output_stem,
                label,
                request_question_count=request_question_count,
                request_question_type_contract=(
                    request_question_type_contract
                ),
            )

        chunk_counts = []
        remaining = request_question_count
        while remaining:
            chunk_count = min(
                remaining, generator.question_type_chunk_size
            )
            chunk_counts.append(chunk_count)
            remaining -= chunk_count

        chunk_directory = (
            paper_dir / ".question_type_chunks" / output_stem
        )
        if (
            chunk_directory.parent.is_symlink()
            or chunk_directory.is_symlink()
        ):
            raise ValueError(
                "Refusing a symlink in the question-type chunk "
                f"checkpoint path: {chunk_directory}"
            )
        chunk_directory.mkdir(parents=True, exist_ok=True)
        merged_root = ET.Element("quiz")
        for chunk_number, chunk_count in enumerate(
            chunk_counts, start=1
        ):
            chunk_stem = (
                f"{output_stem}_part_{chunk_number:03d}"
            )
            chunk_label = (
                f"{label}_part_{chunk_number:03d}"
            )
            chunk_cache_path = (
                chunk_directory
                / f"{chunk_label}.xml"
            )
            chunk_contract = build_question_type_contract(
                {
                    "question_types": {
                        "mode": "exact",
                        "types": [
                            {
                                "type": type_entry["id"],
                                "count": chunk_count,
                            }
                        ],
                    }
                },
                generator.question_types_path,
                chunk_count,
            )
            logger.info(
                "Generating question type %s in chunk %s/%s "
                "(%s questions).",
                type_name,
                chunk_number,
                len(chunk_counts),
                chunk_count,
            )
            chunk_artifact = generate_for_languages(
                languages,
                chunk_stem,
                chunk_label,
                request_question_count=chunk_count,
                request_question_type_contract=chunk_contract,
                chunk_cache_path=chunk_cache_path,
            )
            try:
                normalized_chunk = self.require_type_count(
                    chunk_artifact,
                    f"{label} chunk {chunk_number}",
                    expected_count=chunk_count,
                    output_stem=chunk_stem,
                )
            except ValueError:
                for stale_path in (
                    chunk_cache_path,
                    chunk_cache_path.with_suffix(".json"),
                ):
                    if stale_path.is_file():
                        stale_path.unlink()
                raise

            write_text_atomically(
                chunk_cache_path, normalized_chunk
            )
            write_json_atomically(
                chunk_cache_path.with_suffix(".json"),
                {
                    "prompt_sha256": chunk_request_keys[
                        chunk_cache_path
                    ],
                    "request_identity_sha256": self.request_session
                    .chunk_request_provenance[chunk_cache_path][
                        "request_identity_sha256"
                    ],
                    "result_prompt_sha256": self.request_session.chunk_request_provenance[
                        chunk_cache_path
                    ]["prompt_sha256"],
                    "active_prompt_sha256": self.request_session.chunk_request_provenance[
                        chunk_cache_path
                    ]["prompt_sha256"],
                    "artifact_sha256": hashlib.sha256(
                        normalized_chunk.encode("utf-8")
                    ).hexdigest(),
                    "prompt_change_history": [],
                },
            )
            chunk_root = ET.fromstring(normalized_chunk)
            for node in chunk_root:
                if not (
                    node.tag == "question"
                    and node.get("type") == "category"
                ):
                    merged_root.append(node)
        return ET.tostring(merged_root, encoding="unicode")


def is_valid_moodle_xml_question_file(
    path: Path,
    expected_question_count: int,
) -> bool:
    """Return whether an existing file is Moodle XML with the expected count."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return False
    actual_question_count = sum(
        node.tag == "question" and node.get("type") != "category"
        for node in root
    )
    return root.tag == "quiz" and actual_question_count == expected_question_count


def _cleanup_type_chunk_artifacts(paper_dir: Path, output_stem: str) -> None:
    chunk_directory = paper_dir / ".question_type_chunks" / output_stem
    if chunk_directory.parent.is_symlink():
        raise ValueError(
            "Refusing to clean question-type chunks through a "
            f"symlink: {chunk_directory.parent}"
        )
    if not chunk_directory.exists():
        return
    if chunk_directory.is_symlink() or not chunk_directory.is_dir():
        raise ValueError(
            "Refusing to clean unexpected question-type chunk "
            f"path: {chunk_directory}"
        )
    for chunk_path in chunk_directory.iterdir():
        if (
            chunk_path.is_symlink()
            or not chunk_path.is_file()
            or re.fullmatch(
                r"(?:generation|english_master)_part_\d{3}\.(?:xml|json)",
                chunk_path.name,
            ) is None
        ):
            raise ValueError(
                "Refusing to clean unexpected question-type "
                f"chunk artifact: {chunk_path}"
            )
        chunk_path.unlink()
    chunk_directory.rmdir()
    if not any(chunk_directory.parent.iterdir()):
        chunk_directory.parent.rmdir()
