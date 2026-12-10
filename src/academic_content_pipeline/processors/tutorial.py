"""Tutorial content processing."""

import hashlib
import json
import logging
import os
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from ..ai_communicators import (
    BaseAICommunicator, BatchAPIBackend, ImageAttachment, MultimodalBatch,
    RemoteSandboxBackend, SingleShotBackend,
)
from ..mistral_ocr import MistralOCREngine
from ..chapter_sources import (
    chapter_metadata, is_chapter_source, load_chapter_text, load_syllabus, record_chapter_outputs,
)
from ..tutorial_quality import (
    exam_level_guidance, syllabus_html_contract, syllabus_items, tutorial_guidance,
    validate_syllabus_html, validate_tutorial_math_html, validate_html_document,
    validate_tutorial_blocks_preserved,
)
from ..prompt_sections import prompt_section
from ..prompt_change_provenance import (
    prompt_change_event,
    prompt_only_configuration_change,
)
from ..output_renderers import OutputRenderer
from ..pipeline_utils import (
    build_language_instructions, load_prompt_template, unique_image_items, write_prompt_snapshot,
)
from .shared import build_generated_output_stem, resolve_output_layout, write_text_atomically

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")
MAX_TUTORIAL_CORRECTIONS = 3


@dataclass(frozen=True)
class TutorialPromptSpec:
    prompt_path: Path
    intermediate_extension: str


class TutorialPromptResolver:
    """Resolve the tutorial prompt for a specific engine without any fallback path."""

    def __init__(self, prompt_root: Path):
        self.prompt_root = Path(prompt_root)

    def resolve(self, pdf_engine: str) -> TutorialPromptSpec:
        engine_name = str(pdf_engine).lower().strip()
        prompt_path = self.prompt_root / engine_name / "tutorial_request.md"
        if not prompt_path.exists():
            raise FileNotFoundError(f"Tutorial prompt not found for PDF engine '{engine_name}'.")
        return TutorialPromptSpec(
            prompt_path=prompt_path,
            intermediate_extension="tex" if engine_name == "tex" else "html",
        )


class TutorialSystemPromptResolver:
    """Resolve the tutorial system prompt for the selected engine without fallback behavior."""

    def __init__(self, prompt_root: Path):
        self.prompt_root = Path(prompt_root)

    def resolve(self, pdf_engine: str) -> Path:
        engine_name = str(pdf_engine).lower().strip()
        prompt_path = self.prompt_root / engine_name / "tutorial_system.md"
        if not prompt_path.exists():
            raise FileNotFoundError(f"Tutorial system prompt not found for PDF engine '{engine_name}'.")
        return prompt_path


def build_tutorial_system_instruction(pdf_engine: str = "html") -> str:
    """Load the engine-specific tutorial system instruction from the markdown prompt file."""
    resolver = TutorialSystemPromptResolver(PROMPTS_DIR / "commands" / "generate-tutorial")
    return resolver.resolve(pdf_engine).read_text(encoding="utf-8").strip()


def build_tutorial_language_instruction(languages: List[str], pdf_engine: str = "html") -> str:
    """Build tutorial-specific language guidance from the markdown rules file."""
    clean_langs = [lang.strip().lower() for lang in languages if lang and lang.strip()]
    if not clean_langs:
        clean_langs = ["english"]

    if len(clean_langs) == 1 and clean_langs[0] != "english":
        target_lang = clean_langs[0].capitalize()
        structure_instruction = prompt_section(
            "commands/generate-tutorial/tutorial_runtime.md",
            "Single language HTML structure" if pdf_engine.lower() == "html" else "Single language TeX structure",
        )
        return prompt_section(
            "commands/generate-tutorial/tutorial_runtime.md", "Single language",
            language=target_lang, structure=structure_instruction,
        )

    primary_lang = "english" if "english" in clean_langs else clean_langs[0]
    secondary_langs = [lang for lang in clean_langs if lang != primary_lang]

    if not secondary_langs:
        return prompt_section("commands/generate-tutorial/tutorial_runtime.md", "English")

    tutorial_rules = (PROMPTS_DIR / "commands" / "generate-tutorial" / "tutorial_language_rules.md").read_text(encoding="utf-8").strip()
    prefix = prompt_section(
        "commands/generate-tutorial/tutorial_runtime.md", "Multilingual prefix",
        primary=primary_lang, languages=", ".join(clean_langs),
    )
    return f"{prefix}\n\n{tutorial_rules}"


