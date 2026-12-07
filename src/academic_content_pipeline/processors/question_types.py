"""Question types content processing."""

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..ai_communicators import BaseAICommunicator
from ..grading_rules import moodle_grading_rule
from ..pipeline_utils import load_prompt_template
from .shared import load_yaml_or_json_file

PROMPTS_DIR = Path("prompts")


def _question_type_entries(registry_path: Path) -> list[dict]:
    """Load question-type allocations from the current catalog format."""
    registry = load_yaml_or_json_file(Path(registry_path))
    entries = registry.get("question-types") if isinstance(registry, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("Question-type catalog must contain a nonempty question-types list.")
    return [
        {**entry, "display_name": entry.get("display-name", entry["name"])}
        for entry in entries
    ]


def _validate_chapter_grading_support(
    spec: Dict[str, Any], output_format: str
) -> Optional[Dict[str, Any]]:
    profiles = spec.get("grading_profiles")
    if profiles is None:
        config = spec.get("question_types")
        if output_format.lower() == "xml" and isinstance(config, dict) and config.get("mode") == "adaptive":
            raise ValueError("Adaptive chapter XML requires explicit grading_profiles.")
        return None
    if not isinstance(profiles, list) or not profiles or any(
        not isinstance(profile, dict) or "mode" not in profile for profile in profiles
    ):
        raise ValueError("grading_profiles must be a non-empty list of grading rules with explicit modes.")
    if output_format.lower() != "xml":
        return None
    for profile in profiles:
        moodle_grading_rule(profile)
    return profiles[0] if len(profiles) == 1 and profiles[0]["mode"] == "single-choice" else None


def build_question_type_contract(
    spec_data: Dict[str, Any],
    registry_path: Path,
    max_questions: int,
) -> str:
    """Resolve question-type configuration into an explicit AI contract."""
    entries = _question_type_entries(registry_path)
    by_key = {entry["id"]: entry for entry in entries}
    by_key.update({entry["name"]: entry for entry in entries})
    config = spec_data.get("question_types")
    if config is None:
        if spec_data.get("sections"):
            allocations: Dict[str, int] = {}
            for section in spec_data["sections"]:
                multiplier = max_questions // sum(
                    int(item.get("question_count", item.get("total_questions", 0)))
                    for item in spec_data["sections"]
                ) if section.get("subject", "all") == "all" else 1
                for item in section.get("question_types", []):
                    type_key = item.get("type") if isinstance(item, dict) else item
                    allocations[type_key] = allocations.get(type_key, 0) + int(item.get("count", 0)) * multiplier
            config = {
                "mode": "exact",
                "types": [{"type": key, "count": count} for key, count in allocations.items()],
            }
        else:
            config = {"mode": "automatic", "allowed": [entry["name"] for entry in entries]}
    elif isinstance(config, list):
        config = {"mode": "exact", "types": config}

    forbidden = set(config.get("forbidden", []))
    requested = config.get("types", config.get("allowed", []))
    if isinstance(requested, dict):
        requested = list(requested)
    if not requested:
        requested = [entry["name"] for entry in entries]

    resolved = []
    for item in requested:
        type_key = item.get("type") if isinstance(item, dict) else item
        if type_key in forbidden:
            continue
        if type_key not in by_key:
            raise ValueError(f"Unknown question type: {type_key}")
        entry = by_key[type_key]
        if entry["name"] in forbidden or entry["id"] in forbidden:
            continue
        resolved.append((entry, item if isinstance(item, dict) else {}))

    mode = config.get("mode", "automatic").lower()
    if mode not in {"exact", "weighted", "adaptive", "automatic"}:
        raise ValueError(f"Unsupported question_types mode: {mode}")

    if mode == "exact":
        total = sum(int(item.get("count", 0)) for _, item in resolved)
        if total != max_questions:
            raise ValueError(
                f"Question type counts ({total}) must equal total_questions ({max_questions})"
            )
    if mode in {"weighted", "adaptive"}:
        weights = [float(item.get("weight", 0)) for _, item in resolved]
        if (
            not weights
            or any(not math.isfinite(weight) or weight <= 0 for weight in weights)
            or abs(sum(weights) - 1.0) > 1e-9
        ):
            raise ValueError("Question type weights must be positive and sum to 1.0.")

    allocation_lines = []
    for entry, allocation in resolved:
        line = f"- {entry.get('display_name', entry['name'])} ({entry['name']}): {entry['description']}"
        constraints = entry.get("constraints", {})
        if constraints:
            line += f" Constraints: {json.dumps(constraints, sort_keys=True)}."
        if mode == "exact":
            line += f" Requested count: {int(allocation.get('count', 0))}."
        elif mode in {"weighted", "adaptive"}:
            line += f" Weight: {float(allocation.get('weight', 0)):g}."
        allocation_lines.append(line)

    minimum = config.get("minimum", {})
    minimum_counts = (
        f"Minimum counts: {json.dumps(minimum, sort_keys=True)}."
        if minimum
        else ""
    )
    return load_prompt_template(
        PROMPTS_DIR / "shared" / "assessment" / "question_type_contract.md",
        max_questions=str(max_questions),
        allocation_mode=mode,
        allocations="\n".join(allocation_lines),
        minimum_counts=minimum_counts,
    )


