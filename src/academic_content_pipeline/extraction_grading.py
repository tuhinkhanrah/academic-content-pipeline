"""Apply reviewed, paper-specific grading to extracted Moodle questions."""

import json
import logging
import math
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

from .chapter_sources import load_yaml
from .grading_rules import grading_rule
from .prompt_sections import prompt_fragment

logger = logging.getLogger(__name__)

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
    if mode == "bonus-all":
        if set(scoring) != {"mode", "correct", "incorrect", "unanswered"}:
            raise ValueError("Bonus scoring requires explicit correct, incorrect and unanswered marks.")
        correct = _number(scoring["correct"], "Correct mark")
        incorrect = _number(scoring["incorrect"], "Incorrect mark")
        unanswered = _number(scoring["unanswered"], "Unanswered mark")
        if correct <= 0 or incorrect != correct or unanswered != correct:
            raise ValueError("Bonus scoring must award the same positive mark for every response, including unanswered.")
        return mode, float(correct), float(incorrect)
    if mode == "conditional-multiple-choice":
        if "partial_rules" in scoring or "partial-per-correct" not in scoring:
            raise ValueError("Conditional scoring requires an explicit partial-per-correct mark, not free-text rules.")
        per_correct = _number(scoring["partial-per-correct"], "Partial mark per correct option")
        resolved = grading_rule(scoring)
        if per_correct < 0 or per_correct > _number(scoring["correct"], "Correct mark"):
            raise ValueError("Partial mark per correct option must be non-negative and no greater than the full mark.")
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
    """Load structured scoring and reviewed or explicitly unreviewed answers for one paper."""
    data = load_yaml(path)
    return validate_grading_profile(data)