class TutorialGenerator:
    """Generate exam-oriented HTML tutorials, optionally rendering them to PDF."""

    def __init__(
        self,
        communicator: BaseAICommunicator,
        ocr_engine: Optional[MistralOCREngine] = None,
        rules_dict: Optional[Dict[str, Any]] = None,
        languages: Optional[List[str]] = None,
        standards: str = "General",
        tags: str = "",
        output_format: str = "pdf",
        pdf_engine: str = "html",
        page_range: Optional[List[int]] = None,
        staging_dir: Path = Path("output"),
        tutorial_title: Optional[str] = None,
        watermark_text: str = "",
        header_text: str = "",
        footer_text: str = "",
        generate_pdf: bool = False,
        review_tutorial: bool = False,
        fix_tutorial: bool = False,
        skip_html_mathjax_validation: bool = False,
        allow_prompt_changes: bool = False,
    ):
        self.communicator = communicator
        self.ocr_engine = ocr_engine
        self.rules_dict = rules_dict or {}
        self.languages = languages or ["english"]
        self.standards = standards
        self.tags = tags
        self.output_format = output_format.lower()
        if self.output_format not in {"pdf"}:
            raise ValueError("TutorialGenerator currently supports only PDF output mode.")
        self.pdf_engine = pdf_engine.lower()
        self.generate_pdf = generate_pdf
        self.review_tutorial = review_tutorial or fix_tutorial
        self.fix_tutorial = fix_tutorial
        self.skip_html_mathjax_validation = skip_html_mathjax_validation
        self.allow_prompt_changes = bool(allow_prompt_changes)
        if self.skip_html_mathjax_validation and self.pdf_engine == "html":
            logger.warning(
                "Tutorial MathJax translated-text validation and automatic math repair are disabled; "
                "review equations manually before publication."
            )
        if self.fix_tutorial and self.pdf_engine != "html":
            raise ValueError("Automated tutorial correction requires the HTML engine.")
        if not self.generate_pdf and self.pdf_engine != "html":
            raise ValueError("HTML-only tutorial generation requires --pdf-engine html.")
        self.watermark_text = watermark_text or ""
        self.header_text = header_text or ""
        self.footer_text = footer_text or ""
        self.tutorial_prompt_resolver = TutorialPromptResolver(PROMPTS_DIR / "commands" / "generate-tutorial")
        self.tutorial_spec = self.tutorial_prompt_resolver.resolve(self.pdf_engine)
        self.renderer = OutputRenderer(
            self.output_format,
            self.pdf_engine,
            watermark_text=self.watermark_text,
            header_text=self.header_text,
            footer_text=self.footer_text,
        )
        self.page_range = page_range
        self.staging_dir = Path(staging_dir)
        self.tutorial_title = tutorial_title

    def _resolve_tutorial_prompt_path(self) -> Path:
        """Resolve the engine-specific tutorial prompt and fail fast if it is missing."""
        return self.tutorial_prompt_resolver.resolve(self.pdf_engine).prompt_path

    @staticmethod
    def _parse_json_object_response(response: str) -> Any:
        """Parse a JSON object response, salvaging a clean trailing JSON object if an agent restarted mid-stream."""
        cleaned = BaseAICommunicator.strip_code_fences(response).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as first_exc:
            decoder = json.JSONDecoder()
            search_end = len(cleaned)
            while True:
                brace_pos = cleaned.rfind("{", 0, search_end)
                if brace_pos <= 0:
                    break
                candidate = cleaned[brace_pos:]
                try:
                    obj, end = decoder.raw_decode(candidate)
                except json.JSONDecodeError:
                    search_end = brace_pos
                    continue
                if isinstance(obj, dict) and not candidate[end:].strip():
                    logger.warning(
                        "Recovered trailing JSON object after truncated prefix (%d chars skipped).",
                        brace_pos,
                    )
                    return obj
                search_end = brace_pos
            raise first_exc

    @staticmethod
    def _apply_tutorial_edits(draft: str, edits: List[Dict[str, str]]) -> str:
        """Deterministically apply validated exact search-and-replace edits to a tutorial draft."""
        updated = draft
        for index, edit in enumerate(edits, 1):
            old = edit["old"]
            new = edit["new"]
            if old == new:
                continue
            matches = updated.count(old)
            if matches == 0:
                preview = old[:120].replace("\n", "\\n")
                raise ValueError(f"Tutorial correction edit #{index} target not found in HTML: {preview!r}")
            if matches > 1:
                preview = old[:120].replace("\n", "\\n")
                raise ValueError(
                    f"Tutorial correction edit #{index} matched {matches} locations (must be unique): {preview!r}"
                )
            updated = updated.replace(old, new, 1)
        return updated

    @staticmethod
    def _is_blocking_finding(finding: Dict[str, str]) -> bool:
        return finding.get("severity", "blocking") == "blocking"

    @classmethod
    def _is_valid_finding(cls, finding: Any) -> bool:
        return (
            isinstance(finding, dict)
            and all(isinstance(finding.get(key), str) and finding[key].strip() for key in ("location", "issue"))
            and finding.get("severity", "blocking") in {"blocking", "advisory"}
        )

    def _has_active_session_context(self, reset_session: bool) -> bool:
        if reset_session or isinstance(
            self.communicator, (SingleShotBackend, BatchAPIBackend, RemoteSandboxBackend)
        ):
            return False
        if hasattr(self.communicator, "last_interaction_id"):
            return self.communicator.last_interaction_id is not None
        if hasattr(self.communicator, "chat_session"):
            return self.communicator.chat_session is not None
        return True

    def _build_review_instruction(
        self, items: Optional[List[str]] = None, include_fix_workflow: bool = False,
    ) -> str:
        instruction = (PROMPTS_DIR / "commands" / "generate-tutorial" / "tutorial_review.md").read_text(encoding="utf-8").strip()
        profile = exam_level_guidance(PROMPTS_DIR, self.standards)
        if profile:
            instruction += "\n\n# Exam profile to use for review\n" + profile
        if self.fix_tutorial or include_fix_workflow:
            instruction += "\n\n" + prompt_section("commands/generate-tutorial/tutorial_runtime.md", "Review code execution")
        if include_fix_workflow:
            instruction += "\n\n# Verification review rules\n" + prompt_section(
                "commands/generate-tutorial/tutorial_runtime.md", "Verification review"
            )
            instruction += "\n\n# Correction rules (when asked to fix findings)\n" + prompt_section(
                "commands/generate-tutorial/tutorial_runtime.md", "Fix findings"
            )
            if items is not None:
                instruction += "\n\n" + syllabus_html_contract(items, self.languages)
        return instruction

    def _review_draft(
        self, draft: str, source: str, images: List[ImageAttachment], review_dir: Path, stem: str,
        *, reset_session: bool = True, system_instruction: Optional[str] = None,
        previous_findings: Optional[List[Dict[str, str]]] = None,
        applied_edits: Optional[List[Dict[str, str]]] = None,
    ) -> Tuple[List[Dict[str, str]], Path]:
        review_dir.mkdir(parents=True, exist_ok=True)
        review_stem = f"{stem}_tutorial_review_{uuid4().hex}"
        draft_path = review_dir / f"{review_stem}_draft.{self.tutorial_spec.intermediate_extension}"
        response_path = review_dir / f"{review_stem}_response.txt"
        report_path = review_dir / f"{review_stem}.json"
        snapshot_path = review_dir / f"{review_stem}_prompt.md"
        write_text_atomically(draft_path, draft)
        instruction = system_instruction or self._build_review_instruction()
        in_session = self._has_active_session_context(reset_session)
        if previous_findings is not None:
            payload: Dict[str, Any] = {
                "standard": self.standards,
                "languages": self.languages,
                "previous_findings": previous_findings,
                "applied_edits": applied_edits or [],
                "tutorial_draft": draft,
            }
            if not in_session:
                payload["source"] = source
            batch = MultimodalBatch(
                text=(
                    "## Active task: Verification review\n"
                    "Verify the applied edits against `previous_findings` and check the updated `tutorial_draft` "
                    "for remaining or newly introduced blocking issues. Return only `{\"findings\": [...]}`.\n\n"
                    + json.dumps(payload, ensure_ascii=False)
                ),
                images=[] if in_session else images,
            )
        else:
            prefix = (
                "## Active task: Initial tutorial review\n"
                "Review `tutorial_draft` against `source` and return only `{\"findings\": [...]}`.\n\n"
                if system_instruction is not None else ""
            )
            batch = MultimodalBatch(
                text=prefix + json.dumps({
                    "standard": self.standards,
                    "languages": self.languages,
                    "source": source,
                    "tutorial_draft": draft,
                }, ensure_ascii=False),
                images=images,
            )
        write_prompt_snapshot(snapshot_path, instruction, batch)
        logger.info("Tutorial review draft and prompt saved under %s.", review_dir)
        response = self.communicator.generate(
            system_instruction=instruction,
            contents=batch,
            output_filename=f"{review_stem}.json",
            prompt_snapshot_path=snapshot_path,
            purpose=f"review tutorial for {stem}",
            reset_session=reset_session,
            **({"use_code_execution": True} if self.fix_tutorial else {}),
        )
        if not isinstance(response, str):
            raise ValueError(f"Tutorial review returned a non-text response; draft saved to {draft_path}")
        write_text_atomically(response_path, response)
        try:
            result = self._parse_json_object_response(response)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid tutorial review JSON; response saved to {response_path}") from exc
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("findings"), list)
            or any(not self._is_valid_finding(finding) for finding in result["findings"])
        ):
            raise ValueError(f"Invalid tutorial review findings; response saved to {response_path}")
        report = {
            "draft_sha256": hashlib.sha256(draft.encode("utf-8")).hexdigest(),
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "findings": result["findings"],
        }
        write_text_atomically(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        blocking_count = sum(1 for finding in report["findings"] if self._is_blocking_finding(finding))
        advisory_count = len(report["findings"]) - blocking_count
        if blocking_count:
            logger.warning(
                "Tutorial AI review found %d blocking and %d advisory issue(s)%s: %s",
                blocking_count, advisory_count,
                "" if self.fix_tutorial else "; human review required", report_path,
            )
        elif advisory_count:
            logger.info(
                "Tutorial AI review found 0 blocking and %d advisory issue(s); non-blocking: %s",
                advisory_count, report_path,
            )
        else:
            logger.warning("Tutorial AI review reported no findings; this is not an approval: %s", report_path)
        return report["findings"], report_path

    def _fix_reviewed_tutorial(
        self, draft: str, source: str, images: List[ImageAttachment],
        findings: List[Dict[str, str]], review_dir: Path, stem: str,
        items: Optional[List[str]] = None, *, reset_session: bool = False,
        system_instruction: Optional[str] = None, session_has_draft: bool = False,
    ) -> Tuple[str, List[Dict[str, str]]]:
        fix_stem = f"{stem}_tutorial_fix_{uuid4().hex}"
        if system_instruction is not None:
            instruction = system_instruction
        else:
            instruction = prompt_section("commands/generate-tutorial/tutorial_runtime.md", "Fix findings")
            if items is not None:
                instruction += "\n\n" + syllabus_html_contract(items, self.languages)
        in_session = session_has_draft and self._has_active_session_context(reset_session)
        finding_lines = [
            "## Active task: Fix tutorial findings\n"
            "Return only the JSON object `{\"edits\": [{\"old\": \"...\", \"new\": \"...\"}]}`.",
            "## Fix the following issues",
        ]
        for index, finding in enumerate(findings, 1):
            location = finding["location"].replace("\n", "\n   ")
            issue = finding["issue"].replace("\n", "\n   ")
            finding_lines.append(f"{index}. **Location:** {location}\n   **Issue:** {issue}")
        prompt_text = "\n\n".join(finding_lines)
        if not in_session:
            prompt_text += "\n\n## Source and tutorial data\n" + json.dumps({
                "standard": self.standards, "languages": self.languages, "source": source,
                "tutorial_draft": draft,
            }, ensure_ascii=False)
        batch = MultimodalBatch(
            text=prompt_text,
            images=[] if in_session else images,
        )
        snapshot = review_dir / f"{fix_stem}_prompt.md"
        edits_response_path = review_dir / f"{fix_stem}_edits.txt"
        response_path = review_dir / f"{fix_stem}_response.html"
        write_prompt_snapshot(snapshot, instruction, batch)
        response = self.communicator.generate(
            system_instruction=instruction, contents=batch, output_filename=f"{fix_stem}_edits.json",
            prompt_snapshot_path=snapshot, purpose=f"fix tutorial review findings for {stem}",
            reset_session=reset_session, use_code_execution=True,
        )
        if not isinstance(response, str):
            raise ValueError(f"Tutorial correction returned a non-text response; prompt saved to {snapshot}")
        write_text_atomically(edits_response_path, response)
        try:
            parsed = self._parse_json_object_response(response)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid tutorial correction edits JSON; response saved to {edits_response_path}") from exc
        edits = parsed.get("edits") if isinstance(parsed, dict) else None
        if not isinstance(edits, list) or any(
            not isinstance(edit, dict)
            or not isinstance(edit.get("old"), str)
            or not edit["old"]
            or not isinstance(edit.get("new"), str)
            for edit in edits
        ):
            raise ValueError(f"Invalid tutorial correction edits payload; response saved to {edits_response_path}")
        try:
            corrected = self._apply_tutorial_edits(draft, edits)
        except ValueError as exc:
            raise ValueError(f"{exc}; edits saved to {edits_response_path}") from exc
        write_text_atomically(response_path, corrected)
        return corrected, edits

    @staticmethod
    def _save_review_checkpoint(report_path: Path, context: Dict[str, Any]) -> Path:
        resume_path = report_path.with_suffix(".resume.json")
        checkpoint = {
            **context,
            "report": report_path.name,
            "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        }
        write_text_atomically(resume_path, json.dumps(checkpoint, ensure_ascii=False, indent=2) + "\n")
        logger.info("Tutorial resume checkpoint saved: %s", resume_path)
        return resume_path

    def _review_and_fix(
        self, draft: str, source: str, images: List[ImageAttachment], items: Optional[List[str]],
        review_dir: Path, stem: str, check_original: bool = False,
        resume: Optional[Tuple[str, List[Dict[str, str]]]] = None,
        checkpoint_context: Optional[Dict[str, Any]] = None,
    ) -> str:
        session_instruction = self._build_review_instruction(items=items, include_fix_workflow=True)
        original_is_valid = True
        if check_original:
            try:
                validate_html_document(draft)
                if not self.skip_html_mathjax_validation:
                    validate_tutorial_math_html(draft)
                if items is not None:
                    validate_syllabus_html(draft, items, self.languages)
            except ValueError as exc:
                original_is_valid = False
                original_error = str(exc)
        if resume is None:
            findings, initial_report = self._review_draft(
                draft, source, images, review_dir, stem,
                reset_session=True, system_instruction=session_instruction,
            )
            session_started = True
            session_has_draft = True
            if not original_is_valid:
                findings = findings + [{
                    "severity": "blocking",
                    "location": "document",
                    "issue": f"Structural validation: {original_error}",
                }]
            elif any(self._is_blocking_finding(f) for f in findings) and checkpoint_context is not None:
                self._save_review_checkpoint(initial_report, checkpoint_context)
            current = draft
        else:
            current, findings = resume
            session_started = False
            session_has_draft = False
            validate_html_document(current)
            if not self.skip_html_mathjax_validation:
                validate_tutorial_math_html(current)
            if items is not None:
                validate_syllabus_html(current, items, self.languages)
                if original_is_valid:
                    validate_tutorial_blocks_preserved(draft, current)
        blocking = [finding for finding in findings if self._is_blocking_finding(finding)]
        if not blocking:
            return current
        for round_number in range(1, MAX_TUTORIAL_CORRECTIONS + 1):
            logger.info("Tutorial correction round %d/%d for %s", round_number, MAX_TUTORIAL_CORRECTIONS, stem)
            corrected, applied_edits = self._fix_reviewed_tutorial(
                current, source, images, blocking, review_dir, stem, items,
                reset_session=not session_started,
                system_instruction=session_instruction,
                session_has_draft=session_has_draft,
            )
            session_started = True
            validate_html_document(corrected)
            if not self.skip_html_mathjax_validation:
                validate_tutorial_math_html(corrected)
            if items is not None:
                validate_syllabus_html(corrected, items, self.languages)
                if original_is_valid:
                    validate_tutorial_blocks_preserved(draft, corrected)
            remaining, report_path = self._review_draft(
                corrected, source, images, review_dir, stem,
                reset_session=False, system_instruction=session_instruction,
                previous_findings=blocking, applied_edits=applied_edits,
            )
            session_has_draft = True
            blocking_remaining = [finding for finding in remaining if self._is_blocking_finding(finding)]
            if not blocking_remaining:
                return corrected
            resume_path = None
            if checkpoint_context is not None:
                resume_path = self._save_review_checkpoint(report_path, checkpoint_context)
            normalize = lambda entries: {
                (" ".join(entry["location"].split()).casefold(), " ".join(entry["issue"].split()).casefold())
                for entry in entries
            }
            stopped = normalize(blocking_remaining) == normalize(blocking)
            if stopped or round_number == MAX_TUTORIAL_CORRECTIONS:
                reason = "findings unchanged" if stopped else "correction limit reached"
                resume_hint = f"; resume checkpoint: {resume_path}" if resume_path else ""
                raise ValueError(f"Tutorial review still has findings after correction ({reason}): {report_path}{resume_hint}")
            current, blocking = corrected, blocking_remaining
        raise AssertionError("Unreachable tutorial correction loop")

    def fix_existing_html(
        self, input_file: Path, html_path: Path, resume_review: Optional[Path] = None,
    ) -> Path:
        """Review and correct an existing tutorial using its chapter source."""
        if not self.fix_tutorial:
            raise ValueError("Existing tutorial correction requires fix_tutorial.")
        input_file, html_path = Path(input_file).resolve(), Path(html_path).resolve()
        if not input_file.is_file():
            raise FileNotFoundError(f"Tutorial source does not exist: {input_file}")
        if not html_path.is_file() or html_path.suffix.lower() != ".html":
            raise ValueError(f"Existing tutorial must be an HTML file: {html_path}")
        if input_file == html_path:
            raise ValueError("Tutorial source and HTML must be different files.")
        source_bytes = input_file.read_bytes()
        original_bytes = html_path.read_bytes()
        draft = original_bytes.decode("utf-8")
        sidecar = html_path.with_name(html_path.name + ".source.json")
        if sidecar.exists():
            metadata = json.loads(sidecar.read_text(encoding="utf-8"))
            if metadata.get("source_sha256") != hashlib.sha256(source_bytes).hexdigest():
                logger.warning("Tutorial source differs from its recorded generation source: %s", html_path)
        else:
            logger.warning("No source sidecar exists for the tutorial; source provenance is unverified: %s", html_path)
        temp_dir = html_path.parent / ".tmp"
        image_map: Dict[str, str] = {}
        if input_file.suffix.lower() == ".pdf":
            if self.ocr_engine is None:
                self.ocr_engine = MistralOCREngine()
            ocr_dir = temp_dir / f"existing-tutorial-ocr-{uuid4().hex}"
            ocr_result = self.ocr_engine.process_pdf(
                pdf_path=input_file, img_output_dir=ocr_dir / "images",
                page_range=self.page_range, temp_dir=ocr_dir,
            )
            source = ocr_result.full_markdown
            image_map = ocr_result.all_images
        else:
            source = load_chapter_text(input_file)
        items = None
        if input_file.suffix.lower() in {".yaml", ".yml"}:
            syllabus = load_syllabus(input_file)
            items = syllabus_items(syllabus)
            if syllabus["placeholder"]:
                logger.warning("Tutorial source is an unapproved placeholder syllabus: %s", input_file)
            if not items:
                raise ValueError(f"Cannot review a tutorial against a syllabus without topics: {input_file}")
        images = [
            ImageAttachment(reference_id=name, source=path)
            for name, path in unique_image_items(image_map)
        ]
        image_hashes = []
        for image in images:
            image_bytes = image.to_bytes()
            if image_bytes is None:
                raise ValueError(f"Cannot read tutorial source image: {image.reference_id}")
            image_hashes.append([image.reference_id, hashlib.sha256(image_bytes).hexdigest()])
        checkpoint_context = {
            "version": 1,
            "source_path": str(input_file),
            "html_path": str(html_path),
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
            "source_text_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "images": image_hashes,
            "standard": self.standards,
            "languages": self.languages,
            "page_range": list(self.page_range) if self.page_range is not None else None,
            "review_settings": {
                "pdf_engine": self.pdf_engine,
                "skip_html_mathjax_validation": self.skip_html_mathjax_validation,
                "fix_tutorial": self.fix_tutorial,
            },
        }
        review_instruction = self._build_review_instruction(
            items=items, include_fix_workflow=True
        )
        current_prompt_fingerprints = {
            "review_system_instruction": hashlib.sha256(
                review_instruction.encode("utf-8")
            ).hexdigest()
        }
        checkpoint_context["prompt_sha256"] = current_prompt_fingerprints
        resume = None
        if resume_review is not None:
            checkpoint_path = Path(resume_review).resolve()
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            if not isinstance(checkpoint, dict):
                raise ValueError("Tutorial resume checkpoint does not match the current source, HTML, or review settings.")
            saved_context = {
                key: value
                for key, value in checkpoint.items()
                if key in checkpoint_context
            }
            saved_active_prompt = checkpoint.get("active_prompt_sha256")
            if isinstance(saved_active_prompt, dict):
                saved_context["prompt_sha256"] = saved_active_prompt
            if saved_context != checkpoint_context:
                if (
                    self.allow_prompt_changes
                    and prompt_only_configuration_change(
                        saved_context,
                        checkpoint_context,
                    )
                ):
                    event = prompt_change_event(
                        "tutorial-review-resume",
                        saved_context,
                        checkpoint_context,
                    )
                    history = list(checkpoint.get("prompt_change_history", []))
                    history.append(event)
                    checkpoint_context["prompt_change_history"] = history
                    checkpoint_context["active_prompt_sha256"] = (
                        current_prompt_fingerprints
                    )
                    checkpoint["prompt_change_history"] = history
                    checkpoint["active_prompt_sha256"] = current_prompt_fingerprints
                    write_text_atomically(
                        checkpoint_path,
                        json.dumps(checkpoint, ensure_ascii=False, indent=2)
                        + "\n",
                    )
                    logger.warning(
                        "Resuming tutorial review with a new prompt; the saved findings "
                        "retain their original prompt provenance."
                    )
                elif "prompt_sha256" not in checkpoint:
                    logger.warning(
                        "Resuming a legacy tutorial review checkpoint without prompt "
                        "fingerprints; its original review prompt cannot be verified."
                    )
                    if any(
                        checkpoint.get(key) != value
                        for key, value in checkpoint_context.items()
                        if key not in {"prompt_sha256", "review_settings"}
                    ):
                        raise ValueError("Tutorial resume checkpoint does not match the current source, HTML, or review settings.")
                else:
                    raise ValueError("Tutorial resume checkpoint does not match the current source, HTML, or review settings.")
            report_name = checkpoint.get("report")
            if not isinstance(report_name, str) or Path(report_name).name != report_name or not report_name.endswith(".json"):
                raise ValueError("Invalid tutorial resume checkpoint report path.")
            report_path = checkpoint_path.parent / report_name
            report_bytes = report_path.read_bytes()
            if hashlib.sha256(report_bytes).hexdigest() != checkpoint.get("report_sha256"):
                raise ValueError("Tutorial resume review report has changed.")
            report = json.loads(report_bytes)
            if not isinstance(report, dict):
                raise ValueError("Tutorial resume review report must be a JSON object.")
            draft_path = report_path.with_name(report_path.stem + "_draft.html")
            resumed_draft = draft_path.read_text(encoding="utf-8")
            findings = report.get("findings")
            if (report.get("draft_sha256") != hashlib.sha256(resumed_draft.encode("utf-8")).hexdigest()
                    or report.get("source_sha256") != checkpoint_context["source_text_sha256"]
                    or not isinstance(findings, list) or not findings
                    or any(not self._is_valid_finding(f) for f in findings)):
                raise ValueError("Tutorial resume draft or review report is invalid or has changed.")
            resume = (resumed_draft, findings)
        corrected = self._review_and_fix(
            draft, source, images, items, temp_dir / ".reviews", html_path.stem, check_original=True,
            resume=resume, checkpoint_context=checkpoint_context,
        )
        if input_file.read_bytes() != source_bytes or html_path.read_bytes() != original_bytes:
            raise ValueError("Tutorial or source changed during review; refusing to overwrite the HTML.")
        if corrected != draft:
            temporary_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", prefix=f".{html_path.name}.fix-",
                    suffix=".tmp", dir=html_path.parent, delete=False,
                ) as temporary:
                    temporary_path = Path(temporary.name)
                    temporary.write(corrected)
                os.chmod(temporary_path, stat.S_IMODE(html_path.stat().st_mode))
                if input_file.read_bytes() != source_bytes or html_path.read_bytes() != original_bytes:
                    raise ValueError("Tutorial or source changed during review; refusing to overwrite the HTML.")
                temporary_path.replace(html_path)
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            logger.info("Corrected existing tutorial: %s", html_path)
            if html_path.with_suffix(".pdf").exists():
                logger.warning("Existing PDF may be stale; re-render it from the corrected HTML: %s", html_path.with_suffix(".pdf"))
        else:
            logger.info("Existing tutorial unchanged after review: %s", html_path)
        return html_path

    def _repair_tutorial_math(
        self, raw_output: str, error: ValueError, prompt_dir: Path, generation_stem: str,
        system_instruction: str,
    ) -> str:
        failed_dir = prompt_dir.parent / ".failed"
        failed_dir.mkdir(parents=True, exist_ok=True)
        original_path = failed_dir / f"{generation_stem}_tutorial_math_original_{uuid4().hex}.html"
        write_text_atomically(original_path, raw_output)

        repair_instruction = prompt_section("commands/generate-tutorial/tutorial_runtime.md", "Math repair system")
        batch = MultimodalBatch(
            text=prompt_section(
                "commands/generate-tutorial/tutorial_runtime.md", "Math repair request", error=error, html=raw_output
            )
        )
        repair_stem = f"{generation_stem}_tutorial_math_repair_{uuid4().hex}"
        repair_snapshot = prompt_dir / f"{repair_stem}_prompt.md"
        write_prompt_snapshot(repair_snapshot, repair_instruction, batch)
        repaired = self.communicator.generate(
            system_instruction=repair_instruction,
            contents=batch,
            output_filename=f"{repair_stem}.html",
            prompt_snapshot_path=repair_snapshot,
            purpose=f"repair multilingual MathJax in tutorial for {generation_stem}",
            reset_session=True,
        )
        if not isinstance(repaired, str):
            raise ValueError(
                f"Tutorial MathJax repair returned a non-text response; original saved to {original_path}"
            ) from error
        repaired = BaseAICommunicator.strip_code_fences(repaired)
        repaired_path = failed_dir / f"{repair_stem}.html"
        write_text_atomically(repaired_path, repaired)
        return repaired

    def process_file(self, input_file: Path, output_dir: Path, input_root: Optional[Path] = None) -> Path:
        """Generate a tutorial from a chapter file and write its requested artifact."""
        input_file = Path(input_file)
        if not input_file.exists():
            raise FileNotFoundError(f"Tutorial input file does not exist: {input_file}")

        input_file = input_file.resolve()
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        item_start = time.perf_counter()

        paper_dir, markdown_dir, img_output_dir, temp_dir, prompt_dir = resolve_output_layout(
            input_root=input_root,
            file_path=input_file,
            output_dir=output_dir,
        )
        paper_dir.mkdir(parents=True, exist_ok=True)
        markdown_dir.mkdir(parents=True, exist_ok=True)
        prompt_dir.mkdir(parents=True, exist_ok=True)

        generation_stem = build_generated_output_stem(
            input_file.stem,
            self.languages,
            qualifier=self.standards,
        )
        logger.info(
            f"\n{'='*60}\n📘 [GENERATE-TUTORIAL] Processing: {input_file.name} "
            f"({'PDF' if self.generate_pdf else 'HTML'}) -> {generation_stem}\n{'='*60}"
        )

        image_map: Dict[str, str] = {}
        if input_file.suffix.lower() == ".pdf":
            if self.ocr_engine is None:
                self.ocr_engine = MistralOCREngine()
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

        system_instruction = build_tutorial_system_instruction(self.pdf_engine)
        lang_instruction, lang_tags = build_language_instructions(
            self.languages,
            output_format=self.output_format,
            pdf_engine=self.pdf_engine,
        )
        if self.pdf_engine == "html":
            lang_instruction = ""
        tutorial_lang_instruction = build_tutorial_language_instruction(self.languages, self.pdf_engine)
        language_instruction = "\n\n".join(part for part in [lang_instruction, tutorial_lang_instruction] if part and part.strip())
        all_tags = [t.strip() for t in self.tags.split(",") if t.strip()] + lang_tags

        source_title = chapter_metadata(input_file, markdown_text)["title"]
        tutorial_title = self.tutorial_title or source_title or input_file.stem.replace("_", " ").replace("-", " ").title()
        prompt_path = self._resolve_tutorial_prompt_path()
        prompt_text = load_prompt_template(
            prompt_path,
            title=tutorial_title,
            chapter_content=markdown_text,
            languages=", ".join(self.languages),
            standards=self.standards,
            global_tags=", ".join(all_tags),
            output_format=("HTML and PDF" if self.pdf_engine == "html" else "PDF")
            if self.generate_pdf else "HTML",
            pdf_engine=self.pdf_engine.upper(),
            language_instruction=language_instruction,
        )
        prompt_text += "\n\n" + tutorial_guidance(PROMPTS_DIR, self.standards)
        if self.fix_tutorial:
            prompt_text += "\n\n" + prompt_section("commands/generate-tutorial/tutorial_runtime.md", "Generation code execution")
        items = None
        if input_file.suffix.lower() in {".yaml", ".yml"}:
            syllabus = load_syllabus(input_file)
            items = syllabus_items(syllabus)
            if syllabus["placeholder"]:
                logger.warning("Tutorial source is an unapproved placeholder syllabus: %s", input_file)
            if not items:
                raise ValueError(f"Cannot generate a tutorial from a syllabus without topics: {input_file}")
            if self.pdf_engine == "html":
                prompt_text += "\n\n" + syllabus_html_contract(items, self.languages)

        batch_images = [
            ImageAttachment(reference_id=img_name, source=filepath)
            for img_name, filepath in unique_image_items(image_map)
        ]
        multimodal_batch = MultimodalBatch(
            text=prompt_text,
            images=batch_images,
        )

        output_artifact_name = f"{generation_stem}.{self.tutorial_spec.intermediate_extension}"
        snapshot_path = prompt_dir / f"{generation_stem}_tutorial_prompt.md"
        write_prompt_snapshot(
            snapshot_path,
            system_instruction,
            multimodal_batch,
        )

        raw_output = self.communicator.generate(
            system_instruction=system_instruction,
            contents=multimodal_batch,
            output_filename=output_artifact_name,
            prompt_snapshot_path=snapshot_path,
            purpose=f"generate tutorial for {input_file.name}",
            **({"use_code_execution": True} if self.fix_tutorial else {}),
        )
        if self.pdf_engine == "html":
            try:
                if self.fix_tutorial:
                    validate_html_document(raw_output)
                if not self.skip_html_mathjax_validation:
                    validate_tutorial_math_html(raw_output)
                if items is not None:
                    validate_syllabus_html(raw_output, items, self.languages)
            except ValueError as exc:
                if "translated text inside" in str(exc):
                    logger.warning("Attempting one formatting-only repair for multilingual MathJax: %s", exc)
                    try:
                        raw_output = self._repair_tutorial_math(
                            raw_output, exc, prompt_dir, generation_stem, system_instruction,
                        )
                        validate_tutorial_math_html(raw_output)
                        if items is not None:
                            validate_syllabus_html(raw_output, items, self.languages)
                    except ValueError as repair_exc:
                        failed_dir = prompt_dir.parent / ".failed"
                        failed_dir.mkdir(parents=True, exist_ok=True)
                        failed_path = failed_dir / f"{generation_stem}_tutorial_failed_{uuid4().hex}.html"
                        write_text_atomically(failed_path, raw_output)
                        raise ValueError(
                            f"{repair_exc} Repaired response saved to {failed_path}"
                        ) from repair_exc
                else:
                    failed_dir = prompt_dir.parent / ".failed"
                    failed_dir.mkdir(parents=True, exist_ok=True)
                    failed_path = failed_dir / f"{generation_stem}_tutorial_failed_{uuid4().hex}.html"
                    write_text_atomically(failed_path, raw_output)
                    raise ValueError(f"{exc} Response saved to {failed_path}") from exc

        if self.review_tutorial:
            review_dir = prompt_dir.parent / ".reviews"
            if self.fix_tutorial:
                raw_output = self._review_and_fix(
                    raw_output, markdown_text, batch_images, items, review_dir, generation_stem,
                )
            else:
                self._review_draft(raw_output, markdown_text, batch_images, review_dir, generation_stem)

        if self.generate_pdf:
            output_path = self.renderer.render(
                raw_output,
                markdown_dir.parent,
                generation_stem,
                image_map,
            )
            logger.info("✨ Compiled tutorial PDF to: %s", output_path)
        else:
            output_path = self.renderer.render_html(
                raw_output,
                markdown_dir.parent,
                generation_stem,
                image_map,
            )
            logger.info("✨ Wrote tutorial HTML to: %s", output_path)
        elapsed = time.perf_counter() - item_start
        logger.info("⏱️ [GENERATE-TUTORIAL] %s completed in %.2f seconds (%.2f minutes)", input_file.name, elapsed, elapsed / 60.0)
        outputs = [output_path]
        html_path = output_path.with_suffix(".html")
        if self.generate_pdf and self.pdf_engine == "html" and html_path.is_file():
            outputs.append(html_path)
        record_chapter_outputs(input_file, markdown_text, outputs)
        return output_path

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
            results.append(out_path)
        directory_elapsed = time.perf_counter() - directory_start
        logger.info(
            "⏱️ [GENERATE-TUTORIAL DIRECTORY] Processed %d file(s) in %.2f seconds (%.2f minutes)",
            len(source_files),
            directory_elapsed,
            directory_elapsed / 60.0,
        )
        self.ocr_engine.log_cache_summary()
        return results
