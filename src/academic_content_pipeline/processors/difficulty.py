"""Difficulty content processing."""

import re
from typing import Any, Dict, List, Optional

from ..prompt_sections import prompt_fragment

DEFAULT_DIFFICULTY_MIX = "easy:0.2,medium:0.5,hard:0.3"


def resolve_difficulty_mix(
    cli_mix: Optional[str],
    spec_mix: Optional[str],
) -> str:
    """Choose an explicit CLI mix, then the spec mix, then the generic fallback."""
    if cli_mix is not None:
        return cli_mix
    if spec_mix is not None:
        return spec_mix
    return DEFAULT_DIFFICULTY_MIX


def _normalize_subject_key(subject_name: str) -> str:
    """Normalize subject names for matching difficulty config keys."""
    return re.sub(r"[^a-z0-9]+", "_", str(subject_name).lower()).strip("_")


def _parse_difficulty_mix(mix_value: str) -> Dict[str, float]:
    """Parse a string like 'easy:0.2,medium:0.5,hard:0.3' into ratios."""
    parsed: Dict[str, float] = {}
    if not mix_value:
        return parsed
    for part in str(mix_value).split(","):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        parsed[key.strip().lower()] = float(value.strip())
    return parsed


def _normalize_difficulty_ratios(ratio: Dict[str, float]) -> Dict[str, float]:
    """Normalize easy/medium/hard ratios so they sum to 1.0."""
    labels = ["easy", "medium", "hard"]
    values = {label: float(ratio.get(label, 0.0)) for label in labels}
    if any(value < 0 for value in values.values()):
        raise ValueError("Difficulty mix weights must not be negative.")
    total = sum(values.values())
    if total <= 0:
        return {"easy": 0.2, "medium": 0.5, "hard": 0.3}
    return {label: values[label] / total for label in labels}


def _allocate_subject_difficulty_counts(total_questions: int, ratio: Dict[str, float]) -> Dict[str, int]:
    """Allocate a subject total into easy/medium/hard counts while preserving the total."""
    if total_questions <= 0:
        return {"easy": 0, "medium": 0, "hard": 0}

    labels = ["easy", "medium", "hard"]
    normalized = _normalize_difficulty_ratios(ratio)

    raw = {label: total_questions * normalized[label] for label in labels}
    counts = {label: int(raw[label]) for label in labels}
    remainder = total_questions - sum(counts.values())
    if remainder != 0:
        order = sorted(labels, key=lambda label: raw[label] - counts[label], reverse=True)
        for label in order[: abs(remainder)]:
            counts[label] += 1 if remainder > 0 else -1

    return counts


def build_chapter_difficulty_hint(
    difficulty_mix: str,
    *,
    exact_total_required: bool = True,
) -> str:
    """Format chapter difficulty proportions as explicit percentages."""
    ratio = _normalize_difficulty_ratios(_parse_difficulty_mix(difficulty_mix))
    fragment_name = (
        "chapter-difficulty-distribution-exact"
        if exact_total_required
        else "chapter-difficulty-distribution-target"
    )
    return prompt_fragment(
        "commands/generate-questions/runtime_fragments.md",
        fragment_name,
        easy_percent=f"{ratio['easy'] * 100:g}",
        medium_percent=f"{ratio['medium'] * 100:g}",
        hard_percent=f"{ratio['hard'] * 100:g}",
    )


