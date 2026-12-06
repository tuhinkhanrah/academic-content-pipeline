"""Shared policy routing for generated questions and reviewed extraction scoring."""

import copy
import json
import math
import xml.etree.ElementTree as ET
from typing import Any

from .extraction_grading import apply_extraction_grading, validate_grading_contract, validate_grading_policy
from .grading_rules import grading_rule, moodle_grading_instructions


def grading_policies(spec: dict[str, Any]) -> list[dict[str, Any]]:
    sections = spec.get("sections") or spec.get("instruction_profile", {}).get("sections", [])
    policies = []
    if sections:
        for section in sections:
            scoring = section.get("scoring")
            if not scoring:
                raise ValueError("Every generated section requires an explicit scoring policy.")
            types = {item["type"] for item in section.get("question_types", [])}
            mode, _, _ = grading_rule(scoring, types)
            scoring = {"incorrect": 0, "unanswered": 0, **scoring, "mode": mode}
            validate_grading_policy(scoring)
            multiplier = max(1, len(spec.get("subjects", []))) if section.get("subject", "all") == "all" else 1
            policies.append({
                "scoring": scoring,
                "section": section.get("name", section.get("id", "Section")),
                "count": int(section.get("question_count", section.get("total_questions", 0))) * multiplier,
            })
    else:
        for scoring in spec.get("grading_profiles", []):
            grading_rule(scoring)
            validate_grading_policy(scoring)
            if scoring not in [policy["scoring"] for policy in policies]:
                policies.append({"scoring": scoring})
    return policies


def generation_grading_contract(spec: dict[str, Any]) -> str:
    policies = grading_policies(spec)
    if not policies:
        return ""
    lines = [
        "### MACHINE-READABLE MOODLE GRADING CONTRACT",
        "For each question include exactly one Moodle tag grading-policy:policy-N "
        "from the list below. Follow its section and question count where specified. "
        "Never infer a grading policy from an exam name or silently substitute another policy.",
        "For choice questions emit multichoice with single=true for single-choice "
        "policies and single=false for multiple-response policies, even if only one "
        "option is correct. Identify ALL correct options with positive answer fractions "
        "(total 100); mark every incorrect option with a zero or negative fraction. "
        "For numerical questions emit numerical with accepted values, fraction=100, "
        "and explicit non-negative tolerances. The pipeline applies the policy and "
        "selects the final qtype; do not invent correctness or grading.",
        "The catalog's native XML skeleton is an intermediate content format: "
        "the policy below determines the final Moodle grading type.",
    ]
    for index, policy in enumerate(policies, 1):
        lines.append(f"- grading-policy:policy-{index}: {json.dumps(policy, sort_keys=True)}")
        lines.extend(moodle_grading_instructions(policy["scoring"]))
    return "\n".join(lines)


def finalize_generated_grading(
    root: ET.Element, spec: dict[str, Any], *, enforce_counts: bool = False
) -> ET.Element:
    policies = grading_policies(spec)
    if not policies:
        return root
    if root.tag != "quiz":
        raise ValueError("Generated grading requires a <quiz> root.")
    result = copy.deepcopy(root)
    counts = [0] * len(policies)
    for question_index, question in enumerate(result):
        if question.tag != "question" or not question.get("type"):
            raise ValueError("Generated XML must contain only typed questions.")
        if question.get("type") == "category":
            continue
        xml_type = question.get("type")
        if xml_type in {"numerical", "bsnegativenum"}:
            kind = "numerical"
        elif xml_type in {"multichoice", "bsconditional"}:
            single = (question.findtext("single") or "").strip().lower()
            if single not in {"true", "1", "false", "0"}:
                raise ValueError("Generated choice questions require an explicit single field.")
            kind = "single-choice" if single in {"true", "1"} else "multiple-choice"
            if xml_type == "bsconditional" and kind != "multiple-choice":
                raise ValueError("bsconditional requires multiple-response format.")
        else:
            raise ValueError(f"No supported grading policy for generated XML type {xml_type!r}.")
        tags = [
            node.text or "" for node in question.findall("tags/tag/text")
            if (node.text or "").startswith("grading-policy:")
        ]
        if len(tags) > 1:
            raise ValueError("Question has duplicate grading-policy tags.")
        candidates = [
            index for index, policy in enumerate(policies)
            if ("multiple-choice" if policy["scoring"]["mode"].endswith("multiple-choice")
                else policy["scoring"]["mode"]) == kind
        ]
        if tags:
            candidates = [index for index in candidates if tags[0] == f"grading-policy:policy-{index + 1}"]
        if len(candidates) != 1:
            raise ValueError("Missing, ambiguous or incompatible grading-policy tag.")
        index = candidates[0]
        counts[index] += 1
        scoring = policies[index]["scoring"]
        if not tags:
            tag_container = question.find("tags")
            if tag_container is None:
                tag_container = ET.SubElement(question, "tags")
            tag = ET.SubElement(tag_container, "tag")
            ET.SubElement(tag, "text").text = f"grading-policy:policy-{index + 1}"

        original_ids = question.findall("idnumber")
        if len(original_ids) > 1:
            raise ValueError("Question has duplicate idnumber fields.")
        original_id = original_ids[0].text if original_ids else None
        for node in original_ids:
            question.remove(node)
        ET.SubElement(question, "idnumber").text = "generated"
        entry: dict[str, Any] = {"section": "policy"}
        if kind == "numerical":
            question.set("type", "numerical")
            accepted = []
            for answer in list(question.findall("answer")):
                if answer.findtext("text") == "*" and xml_type == "bsnegativenum":
                    question.remove(answer)
                    continue
                if float(answer.get("fraction", "nan")) != 100:
                    raise ValueError("Generated numerical answers must identify accepted values with fraction=100.")
                accepted.append({"value": answer.findtext("text"), "tolerance": answer.findtext("tolerance")})
            entry["answers"] = accepted
        else:
            question.set("type", "multichoice")
            fractions = [float(answer.get("fraction", "nan")) for answer in question.findall("answer")]
            if any(not math.isfinite(value) for value in fractions):
                raise ValueError("Generated answer fractions must be finite.")
            choices = [position for position, value in enumerate(fractions, 1) if value > 0]
            if not math.isclose(sum(value for value in fractions if value > 0), 100, abs_tol=0.0001):
                raise ValueError("Generated correct answer fractions must total 100.")
            entry["correct-options"] = choices
        profile = {
            "sections": {"policy": scoring},
            "questions": {"generated": entry},
        }
        validate_grading_contract(profile["sections"], profile["questions"])
        graded = ET.fromstring(apply_extraction_grading(
            [ET.tostring(question, encoding="unicode")], profile, complete=True, enforce_policy_tags=False
        )[0])
        for node in graded.findall("idnumber"):
            graded.remove(node)
        if original_ids:
            ET.SubElement(graded, "idnumber").text = original_id
        result[question_index] = graded
    if enforce_counts:
        for count, policy in zip(counts, policies):
            if "count" in policy and count != policy["count"]:
                raise ValueError(f"Generated section {policy['section']!r} has {count} questions; expected {policy['count']}.")
    return result
