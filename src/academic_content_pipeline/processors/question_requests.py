"""Build, cache, and validate chapter question-generation requests."""

from __future__ import annotations

import hashlib
import json
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Optional

from ..ai_communicators import ImageAttachment, MultimodalBatch
from ..pipeline_utils import build_language_instructions, load_prompt_template, write_prompt_snapshot
from ..prompt_sections import prompt_fragment
from ..prompt_change_provenance import prompt_change_event
from .difficulty import build_chapter_difficulty_contract, build_chapter_difficulty_hint
from .shared import _check_preserved_questions, _repair_malformed_xml, _xml_syntax_error, write_text_atomically

if TYPE_CHECKING:
    from .questions import QuestionGenerator

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")


@dataclass
class QuestionRequestSession:
    generator: QuestionGenerator
    input_file: Path
    paper_dir: Path
    prompt_dir: Path
    master_cache_dir: Path
    generation_question_count: int
    markdown_text: str
    paper_header: str
    question_type_contract: str
    question_count_contract: str
    difficulty_count_contract: str = ""
    effective_standard: str = ""
    duration_line: str = ""
    system_instruction: str = ""
    batch_images: List[ImageAttachment] = field(default_factory=list)
    intermediate_ext: str = "xml"
    validate_generated_xml: Optional[Callable[[str, Optional[int]], str]] = None
    exact_question_count_required: bool = False
    effective_difficulty_mix: Optional[str] = None
    prompt_sha256: Dict[str, str | None] = field(default_factory=dict)
    request_context: Dict[str, object] = field(default_factory=dict)
    master_cache_key: Optional[str] = None
    master_request_provenance: Optional[Dict[str, object]] = None
    chunk_request_keys: Dict[Path, str] = field(default_factory=dict)
    chunk_request_provenance: Dict[Path, Dict[str, object]] = field(default_factory=dict)

    def generate(
        self,
        languages: List[str],
        output_stem: str,
        label: str,
        *,
        request_question_count: int | None = None,
        request_question_type_contract: str | None = None,
        chunk_cache_path: Optional[Path] = None,
    ) -> str:
        generator = self.generator
        input_file = self.input_file
        paper_dir = self.paper_dir
        prompt_dir = self.prompt_dir
        master_cache_dir = self.master_cache_dir
        generation_question_count = self.generation_question_count
        markdown_text = self.markdown_text
        paper_header = self.paper_header
        question_type_contract = self.question_type_contract
        question_count_contract = self.question_count_contract
        effective_standard = self.effective_standard
        duration_line = self.duration_line
        system_instruction = self.system_instruction
        batch_images = self.batch_images
        intermediate_ext = self.intermediate_ext
        validate_generated_xml = self.validate_generated_xml
        assert validate_generated_xml is not None
        requested_count = (
            generation_question_count
            if request_question_count is None
            else request_question_count
        )
        exact_count_required = (
            request_question_count is not None
            or generator.separate_by_question_type
            or generator.num_papers > 1
            or self.exact_question_count_required
        )
        difficulty_mix_value = (
            self.effective_difficulty_mix
            if self.effective_difficulty_mix is not None
            else generator.difficulty_mix
        )
        difficulty_hint = build_chapter_difficulty_hint(
            difficulty_mix_value,
            exact_total_required=exact_count_required,
        )
        difficulty_contract = build_chapter_difficulty_contract(
            requested_count,
            difficulty_mix_value,
            exact_total_required=exact_count_required,
        )
        expected_xml_count = requested_count if generator.separate_by_question_type else None
        lang_instruction, lang_tags = build_language_instructions(
            languages, output_format=generator.output_format, pdf_engine=generator.pdf_engine
        )
        all_tags = [tag.strip() for tag in generator.tags.split(",") if tag.strip()] + lang_tags
        prompt_text = load_prompt_template(
            PROMPTS_DIR / "commands" / "generate-questions" / "generation_request.md",
            chapter_content=markdown_text,
            paper_header=paper_header,
            question_type_contract=(
                question_type_contract
                if request_question_type_contract is None
                else request_question_type_contract
            ),
            question_count=str(requested_count),
            question_count_contract=(
                question_count_contract
                if request_question_count is None
                else prompt_fragment(
                    "shared/assessment/runtime_fragments.md",
                    "chunk-question-count",
                    requested_count=f'{requested_count}',
                )
            ),
            difficulty_mix=difficulty_hint,
            difficulty_count_contract=difficulty_contract,
            languages=", ".join(languages),
            standards=effective_standard,
            global_tags=", ".join(all_tags),
            output_format=generator.output_format.upper(),
            pdf_engine=generator.pdf_engine.upper(),
            duration_line=duration_line,
            language_instruction=lang_instruction,
        )
        normalized_languages = [
            language.strip().lower()
            for language in languages
            if language and language.strip()
        ]
        is_english_master = bool(generator.translate_to) and normalized_languages == [
            "english"
        ]
        cache_path: Optional[Path] = None
        request_digest = hashlib.sha256()
        request_digest.update(system_instruction.encode("utf-8"))
        request_digest.update(prompt_text.encode("utf-8"))
        request_digest.update(
            type(generator.communicator).__qualname__.encode("utf-8")
        )
        request_digest.update(
            str(getattr(generator.communicator, "model_name", "")).encode("utf-8")
        )
        for image in batch_images:
            request_digest.update(image.reference_id.encode("utf-8"))
            image_bytes = image.to_bytes()
            if image_bytes is not None:
                request_digest.update(image_bytes)
            else:
                request_digest.update(str(image.source).encode("utf-8"))
        request_sha256 = request_digest.hexdigest()
        request_identity_payload = {
            **self.request_context,
            "source_sha256": hashlib.sha256(
                markdown_text.encode("utf-8")
            ).hexdigest(),
            "request_variables": {
                "question_count": requested_count,
                "question_type_contract": (
                    question_type_contract
                    if request_question_type_contract is None
                    else request_question_type_contract
                ),
                "question_count_contract": (
                    question_count_contract
                    if request_question_count is None
                    else prompt_fragment(
                        "shared/assessment/runtime_fragments.md",
                        "chunk-question-count",
                        requested_count=f"{requested_count}",
                    )
                ),
                "difficulty_hint": difficulty_hint,
                "difficulty_contract": difficulty_contract,
                "languages": normalized_languages,
                "paper_header": paper_header,
                "duration_line": duration_line,
                "standards": effective_standard,
            },
            "images_sha256": [
                [
                    image.reference_id,
                    hashlib.sha256(image.to_bytes() or b"").hexdigest(),
                ]
                for image in batch_images
            ],
            "communicator": type(generator.communicator).__qualname__,
            "model_name": str(getattr(generator.communicator, "model_name", "")),
        }
        request_identity_sha256 = hashlib.sha256(
            json.dumps(
                request_identity_payload,
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        request_provenance = {
            "request_identity_sha256": request_identity_sha256,
            "prompt_sha256": self.prompt_sha256,
        }
        snapshot_path = prompt_dir / f"{output_stem}_{label}_prompt.md"
        if chunk_cache_path is not None:
            self.chunk_request_keys[chunk_cache_path] = request_sha256
            self.chunk_request_provenance[chunk_cache_path] = request_provenance
        if is_english_master:
            self.master_cache_key = request_sha256
            self.master_request_provenance = request_provenance
            if chunk_cache_path is None:
                cache_path = master_cache_dir / f"{output_stem}.json"
            if (
                cache_path is not None
                and cache_path.is_file()
                and not generator.force_overwrite
            ):
                cache_payload = json.loads(cache_path.read_text(encoding="utf-8"))
                exact_match = cache_payload.get("cache_key") == self.master_cache_key
                active_prompt_sha256 = cache_payload.get(
                    "active_prompt_sha256",
                    cache_payload.get("prompt_sha256"),
                )
                previously_allowed_match = bool(
                    generator.allow_prompt_changes
                    and not exact_match
                    and cache_payload.get("request_identity_sha256")
                    == request_identity_sha256
                    and active_prompt_sha256 == self.prompt_sha256
                )
                prompt_only_match = bool(
                    generator.allow_prompt_changes
                    and not exact_match
                    and cache_payload.get("request_identity_sha256")
                    == request_identity_sha256
                    and isinstance(active_prompt_sha256, dict)
                    and active_prompt_sha256 != self.prompt_sha256
                    and active_prompt_sha256.keys()
                    == self.prompt_sha256.keys()
                )
                if (
                    generator.allow_prompt_changes
                    and not exact_match
                    and not prompt_only_match
                ):
                    logger.info(
                        "Not reusing English master %s: the saved request does not prove a prompt-only change (source, scoring, or cache provenance differs).",
                        cache_path,
                    )
                if exact_match or previously_allowed_match or prompt_only_match:
                    cached_artifact = cache_payload.get("artifact")
                    if not isinstance(cached_artifact, str) or not cached_artifact.strip():
                        if generator.output_format != "xml":
                            raise ValueError(f"English master cache is invalid: {cache_path}")
                        logger.warning("Ignoring empty English master cache %s.", cache_path)
                    else:
                        try:
                            if generator.output_format == "xml":
                                cached_artifact = validate_generated_xml(cached_artifact, expected_xml_count)
                        except ValueError as exc:
                            logger.warning("Ignoring invalid English master cache %s: %s", cache_path, exc)
                        else:
                            if prompt_only_match:
                                cache_payload.setdefault(
                                    "prompt_change_history", []
                                ).append(
                                    prompt_change_event(
                                        "question-master-cache-reuse",
                                        {
                                            "prompt_sha256": active_prompt_sha256
                                        },
                                        {"prompt_sha256": self.prompt_sha256},
                                    )
                                )
                            if prompt_only_match or previously_allowed_match:
                                cache_payload["active_prompt_sha256"] = (
                                    self.prompt_sha256
                                )
                                cache_path.write_text(
                                    json.dumps(
                                        cache_payload,
                                        ensure_ascii=False,
                                    ),
                                    encoding="utf-8",
                                )
                                logger.warning(
                                    "Reusing an English master generated with older prompts; "
                                    "its original prompt fingerprint is retained in %s.",
                                    cache_path,
                                )
                            logger.info("Reusing unchanged English master: %s", cache_path)
                            return cached_artifact

        if chunk_cache_path is not None:
            chunk_metadata_path = chunk_cache_path.with_suffix(".json")
            if (
                chunk_cache_path.is_symlink()
                or chunk_metadata_path.is_symlink()
            ):
                raise ValueError(
                    "Refusing to use a symlink as a question-type chunk "
                    f"checkpoint: {chunk_cache_path}"
                )
            if (
                not generator.force_overwrite
                and chunk_cache_path.is_file()
                and chunk_metadata_path.is_file()
            ):
                try:
                    chunk_metadata = json.loads(
                        chunk_metadata_path.read_text(encoding="utf-8")
                    )
                    cached_chunk = chunk_cache_path.read_text(encoding="utf-8")
                except (OSError, json.JSONDecodeError) as exc:
                    logger.warning(
                        "Ignoring invalid question-type chunk checkpoint %s: %s",
                        chunk_metadata_path,
                        exc,
                    )
                else:
                    exact_match = (
                        isinstance(chunk_metadata, dict)
                        and chunk_metadata.get("prompt_sha256")
                        == request_sha256
                        and chunk_metadata.get("artifact_sha256")
                        == hashlib.sha256(
                            cached_chunk.encode("utf-8")
                        ).hexdigest()
                    )
                    prompt_only_match = bool(
                        isinstance(chunk_metadata, dict)
                        and generator.allow_prompt_changes
                        and chunk_metadata.get("request_identity_sha256")
                        == request_identity_sha256
                        and isinstance(
                            chunk_metadata.get(
                                "active_prompt_sha256",
                                chunk_metadata.get("result_prompt_sha256"),
                            ),
                            dict,
                        )
                        and chunk_metadata.get(
                            "active_prompt_sha256",
                            chunk_metadata.get("result_prompt_sha256"),
                        )
                        != self.prompt_sha256
                        and chunk_metadata.get(
                            "active_prompt_sha256",
                            chunk_metadata.get("result_prompt_sha256", {}),
                        ).keys()
                        == self.prompt_sha256.keys()
                        and chunk_metadata.get("artifact_sha256")
                        == hashlib.sha256(
                            cached_chunk.encode("utf-8")
                        ).hexdigest()
                    )
                    if (
                        generator.allow_prompt_changes
                        and not exact_match
                        and not prompt_only_match
                    ):
                        logger.info(
                            "Not reusing question chunk %s: the request digest includes changed source/scoring inputs or lacks prompt-only provenance.",
                            chunk_cache_path,
                        )
                    previously_allowed_match = bool(
                        isinstance(chunk_metadata, dict)
                        and generator.allow_prompt_changes
                        and chunk_metadata.get("request_identity_sha256")
                        == request_identity_sha256
                        and chunk_metadata.get(
                            "active_prompt_sha256",
                            chunk_metadata.get("result_prompt_sha256"),
                        )
                        == self.prompt_sha256
                        and chunk_metadata.get("artifact_sha256")
                        == hashlib.sha256(
                            cached_chunk.encode("utf-8")
                        ).hexdigest()
                    )
                    if exact_match or prompt_only_match or previously_allowed_match:
                        try:
                            cached_chunk = validate_generated_xml(cached_chunk, expected_xml_count)
                        except ValueError as exc:
                            logger.warning("Ignoring invalid question-type chunk %s: %s", chunk_cache_path, exc)
                        else:
                            if prompt_only_match:
                                chunk_metadata.setdefault(
                                    "prompt_change_history", []
                                ).append(
                                    prompt_change_event(
                                        "question-type-chunk-reuse",
                                        {
                                            "prompt_sha256": chunk_metadata.get(
                                                "active_prompt_sha256",
                                                chunk_metadata.get(
                                                    "result_prompt_sha256"
                                                ),
                                            )
                                        },
                                        {"prompt_sha256": self.prompt_sha256},
                                    )
                                )
                                logger.warning(
                                    "Reusing a completed question chunk generated with older prompts: %s",
                                    chunk_cache_path,
                                )
                            if prompt_only_match or previously_allowed_match:
                                chunk_metadata["active_prompt_sha256"] = (
                                    self.prompt_sha256
                                )
                                write_text_atomically(
                                    chunk_metadata_path,
                                    json.dumps(
                                        chunk_metadata,
                                        ensure_ascii=False,
                                        indent=2,
                                    )
                                    + "\n",
                                )
                            logger.info(
                                "Reusing completed question-type chunk: %s",
                                chunk_cache_path,
                            )
                            return cached_chunk

        multimodal_batch = MultimodalBatch(text=prompt_text, images=batch_images)
        extension = intermediate_ext if generator.output_format == "pdf" else "xml"
        write_prompt_snapshot(snapshot_path, system_instruction, multimodal_batch)
        validation_attempts = 3 if generator.output_format == "xml" else 1
        for attempt in range(1, validation_attempts + 1):
            generated = generator.communicator.generate(
                system_instruction=system_instruction,
                contents=multimodal_batch,
                output_filename=f"{output_stem}.{extension}",
                prompt_snapshot_path=snapshot_path,
                purpose=f"generate chapter questions for {input_file.name} ({label}, {output_stem})",
            )
            if generator.output_format != "xml":
                if not generated or not generated.strip():
                    raise ValueError(f"AI returned an empty response for chapter input: {input_file}")
                break
            try:
                generated = validate_generated_xml(generated, expected_xml_count)
                break
            except ValueError as exc:
                artifact = generated if isinstance(generated, str) else repr(generated)
                digest = hashlib.sha256(artifact.encode("utf-8")).hexdigest()[:12]
                failed_directory = paper_dir / ".failed"
                if failed_directory.is_symlink():
                    raise ValueError(f"Refusing to save a failed XML artifact through a symlink: {failed_directory}") from exc
                failed_path = failed_directory / f"{output_stem}_failed_{digest}.xml"
                write_text_atomically(failed_path, artifact)
                logger.warning(
                    "Invalid generated XML for %s (attempt %d/%d): %s; saved to %s",
                    output_stem, attempt, validation_attempts, exc, failed_path,
                )
                syntax_error = _xml_syntax_error(generated) if generator.repair_invalid_xml else None
                if syntax_error:
                    repaired = _repair_malformed_xml(
                        generator.communicator, generated, syntax_error,
                        failed_directory, output_stem,
                    )
                    try:
                        repair_error = _xml_syntax_error(repaired)
                        if repair_error:
                            raise ValueError(repair_error)
                        _check_preserved_questions(generated, repaired)
                        generated = validate_generated_xml(repaired, expected_xml_count)
                    except (ValueError, ET.ParseError) as repair_exc:
                        logger.warning("AI XML repair failed for %s: %s", output_stem, repair_exc)
                    else:
                        break
                if attempt == validation_attempts:
                    raise ValueError(
                        f"Generated XML failed validation after {validation_attempts} attempts: {exc}. "
                        f"Failed artifact saved to {failed_path}."
                    ) from exc
                multimodal_batch = MultimodalBatch(
                    text=prompt_text + prompt_fragment(
                        "shared/assessment/runtime_fragments.md",
                        "question-xml-retry",
                        exc=f'{exc}',
                    ),
                    images=batch_images,
                )
                write_prompt_snapshot(snapshot_path, system_instruction, multimodal_batch)
        if cache_path is not None and self.master_cache_key is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_cache_path = cache_path.with_suffix(".json.tmp")
            temporary_cache_path.write_text(
                json.dumps(
                    {
                        "cache_key": self.master_cache_key,
                        "request_identity_sha256": request_identity_sha256,
                        "prompt_sha256": self.prompt_sha256,
                        "active_prompt_sha256": self.prompt_sha256,
                        "artifact": generated,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            temporary_cache_path.replace(cache_path)
        return generated
