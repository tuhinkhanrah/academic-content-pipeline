"""Apply reviewed, paper-specific grading to extracted Moodle questions."""

import math
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .chapter_sources import load_yaml
from .grading_rules import grading_rule


_MOODLE_FRACTIONS = tuple(Decimal(value) for value in (
    "0", "0.05", "0.1", "0.1111111", "0.125", "0.1428571", "0.1666667",
    "0.2", "0.25", "0.3", "0.3333333", "0.4", "0.5", "0.6", "0.6666667",
    "0.7", "0.75", "0.8", "0.8333333", "0.9", "1",
))


def _number(value: Any, label: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number.")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not number.is_finite():
        raise ValueError(f"{label} must be a finite number.")
    converted = float(number)
    if not math.isfinite(converted) or (number != 0 and converted == 0):
        raise ValueError(f"{label} is outside Moodle's numerical range.")
    return number


def _moodle_fraction(value: Decimal) -> Decimal:
    for candidate in _MOODLE_FRACTIONS:
        candidate = candidate.copy_sign(value)
        if abs(candidate - value) <= Decimal("0.00000005"):
            if candidate == 0 and value != 0:
                break
            return candidate
    raise ValueError(f"Fraction {value} is not supported by Moodle XML grade matching.")


def _profile_rule(scoring: dict[str, Any]) -> tuple[str, float, float]:
    mode = scoring.get("mode")
    if mode == "conditional-multiple-choice":
        if "partial_rules" in scoring or "partial-per-correct" not in scoring:
            raise ValueError("Conditional scoring requires an explicit partial-per-correct mark, not free-text rules.")
        per_correct = _number(scoring["partial-per-correct"], "Partial mark per correct option")
        resolved = grading_rule(scoring)
        if per_correct < 0 or per_correct >= _number(scoring["correct"], "Correct mark"):
            raise ValueError("Partial mark per correct option must be non-negative and less than the full mark.")
        return resolved
    if "partial-per-correct" in scoring:
        raise ValueError("partial-per-correct is valid only for conditional scoring.")
    return grading_rule(scoring)


def _plugin_fraction(value: Decimal) -> str:
    rounded = value.quantize(Decimal("0.0000001"))
    if value != 0 and rounded == 0:
        raise ValueError("The grading fraction is too small for Moodle storage.")
    return f"{rounded:.7f}"


def load_extraction_grading(path: Path) -> dict[str, Any]:
    """Load a reviewed section mapping and answer key for one paper."""
    data = load_yaml(path)
    return validate_grading_profile(data)


def validate_grading_profile(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a reviewed machine-readable grading contract bound to a PDF."""
    if not isinstance(data, dict) or set(data) != {"source-sha256", "sections", "questions"}:
        raise ValueError("Grading profile must contain source-sha256, sections and questions.")
    if not isinstance(data["source-sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["source-sha256"]):
        raise ValueError("source-sha256 must be the lowercase SHA-256 digest of the paper PDF.")
    validate_grading_contract(data["sections"], data["questions"])
    return data


def validate_grading_policy(scoring: dict[str, Any]) -> None:
    if "mode" not in scoring or set(scoring) - {"mode", "correct", "incorrect", "unanswered", "partial", "partial_rules", "partial-per-correct"}:
        raise ValueError("Grading policy must declare a supported scoring mode and fields.")
    mode, _, _ = _profile_rule(scoring)
    mark = _number(scoring["correct"], "Correct mark")
    if mark >= 100000 or mark.normalize().as_tuple().exponent < -7:
        raise ValueError("Grading policy has a default mark Moodle cannot store exactly.")
    incorrect = _number(scoring["incorrect"], "Incorrect mark")
    if mode in {"single-choice", "numerical"}:
        _moodle_fraction(incorrect / mark)
    if mode == "conditional-multiple-choice":
        _plugin_fraction(_number(scoring["partial-per-correct"], "Partial mark") / mark)
        _plugin_fraction(incorrect / mark)


def validate_grading_contract(sections: dict[str, Any], questions: dict[str, Any]) -> None:
    """Validate scoring and answer identities independently of their source."""
    if not isinstance(sections, dict) or not sections or not isinstance(questions, dict) or not questions:
        raise ValueError("Grading profile sections and questions must be nonempty mappings.")
    for name, scoring in sections.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(scoring, dict):
            raise ValueError("Each grading section needs a nonempty string name and scoring mapping.")
        validate_grading_policy(scoring)
    for question_id, entry in questions.items():
        if (not isinstance(question_id, str) or not question_id.strip()
                or question_id != question_id.strip() or len(question_id) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in question_id)):
            raise ValueError("Question IDs must be nonempty quoted strings without surrounding whitespace.")
        if not isinstance(entry, dict) or not isinstance(entry.get("section"), str) or entry["section"] not in sections:
            raise ValueError(f"Question {question_id!r} must refer to a declared section.")
        scoring = sections[entry["section"]]
        mode, _, _ = _profile_rule(scoring)
        if mode == "numerical":
            if set(entry) != {"section", "answers"} or not isinstance(entry["answers"], list) or not entry["answers"]:
                raise ValueError(f"Question {question_id!r} requires numerical answers.")
            values = []
            for answer in entry["answers"]:
                if not isinstance(answer, dict) or set(answer) != {"value", "tolerance"}:
                    raise ValueError(f"Question {question_id!r} requires a value and tolerance for each answer.")
                value = _number(answer["value"], "Answer value")
                if _number(answer["tolerance"], "Answer tolerance") < 0:
                    raise ValueError("Answer tolerance must not be negative.")
                values.append(value)
            if len(set(values)) != len(values):
                raise ValueError(f"Question {question_id!r} has duplicate numerical answers.")
        else:
            options = entry.get("correct-options")
            if set(entry) != {"section", "correct-options"} or not isinstance(options, list) or not options:
                raise ValueError(f"Question {question_id!r} requires correct-options.")
            if any(type(option) is not int or option < 1 for option in options) or len(set(options)) != len(options):
                raise ValueError(f"Question {question_id!r} has invalid option positions.")
            if mode == "single-choice" and len(options) != 1:
                raise ValueError(f"Question {question_id!r} must have exactly one correct option.")
            if mode != "single-choice":
                _moodle_fraction(Decimal(1) / len(options))
            if mode == "conditional-multiple-choice" and (
                (len(options) - 1) * Decimal(_plugin_fraction(
                    _number(scoring["partial-per-correct"], "Partial mark")
                    / _number(scoring["correct"], "Correct mark")
                )) >= 1
            ):
                raise ValueError(f"Question {question_id!r} partial credit must be less than full credit.")


def _set_unique(question: ET.Element, tag: str, value: str) -> None:
    children = question.findall(tag)
    if len(children) > 1:
        raise ValueError(f"Question has multiple {tag} elements.")
    child = children[0] if children else ET.SubElement(question, tag)
    child.text = value


def apply_extraction_grading(nodes: list[str], profile: dict[str, Any], *, complete: bool = False) -> list[str]:
    """Validate identities and apply the reviewed key and configured Moodle scoring."""
    output = []
    seen: set[str] = set()
    for node in nodes:
        question = ET.fromstring(node)
        ids = question.findall("idnumber")
        question_id = (ids[0].text or "") if len(ids) == 1 else ""
        if not question_id or question_id in seen:
            raise ValueError(f"Missing or duplicate source question idnumber: {question_id!r}.")
        seen.add(question_id)
        entry = profile["questions"].get(question_id)
        if entry is None:
            raise ValueError(f"No reviewed grading entry for source question {question_id!r}.")
        scoring = profile["sections"][entry["section"]]
        mode, correct, incorrect = _profile_rule(scoring)
        mark = _number(scoring["correct"], "Correct mark")
        wrong = _number(scoring["incorrect"], "Incorrect mark")
        answers = question.findall("answer")
        if any(len(answer.findall("text")) != 1 for answer in answers):
            raise ValueError(f"Question {question_id!r} must have exactly one text element per answer.")
        if mode == "numerical":
            if question.get("type") != "numerical":
                raise ValueError(f"Question {question_id!r} must be numerical.")
            if (
                question.findall("units/unit")
                or len(question.findall("showunits")) > 1
                or len(question.findall("unitgradingtype")) > 1
                or (question.findtext("showunits") or "3").strip() != "3"
                or (question.findtext("unitgradingtype") or "0").strip() != "0"
            ):
                raise ValueError(f"Question {question_id!r} uses unsupported numerical units.")
            if any(answer.findall("fraction") for answer in answers):
                raise ValueError(f"Question {question_id!r} has unsupported numerical fraction elements.")
            _set_unique(question, "showunits", "3")
            _set_unique(question, "unitgradingtype", "0")
            expected = entry["answers"]
            if len(answers) != len(expected):
                raise ValueError(f"Question {question_id!r} numerical answers do not match the reviewed key.")
            actual_by_value = {}
            for answer in answers:
                value = _number(answer.findtext("text"), "Extracted answer")
                if value in actual_by_value:
                    raise ValueError(f"Question {question_id!r} has duplicate numerical answers.")
                actual_by_value[value] = answer
            for item in expected:
                answer = actual_by_value.get(_number(item["value"], "Answer value"))
                if answer is None:
                    raise ValueError(f"Question {question_id!r} numerical answers do not match the reviewed key.")
                answer.set("fraction", "100")
                tolerances = answer.findall("tolerance")
                if len(tolerances) > 1:
                    raise ValueError(f"Question {question_id!r} has multiple tolerances.")
                tolerance = tolerances[0] if tolerances else ET.SubElement(answer, "tolerance")
                tolerance.text = str(item["tolerance"])
            if incorrect < 0:
                question.set("type", "bsnegativenum")
                wildcard = ET.Element("answer", {
                    "fraction": f"{100 * _moodle_fraction(wrong / mark):.7f}",
                })
                ET.SubElement(wildcard, "text").text = "*"
                ET.SubElement(wildcard, "tolerance").text = "0"
                question.insert(list(question).index(answers[-1]) + 1, wildcard)
        else:
            if question.get("type") != "multichoice" or len(answers) < 2:
                raise ValueError(f"Question {question_id!r} must be multichoice with at least two options.")
            if any(not (answer.findtext("text") or "").strip() for answer in answers):
                raise ValueError(f"Question {question_id!r} contains an empty option.")
            choices = entry["correct-options"]
            if max(choices) > len(answers):
                raise ValueError(f"Question {question_id!r} refers to an absent option.")
            _set_unique(question, "single", "true" if mode == "single-choice" else "false")
            if mode == "conditional-multiple-choice":
                question.set("type", "bsconditional")
                _set_unique(question, "partialfraction", _plugin_fraction(
                    _number(scoring["partial-per-correct"], "Partial mark") / mark
                ))
                _set_unique(question, "wrongfraction", _plugin_fraction(wrong / mark))
            for index, answer in enumerate(answers, 1):
                fraction = (
                    100 if mode == "single-choice" else 100 * _moodle_fraction(Decimal(1) / len(choices))
                ) if index in choices else (
                    100 * _moodle_fraction(wrong / mark) if mode == "single-choice"
                    else 0 if mode == "conditional-multiple-choice" else -100
                )
                answer.set("fraction", f"{fraction:.7f}")
        _set_unique(question, "defaultgrade", f"{correct:.7f}")
        _set_unique(question, "penalty", "0.0000000")
        output.append(ET.tostring(question, encoding="unicode"))
    if complete:
        missing = set(profile["questions"]) - seen
        if missing:
            raise ValueError(f"Reviewed question IDs missing from extraction: {sorted(missing)}.")
    return output