def build_chapter_difficulty_contract(
    total_questions: int,
    difficulty_mix: str,
    *,
    exact_total_required: bool = True,
) -> str:
    """Build explicit integer difficulty quotas and percentages for chapter question generation."""
    ratio = _normalize_difficulty_ratios(_parse_difficulty_mix(difficulty_mix))
    counts = _allocate_subject_difficulty_counts(total_questions, ratio)
    rules_fragment = (
        "chapter-difficulty-quota-rules-exact"
        if exact_total_required
        else "chapter-difficulty-quota-rules-target"
    )
    line_fragment = (
        "chapter-difficulty-quota-line-exact"
        if exact_total_required
        else "chapter-difficulty-quota-line-target"
    )
    rounding_line = (
        prompt_fragment("shared/assessment/runtime_fragments.md", "difficulty-rounding")
        if exact_total_required
        else prompt_fragment(
            "commands/generate-questions/runtime_fragments.md",
            "chapter-difficulty-rounding-target",
        )
    )
    return "\n".join(
        [
            prompt_fragment(
                "commands/generate-questions/runtime_fragments.md",
                rules_fragment,
                total_questions=f"{total_questions}",
            ),
            prompt_fragment(
                "commands/generate-questions/runtime_fragments.md",
                line_fragment,
                total_questions=f"{total_questions}",
                easy_count=f"{counts['easy']}",
                easy_percent=f"{ratio['easy'] * 100:g}",
                medium_count=f"{counts['medium']}",
                medium_percent=f"{ratio['medium'] * 100:g}",
                hard_count=f"{counts['hard']}",
                hard_percent=f"{ratio['hard'] * 100:g}",
            ),
            prompt_fragment("shared/assessment/runtime_fragments.md", "difficulty-meaning"),
            rounding_line,
        ]
    )


def build_global_difficulty_hint(spec_data: Dict[str, Any]) -> str:
    """Describe the fallback difficulty proportions used to derive subject quotas."""
    fallback_mix = _parse_difficulty_mix(
        spec_data.get("difficulty_mix", DEFAULT_DIFFICULTY_MIX)
    )
    return prompt_fragment(
        "shared/assessment/runtime_fragments.md",
        "difficulty-fallback",
        easy_percent=f"{fallback_mix.get('easy', 0.2) * 100:g}",
        medium_percent=f"{fallback_mix.get('medium', 0.5) * 100:g}",
        hard_percent=f"{fallback_mix.get('hard', 0.3) * 100:g}",
    )


def build_subject_difficulty_contract(
    spec_data: Dict[str, Any],
    subjects: List[Dict[str, Any]],
) -> str:
    """Build explicit per-subject difficulty quotas for AI paper generation."""
    difficulty_by_subject = spec_data.get("difficulty_by_subject") or {}
    fallback_mix = _parse_difficulty_mix(
        spec_data.get("difficulty_mix", DEFAULT_DIFFICULTY_MIX)
    )

    lines = [
        prompt_fragment("shared/assessment/runtime_fragments.md", "difficulty-quota-rules")
    ]
    for subject in subjects:
        subject_name = str(subject.get("name", "Subject"))
        total_questions = int(subject.get("total_questions", 0))
        subject_key = _normalize_subject_key(subject_name)
        config = (
            difficulty_by_subject.get(subject_key)
            or difficulty_by_subject.get(subject_name.lower())
            or difficulty_by_subject.get(subject_name)
            or fallback_mix
        )
        ratio = {
            "easy": float(config.get("easy", config.get("Easy", fallback_mix.get("easy", 0.2)))),
            "medium": float(config.get("medium", config.get("Medium", fallback_mix.get("medium", 0.5)))),
            "hard": float(config.get("hard", config.get("Hard", fallback_mix.get("hard", 0.3)))),
        }
        counts = _allocate_subject_difficulty_counts(total_questions, ratio)
        lines.append(
            prompt_fragment(
                "shared/assessment/runtime_fragments.md",
                "difficulty-subject-quota",
                subject_name=f'{subject_name}',
                total_questions=f'{total_questions}',
                easy_count=f"{counts['easy']}",
                easy_percent=f"{ratio['easy'] * 100:g}",
                medium_count=f"{counts['medium']}",
                medium_percent=f"{ratio['medium'] * 100:g}",
                hard_count=f"{counts['hard']}",
                hard_percent=f"{ratio['hard'] * 100:g}",
            )
        )

    lines.extend(
        [
            prompt_fragment("shared/assessment/runtime_fragments.md", "difficulty-meaning"),
            prompt_fragment("shared/assessment/runtime_fragments.md", "difficulty-rounding"),
        ]
    )
    return "\n".join(lines)
