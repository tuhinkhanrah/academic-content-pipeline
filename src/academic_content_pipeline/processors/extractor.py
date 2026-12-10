"""Extractor content processing."""

import hashlib
import json
import logging
import math
import re
import time
import xml.etree.ElementTree as ET
from xml.dom import minidom
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..ai_communicators import BaseAICommunicator, ImageAttachment, MultimodalBatch
from ..mistral_ocr import MistralOCREngine
from ..moodle_categories import build_category_path, set_moodle_category
from ..extraction_grading import (
    apply_extraction_grading, apply_markdown_grading,
    extraction_grading_instructions, load_extraction_grading,
)
from ..grading_profiles import (
    DEFAULT_GRADING_PROFILE_MODEL, DEFAULT_SCHEME, ensure_profile,
    render_extraction_profile_prompt,
)
from ..output_renderers import OutputRenderer
from ..pipeline_utils import (
    LANGUAGE_CATALOG_PATH, LANGUAGE_RULES_PATH, assemble_prompt_files,
    build_language_instructions, configuration_differences,
    extract_clean_question_nodes_with_status, load_prompt_template,
    fix_and_inject_moodle_xml, format_moodle_xml, unique_image_items, write_prompt_snapshot,
)
from ..prompt_sections import prompt_fingerprints, prompt_fragment
from ..prompt_change_provenance import prompt_change_event
from ..prompt_paths import canonical_prompt_path, legacy_prompt_path
from .shared import (
    _check_preserved_questions, _repair_malformed_xml, _xml_syntax_error,
    build_generated_output_stem, find_existing_output, resolve_output_layout,
    write_json_atomically, write_text_atomically,
)

PROMPTS_DIR = Path("prompts")
logger = logging.getLogger("academic_content_pipeline")

_RULE_FILE_KEYS = {
    "main_prompt", "instruction_file", "xml_rules", "xml_extraction_rules",
    "reasoning_rules", "tags_rules", "templates", "pdf_rules",
    "pdf_rules_html", "pdf_rules_tex",
}


def flag_unreviewed_grading(xml: str) -> str:
    """Mark each extracted question when no reviewed grading contract was applied."""
    document = minidom.parseString(xml)
    for question in document.documentElement.childNodes:
        if question.nodeType != question.ELEMENT_NODE or question.tagName != "question":
            continue
        if question.getAttribute("type") == "category":
            continue
        tags = next((child for child in question.childNodes
                     if child.nodeType == child.ELEMENT_NODE and child.tagName == "tags"), None)
        if tags is None:
            tags = document.createElement("tags")
            question.appendChild(tags)
        if any(
            "".join(node.data for node in text.childNodes if node.nodeType == node.TEXT_NODE).strip() == "review:required"
            for tag in tags.childNodes if tag.nodeType == tag.ELEMENT_NODE and tag.tagName == "tag"
            for text in tag.childNodes if text.nodeType == text.ELEMENT_NODE and text.tagName == "text"
        ):
            continue
        tag = document.createElement("tag")
        text = document.createElement("text")
        text.appendChild(document.createTextNode("review:required"))
        tag.appendChild(text)
        tags.appendChild(tag)
    return document.toxml(encoding="UTF-8").decode("UTF-8")


def load_question_checkpoint(path: Path) -> Optional[List[str]]:
    """Load question nodes from a valid checkpoint XML; return None if invalid."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    if root.tag != "quiz":
        return None
    return [
        ET.tostring(node, encoding="unicode")
        for node in root
        if node.tag == "question" and node.get("type") != "category"
    ]


def is_valid_empty_question_response(response: str) -> bool:
    """Return whether a no-question response is a well-formed empty Moodle quiz."""
    cleaned = BaseAICommunicator.strip_code_fences(response).strip()
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        return False
    return root.tag == "quiz" and not any(
        node.tag == "question" and node.get("type") != "category"
        for node in root
    )


def is_ncert_exemplar_source(pdf_path: Path) -> bool:
    return any(part.casefold() == "ncert_exemplar" for part in Path(pdf_path).parts)


def ncert_exemplar_section_context(pages: List[Any]) -> Dict[int, Optional[str]]:
    contexts: Dict[int, Optional[str]] = {}
    section = None
    in_answers = False
    for page in pages:
        contexts[page.page_num] = section
        for line in page.markdown.splitlines():
            heading = re.sub(r"^\s*#+\s*", "", line).strip().strip("* ")
            if re.fullmatch(r"answers(?:\s+and\s+explanations)?", heading, re.IGNORECASE):
                section = "Answers"
                in_answers = True
            elif not in_answers and (
                re.fullmatch(r"(?:MCQ|MC9|MCG)\s*(?:I{1,3}|[1-3])?", heading, re.IGNORECASE)
                or re.fullmatch(r"(?:VSA|SA|LA)", heading, re.IGNORECASE)
                or re.fullmatch(
                    r"(?:[IVX]+\.\s*)?(?:multiple[- ]choice questions?|"
                    r"(?:very\s+)?short answer(?: type)?(?: questions?)?|"
                    r"long answer(?: type)?(?: questions?)?|matching type|"
                    r"assertion and reason type)(?:\s*\(type[- ](?:I{1,3}|[1-3])\))?",
                    heading,
                    re.IGNORECASE,
                )
                or (
                    "comprehension given below" in heading.casefold()
                    and "multiple choice questions" in heading.casefold()
                )
            ):
                section = heading
    return contexts


def validate_ncert_exemplar_questions(nodes: List[str]) -> None:
    for node in nodes:
        question = ET.fromstring(node)
        if question.tag != "question" or question.get("type") not in {"multichoice", "matching"}:
            raise ValueError(
                "NCERT Exemplar output must contain only multichoice or matching questions; "
                f"found tag={question.tag!r}, type={question.get('type')!r}."
            )
        name = (question.findtext("name/text") or "").strip()
        label = f"{name!r}" if name else "(unnamed)"
        for field in ("name/text", "questiontext/text", "generalfeedback/text"):
            if not (question.findtext(field) or "").strip():
                raise ValueError(f"NCERT Exemplar question {label} is missing {field}.")
        if question.get("type") == "matching":
            subquestions = question.findall("subquestion")
            if len(subquestions) < 3 or sum(
                bool((subquestion.findtext("text") or "").strip())
                for subquestion in subquestions
            ) < 2:
                raise ValueError(
                    f"NCERT Exemplar matching question {label} must have at least "
                    "two items and three choices."
                )
            for subquestion in subquestions:
                if subquestion.find("text") is None or not (
                    subquestion.findtext("answer/text") or ""
                ).strip():
                    raise ValueError(
                        f"NCERT Exemplar matching question {label} has an invalid item or answer."
                    )
            continue
        single = (question.findtext("single") or "").strip().lower()
        if single not in {"true", "false"}:
            raise ValueError(f"NCERT Exemplar question {label} must specify single=true or false.")
        answers = question.findall("answer")
        if len(answers) < 2:
            raise ValueError(f"NCERT Exemplar question {label} must have at least two answers.")
        fractions = []
        for answer in answers:
            if not (answer.findtext("text") or "").strip():
                raise ValueError(f"NCERT Exemplar question {label} has an empty answer.")
            try:
                fraction = float(answer.attrib["fraction"])
            except (KeyError, ValueError) as exc:
                raise ValueError(f"Invalid answer fraction in NCERT Exemplar question {label}.") from exc
            if not math.isfinite(fraction) or not -100 <= fraction <= 100:
                raise ValueError(f"Invalid answer fraction in NCERT Exemplar question {label}.")
            fractions.append(fraction)
        positive = [fraction for fraction in fractions if fraction > 0]
        if (
            not positive
            or abs(sum(positive) - 100) > 0.02
            or (single == "true" and len(positive) != 1)
        ):
            raise ValueError(f"Invalid correct-answer grading in NCERT Exemplar question {label}.")


def validate_ncert_exemplar_files(quiz: ET.Element) -> None:
    for question in quiz.findall("question"):
        name = (question.findtext("name/text") or "").strip()
        label = f"{name!r}" if name else "(unnamed)"
        fields = (
            question.findall("questiontext")
            + question.findall("generalfeedback")
            + question.findall("answer")
            + question.findall("subquestion")
            + question.findall("subquestion/answer")
        )
        for field in fields:
            references = set(
                re.findall(r"""@@PLUGINFILE@@/([^"'\s<>?#]+)""", field.findtext("text") or "")
            )
            embedded = {
                file.get("name")
                for file in field.findall("file")
                if (file.text or "").strip()
            }
            missing = sorted(references - embedded)
            if missing:
                raise ValueError(
                    f"NCERT Exemplar question {label} has missing embedded files: {missing}."
                )


