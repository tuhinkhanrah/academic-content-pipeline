"""Moodle grading rules independent of any particular examination."""

import math
import xml.etree.ElementTree as ET
from functools import lru_cache
from typing import Any

import yaml

from .resource_paths import resource_path


@lru_cache(maxsize=1)
def _catalog_grading_kinds() -> dict[str, str]:
    catalog = yaml.safe_load(
        resource_path("catalogs/question-types.yaml").read_text(encoding="utf-8")
    )
    kinds = {}
    for entry in catalog["question-types"]:
        xml_type = entry["moodle-xml-type"]
        if xml_type == "multichoice":
            kind = "single-choice" if entry["single"] else "multiple-choice"
        else:
            kind = xml_type
        kinds[entry["id"]] = kind
        kinds[entry["name"]] = kind
    return kinds


def grading_rule(scoring: dict[str, Any], types: set[str] | None = None) -> tuple[str, float, float]:
    """Resolve and validate a declared grading rule independently of Moodle."""
    types = types or set()
    catalog_kinds = _catalog_grading_kinds()
    unknown = types - catalog_kinds.keys()
    if unknown:
        raise ValueError(f"Unknown question types for grading: {sorted(unknown)}.")
    kinds = {catalog_kinds[name] for name in types}
    mode = scoring.get("mode")
    if mode is None:
        if "multiple-choice" in kinds:
            raise ValueError("Multiple-response scoring requires an explicit grading mode.")
        mode = "numerical" if "numerical" in kinds else "single-choice"
        scoring = {"incorrect": 0, "unanswered": 0, **scoring}
    if mode not in {"single-choice", "numerical", "proportional-multiple-choice", "conditional-multiple-choice", "exact-multiple-choice"}:
        raise ValueError(f"Unsupported grading mode: {mode!r}.")
    for key in ("correct", "incorrect", "unanswered"):
        value = scoring.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"scoring.{key} must be a finite number.")
    correct = float(scoring["correct"])
    incorrect = float(scoring["incorrect"])
    if correct <= 0 or incorrect > 0 or incorrect < -correct or scoring["unanswered"] != 0:
        raise ValueError("Scoring must have a positive correct mark, a non-positive incorrect mark no smaller than its negative, and zero for unanswered.")
    if "matching" in kinds:
        raise ValueError("Native matching grading is not supported by these grading modes.")
    expected_kind = (
        "multiple-choice" if mode in {"proportional-multiple-choice", "conditional-multiple-choice", "exact-multiple-choice"}
        else mode
    )
    if kinds and kinds != {expected_kind}:
        raise ValueError(f"Question types {sorted(kinds)} do not match grading mode {mode!r}.")
    if mode == "proportional-multiple-choice":
        if incorrect != 0 or scoring.get("partial") is not True or scoring.get("partial_rules"):
            raise ValueError("Unsupported proportional multiple-response grading rule.")
    elif mode == "conditional-multiple-choice":
        partial = scoring.get("partial-per-correct")
        if (
            scoring.get("partial") is not True
            or scoring.get("partial_rules")
            or isinstance(partial, bool)
            or not isinstance(partial, (int, float))
            or not math.isfinite(partial)
            or partial < 0
            or partial > correct
        ):
            raise ValueError("Conditional multiple-response grading requires an explicit partial-per-correct mark no greater than the full mark.")
    elif scoring.get("partial") or scoring.get("partial_rules") or "partial-per-correct" in scoring:
        raise ValueError(f"Partial credit is not supported for grading mode {mode!r}.")
    return mode, correct, incorrect


def moodle_grading_rule(scoring: dict[str, Any], types: set[str] | None = None) -> tuple[str, float, float]:
    """Resolve rules supported by native Moodle or the documented custom types."""
    return grading_rule(scoring, types)


def moodle_grading_instructions(scoring: dict[str, Any], types: set[str] | None = None) -> list[str]:
    mode, correct, incorrect = moodle_grading_rule(scoring, types)
    lines = [
        "Required Moodle XML child elements for every <question> (override any generic XML template defaults): "
        f"<defaultgrade>{correct:.7f}</defaultgrade>, <penalty>0.0000000</penalty>.",
        "Include both elements directly inside each <question> node; do not use a generic defaultgrade value such as 1.0000000 when it differs from the value above.",
        "Moodle penalty is a retry penalty, not a wrong-answer deduction. Use deferred feedback and keep the quiz slot mark equal to defaultgrade.",
    ]
    if mode == "single-choice":
        lines.append(
            "For single-answer multichoice, set the correct answer fraction to 100 "
            f"and every wrong answer fraction to {100 * incorrect / correct:.5f}."
        )
    elif mode == "proportional-multiple-choice":
        lines.append(
            "For proportional partial credit, use single=false, divide 100 equally "
            "among correct options, and set each incorrect option fraction to -100. "
            "Any incorrect selection then scores zero; rounding of thirds may cause "
            "tiny precision differences."
        )
    elif mode == "conditional-multiple-choice":
        lines.append(
            "The pipeline finalizes type=bsconditional with single=false; never use "
            "native additive fractions as a substitute for conditional scoring. "
            f"Full credit is {correct:g}; a proper correct-only subset earns "
            f"{scoring['partial-per-correct']:g} per selected correct option; any "
            f"incorrect selection earns {incorrect:g}; unanswered earns zero."
        )
    elif mode == "exact-multiple-choice":
        lines.append(
            "The pipeline finalizes type=bsconditional with exactonly=1; "
            f"the exact correct set earns {correct:g}, any other nonempty selection "
            f"earns {incorrect:g}, and unanswered earns zero."
        )
    elif mode == "numerical" and incorrect < 0:
        lines.append(
            "The pipeline finalizes type=bsnegativenum with a negative wildcard "
            "answer for unmatched responses. Emit the accepted numerical values "
            "and explicit non-negative tolerances; unanswered earns zero."
        )
    return lines


def validate_single_choice_xml(root: ET.Element, scoring: dict[str, Any]) -> None:
    mode, correct, incorrect = moodle_grading_rule(scoring)
    if mode != "single-choice":
        raise ValueError("Single-choice XML validation requires single-choice grading.")
    questions = [node for node in root if node.tag == "question" and node.get("type") != "category"]
    if root.tag != "quiz" or not questions:
        raise ValueError("Graded XML must contain questions in a quiz.")
    wrong_fraction = 100 * incorrect / correct
    for index, question in enumerate(questions, 1):
        label = question.findtext("name/text") or str(index)
        if question.get("type") != "multichoice" or (question.findtext("single") or "").strip().lower() not in {"true", "1"}:
            raise ValueError(f"Question {label!r} must be single-correct multichoice.")
        try:
            grade = float(question.findtext("defaultgrade", ""))
            penalty = float(question.findtext("penalty", ""))
            fractions = [float(answer.attrib["fraction"]) for answer in question.findall("answer")]
        except (ValueError, KeyError) as exc:
            raise ValueError(f"Question {label!r} has invalid grading fields.") from exc
        if (
            not math.isclose(grade, correct, abs_tol=1e-7)
            or not math.isclose(penalty, 0, abs_tol=1e-7)
            or len(fractions) < 2
            or sum(math.isclose(value, 100, abs_tol=1e-7) for value in fractions) != 1
            or any(not math.isclose(value, 100, abs_tol=1e-7) and not math.isclose(value, wrong_fraction, abs_tol=1e-5) for value in fractions)
        ):
            raise ValueError(f"Question {label!r} does not match configured single-choice grading and zero retry penalty.")