def resolve_separate_question_type_allocations(
    spec_data: Dict[str, Any],
    registry_path: Path,
    total_questions: int,
) -> List[tuple[Dict[str, Any], int]]:
    """Resolve exact per-type counts for separate Moodle XML generation."""
    config = spec_data.get("question_types")
    if isinstance(config, list):
        config = {"mode": "exact", "types": config}
    mode = config.get("mode", "automatic") if isinstance(config, dict) else None
    if not isinstance(mode, str) or mode.casefold() != "exact":
        raise ValueError(
            "Separate question-type output requires --spec with "
            "question_types.mode: exact and explicit per-type counts."
        )

    requested = config.get("types")
    if not isinstance(requested, list) or not requested:
        raise ValueError(
            "Separate question-type output requires question_types.types "
            "to be a non-empty list of {type, count} entries."
        )

    entries = _question_type_entries(registry_path)
    by_key = {entry["id"]: entry for entry in entries}
    by_key.update({entry["name"]: entry for entry in entries})

    allocations: List[tuple[Dict[str, Any], int]] = []
    seen_types: set[str] = set()
    for allocation in requested:
        if not isinstance(allocation, dict) or "type" not in allocation:
            raise ValueError(
                "Each question_types.types entry must include both 'type' and 'count'."
            )
        type_key = allocation["type"]
        if not isinstance(type_key, str):
            raise ValueError("Question type names and IDs must be strings.")
        if type_key not in by_key:
            raise ValueError(f"Unknown question type: {type_key}")
        entry = by_key[type_key]
        type_name = entry["name"]
        if type_name in seen_types:
            raise ValueError(f"Question type is allocated more than once: {type_name}")
        seen_types.add(type_name)
        count_value = allocation.get("count")
        if isinstance(count_value, bool) or not isinstance(count_value, int):
            raise ValueError(
                f"Question type '{type_name}' must have an integer count."
            )
        count = count_value
        if count < 0:
            raise ValueError(f"Question type '{type_name}' cannot have a negative count.")
        if count:
            allocations.append((entry, count))

    allocated_total = sum(count for _, count in allocations)
    if allocated_total != total_questions:
        raise ValueError(
            f"Separate question-type counts ({allocated_total}) must equal "
            f"total_questions ({total_questions})."
        )
    return allocations


