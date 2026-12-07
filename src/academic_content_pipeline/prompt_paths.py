"""Canonical and historical locations of built-in prompt files."""

from pathlib import Path

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"

_LEGACY_PREFIXES = {
    "core": "shared/core",
    "extractor": "commands/extract",
    "grading": "shared/grading",
    "instructions": "exams/instructions",
    "translator": "commands/translate-artifacts",
    "generator/syllabus": "exams/syllabus",
    "generator/tutorial_exams": "exams/tutorial",
}
_LEGACY_FILES = {
    "generator/generation_request.md": "commands/generate-questions/generation_request.md",
    "generator/question_type_allocation.md": "commands/generate-questions/question_type_allocation.md",
    "generator/paper_request.md": "commands/generate-paper/paper_request.md",
    "generator/paper_batch_runtime.md": "commands/generate-paper/paper_batch_runtime.md",
    "generator/reference_runtime.md": "commands/generate-paper/reference_runtime.md",
    "generator/subject_scope.md": "commands/generate-paper/subject_scope.md",
    "generator/paper_metadata_contract.md": "shared/assessment/paper_metadata_contract.md",
    "generator/question_type_contract.md": "shared/assessment/question_type_contract.md",
    "generator/runtime_fragments.md": "shared/assessment/runtime_fragments.md",
    "generator/tutorial_language_rules.md": "commands/generate-tutorial/tutorial_language_rules.md",
    "generator/tutorial_quality.md": "commands/generate-tutorial/tutorial_quality.md",
    "generator/tutorial_review.md": "commands/generate-tutorial/tutorial_review.md",
    "generator/tutorial_runtime.md": "commands/generate-tutorial/tutorial_runtime.md",
}
for _format in ("html", "tex", "xml"):
    for _name, _command in (
        ("paper_generator", "generate-paper"),
        ("question_generator", "generate-questions"),
        ("tutorial_request", "generate-tutorial"),
        ("tutorial_system", "generate-tutorial"),
    ):
        if _format == "xml" and _name.startswith("tutorial_"):
            continue
        _LEGACY_FILES[f"generator/{_format}/{_name}.md"] = (
            f"commands/{_command}/{_format}/{_name}.md"
        )


def _map_prompt_path(path: Path | str, *, legacy: bool) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            relative = candidate.relative_to(PROMPTS_ROOT)
        except ValueError:
            return candidate
        root = PROMPTS_ROOT
    else:
        try:
            relative = candidate.relative_to("prompts")
        except ValueError:
            return candidate
        root = Path("prompts")
    mappings = {**_LEGACY_PREFIXES, **_LEGACY_FILES}
    if legacy:
        mappings = {target: source for source, target in mappings.items()}
    for source, target in sorted(mappings.items(), key=lambda item: len(item[0]), reverse=True):
        try:
            remainder = relative.relative_to(source)
        except ValueError:
            continue
        return root / target / remainder
    return candidate


def canonical_prompt_path(path: Path | str) -> Path:
    """Translate a known historical built-in prompt path to its current location."""
    return _map_prompt_path(path, legacy=False)


def legacy_prompt_path(path: Path | str) -> Path:
    """Reconstruct the historical spelling of a known built-in prompt path."""
    return _map_prompt_path(path, legacy=True)


def legacy_prompt_paths_in_text(text: str) -> str:
    """Reconstruct built-in path spellings in an old spec for digest comparison."""
    for source, target in sorted(
        {**_LEGACY_PREFIXES, **_LEGACY_FILES}.items(),
        key=lambda item: len(item[1]),
        reverse=True,
    ):
        text = text.replace(f"prompts/{target}", f"prompts/{source}")
    return text