class QuestionPaperExtractor:
    """Extracts questions from PDF exam papers using Mistral OCR and AI Communicator."""

    def __init__(
        self,
        communicator: BaseAICommunicator,
        ocr_engine: Optional[MistralOCREngine] = None,
        rules_dict: Optional[Dict[str, Any]] = None,
        languages: Optional[List[str]] = None,
        standards: str = "General",
        tags: str = "",
        page_range: Optional[List[int]] = None,
        no_instruction_page: bool = False,
        instruction_page: int = 1,
        verify_online: bool = False,
        rate_limit_delay: float = 4.0,
        output_format: str = "xml",
        pdf_engine: str = "html",
        staging_dir: Path = Path("output"),
        batch_size: int = 5,
        force_overwrite: bool = False,
        page_check_communicator: Optional[BaseAICommunicator] = None,
        header_text: str = "",
        footer_text: str = "",
        resume: bool = False,
        replace_pages: Optional[List[int]] = None,
        top_category: Optional[str] = None,
        source_root: Optional[Path] = None,
        grading_profile: Optional[Path] = None,
        repair_invalid_xml: bool = False,
        use_grading_profile: bool = False,
        grading_profile_model: str = DEFAULT_GRADING_PROFILE_MODEL,
        force_grading_profile: bool = False,
        default_scheme: Optional[str] = DEFAULT_SCHEME,
        grading_policy: Optional[Path] = None,
        allow_prompt_changes: bool = False,
    ):
        self.communicator = communicator
        self.page_check_communicator = page_check_communicator or communicator
        self.ocr_engine = ocr_engine or MistralOCREngine()
        self.rules_dict = rules_dict or {}
        self.languages = languages or ["english"]
        self.standards = standards
        self.tags = tags
        self.page_range = page_range
        self.no_instruction_page = no_instruction_page
        self.instruction_page = instruction_page
        self.verify_online = verify_online
        self.rate_limit_delay = rate_limit_delay
        self.repair_invalid_xml = repair_invalid_xml
        self.output_format = output_format.lower()
        if self.repair_invalid_xml and self.output_format != "xml":
            raise ValueError("--repair-invalid-xml requires --output-format xml.")
        self.pdf_engine = pdf_engine.lower()
        self.staging_dir = Path(staging_dir)
        self.batch_size = int(batch_size)
        self.force_overwrite = bool(force_overwrite)
        self.resume = bool(resume)
        self.replace_pages = list(replace_pages) if replace_pages else None
        self.header_text = header_text or ""
        self.footer_text = footer_text or ""
        self.top_category = top_category
        self.source_root = source_root
        if grading_profile is not None and self.output_format != "xml":
            raise ValueError("A grading profile is supported only for XML extraction.")
        self.grading_profile = load_extraction_grading(Path(grading_profile)) if grading_profile else None
        self.use_grading_profile = use_grading_profile
        self.grading_profile_model = grading_profile_model
        self.force_grading_profile = force_grading_profile
        self.default_scheme = default_scheme
        self.grading_policy = grading_policy
        self.allow_prompt_changes = bool(allow_prompt_changes)
        if grading_policy is not None and not use_grading_profile:
            raise ValueError("--grading-policy requires --use-grading-profile.")
        if default_scheme is not None and not default_scheme.strip():
            raise ValueError("--default-scheme must not be empty.")
        self.grading_profile_markdown: Optional[str] = None
        if force_grading_profile and not use_grading_profile:
            raise ValueError("--force-grading-profile requires --use-grading-profile.")
        if force_grading_profile and (resume or replace_pages):
            raise ValueError("--force-grading-profile cannot be combined with --resume or --replace-pages.")
        self.category_path: Optional[str] = None

    @staticmethod
    def parse_instruction_page_summary(response: Optional[str]) -> Optional[str]:
        """Parse the instruction-page JSON response into a summary string."""
        if response is None:
            return None

        cleaned = BaseAICommunicator.strip_code_fences(response).strip()
        if not cleaned:
            return None

        try:
            payload = json.loads(cleaned)
            if isinstance(payload, dict):
                is_instruction = bool(payload.get("is_instruction_page"))
                if not is_instruction:
                    return None
                summary = payload.get("summary")
                summary_text = str(summary or "").strip()
                if summary_text:
                    return summary_text
                return ""
        except json.JSONDecodeError:
            pass

        normalized = cleaned.replace("**", "").replace("`", "").strip()
        if re.search(r"(?is)^\s*(?:NOT_INSTRUCTION_PAGE|NO_INSTRUCTION_PAGE)\b", normalized):
            return None

        if re.search(r"(?is)^\s*(?:INSTRUCTION_PAGE|INSTRUCTION\s+PAGE)\b", normalized):
            return normalized

        return normalized

    def _detect_instruction_page_summary(
        self,
        page_data: Any,
        markdown_dir: Path,
        pdf_path: Path,
        output_stem: str,
    ) -> Optional[str]:
        if page_data is None:
            return None

        prompt_text = (
            prompt_fragment(
                "commands/extract/runtime_fragments.md",
                "instruction-page-request",
                page_markdown=f'{page_data.markdown}',
            )
        )

        batch_images = [
            ImageAttachment(reference_id=img_name, source=filepath)
            for img_name, filepath in unique_image_items(page_data.images)
        ]
        multimodal_batch = MultimodalBatch(
            text=prompt_text,
            images=batch_images,
            page_range=(page_data.page_num, page_data.page_num),
        )

        snapshot_path = markdown_dir / f"{output_stem}_instruction_page_check_prompt.md"
        raw_response = self.page_check_communicator.generate(
            system_instruction=(
                prompt_fragment("commands/extract/runtime_fragments.md", "instruction-page-system")
            ),
            contents=multimodal_batch,
            output_filename=f"{output_stem}_instruction_page_check.json",
            prompt_snapshot_path=snapshot_path,
            purpose=f"classify instruction page {page_data.page_num} of {pdf_path.name}",
        )
        parsed_summary = self.parse_instruction_page_summary(raw_response)
        try:
            payload = json.loads(BaseAICommunicator.strip_code_fences(raw_response or "")) if raw_response else None
            is_instruction_page = bool(payload.get("is_instruction_page")) if isinstance(payload, dict) else False
        except Exception:
            is_instruction_page = parsed_summary is not None

        if is_instruction_page:
            logger.info(
                "📄 AI classified page %s as an instruction page. Summary: %s",
                page_data.page_num,
                (parsed_summary or "").strip()[:300],
            )
        else:
            logger.info("📄 AI classified page %s as NOT an instruction page.", page_data.page_num)

        return parsed_summary

    @staticmethod
    def _page_batches(pages: List[Any], batch_size: int) -> List[List[Any]]:
        page_batch_size = len(pages) if batch_size <= 0 else max(1, int(batch_size))
        return [pages[i : i + page_batch_size] for i in range(0, len(pages), page_batch_size)]

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with Path(path).open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _checkpoint_configuration(self, *, rules_identity_version: int = 3) -> Dict[str, Any]:
        active_rule_keys = {"main_prompt", "instruction_file", "reasoning_rules"}
        if self.output_format == "pdf":
            active_rule_keys.update({"pdf_rules", f"pdf_rules_{self.pdf_engine}"})
        else:
            active_rule_keys.update({"xml_rules", "xml_extraction_rules", "tags_rules", "templates"})
        if rules_identity_version == 2:
            active_rule_keys = _RULE_FILE_KEYS
        rules_identity = {
            name: (
                {"sha256": self._sha256_file(canonical_prompt_path(value))}
                if rules_identity_version != 2 or canonical_prompt_path(value).is_file()
                else {"missing": True}
            )
            if name in _RULE_FILE_KEYS and value
            else value
            for name, value in self.rules_dict.items()
            if name not in _RULE_FILE_KEYS or name in active_rule_keys
        }
        configuration = {
            "communicator": type(self.communicator).__name__,
            "model_name": getattr(self.communicator, "model_name", None),
            "agent_name": getattr(self.communicator, "agent_name", None),
            "agent_type": getattr(self.communicator, "agent_type", None),
            "bucket_name": getattr(self.communicator, "bucket_name", None),
            "ocr_model": getattr(self.ocr_engine, "model_name", None),
            "languages": [language.strip().casefold() for language in self.languages if language.strip()],
            "standards": self.standards,
            "tags": self.tags,
            "page_range": list(self.page_range) if self.page_range else None,
            "no_instruction_page": self.no_instruction_page,
            "instruction_page": self.instruction_page,
            "output_format": self.output_format,
            "pdf_engine": self.pdf_engine,
            "batch_size": self.batch_size,
            "verify_online": self.verify_online,
            "rules_identity_version": rules_identity_version,
            "rules_sha256": hashlib.sha256(
                json.dumps(rules_identity, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest(),
        }
        prompt_paths = {
            "extraction_contract": PROMPTS_DIR / "shared/core/extraction_contract.md",
            "extraction_page": PROMPTS_DIR / "shared/core/extraction_page_turn.md",
            "extraction_request": PROMPTS_DIR / "commands/extract/extraction_request.md",
            "extraction_runtime": PROMPTS_DIR / "commands/extract/runtime_fragments.md",
            "core_runtime": PROMPTS_DIR / "shared/core/runtime_fragments.md",
            "grading_runtime": PROMPTS_DIR / "shared/grading/runtime_fragments.md",
            "language_rules": LANGUAGE_RULES_PATH,
            "language_catalog": LANGUAGE_CATALOG_PATH,
            "ncert_exemplar": PROMPTS_DIR / "commands/extract/ncert_exemplar.md",
        }
        prompt_paths.update({
            f"rule:{name}": canonical_prompt_path(value)
            for name, value in self.rules_dict.items()
            if name in active_rule_keys and value
        })
        configuration["prompt_sha256"] = prompt_fingerprints(prompt_paths)
        if self.category_path is not None:
            configuration["category_path"] = self.category_path
        if self.grading_profile_markdown is not None:
            configuration["grading_profile_markdown_sha256"] = hashlib.sha256(
                self.grading_profile_markdown.encode("utf-8")
            ).hexdigest()
            if self.grading_policy is not None:
                configuration["grading_policy_sha256"] = self._sha256_file(self.grading_policy)
            if self.grading_profile is None and self.output_format == "xml":
                configuration["markdown_grading_contract_version"] = 2
        if self.grading_profile is not None:
            configuration["grading_contract_version"] = 3
            configuration["grading_profile_sha256"] = hashlib.sha256(
                json.dumps(self.grading_profile, sort_keys=True).encode("utf-8")
            ).hexdigest()
            prompt_paths = {
                name: canonical_prompt_path(value)
                for name, value in self.rules_dict.items()
                if name in {
                    "main_prompt", "instruction_file", "xml_rules", "xml_extraction_rules",
                    "reasoning_rules", "tags_rules", "templates",
                } and value
            }
            prompt_paths.update({
                "extraction_contract": PROMPTS_DIR / "shared" / "core" / "extraction_contract.md",
                "extraction_page_turn": PROMPTS_DIR / "shared" / "core" / "extraction_page_turn.md",
                "language_rules": LANGUAGE_RULES_PATH,
                "language_catalog": LANGUAGE_CATALOG_PATH,
                "ncert_exemplar": PROMPTS_DIR / "commands" / "extract" / "ncert_exemplar.md",
            })
            configuration["grading_prompt_sha256"] = {
                name: self._sha256_file(path) for name, path in prompt_paths.items()
            }
        return configuration

    @staticmethod
    def _comparable_checkpoint_configuration(configuration: Dict[str, Any]) -> Dict[str, Any]:
        ignored_keys = {
            "page_check_model_name",
            "model_name",
            "agent_name",
            "agent_type",
            "bucket_name",
            "ocr_model",
            "verify_online",
            "ncert_exemplar_prompt_sha256",
        }
        return {
            key: value
            for key, value in configuration.items()
            if key not in ignored_keys
        }

    @classmethod
    def _checkpoint_configuration_matches(
        cls,
        saved_configuration: Any,
        current_configuration: Dict[str, Any],
        legacy_rules_sha256: Optional[str] = None,
    ) -> bool:
        if not isinstance(saved_configuration, dict):
            return False
        saved = cls._comparable_checkpoint_configuration(saved_configuration)
        current = cls._comparable_checkpoint_configuration(current_configuration)
        if "rules_identity_version" not in saved and "rules_identity_version" in current:
            current.pop("rules_identity_version")
            current["rules_sha256"] = legacy_rules_sha256
        legacy_prompts = "prompt_sha256" not in saved and "prompt_sha256" in current
        if legacy_prompts:
            current.pop("prompt_sha256")
        matches = saved == current
        if matches and legacy_prompts:
            logger.warning(
                "Resuming a legacy extraction checkpoint without prompt fingerprints; "
                "the original prompts cannot be verified."
            )
        return matches

    def _require_checkpoint_configuration(
        self,
        saved_configuration: Any,
        current_configuration: Dict[str, Any],
        pdf_path: Path,
        operation: str,
    ) -> bool:
        legacy_rules = {
            name: legacy_prompt_path(value) if name in _RULE_FILE_KEYS and value else value
            for name, value in self.rules_dict.items()
        }
        legacy_hash = hashlib.sha256(
            json.dumps(legacy_rules, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        comparison_configuration = current_configuration
        if isinstance(saved_configuration, dict) and saved_configuration.get("rules_identity_version") == 2:
            comparison_configuration = self._checkpoint_configuration(rules_identity_version=2)
        if self._checkpoint_configuration_matches(saved_configuration, comparison_configuration, legacy_hash):
            return False
        if self.allow_prompt_changes and self._is_prompt_only_checkpoint_change(
            saved_configuration, current_configuration
        ):
            logger.warning(
                "Allowing prompt-only checkpoint change for %s; existing responses retain "
                "their original prompt provenance.",
                pdf_path.name,
            )
            return True
        if isinstance(saved_configuration, dict):
            differences = configuration_differences(
                self._comparable_checkpoint_configuration(saved_configuration),
                self._comparable_checkpoint_configuration(current_configuration),
                max_length=None,
            )
        else:
            differences = ["configuration: saved checkpoint has no valid configuration mapping"]
        logger.error(
            "Cannot %s %s because extraction checkpoint settings differ:\n%s",
            operation, pdf_path.name, "\n".join(f"- {entry}" for entry in differences),
        )
        raise ValueError(
            f"Cannot {operation} {pdf_path.name}: extraction settings differ from its checkpoint."
        )

    def _is_prompt_only_checkpoint_change(
        self, saved_configuration: Any, current_configuration: Dict[str, Any]
    ) -> bool:
        if not isinstance(saved_configuration, dict):
            return False
        prompt_ignored_comparison_keys = (
            "model_name",
            "agent_name",
            "agent_type",
            "bucket_name",
            "ocr_model",
            "verify_online",
            "page_check_model_name",
        )
        if any(
            saved_configuration.get(key) != current_configuration.get(key)
            for key in prompt_ignored_comparison_keys
        ):
            return False
        saved = self._comparable_checkpoint_configuration(saved_configuration)
        current = self._comparable_checkpoint_configuration(current_configuration)
        prompt_keys = ("prompt_sha256", "grading_prompt_sha256")
        for key in prompt_keys:
            if key not in saved and key not in current:
                continue
            if not isinstance(saved.get(key), dict) or not isinstance(
                current.get(key), dict
            ) or saved[key].keys() != current[key].keys():
                return False
        changed_rule_keys = {
            key for key in saved["prompt_sha256"]
            if key.startswith("rule:")
            and saved["prompt_sha256"][key] != current["prompt_sha256"][key]
        }
        saved_without_prompts = {
            key: value for key, value in saved.items()
            if key not in {*prompt_keys, "rules_sha256"}
        }
        current_without_prompts = {
            key: value for key, value in current.items()
            if key not in {*prompt_keys, "rules_sha256"}
        }
        if saved_without_prompts != current_without_prompts:
            return False
        if all(saved.get(key) == current.get(key) for key in prompt_keys):
            return False
        if saved.get("rules_sha256") == current.get("rules_sha256"):
            return True
        if not changed_rule_keys or saved.get("rules_identity_version") != 3:
            return False
        active_rule_keys = {"main_prompt", "instruction_file", "reasoning_rules"}
        if self.output_format == "pdf":
            active_rule_keys.update({"pdf_rules", f"pdf_rules_{self.pdf_engine}"})
        else:
            active_rule_keys.update(
                {"xml_rules", "xml_extraction_rules", "tags_rules", "templates"}
            )
        current_identity = {
            name: (
                {"sha256": self._sha256_file(canonical_prompt_path(value))}
                if name in _RULE_FILE_KEYS and value
                else value
            )
            for name, value in self.rules_dict.items()
            if name not in _RULE_FILE_KEYS or name in active_rule_keys
        }
        for key in changed_rule_keys:
            name = key.removeprefix("rule:")
            value = current_identity.get(name)
            if not isinstance(value, dict) or set(value) != {"sha256"}:
                return False
            value["sha256"] = saved["prompt_sha256"][key]
        reconstructed_saved_hash = hashlib.sha256(
            json.dumps(current_identity, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        return reconstructed_saved_hash == saved.get("rules_sha256")

    @staticmethod
    def _record_checkpoint_prompt_change(
        manifest: Dict[str, Any],
        current_configuration: Dict[str, Any],
        manifest_path: Path,
        operation: str,
    ) -> None:
        old_configuration = manifest.get("configuration")
        if not isinstance(old_configuration, dict):
            return
        event = prompt_change_event(
            operation,
            old_configuration,
            current_configuration,
            prompt_keys=("prompt_sha256", "grading_prompt_sha256"),
        )
        event["old_rules_sha256"] = old_configuration.get("rules_sha256")
        event["new_rules_sha256"] = current_configuration.get("rules_sha256")
        manifest.setdefault("prompt_change_history", []).append(event)
        for record in manifest.get("batches", []):
            record.setdefault("prompt_provenance", []).append(
                {
                    "prompt_sha256": old_configuration.get("prompt_sha256"),
                    "grading_prompt_sha256": old_configuration.get(
                        "grading_prompt_sha256"
                    ),
                    "source": "checkpoint-existing",
                    "recorded_at": event["recorded_at"],
                }
            )
        manifest["configuration"] = current_configuration
        write_json_atomically(manifest_path, manifest)

    @staticmethod
    def _load_extraction_manifest(path: Path) -> Dict[str, Any]:
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Unable to read extraction checkpoint manifest: {path}") from exc
        if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
            raise ValueError(f"Unsupported extraction checkpoint manifest: {path}")
        return manifest

    def process_file(self, pdf_path: Path, output_dir: Path, input_root: Optional[Path] = None) -> Path:
        """Extracts questions from a single PDF and writes Moodle XML."""
        pdf_path = Path(pdf_path).resolve()
        if self.source_root is not None:
            self.category_path = build_category_path(
                self.top_category, self.source_root, pdf_path, self.languages
            )
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        item_start = time.perf_counter()
        ncert_prompt = None
        if is_ncert_exemplar_source(pdf_path):
            ncert_prompt = (PROMPTS_DIR / "commands" / "extract" / "ncert_exemplar.md").read_text(
                encoding="utf-8"
            )

        paper_dir, markdown_dir, img_output_dir, temp_dir, prompt_dir = resolve_output_layout(
            input_root=input_root,
            file_path=pdf_path,
            output_dir=output_dir,
        )
        paper_dir.mkdir(parents=True, exist_ok=True)
        markdown_dir.mkdir(parents=True, exist_ok=True)
        prompt_dir.mkdir(parents=True, exist_ok=True)

        output_stem = build_generated_output_stem(
            pdf_path.stem if self.output_format == "xml" else f"{pdf_path.stem}_extracted",
            self.languages,
            qualifier=self.standards,
        )
        output_prefix = output_stem
        is_default_naming = (
            self.standards.strip().lower() == "general"
            and [language.strip().lower() for language in self.languages] == ["english"]
        )
        manifest_path = paper_dir / f"{output_stem}.extract.json"
        batch_output_dir = paper_dir / f".{output_stem}.extract_batches"
        if manifest_path.is_file():
            saved_manifest = self._load_extraction_manifest(manifest_path)
            if saved_manifest.get("status") == "offline_repair_pending":
                raise ValueError(
                    "Offline extraction repair was interrupted. Restore the XML, batches and "
                    "checkpoint from its backup before continuing."
                )
            if (self.resume or self.replace_pages) and any(
                repair.get("operation") == "reviewed-policy-regrade"
                for repair in saved_manifest.get("offline_repairs", [])
            ):
                raise ValueError(
                    "This checkpoint was regraded offline with a different policy. "
                    "Resume and page replacement cannot reproduce that grading; use a new "
                    "output directory or --force after backing up the recovered output."
                )
        existing_output = find_existing_output(
            paper_dir,
            pdf_path.stem,
            self.output_format,
            generated_prefix=output_prefix,
            include_legacy=is_default_naming and not manifest_path.is_file(),
        )
        if self.resume and self.output_format != "xml":
            raise ValueError("--resume is supported only for XML extraction.")
        if self.replace_pages and self.output_format != "xml":
            raise ValueError("--replace-pages is supported only for XML extraction.")
        if self.resume and self.force_overwrite:
            raise ValueError("--resume and --force cannot be used together.")
        if self.replace_pages and self.force_overwrite:
            raise ValueError("--replace-pages and --force cannot be used together.")
        if self.resume and self.replace_pages:
            raise ValueError("Use --replace-pages by itself to resume a page replacement.")
        if self.replace_pages and self.page_range:
            raise ValueError("--page-range cannot be combined with --replace-pages.")
        if self.replace_pages and (
            len(self.replace_pages) != 2
            or self.replace_pages[0] < 1
            or self.replace_pages[1] < self.replace_pages[0]
        ):
            raise ValueError("--replace-pages requires a valid 1-based inclusive page range.")

        if self.output_format == "xml" and self.grading_profile is None:
            logger.warning(
                "No reviewed per-paper grading profile was supplied; extracted XML grading "
                "and answer keys must be reviewed before import."
            )
        elif self.grading_profile is not None and "questions" not in self.grading_profile:
            logger.warning(
                "The per-paper grading profile has an unreviewed answer key; extracted answers "
                "and policy assignments must be reviewed before import."
            )
        source_sha256 = self._sha256_file(pdf_path)
        if self.grading_profile is not None and self.grading_profile["source-sha256"] != source_sha256:
            raise ValueError(f"Grading profile source-sha256 does not match {pdf_path.name}.")
        full_ocr_result = None
        self.grading_profile_markdown = None
        if self.use_grading_profile:
            if existing_output is not None and self.force_grading_profile and not self.force_overwrite:
                raise ValueError(
                    "Existing extraction output requires --force when using --force-grading-profile."
                )
            markdown_path = markdown_dir / f"{pdf_path.stem}.md"
            if not markdown_path.is_file():
                full_ocr_result = self.ocr_engine.process_pdf(
                    pdf_path=pdf_path, img_output_dir=img_output_dir,
                    page_range=None, temp_dir=temp_dir,
                )
                write_text_atomically(markdown_path, full_ocr_result.full_markdown)
            profile_path = ensure_profile(
                pdf_path, markdown_dir.parent,
                default_scheme=self.default_scheme,
                model_name=self.grading_profile_model,
                force=self.force_grading_profile,
                policy_path=self.grading_policy,
            )
            self.grading_profile_markdown = profile_path.read_text(encoding="utf-8")
        manifest = None
        if self.resume:
            if not manifest_path.is_file():
                if existing_output is not None:
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: an existing XML has no extraction checkpoint. "
                        "A legacy XML cannot be safely resumed or merged automatically; "
                        "use --force for a full re-extraction and preserve the old XML separately."
                    )
            else:
                manifest = self._load_extraction_manifest(manifest_path)
                if manifest.get("status") == "category_backfill_pending":
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: category backfill is incomplete. "
                        "Restore its XML and checkpoint from the backfill backup."
                    )
                if manifest.get("source_sha256") != source_sha256:
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: the source PDF changed since its checkpoint."
                    )
                if manifest.get("status") == "repair_pending":
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: its checkpoint contains an unfinished "
                        "repair transaction from an earlier version. Preserve the current XML "
                        "and checkpoint files and recover them manually before continuing."
                    )
                current_configuration = self._checkpoint_configuration()
                prompt_changed = self._require_checkpoint_configuration(
                    manifest.get("configuration"),
                    current_configuration,
                    pdf_path,
                    "resume",
                )
                if prompt_changed:
                    self._record_checkpoint_prompt_change(
                        manifest, current_configuration, manifest_path, "resume"
                    )
                if (
                    manifest.get("status") == "completed"
                    and existing_output is not None
                    and manifest.get("final_sha256") == self._sha256_file(existing_output)
                ):
                    logger.info("Extraction checkpoint is already complete: %s", existing_output)
                    return existing_output
                if (
                    manifest.get("status") == "completed"
                    and existing_output is not None
                    and manifest.get("final_sha256") != self._sha256_file(existing_output)
                ):
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: the completed XML changed after extraction. "
                        "Use --force for a full re-extraction."
                    )
        elif self.replace_pages:
            if not manifest_path.is_file() or existing_output is None:
                raise ValueError(
                    f"Cannot replace pages for {pdf_path.name}: a completed extraction checkpoint "
                    "and its existing XML are required. Legacy XMLs without checkpoints are left untouched."
                )
            manifest = self._load_extraction_manifest(manifest_path)
            if manifest.get("status") == "category_backfill_pending":
                raise ValueError(
                    f"Cannot replace pages for {pdf_path.name}: category backfill is incomplete. "
                    "Restore its XML and checkpoint from the backfill backup."
                )
            if manifest.get("source_sha256") != source_sha256:
                raise ValueError(
                    f"Cannot replace pages for {pdf_path.name}: the source PDF changed since extraction."
                )
            current_configuration = self._checkpoint_configuration()
            prompt_changed = self._require_checkpoint_configuration(
                manifest.get("configuration"),
                current_configuration,
                pdf_path,
                "replace pages for",
            )
            if prompt_changed:
                self._record_checkpoint_prompt_change(
                    manifest, current_configuration, manifest_path, "replace-pages"
                )
            if manifest.get("status") == "in_progress" and (
                manifest.get("operation") != "replace_pages"
                or manifest.get("replace_pages") != self.replace_pages
            ):
                raise ValueError(
                    f"Cannot replace pages for {pdf_path.name}: another extraction operation is incomplete."
                )
            if manifest.get("status") == "completed" and (
                manifest.get("final_sha256") != self._sha256_file(existing_output)
            ):
                raise ValueError(
                    f"Cannot replace pages for {pdf_path.name}: the existing XML changed since its checkpoint."
                )
        elif existing_output is not None and not self.force_overwrite:
            if self.grading_profile is not None or self.use_grading_profile:
                if not manifest_path.is_file():
                    raise ValueError("Existing XML has no checkpoint for the requested grading profile.")
                existing_manifest = self._load_extraction_manifest(manifest_path)
                current_configuration = self._checkpoint_configuration()
                prompt_changed = self._require_checkpoint_configuration(
                    existing_manifest.get("configuration"), current_configuration,
                    pdf_path, "reuse",
                )
                if prompt_changed:
                    self._record_checkpoint_prompt_change(
                        existing_manifest,
                        current_configuration,
                        manifest_path,
                        "reuse",
                    )
                if (
                    existing_manifest.get("status") != "completed"
                    or existing_manifest.get("final_sha256") != self._sha256_file(existing_output)
                ):
                    raise ValueError("Existing XML is not a verified completed extraction for this profile.")
            logger.info(f"⏭️ Skipping {pdf_path.name}: output already exists at {existing_output}")
            return existing_output
        elif (
            existing_output is not None
            and self.force_overwrite
            and self.page_range
            and not self.replace_pages
        ):
            raise ValueError(
                "Refusing to overwrite an existing full XML with a page-range-only extraction. "
                "Use --replace-pages with a matching checkpoint or write to a separate --output-dir."
            )
        elif manifest_path.is_file() and not self.force_overwrite:
            existing_manifest = self._load_extraction_manifest(manifest_path)
            if existing_manifest.get("status") != "completed" or existing_output is None:
                raise ValueError(
                    f"An incomplete extraction checkpoint exists for {pdf_path.name}; "
                    "use --resume to continue or --force to start over."
                )
        if existing_output is not None and self.force_overwrite:
            logger.info(f"🔄 Reprocessing {pdf_path.name}: force_overwrite enabled; the stable output will be replaced (existing output: {existing_output}).")
        logger.info(f"\n{'='*60}\n📄 [EXTRACT] Processing: {pdf_path.name}\n{'='*60}")

        # 1. Convert PDF to Markdown & extract isolated diagrams via Mistral OCR
        if full_ocr_result is not None and not self.page_range:
            ocr_result = full_ocr_result
        else:
            ocr_result = self.ocr_engine.process_pdf(
                pdf_path=pdf_path,
                img_output_dir=img_output_dir,
                page_range=self.page_range,
                temp_dir=temp_dir,
            )

        instruction_page_summary = None
        if (
            getattr(ocr_result, "pages", None)
            and self.grading_profile_markdown is None
        ):
            target_page_num = self.instruction_page
            instruction_page = next(
                (page for page in ocr_result.pages if getattr(page, "page_num", None) == target_page_num),
                ocr_result.pages[0],
            )
            instruction_page_summary = self._detect_instruction_page_summary(
                instruction_page, markdown_dir, pdf_path, output_stem
            )

        # 2. Assemble system prompt rules
        system_instruction = assemble_prompt_files(
            self.rules_dict,
            mode="extract",
            output_format="xml" if self.output_format == "xml" else "pdf",
            pdf_engine=self.pdf_engine,
            verify_online=self.verify_online,
            instruction_page_summary=instruction_page_summary,
        )

        lang_instruction, lang_tags = build_language_instructions(
            self.languages,
            output_format="xml" if self.output_format == "xml" else "pdf",
            pdf_engine=self.pdf_engine,
        )
        all_tags = [t.strip() for t in self.tags.split(",") if t.strip()] + lang_tags
        if self.output_format == "xml":
            system_instruction += "\n\n" + load_prompt_template(
                PROMPTS_DIR / "shared" / "core" / "extraction_contract.md",
                language_instruction=lang_instruction,
                standards=self.standards,
                global_tags="\n".join(f"  <tag><text>{tag}</text></tag>" for tag in all_tags),
            )
        if ncert_prompt is not None:
            system_instruction += (
                prompt_fragment(
                    "commands/extract/runtime_fragments.md",
                    "ncert-profile-label",
                    ncert_prompt=f'{ncert_prompt}',
                )
            )
        if self.grading_profile is not None:
            system_instruction += "\n\n" + extraction_grading_instructions(self.grading_profile)
        if self.grading_profile_markdown is not None:
            system_instruction += (
                prompt_fragment("commands/extract/runtime_fragments.md", "markdown-profile-scope")
                + render_extraction_profile_prompt(self.grading_profile_markdown)
            )
            if self.grading_profile is None and self.output_format == "xml":
                system_instruction += "\n\n" + prompt_fragment("shared/grading/runtime_fragments.md", "markdown-policy-tags").strip()
            elif self.grading_profile is not None:
                system_instruction += (
                    prompt_fragment("commands/extract/runtime_fragments.md", "profile-precedence")
                )

        pages_to_process = ocr_result.pages if hasattr(ocr_result, "pages") and ocr_result.pages else []
        section_context = (
            ncert_exemplar_section_context(pages_to_process)
            if ncert_prompt is not None
            else {}
        )

        if self.output_format == "xml":
            page_batches = []
            for batch_pages in self._page_batches(pages_to_process, self.batch_size):
                filtered_batch = [
                    page_data
                    for page_data in batch_pages
                    if not (
                        self.no_instruction_page
                        and page_data.page_num == self.instruction_page
                    )
                ]
                if filtered_batch:
                    page_batches.append(filtered_batch)

            expected_batch_ids = [
                f"pages_{batch[0].page_num}_{batch[-1].page_num}"
                for batch in page_batches
            ]
            configuration = self._checkpoint_configuration()
            replacement_batch_ids: set[str] = set()

            if self.replace_pages and manifest is not None:
                self._require_checkpoint_configuration(
                    manifest.get("configuration"),
                    configuration,
                    pdf_path,
                    "replace pages for",
                )
                if manifest.get("batch_ids") != expected_batch_ids:
                    raise ValueError(
                        f"Cannot replace pages for {pdf_path.name}: the current page batches differ from "
                        "the saved checkpoint. Keep --batch-size unchanged."
                    )
                start_page, end_page = self.replace_pages
                overlapping_batches = [
                    batch
                    for batch in page_batches
                    if batch[-1].page_num >= start_page and batch[0].page_num <= end_page
                ]
                if not overlapping_batches:
                    raise ValueError(
                        f"No extracted page batches overlap pages {start_page}-{end_page}."
                    )
                if any(
                    batch[0].page_num < start_page or batch[-1].page_num > end_page
                    for batch in overlapping_batches
                ):
                    raise ValueError(
                        f"Pages {start_page}-{end_page} split a saved batch. "
                        "Choose a range aligned to the original --batch-size."
                    )
                replacement_batch_ids = {
                    f"pages_{batch[0].page_num}_{batch[-1].page_num}"
                    for batch in overlapping_batches
                }
                if manifest.get("status") == "completed":
                    manifest["operation"] = "replace_pages"
                    manifest["replace_pages"] = self.replace_pages
                    for record in manifest.get("batches", []):
                        if record.get("id") in replacement_batch_ids:
                            record["status"] = "pending"
                            record["error"] = None
                    manifest["status"] = "in_progress"
                    write_json_atomically(manifest_path, manifest)
                elif manifest.get("replace_pages") != self.replace_pages:
                    raise ValueError(
                        f"Cannot replace pages for {pdf_path.name}: the saved replacement range differs."
                    )

            if (self.resume or self.replace_pages) and manifest is not None:
                self._require_checkpoint_configuration(
                    manifest.get("configuration"),
                    configuration,
                    pdf_path,
                    "resume",
                )
                if manifest.get("batch_ids") != expected_batch_ids:
                    raise ValueError(
                        f"Cannot resume {pdf_path.name}: the page batches differ from its checkpoint. "
                        "Keep --page-range and --batch-size unchanged."
                    )
                if (
                    manifest.get("status") == "completed"
                    and existing_output is not None
                    and not self.replace_pages
                    and manifest.get("final_sha256") == self._sha256_file(existing_output)
                ):
                    logger.info("Extraction checkpoint is already complete: %s", existing_output)
                    return existing_output
            else:
                manifest = {
                    "schema_version": 1,
                    "status": "in_progress",
                    "operation": "full",
                    "preserve_existing_output": bool(
                        self.grading_profile is not None and existing_output is not None and self.force_overwrite
                    ),
                    "source_pdf": pdf_path.name,
                    "source_sha256": source_sha256,
                    "configuration": configuration,
                    "output_file": f"{output_stem}.xml",
                    "batch_ids": expected_batch_ids,
                    "batches": [
                        {
                            "id": batch_id,
                            "status": "pending",
                            "page_start": batch[0].page_num,
                            "page_end": batch[-1].page_num,
                            "response_file": f"{batch_id}.response.txt",
                            "questions_file": f"{batch_id}.xml",
                            "question_count": None,
                            "error": None,
                        }
                        for batch_id, batch in zip(expected_batch_ids, page_batches)
                    ],
                    "final_sha256": None,
                }
                batch_output_dir.mkdir(parents=True, exist_ok=True)
                write_json_atomically(manifest_path, manifest)

            batch_output_dir.mkdir(parents=True, exist_ok=True)
            records = {record["id"]: record for record in manifest.get("batches", [])}
            all_questions_xml: List[str] = []
            output_filepath = paper_dir / f"{output_stem}.xml"

            def write_current_output(current_record: Optional[Dict[str, Any]] = None, *, complete: bool = False) -> None:
                graded_nodes = (
                    apply_extraction_grading(all_questions_xml, self.grading_profile, complete=complete)
                    if self.grading_profile is not None
                    else apply_markdown_grading(all_questions_xml, self.grading_profile_markdown)
                    if self.grading_profile_markdown is not None else all_questions_xml
                )
                if manifest.get("preserve_existing_output") and not complete:
                    return
                combined_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    "<quiz>\n"
                    + "\n".join(graded_nodes)
                    + "\n</quiz>"
                )
                current_xml = fix_and_inject_moodle_xml(
                    combined_xml,
                    ocr_result.all_images,
                )
                try:
                    quiz = ET.fromstring(current_xml)
                except ET.ParseError as exc:
                    raise ValueError(
                        "Final extracted Moodle XML is not well-formed."
                    ) from exc
                if ncert_prompt is not None:
                    try:
                        validate_ncert_exemplar_files(quiz)
                    except ValueError as exc:
                        if current_record is not None:
                            current_record["status"] = "failed"
                            current_record["error"] = str(exc)
                            write_json_atomically(manifest_path, manifest)
                        raise
                if self.grading_profile is None:
                    current_xml = flag_unreviewed_grading(current_xml)
                if self.category_path is not None:
                    current_xml = set_moodle_category(current_xml, self.category_path)
                write_text_atomically(output_filepath, format_moodle_xml(current_xml))

            for batch_index, (batch_id, filtered_batch) in enumerate(
                zip(expected_batch_ids, page_batches),
                start=1,
            ):
                batch_start = filtered_batch[0].page_num
                batch_end = filtered_batch[-1].page_num
                record = records[batch_id]
                questions_path = batch_output_dir / record["questions_file"]
                response_path = batch_output_dir / record["response_file"]

                valid_nodes = (
                    load_question_checkpoint(questions_path)
                    if record.get("status") == "completed"
                    else None
                )
                if valid_nodes is not None and len(valid_nodes) == record.get("question_count"):
                    if self.grading_profile is not None:
                        try:
                            apply_extraction_grading(all_questions_xml + valid_nodes, self.grading_profile)
                        except (ValueError, ET.ParseError) as exc:
                            record["status"] = "failed"
                            record["error"] = str(exc)
                            write_json_atomically(manifest_path, manifest)
                            raise
                    if ncert_prompt is not None:
                        try:
                            validate_ncert_exemplar_questions(all_questions_xml + valid_nodes)
                        except ValueError as exc:
                            record["status"] = "failed"
                            record["error"] = str(exc)
                            write_json_atomically(manifest_path, manifest)
                            raise
                    logger.info(
                        "⏭️ Reusing completed extraction for pages %s-%s (%s question(s)).",
                        batch_start,
                        batch_end,
                        len(valid_nodes),
                    )
                    all_questions_xml.extend(valid_nodes)
                    if not self.replace_pages:
                        write_current_output(record)
                    continue

                if (
                    record.get("status") == "in_progress"
                    and response_path.is_file()
                ):
                    recovered_response = response_path.read_text(encoding="utf-8")
                    if recovered_response.strip() and not record.get("response_provenance"):
                        old_provenance = record.get("prompt_provenance", [])
                        old_prompts = (
                            {
                                key: old_provenance[-1][key]
                                for key in ("prompt_sha256", "grading_prompt_sha256")
                                if key in old_provenance[-1]
                            }
                            if old_provenance
                            else {"source": "legacy-response-prompt-unrecorded"}
                        )
                        record.setdefault("response_provenance", []).append(
                            {
                                **old_prompts,
                                "source": "resumed-saved-response",
                                "response_sha256": hashlib.sha256(
                                    recovered_response.encode("utf-8")
                                ).hexdigest(),
                                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            }
                        )
                        write_json_atomically(manifest_path, manifest)
                elif (
                    self.repair_invalid_xml
                    and record.get("status") == "failed"
                    and response_path.is_file()
                    and _xml_syntax_error(response_path.read_text(encoding="utf-8"))
                ):
                    recovered_response = response_path.read_text(encoding="utf-8")
                else:
                    recovered_response = ""
                batch_prompt_parts = []
                batch_images: List[ImageAttachment] = []
                for page_data in filtered_batch:
                    page_prompt = load_prompt_template(
                        PROMPTS_DIR / "shared" / "core" / "extraction_page_turn.md",
                        page_number=str(page_data.page_num),
                        image_ids=str(list(page_data.images.keys())),
                        ocr_markdown=page_data.markdown,
                    )
                    if ncert_prompt is not None:
                        previous_section = section_context.get(page_data.page_num)
                        page_prompt = (
                            prompt_fragment(
                                "commands/extract/runtime_fragments.md",
                                "ncert-section-context",
                                preceding_section=f"{previous_section or 'unknown'}",
                            )
                            + page_prompt
                        )
                    batch_prompt_parts.append(page_prompt)
                    for img_name, filepath in unique_image_items(page_data.images):
                        batch_images.append(
                            ImageAttachment(reference_id=img_name, source=filepath)
                        )

                batch_prompt = "\n\n".join(batch_prompt_parts)
                multimodal_batch = MultimodalBatch(
                    text=batch_prompt,
                    images=batch_images,
                    page_range=(batch_start, batch_end),
                )
                snapshot_name = f"{output_stem}_pages_{batch_start}_{batch_end}_prompt.md"
                snapshot_path = prompt_dir / snapshot_name
                validation_attempts = 3
                for attempt in range(1, validation_attempts + 1):
                    if attempt == 1 and recovered_response.strip():
                        raw_batch_output = recovered_response
                        logger.info("Recovering saved AI response for pages %s-%s.", batch_start, batch_end)
                    else:
                        write_prompt_snapshot(snapshot_path, system_instruction, multimodal_batch)
                        record["status"] = "in_progress"
                        record["error"] = None
                        record["attempt_count"] = int(record.get("attempt_count", 0)) + 1
                        manifest["status"] = "in_progress"
                        write_json_atomically(manifest_path, manifest)
                        try:
                            raw_batch_output = self.communicator.generate(
                                system_instruction=system_instruction,
                                contents=multimodal_batch,
                                output_filename=f"{output_stem}_{batch_id}.xml",
                                prompt_snapshot_path=snapshot_path,
                                purpose=(
                                    f"extract questions from {pdf_path.name}, pages {batch_start}-{batch_end} "
                                    f"(validation attempt {attempt}/{validation_attempts})"
                                ),
                            )
                        except Exception as exc:
                            record["status"] = "failed"
                            record["error"] = f"{type(exc).__name__}: {exc}"
                            write_json_atomically(manifest_path, manifest)
                            raise
                        if not isinstance(raw_batch_output, str) or not raw_batch_output.strip():
                            record["status"] = "failed"
                            record["error"] = "The AI backend returned an empty response."
                            write_json_atomically(manifest_path, manifest)
                            raise RuntimeError(
                                f"Empty extraction response for pages {batch_start}-{batch_end}."
                            )
                        write_text_atomically(response_path, raw_batch_output)
                        record.setdefault("response_provenance", []).append(
                            {
                                "prompt_sha256": configuration.get("prompt_sha256"),
                                "grading_prompt_sha256": configuration.get(
                                    "grading_prompt_sha256"
                                ),
                                "source": "new-response",
                                "response_sha256": hashlib.sha256(
                                    raw_batch_output.encode("utf-8")
                                ).hexdigest(),
                                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            }
                        )
                        write_json_atomically(manifest_path, manifest)

                    valid_nodes, parse_error = extract_clean_question_nodes_with_status(
                        raw_batch_output
                    )
                    syntax_error = (
                        parse_error or _xml_syntax_error(raw_batch_output)
                        if self.repair_invalid_xml else None
                    )
                    if syntax_error:
                        repaired = _repair_malformed_xml(
                            self.communicator, raw_batch_output, syntax_error,
                            batch_output_dir / ".failed", batch_id,
                        )
                        try:
                            repair_error = _xml_syntax_error(repaired)
                            if repair_error:
                                raise ValueError(repair_error)
                            _check_preserved_questions(raw_batch_output, repaired)
                            repaired_nodes, repaired_parse_error = extract_clean_question_nodes_with_status(repaired)
                            if repaired_parse_error or (
                                not repaired_nodes and not is_valid_empty_question_response(repaired)
                            ):
                                raise ValueError(repaired_parse_error or "No valid question nodes in repaired XML.")
                        except (ValueError, ET.ParseError) as exc:
                            logger.warning("AI XML repair failed for pages %s-%s: %s", batch_start, batch_end, exc)
                            parse_error = syntax_error
                        else:
                            raw_batch_output = repaired
                            valid_nodes, parse_error = repaired_nodes, None
                            write_text_atomically(response_path, repaired)
                    if not parse_error and (
                        valid_nodes or is_valid_empty_question_response(raw_batch_output)
                    ):
                        break
                    error_message = parse_error or (
                        "The AI response contained no valid Moodle quiz or question nodes."
                    )
                    digest = hashlib.sha256(raw_batch_output.encode("utf-8")).hexdigest()[:12]
                    failed_path = batch_output_dir / ".failed" / f"{batch_id}_failed_{digest}.xml"
                    write_text_atomically(failed_path, raw_batch_output)
                    logger.warning(
                        "Invalid extraction XML for pages %s-%s (validation attempt %d/%d): %s; saved to %s",
                        batch_start, batch_end, attempt, validation_attempts, error_message, failed_path,
                    )
                    record["status"] = "failed"
                    record["error"] = error_message
                    write_json_atomically(manifest_path, manifest)
                    if attempt == validation_attempts:
                        raise ValueError(
                            f"Invalid extraction response for pages {batch_start}-{batch_end} "
                            f"after {validation_attempts} validation attempts: {error_message}. "
                            f"Failed artifact saved to {failed_path}."
                        )
                    multimodal_batch = MultimodalBatch(
                        text=batch_prompt + prompt_fragment(
                            "commands/extract/runtime_fragments.md",
                            "extraction-retry",
                            error_message=f'{error_message}',
                        ),
                        images=batch_images,
                        page_range=(batch_start, batch_end),
                    )
                if ncert_prompt is not None:
                    try:
                        validate_ncert_exemplar_questions(all_questions_xml + valid_nodes)
                    except ValueError as exc:
                        record["status"] = "failed"
                        record["error"] = str(exc)
                        write_json_atomically(manifest_path, manifest)
                        raise
                if self.grading_profile is not None:
                    try:
                        apply_extraction_grading(all_questions_xml + valid_nodes, self.grading_profile)
                    except (ValueError, ET.ParseError) as exc:
                        record["status"] = "failed"
                        record["error"] = str(exc)
                        write_json_atomically(manifest_path, manifest)
                        raise
                if (
                    self.replace_pages
                    and batch_id in replacement_batch_ids
                    and not valid_nodes
                    and int(record.get("question_count") or 0) > 0
                ):
                    record["status"] = "failed"
                    record["error"] = (
                        "The replacement response contained no questions; "
                        "the previous batch XML was retained."
                    )
                    write_json_atomically(manifest_path, manifest)
                    raise ValueError(
                        f"Page replacement for {batch_start}-{batch_end} returned no questions; "
                        "the existing XML was left unchanged."
                    )
                checkpoint_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n<quiz>\n'
                    + "\n".join(valid_nodes)
                    + "\n</quiz>\n"
                )
                write_text_atomically(questions_path, checkpoint_xml)
                if load_question_checkpoint(questions_path) is None:
                    record["status"] = "failed"
                    record["error"] = "The normalized batch XML did not validate."
                    write_json_atomically(manifest_path, manifest)
                    raise ValueError(
                        f"Invalid normalized Moodle XML for pages {batch_start}-{batch_end}."
                    )
                record["status"] = "completed"
                record["question_count"] = len(valid_nodes)
                record["error"] = None
                manifest["status"] = "in_progress"
                write_json_atomically(manifest_path, manifest)
                all_questions_xml.extend(valid_nodes)
                if not self.replace_pages:
                    write_current_output(record)
                if valid_nodes:
                    logger.info(
                        "  ✓ Pages %s-%s: Extracted %s question(s).",
                        batch_start,
                        batch_end,
                        len(valid_nodes),
                    )
                else:
                    logger.info(
                        "  ℹ Pages %s-%s: No complete questions concluded in this batch.",
                        batch_start,
                        batch_end,
                    )
                if self.rate_limit_delay > 0:
                    time.sleep(self.rate_limit_delay)

            write_current_output(complete=True)
            manifest["status"] = "completed"
            manifest["final_sha256"] = self._sha256_file(output_filepath)
            write_json_atomically(manifest_path, manifest)

            logger.info(f"✅ Extracted {len(all_questions_xml)} total question(s) -> {output_filepath}")
            elapsed = time.perf_counter() - item_start
            logger.info("⏱️ [EXTRACT] %s completed in %.2f seconds (%.2f minutes)", pdf_path.name, elapsed, elapsed / 60.0)
            return output_filepath

        if self.resume:
            raise ValueError("--resume is supported only for XML extraction.")

        prompt_text = load_prompt_template(
            PROMPTS_DIR / "commands" / "extract" / "extraction_request.md",
            ocr_content=ocr_result.full_markdown,
            languages=", ".join(self.languages),
            standards=self.standards,
            global_tags=", ".join(all_tags),
            image_ids=str(list(ocr_result.all_images.keys())),
            language_instruction=lang_instruction,
        )
        batch_images = [
            ImageAttachment(reference_id=img_name, source=filepath)
            for img_name, filepath in unique_image_items(ocr_result.all_images)
        ]
        multimodal_batch = MultimodalBatch(text=prompt_text, images=batch_images)
        output_extension = "tex" if self.pdf_engine == "tex" else "html"
        snapshot_path = prompt_dir / f"{output_stem}_extraction_prompt.md"
        write_prompt_snapshot(snapshot_path, system_instruction, multimodal_batch)
        raw_output = self.communicator.generate(
            system_instruction=system_instruction,
            contents=multimodal_batch,
            output_filename=f"{output_stem}.{output_extension}",
            prompt_snapshot_path=snapshot_path,
            purpose=f"extract questions from {pdf_path.name} for PDF output",
        )
        return OutputRenderer(
            "pdf",
            self.pdf_engine,
            header_text=self.header_text,
            footer_text=self.footer_text,
        ).render(raw_output, paper_dir, output_stem, ocr_result.all_images)

    def process_directory(self, input_dir: Path, output_dir: Path) -> List[Path]:
        """Processes all PDFs in an input directory."""
        if self.grading_profile is not None:
            raise ValueError("A per-paper grading profile requires a single input file.")
        input_dir = Path(input_dir).resolve()
        pdf_files = [
            f for f in input_dir.rglob("*.pdf")
            if not f.name.startswith("sliced_") and not f.name.startswith("temp_")
        ]
        if not pdf_files:
            logger.warning(f"No PDF files found in {input_dir}")
            return []

        directory_start = time.perf_counter()
        results = []
        for pdf_path in pdf_files:
            out_file = self.process_file(pdf_path, output_dir, input_root=input_dir)
            results.append(out_file)
        directory_elapsed = time.perf_counter() - directory_start
        logger.info("⏱️ [EXTRACT DIRECTORY] Processed %d PDF(s) in %.2f seconds (%.2f minutes)", len(pdf_files), directory_elapsed, directory_elapsed / 60.0)
        self.ocr_engine.log_cache_summary()
        return results
