"""Resolve reviewed marking policies against paper-specific OCR proposals."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml


def discover_year_policy(pdf: Path, source_root: Path) -> Path | None:
    root = source_root.resolve()
    pdf = pdf.resolve()
    if not pdf.is_relative_to(root):
        raise ValueError(f"PDF is outside the source root: {pdf}")
    years = [
        directory for directory in (pdf.parent, *pdf.parent.parents)
        if directory.is_relative_to(root) and re.fullmatch(r"(?:19|20)\d{2}", directory.name)
    ]
    if len(years) > 1:
        raise ValueError(f"Ambiguous year directories for {pdf}")
    if not years:
        return None
    candidate = years[0] / "grading-policy.yaml"
    if candidate.is_symlink():
        raise ValueError(f"Grading policy must not be a symbolic link: {candidate}")
    if candidate.exists() and not candidate.is_file():
        raise ValueError(f"Grading policy is not a file: {candidate}")
    return candidate if candidate.is_file() else None


def load_policy(path: Path) -> dict[str, Any]:
    policy = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(policy, dict) or set(policy) != {
        "schema-version", "exam", "paper", "year", "reviewed", "source", "identity", "sections"
    }:
        raise ValueError(f"Invalid grading policy fields: {path}")
    if type(policy["schema-version"]) is not int or policy["schema-version"] != 1 or policy["reviewed"] is not True:
        raise ValueError("Grading policy must use schema-version 1 and be reviewed.")
    if not all(isinstance(policy[key], str) and policy[key].strip() for key in ("exam", "paper", "identity")):
        raise ValueError("Grading policy exam, paper and identity must be nonempty strings.")
    if type(policy["year"]) is not int or not 1900 <= policy["year"] <= 2100:
        raise ValueError("Grading policy year must be an integer.")
    source = policy["source"]
    if not isinstance(source, dict) or set(source) != {"title", "url"} or not all(
        isinstance(value, str) and value.strip() for value in source.values()
    ) or not source["url"].startswith("https://"):
        raise ValueError("Grading policy source must have a title and an HTTPS URL.")
    sections = policy["sections"]
    if not isinstance(sections, list) or not sections:
        raise ValueError("Grading policy must have sections.")
    seen: set[tuple[str, int]] = set()
    for section in sections:
        if not isinstance(section, dict) or set(section) != {
            "subject", "section", "heading", "questions", "scoring"
        }:
            raise ValueError("Each policy section must have subject, section, heading, questions and scoring.")
        if not all(isinstance(section[key], str) and section[key].strip()
                   for key in ("subject", "section", "heading")):
            raise ValueError("Policy section names and heading must be nonempty strings.")
        numbers = _range(section["questions"])
        for number in numbers:
            key = (section["subject"].casefold(), number)
            if key in seen:
                raise ValueError("Overlapping policy question ranges.")
            seen.add(key)
        scoring = section["scoring"]
        if not isinstance(scoring, dict) or set(scoring) != {"correct", "incorrect", "unanswered"}:
            raise ValueError("Policy scoring must contain correct, incorrect and unanswered marks.")
        if not all(type(value) in (int, float) and abs(value) < 1000000 for value in scoring.values()):
            raise ValueError("Policy marks must be finite numbers.")
        if scoring["correct"] <= 0 or scoring["incorrect"] > 0 or scoring["unanswered"] != 0:
            raise ValueError("Policy requires positive correct, nonpositive incorrect and zero unanswered marks.")
    return policy


def _range(value: Any) -> range:
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d*(?:-[1-9]\d*)?", value):
        raise ValueError(f"Invalid question range: {value!r}")
    first, _, last = value.partition("-")
    start, end = int(first), int(last or first)
    if end < start or end - start > 10000:
        raise ValueError(f"Invalid question range: {value!r}")
    return range(start, end + 1)


def validate_paper(policy: dict[str, Any], markdown: str) -> None:
    if policy["identity"].casefold() not in markdown[:2000].casefold():
        raise ValueError("Grading policy paper identity is not present in the OCR.")
    if not re.search(rf"(?i)creation\s+date\s*:?\s*\|?\s*{policy['year']}[-/]\d{{1,2}}[-/]\d{{1,2}}\b", markdown[:2000]):
        raise ValueError("Grading policy year is not supported by an OCR date.")
    headings = list(re.finditer(r"(?m)^#{1,6}\s+(.+?)\s*$", markdown))
    for section in policy["sections"]:
        matches = [i for i, heading in enumerate(headings)
                   if heading.group(1).strip().casefold() == section["heading"].casefold()]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous OCR heading: {section['heading']}")
        index = matches[0]
        start = headings[index].end()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
        text = markdown[start:end]
        found = [int(value) for value in re.findall(
            r"(?i)\bQuestion\s+Number\s*:?\s*(?:\*\*)?\s*:?\s*(\d+)", text
        )]
        expected = list(_range(section["questions"]))
        if sorted(found) != expected:
            raise ValueError(f"OCR question numbers do not match policy scope {section['heading']}.")


def _simple_scheme(scheme: str) -> bool:
    part = r"(?:correct|incorrect|unanswered)\s*[:=]?\s*[+-]?\d+(?:\.\d+)?"
    return bool(re.fullmatch(rf"(?i)\s*{part}(?:\s*[,;]\s*{part})*\.?\s*", scheme))


def _paper_marks(scheme: str, evidence: list[str] | None) -> dict[str, float] | None:
    if not _simple_scheme(scheme):
        return None
    result: dict[str, float] = {}
    source = " ".join(evidence or [])
    names = {"correct": "correct|full", "incorrect": "incorrect|wrong|negative",
             "unanswered": "unanswered|blank"}
    for match in re.finditer(r"(?i)\b(correct|incorrect|unanswered)\s*[:=]?\s*([+-]?\d+(?:\.\d+)?)", scheme):
        field, value = match.group(1).lower(), float(match.group(2))
        pattern = rf"(?i)\b(?:{names[field]})\b(?:\s+(?:answer|answers|marks?))?\s*[:=]?\s*([+-]?\d+(?:\.\d+)?)"
        source_match = re.search(pattern, source.replace("−", "-"))
        if field in result or not source_match or float(source_match.group(1)) != value:
            return None
        result[field] = value
    return result or None


def resolve_policy(profile: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    resolved: list[dict[str, Any]] = []
    proposals = [] if profile["scheme_status"] == "missing" else profile["schemes"]
    subjects = {section["subject"].casefold() for section in policy["sections"]}
    if any(entry["subject"].casefold() not in subjects | {"all"} for entry in proposals):
        raise ValueError("Paper grading proposal has a subject absent from the policy.")
    for section in policy["sections"]:
        for number in _range(section["questions"]):
            applicable = []
            for entry in proposals:
                if entry["subject"].casefold() not in ("all", section["subject"].casefold()):
                    continue
                if not any(value == "all" or number in _range(value) for value in entry["question_ranges"]):
                    continue
                applicable.append(entry)
            conflicts = []
            unsupported = []
            evidence = []
            field_sources = {name: ["policy"] for name in ("correct", "incorrect", "unanswered")}
            for entry in applicable:
                if entry["evidence"]:
                    evidence.extend(entry["evidence"])
                marks = _paper_marks(entry["scheme"], entry["evidence"]) if entry["scheme"] else None
                if marks is None:
                    evidence_text = " ".join(entry["evidence"] or [])
                    if (entry["scheme"] and _simple_scheme(entry["scheme"]) and evidence_text
                            and not re.search(
                                r"(?i)\b(partial|bonus|dropped|alternative|override|all candidates)\b",
                                evidence_text,
                            )):
                        conflicts.append("Paper marks could not be verified against their evidence")
                    else:
                        unsupported.append("Paper rule is ambiguous or unsupported")
                elif any(value != section["scoring"][field] for field, value in marks.items()):
                    conflicts.append("Paper rule conflicts with the reviewed policy")
                else:
                    for field in marks:
                        field_sources[field].append("paper")
            scoring = section["scoring"]
            rule = (
                f"Single-choice options or numerical: correct {scoring['correct']:+g}, "
                f"incorrect {scoring['incorrect']:+g}, unanswered {scoring['unanswered']:g}."
            )
            resolved.append({
                "subject": section["subject"], "section": section["section"],
                "question_ranges": [str(number)],
                "origin": ("unknown" if unsupported else
                           "paper-policy" if not conflicts and all("paper" in sources for sources in field_sources.values())
                           else "policy"),
                "scheme": "; ".join(unsupported) if unsupported else rule,
                "defaultgrade": None if unsupported else scoring["correct"],
                "evidence": evidence or None,
                "field_sources": field_sources,
                "conflicts": conflicts,
            })
    grouped: list[dict[str, Any]] = []
    for entry in resolved:
        identity = {key: value for key, value in entry.items() if key not in {"question_ranges", "evidence"}}
        if grouped:
            previous = grouped[-1]
            previous_identity = {
                key: value for key, value in previous.items() if key not in {"question_ranges", "evidence"}
            }
            start = previous["question_ranges"][0].split("-")[0]
            end = previous["question_ranges"][0].split("-")[-1]
            number = entry["question_ranges"][0]
            if identity == previous_identity and int(number) == int(end) + 1:
                previous["question_ranges"] = [f"{start}-{number}"]
                evidence = list(dict.fromkeys((previous["evidence"] or []) + (entry["evidence"] or [])))
                previous["evidence"] = evidence or None
                continue
        grouped.append(entry)
    return {**profile, "schemes": grouped}