def resolve_adaptive_question_type_profile(
    spec_data: Dict[str, Any],
    registry_path: Path,
) -> List[tuple[Dict[str, Any], float]]:
    """Resolve weighted type preferences used to plan a chapter-specific mix."""
    config = spec_data.get("question_types")
    if not isinstance(config, dict) or config.get("mode") != "adaptive":
        raise ValueError(
            "Adaptive question-type output requires question_types.mode: adaptive."
        )
    requested = config.get("types")
    if not isinstance(requested, list) or not requested:
        raise ValueError(
            "Adaptive question_types.types must be a non-empty list of "
            "{type, weight} entries."
        )

    entries = _question_type_entries(registry_path)
    by_key = {entry["id"]: entry for entry in entries}
    by_key.update({entry["name"]: entry for entry in entries})

    profile: List[tuple[Dict[str, Any], float]] = []
    seen_types: set[str] = set()
    for allocation in requested:
        if not isinstance(allocation, dict) or not isinstance(
            allocation.get("type"), str
        ):
            raise ValueError("Each adaptive question type must include a string 'type'.")
        type_key = allocation["type"]
        if type_key not in by_key:
            raise ValueError(f"Unknown question type: {type_key}")
        entry = by_key[type_key]
        type_name = entry["name"]
        if type_name in seen_types:
            raise ValueError(f"Question type is listed more than once: {type_name}")
        seen_types.add(type_name)
        weight_value = allocation.get("weight")
        if isinstance(weight_value, bool) or not isinstance(
            weight_value, (int, float)
        ):
            raise ValueError(
                f"Adaptive question type '{type_name}' must have a numeric weight."
            )
        weight = float(weight_value)
        if not math.isfinite(weight) or weight <= 0:
            raise ValueError(
                f"Adaptive question type '{type_name}' weight must be positive."
            )
        profile.append((entry, weight))

    if abs(sum(weight for _, weight in profile) - 1.0) > 1e-9:
        raise ValueError("Adaptive question-type weights must sum to 1.0.")
    return profile


def parse_adaptive_question_type_plan(
    raw_plan: str,
    profile: List[tuple[Dict[str, Any], float]],
    target_questions: int,
) -> List[tuple[Dict[str, Any], int]]:
    """Validate a model-produced per-type plan against the configured profile."""
    try:
        plan = json.loads(BaseAICommunicator.strip_code_fences(raw_plan))
    except json.JSONDecodeError as exc:
        raise ValueError("AI returned an invalid JSON question-type allocation plan.") from exc
    if not isinstance(plan, dict) or not isinstance(plan.get("allocations"), list):
        raise ValueError("Question-type allocation plan must contain an 'allocations' list.")

    profile_by_name = {entry["name"]: entry for entry, _ in profile}
    profile_by_id = {entry["id"]: entry for entry, _ in profile}
    allocations: Dict[str, int] = {}
    for item in plan["allocations"]:
        if not isinstance(item, dict) or not isinstance(item.get("type"), str):
            raise ValueError("Each planned allocation must contain a string 'type'.")
        type_key = item["type"]
        entry = profile_by_name.get(type_key) or profile_by_id.get(type_key)
        if entry is None:
            raise ValueError(
                f"AI allocated a type not enabled by the profile: {type_key}"
            )
        count = item.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(
                f"AI allocation for '{entry['name']}' must be a non-negative integer."
            )
        if entry["name"] in allocations:
            raise ValueError(
                f"AI allocated question type more than once: {entry['name']}"
            )
        allocations[entry["name"]] = count

    resolved = [
        (entry, allocations.get(entry["name"], 0))
        for entry, _ in profile
        if allocations.get(entry["name"], 0) > 0
    ]
    allocated_total = sum(count for _, count in resolved)
    if allocated_total < 1:
        raise ValueError("AI found no suitable questions to allocate for this chapter.")
    if allocated_total > target_questions:
        raise ValueError(
            f"AI allocated {allocated_total} questions, exceeding the target "
            f"of {target_questions}."
        )
    return resolved