def validate_grading_profile(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a machine-readable grading contract bound to a PDF."""
    if not isinstance(data, dict) or set(data) not in (
        {"source-sha256", "sections", "questions"},
        {"source-sha256", "sections", "answer-key"},
    ):
        raise ValueError("Grading profile must contain source-sha256, sections and either questions or answer-key.")
    if not isinstance(data["source-sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["source-sha256"]):
        raise ValueError("source-sha256 must be the lowercase SHA-256 digest of the paper PDF.")
    if "questions" in data:
        validate_grading_contract(data["sections"], data["questions"])
    else:
        if data["answer-key"] != "unreviewed":
            raise ValueError("A policy-only profile must declare answer-key: unreviewed.")
        validate_grading_sections(data["sections"])
    return data


def validate_grading_sections(sections: dict[str, Any]) -> None:
    if not isinstance(sections, dict) or not sections:
        raise ValueError("Grading profile sections must be a nonempty mapping.")
    for name, scoring in sections.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(scoring, dict):
            raise ValueError("Each grading section needs a nonempty string name and scoring mapping.")
        validate_grading_policy(scoring)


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
    if mode in {"conditional-multiple-choice", "exact-multiple-choice"}:
        if mode == "conditional-multiple-choice":
            _plugin_fraction(_number(scoring["partial-per-correct"], "Partial mark") / mark)
        _plugin_fraction(incorrect / mark)


def validate_grading_contract(sections: dict[str, Any], questions: dict[str, Any]) -> None:
    """Validate scoring and answer identities independently of their source."""
    if not isinstance(sections, dict) or not sections or not isinstance(questions, dict) or not questions:
        raise ValueError("Grading profile sections and questions must be nonempty mappings.")
    validate_grading_sections(sections)
    for question_id, entry in questions.items():
        if (not isinstance(question_id, str) or not question_id.strip()
                or question_id != question_id.strip() or len(question_id) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in question_id)):
            raise ValueError("Question IDs must be nonempty quoted strings without surrounding whitespace.")
        if not isinstance(entry, dict) or not isinstance(entry.get("section"), str) or entry["section"] not in sections:
            raise ValueError(f"Question {question_id!r} must refer to a declared section.")
        scoring = sections[entry["section"]]
        mode, _, _ = _profile_rule(scoring)
        if mode == "bonus-all":
            if set(entry) != {"section"}:
                raise ValueError(f"Question {question_id!r} bonus entry must contain only its section.")
        elif mode == "numerical":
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
            if "accepted-sets" in entry:
                sets = entry["accepted-sets"]
                if mode != "exact-multiple-choice" or set(entry) != {"section", "accepted-sets"}:
                    raise ValueError(f"Question {question_id!r} alternative sets require exact-multiple-choice scoring.")
                if not isinstance(sets, list) or not sets:
                    raise ValueError(f"Question {question_id!r} requires nonempty accepted-sets.")
                normalized = []
                for option_set in sets:
                    if (not isinstance(option_set, list) or not option_set
                            or any(type(option) is not int or option < 1 for option in option_set)
                            or option_set != sorted(set(option_set))):
                        raise ValueError(f"Question {question_id!r} has invalid accepted-sets.")
                    normalized.append(tuple(option_set))
                if len(normalized) != len(set(normalized)):
                    raise ValueError(f"Question {question_id!r} has duplicate accepted-sets.")
                options = sorted({option for option_set in normalized for option in option_set})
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
                )) > 1
            ):
                raise ValueError(f"Question {question_id!r} partial credit must not exceed full credit.")


def _set_unique(question: ET.Element, tag: str, value: str) -> None:
    children = question.findall(tag)
    if len(children) > 1:
        raise ValueError(f"Question has multiple {tag} elements.")
    child = children[0] if children else ET.SubElement(question, tag)
    child.text = value


def extraction_grading_instructions(profile: dict[str, Any]) -> str:
    sections = sorted(profile["sections"])
    lines = [
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-contract-heading"),
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-policy-tag"),
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-policy-assignment"),
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-answer-format"),
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-finalization"),
        prompt_fragment("shared/grading/runtime_fragments.md", "extraction-bonus"),
    ]
    for index, name in enumerate(sections, 1):
        lines.append(f"- grading-policy:policy-{index}: section={json.dumps(name, ensure_ascii=False)}, "
                     f"scoring={json.dumps(profile['sections'][name], ensure_ascii=False, sort_keys=True)}")
    if "questions" in profile:
        identities = {key: entry["section"] for key, entry in profile["questions"].items()}
        lines.extend([
            prompt_fragment("shared/grading/runtime_fragments.md", "reviewed-source-identities"),
            "Reviewed source identities and sections: " + json.dumps(identities, ensure_ascii=False, sort_keys=True),
        ])
    else:
        lines.append(prompt_fragment("shared/grading/runtime_fragments.md", "unreviewed-key"))
    return "\n".join(lines)


def _add_moodle_tag(question: ET.Element, value: str) -> None:
    if any((node.text or "").strip() == value for node in question.findall("./tags/tag/text")):
        return
    container = question.find("tags")
    if container is None:
        container = ET.SubElement(question, "tags")
    ET.SubElement(ET.SubElement(container, "tag"), "text").text = value


MARKDOWN_GRADING_INSTRUCTIONS = prompt_fragment(
    "shared/grading/runtime_fragments.md", "markdown-policy-tags"
).strip()


def _markdown_schemes(markdown: str) -> dict[int, dict[str, str]]:
    result: dict[int, dict[str, str]] = {}
    number = None
    for line in markdown.splitlines():
        match = re.match(r"^### Scheme ([1-9][0-9]*): (.+?) — (.+)$", line)
        if match:
            number = int(match.group(1))
            if number in result:
                raise ValueError(f"Duplicate Markdown grading scheme {number}.")
            result[number] = {"subject": match.group(2)}
        elif number is not None and line.startswith("- Questions: "):
            result[number]["questions"] = line.removeprefix("- Questions: ").strip()
        elif number is not None and line.startswith("- Origin: "):
            if "origin" in result[number]:
                raise ValueError(f"Duplicate origin for Markdown grading scheme {number}.")
            result[number]["origin"] = line.removeprefix("- Origin: ").strip().strip("`")
        elif number is not None and line.startswith("- Marking scheme: "):
            if "scheme" in result[number]:
                raise ValueError(f"Duplicate rule for Markdown grading scheme {number}.")
            result[number]["scheme"] = line.removeprefix("- Marking scheme: ").strip()
    if not result or any(
        entry.get("origin") not in {"paper", "paper-policy", "policy", "default", "unknown"} or not entry.get("scheme")
        for entry in result.values()
    ):
        raise ValueError("Markdown grading profile has missing or invalid scheme origins.")
    return result


def _check_markdown_scoring(scoring: dict[str, Any], scheme: str) -> None:
    text = scheme.casefold()
    mode = scoring["mode"]
    if re.search(r"\b(alternative|alternatives|matrix|matrices)\b", text):
        raise ValueError("Alternative-key and matrix rules require separate review.")
    if "partial" in text and mode not in {"conditional-multiple-choice", "proportional-multiple-choice"}:
        raise ValueError("The proposed mode does not represent the stated partial-credit rule.")
    if mode == "conditional-multiple-choice":
        clauses = [re.sub(r"\s+", " ", clause.strip().rstrip(".")) for clause in text.split(";")]
        expected = [
            "full marks : +4 only if (all) the correct option(s) is(are) chosen",
            "partial marks : +3 if all the four options are correct but only three options are chosen",
            "partial marks : +2 if three or more options are correct but only two options are chosen, both of which are correct",
            "partial marks : +1 if two or more options are correct but only one option is chosen and it is a correct option",
            "zero marks : 0 if none of the options is chosen (i.e. the question is unanswered)",
        ]
        if (len(clauses) != 6 or clauses[:5] != expected
                or not re.fullmatch(r"negative marks : -\d+(?:\.\d+)? in all other cases", clauses[5])
                or scoring["correct"] != 4 or scoring["partial-per-correct"] != 1):
            raise ValueError("The conditional partial-credit conditions are not a recognized exact rule.")
    if mode == "proportional-multiple-choice":
        raise ValueError("Proportional partial-credit conditions require separate review.")
    if mode == "bonus-all" and not (
        re.search(r"\ball candidates\b", text)
        and re.search(r"\bincluding\b[^.;]*(?:unanswered|blank)", text)
    ):
        raise ValueError("The proposed bonus must explicitly include blank responses.")
    if mode == "numerical" and not re.search(r"\b(integer|numerical|decimal)\b", text):
        raise ValueError("The proposed numerical format is not stated.")
    if mode in {"single-choice", "conditional-multiple-choice", "proportional-multiple-choice",
                "exact-multiple-choice"} and not re.search(r"\b(option|options|bubble|bubbles)\b", text):
        raise ValueError("The proposed choice format is not stated.")
    for label, field in (("full", "correct"), ("negative", "incorrect")):
        match = re.search(rf"\b{label}\s+marks?\s*:\s*([+-]?\d+(?:\.\d+)?(?:/\d+)?)", text)
        if match and abs(float(Fraction(match.group(1))) - scoring[field]) > 0.00000005:
            raise ValueError(f"Proposed {field} mark contradicts the Markdown rule.")
    values = []
    for token in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?:/\d+)?(?!\w)", text):
        try:
            values.append(float(Fraction(token)))
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError("Invalid mark in Markdown grading rule.") from exc
    for field in ("correct", "incorrect", "unanswered", "partial-per-correct"):
        if field in scoring and not any(abs(value - scoring[field]) <= 0.00000005 for value in values):
            raise ValueError(f"Proposed {field} mark is not stated in the Markdown rule.")
    if scoring["incorrect"] == 0 and not re.search(r"all other cases|incorrect|wrong|no negative", text):
        raise ValueError("The Markdown rule does not state the incorrect-answer mark.")
    if scoring["unanswered"] == 0 and not re.search(r"unanswered|none|no answer|all other cases", text):
        raise ValueError("The Markdown rule does not state the unanswered mark.")


_MARKDOWN_GRADING_FIELDS = {
    "mode": "grading-mode:",
    "correct": "grading-correct:",
    "incorrect": "grading-incorrect:",
    "unanswered": "grading-unanswered:",
    "partial-per-correct": "grading-partial-per-correct:",
}


def _markdown_scoring(tags: list[str]) -> dict[str, Any]:
    values: dict[str, str] = {}
    for name, prefix in _MARKDOWN_GRADING_FIELDS.items():
        matches = [tag[len(prefix):] for tag in tags if tag.startswith(prefix)]
        if len(matches) > 1:
            raise ValueError(f"Duplicate {prefix} tag.")
        if matches:
            values[name] = matches[0]
    if not all(name in values for name in ("mode", "correct", "incorrect", "unanswered")):
        raise ValueError("Missing structured grading tags.")
    scoring: dict[str, Any] = {"mode": values["mode"]}
    for name in ("correct", "incorrect", "unanswered", "partial-per-correct"):
        if name in values:
            scoring[name] = float(_number(values[name], name))
    if values["mode"] in {"conditional-multiple-choice", "proportional-multiple-choice"}:
        scoring["partial"] = True
    validate_grading_policy(scoring)
    return scoring


def apply_markdown_grading(nodes: list[str], markdown: str) -> list[str]:
    """Apply unreviewed AI-proposed policy tags; preserve unsupported questions explicitly."""
    schemes = _markdown_schemes(markdown)
    questions = [ET.fromstring(node) for node in nodes]
    candidates: list[tuple[int | None, dict[str, Any] | None, str | None]] = []
    proposals: dict[int, list[dict[str, Any]]] = {}
    for question in questions:
        tags = [(tag.text or "").strip() for tag in question.findall("./tags/tag/text")]
        policies = [tag for tag in tags if tag.startswith("grading-policy:")]
        reason = None
        number = None
        scoring = None
        if "grading:unsupported" in tags:
            reason = "AI flagged the grading as unsupported"
        elif len(policies) != 1 or not re.fullmatch(r"grading-policy:policy-[1-9][0-9]*", policies[0]):
            reason = "missing, duplicate, or malformed policy tag"
        else:
            number = int(policies[0].removeprefix("grading-policy:policy-"))
            scheme = schemes.get(number)
            if not scheme or scheme["origin"] not in {"paper", "paper-policy", "policy"}:
                reason = "unknown, unsupported, or unsourced policy"
            else:
                try:
                    if scheme["origin"] in {"paper-policy", "policy"}:
                        numbers = [tag.removeprefix("source-question:") for tag in tags
                                   if tag.startswith("source-question:")]
                        subjects = [tag.removeprefix("subject:") for tag in tags
                                    if tag.startswith("subject:")]
                        expected_subject = re.sub(r"\s+", "-", scheme["subject"].strip().casefold())
                        ranges = scheme.get("questions", "").split(", ")
                        in_scope = False
                        for question_range in ranges:
                            match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", question_range)
                            if not match or int(match.group(2) or match.group(1)) < int(match.group(1)):
                                raise ValueError("Invalid reviewed policy question range.")
                            if (len(numbers) == 1 and re.fullmatch(r"[1-9]\d*", numbers[0])
                                    and int(match.group(1)) <= int(numbers[0]) <= int(match.group(2) or match.group(1))):
                                in_scope = True
                        if not in_scope or subjects != [expected_subject]:
                            raise ValueError("Source question or subject does not match the policy scope.")
                    scoring = _markdown_scoring(tags)
                    proposals.setdefault(number, []).append(scoring)
                    if scheme["origin"] in {"paper-policy", "policy"}:
                        match = re.fullmatch(
                            r"Single-choice options or numerical: correct ([+-]?\d+(?:\.\d+)?), "
                            r"incorrect ([+-]?\d+(?:\.\d+)?), unanswered ([+-]?\d+(?:\.\d+)?)\.",
                            scheme["scheme"],
                        )
                        if not match or scoring["mode"] not in {"single-choice", "numerical"}:
                            raise ValueError("Unsupported reviewed policy format or question type.")
                        if any(scoring[field] != float(value) for field, value in zip(
                            ("correct", "incorrect", "unanswered"), match.groups()
                        )):
                            raise ValueError("Proposed marks do not match the reviewed policy.")
                    _check_markdown_scoring(scoring, scheme["scheme"])
                    if scoring["mode"] == "conditional-multiple-choice" and len(question.findall("answer")) != 4:
                        raise ValueError("The recognized conditional rule requires four options.")
                except ValueError as exc:
                    reason = str(exc)
        candidates.append((number, scoring, reason))
    conflicts = {
        number for number, values in proposals.items()
        if any(value != values[0] for value in values[1:])
    }
    output = []
    for question, (number, scoring, reason) in zip(questions, candidates):
        if number in conflicts:
            reason = "conflicting scoring proposals for the same Markdown policy"
        if reason is None:
            profile = {"sections": {"policy": scoring}, "answer-key": "unreviewed"}
            policy = next(tag for tag in question.findall("./tags/tag/text")
                          if (tag.text or "").strip().startswith("grading-policy:"))
            original_policy = policy.text
            policy.text = "grading-policy:policy-1"
            try:
                graded = apply_extraction_grading([ET.tostring(question, encoding="unicode")], profile)[0]
            except ValueError as exc:
                reason = str(exc)
            else:
                question = ET.fromstring(graded)
                next(tag for tag in question.findall("./tags/tag/text")
                     if (tag.text or "").strip() == "grading-policy:policy-1").text = original_policy
            if reason is not None:
                policy.text = original_policy
        if reason is not None:
            logger.warning("Unverified Markdown grading for %s: %s; flagged as unsupported.",
                           question.findtext("name/text") or "unnamed question", reason)
            _add_moodle_tag(question, "review:required")
            _add_moodle_tag(question, "grading:unsupported")
        for container in question.findall("tags"):
            for tag in container.findall("tag"):
                value = (tag.findtext("text") or "").strip()
                if any(value.startswith(prefix) for prefix in _MARKDOWN_GRADING_FIELDS.values()):
                    container.remove(tag)
        output.append(ET.tostring(question, encoding="unicode"))
    return output


def _unreviewed_entry(question: ET.Element, section: str, mode: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"section": section}
    answers = question.findall("answer")
    if mode == "bonus-all":
        fractions = [_number(answer.get("fraction"), "Answer fraction") for answer in answers]
        if (not fractions or any(f < -100 or f > 100 for f in fractions) or not any(f > 0 for f in fractions)
                or any(not (answer.findtext("text") or "").strip() for answer in answers)):
            raise ValueError("Bonus questions require valid answer metadata with positive credit.")
        if question.get("type") == "numerical":
            for answer in answers:
                _number(answer.findtext("text"), "Answer value")
                if _number(answer.findtext("tolerance"), "Answer tolerance") < 0:
                    raise ValueError("Answer tolerance must not be negative.")
        elif question.get("type") == "multichoice":
            single = (question.findtext("single") or "").strip().lower()
            if (single in {"true", "1"} and not any(f == 100 for f in fractions)) or (
                single in {"false", "0"} and abs(sum(max(f, 0) for f in fractions) - 100) > Decimal("0.0001")
            ):
                raise ValueError("Bonus choice fractions do not have valid nominal credit.")
        return entry
    if mode == "numerical":
        values = []
        for answer in answers:
            if _number(answer.get("fraction"), "Answer fraction") != 100:
                raise ValueError("Unreviewed numerical answers must have fraction 100.")
            value = answer.findtext("text")
            tolerance = answer.findtext("tolerance")
            _number(value, "Answer value")
            if _number(tolerance, "Answer tolerance") < 0:
                raise ValueError("Answer tolerance must not be negative.")
            values.append({"value": value, "tolerance": tolerance})
        if not values:
            raise ValueError("Unreviewed numerical questions require proposed answers.")
        entry["answers"] = values
    else:
        fractions = [_number(answer.get("fraction"), "Answer fraction") for answer in answers]
        if any(f < -100 or f > 100 for f in fractions) or abs(sum(max(f, 0) for f in fractions) - 100) > Decimal("0.0001"):
            raise ValueError("Unreviewed correct choice fractions must be finite and total 100.")
        entry["correct-options"] = [index for index, fraction in enumerate(fractions, 1) if fraction > 0]
    return entry


def apply_extraction_grading(nodes: list[str], profile: dict[str, Any], *, complete: bool = False,
                             enforce_policy_tags: bool = True) -> list[str]:
    """Validate identities and apply the reviewed key and configured Moodle scoring."""
    output = []
    seen: set[str] = set()
    sections = sorted(profile["sections"])
    reviewed = "questions" in profile
    for node in nodes:
        question = ET.fromstring(node)
        tags = [(tag.text or "").strip() for tag in question.findall("./tags/tag/text")]
        if "grading:unsupported" in tags:
            raise ValueError("Unsupported grading cannot be applied from a grading profile.")
        policies = [tag for tag in tags if tag.startswith("grading-policy:")]
        identities = [tag for tag in tags if tag.startswith("source-question:")]
        if len(policies) > 1 or len(identities) > 1:
            raise ValueError("Duplicate grading-policy or source-question tags.")
        section = None
        if enforce_policy_tags and policies:
            match = re.fullmatch(r"grading-policy:policy-([1-9][0-9]*)", policies[0])
            if not match or int(match.group(1)) > len(sections):
                raise ValueError(f"Unknown grading policy tag: {policies[0]!r}.")
            section = sections[int(match.group(1)) - 1]
        elif enforce_policy_tags and not reviewed:
            raise ValueError("Missing grading-policy tag.")
        if enforce_policy_tags and identities and not policies:
            raise ValueError("Missing grading-policy tag for reviewed source identity.")
        ids = question.findall("idnumber")
        question_id = identities[0][len("source-question:"):] if identities else (
            (ids[0].text or "") if len(ids) == 1 else ""
        )
        if reviewed:
            if not question_id or question_id in seen:
                raise ValueError(f"Missing or duplicate source question identity: {question_id!r}.")
            seen.add(question_id)
            entry = profile["questions"].get(question_id)
            if entry is None:
                raise ValueError(f"No reviewed grading entry for source question {question_id!r}.")
            if section is not None and section != entry["section"]:
                raise ValueError(f"Question {question_id!r} grading-policy does not match the reviewed section.")
            section = entry["section"]
            if enforce_policy_tags and not policies:
                _add_moodle_tag(question, f"grading-policy:policy-{sections.index(section) + 1}")
        else:
            if section is None:
                raise ValueError("Missing grading-policy tag.")
            mode = _profile_rule(profile["sections"][section])[0]
            entry = _unreviewed_entry(question, section, mode)
            validate_grading_contract({section: profile["sections"][section]}, {"unreviewed": entry})
            _add_moodle_tag(question, "review:required")
        if reviewed and "review:required" in tags:
            raise ValueError(f"Question {question_id!r} requires manual review before applying the reviewed key.")
        scoring = profile["sections"][section]
        mode, correct, incorrect = _profile_rule(scoring)
        if enforce_policy_tags and policies and mode in {
            "single-choice", "proportional-multiple-choice", "conditional-multiple-choice", "exact-multiple-choice"
        }:
            single = (question.findtext("single") or "").strip().lower()
            expected = {"true", "1"} if mode == "single-choice" else {"false", "0"}
            if single not in expected:
                raise ValueError(f"Question {question_id!r} response format does not match its grading policy.")
        mark = _number(scoring["correct"], "Correct mark")
        wrong = _number(scoring["incorrect"], "Incorrect mark")
        answers = question.findall("answer")
        if any(len(answer.findall("text")) != 1 for answer in answers):
            raise ValueError(f"Question {question_id!r} must have exactly one text element per answer.")
        if mode == "bonus-all":
            if question.get("type") == "numerical" and answers:
                question.set("type", "bsbonusnum")
            elif (question.get("type") == "multichoice" and len(answers) >= 2
                  and (question.findtext("single") or "").strip().lower() in {"true", "1", "false", "0"}):
                question.set("type", "bsbonuschoice")
            else:
                raise ValueError(f"Question {question_id!r} has an unsupported bonus response format.")
        elif mode == "numerical":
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
            if question.findall("acceptedsets"):
                raise ValueError(f"Question {question_id!r} contains unexpected alternative-set grading.")
            if any(not (answer.findtext("text") or "").strip() for answer in answers):
                raise ValueError(f"Question {question_id!r} contains an empty option.")
            sets = entry.get("accepted-sets")
            choices = sorted({choice for group in sets for choice in group}) if sets else entry["correct-options"]
            if max(choices) > len(answers):
                raise ValueError(f"Question {question_id!r} refers to an absent option.")
            _set_unique(question, "single", "true" if mode == "single-choice" else "false")
            if mode in {"conditional-multiple-choice", "exact-multiple-choice"}:
                question.set("type", "bsconditional")
                _set_unique(question, "partialfraction", _plugin_fraction(
                    _number(scoring.get("partial-per-correct", 0), "Partial mark") / mark
                ))
                _set_unique(question, "wrongfraction", _plugin_fraction(wrong / mark))
                _set_unique(question, "exactonly", "1" if mode == "exact-multiple-choice" else "0")
                if sets:
                    _set_unique(question, "acceptedsets", json.dumps(sets, separators=(",", ":")))
            for index, answer in enumerate(answers, 1):
                fraction = (
                    100 if mode == "single-choice" else 100 * _moodle_fraction(Decimal(1) / len(choices))
                ) if index in choices else (
                    100 * _moodle_fraction(wrong / mark) if mode == "single-choice"
                    else 0 if mode in {"conditional-multiple-choice", "exact-multiple-choice"} else -100
                )
                answer.set("fraction", f"{fraction:.7f}")
        _set_unique(question, "defaultgrade", f"{correct:.7f}")
        _set_unique(question, "penalty", "0.0000000")
        output.append(ET.tostring(question, encoding="unicode"))
    if complete and reviewed:
        missing = set(profile["questions"]) - seen
        if missing:
            raise ValueError(f"Reviewed question IDs missing from extraction: {sorted(missing)}.")
    return output
