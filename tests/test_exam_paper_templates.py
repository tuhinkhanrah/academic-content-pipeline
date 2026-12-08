import unittest
import tempfile
import re
import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

from academic_content_pipeline.content_processors import (
    _validate_chapter_grading_support,
    DEFAULT_DIFFICULTY_MIX,
    build_chapter_difficulty_contract,
    build_chapter_difficulty_hint,
    build_global_difficulty_hint,
    build_paper_metadata,
    build_subject_difficulty_contract,
    build_question_type_contract,
    parse_adaptive_question_type_plan,
    resolve_adaptive_question_type_profile,
    resolve_difficulty_mix,
)
from academic_content_pipeline.grading_rules import grading_rule, validate_single_choice_xml
from academic_content_pipeline.assessment_grading import finalize_generated_grading, grading_policies
from academic_content_pipeline.paper_batch import PaperBatchRunner, _read_spec
from academic_content_pipeline.template_tools import (
    DEFAULT_MANIFEST_PATH,
    TemplateValidationError,
    _chapter_practice_weights,
    generate_exam_templates,
    validate_exam_templates,
)
from academic_content_pipeline.pipeline_utils import format_instruction_profile
from academic_content_pipeline.unified_pipeline import add_task_subparsers
from academic_content_pipeline.processors.shared import instruction_profile_with_duration


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = (
    REPOSITORY_ROOT
    / "src"
    / "academic_content_pipeline"
    / "resources"
    / "spec_templates"
)
QUESTION_TYPES_PATH = (
    REPOSITORY_ROOT
    / "src"
    / "academic_content_pipeline"
    / "resources"
    / "catalogs"
    / "question-types.yaml"
)


class ExamPaperTemplateTests(unittest.TestCase):
    def test_full_paper_templates_record_per_paper_durations(self):
        for exam, paper, minutes in (
            ("neet_ug", "neet_ug", 180), ("jee_main", "jee_main", 180),
            ("jee_advanced", "paper1", 180), ("jee_advanced", "paper2", 180),
            ("wbjee", "mathematics", 120), ("wbjee", "physics_chemistry", 120),
        ):
            with self.subTest(exam=exam, paper=paper):
                spec = _read_spec(TEMPLATE_ROOT / exam / f"{paper}.template.yaml")
                self.assertEqual(minutes, spec["duration_minutes"])
                self.assertEqual(minutes, spec["instruction_profile"]["exam"]["duration_minutes"])
                metadata = build_paper_metadata(spec, spec["subjects"], None)
                self.assertEqual(minutes, metadata["duration_minutes"])

    def test_explicit_duration_keeps_instruction_profile_consistent(self):
        spec = _read_spec(TEMPLATE_ROOT / "jee_advanced" / "paper2.template.yaml")
        profile = instruction_profile_with_duration(spec["instruction_profile"], 195)
        self.assertEqual(195, profile["exam"]["duration_minutes"])
        self.assertEqual(180, spec["instruction_profile"]["exam"]["duration_minutes"])
        self.assertEqual(195, build_paper_metadata(spec, spec["subjects"], 195)["duration_minutes"])

    def test_all_six_exam_papers_finalize_their_section_policies_and_counts(self):
        for exam, paper in (
            ("neet_ug", "neet_ug"), ("jee_main", "jee_main"),
            ("jee_advanced", "paper1"), ("jee_advanced", "paper2"),
            ("wbjee", "mathematics"), ("wbjee", "physics_chemistry"),
        ):
            spec = _read_spec(TEMPLATE_ROOT / exam / f"{paper}.template.yaml")
            root = ET.Element("quiz")
            expected_types = []
            expected_marks = []
            for index, policy in enumerate(grading_policies(spec), 1):
                scoring = policy["scoring"]
                mode = scoring["mode"]
                numerical = mode == "numerical"
                for _ in range(policy["count"]):
                    question = ET.SubElement(root, "question", type="numerical" if numerical else "multichoice")
                    ET.SubElement(ET.SubElement(question, "name"), "text").text = f"Question {len(root)}"
                    if not numerical:
                        ET.SubElement(question, "single").text = "true" if mode == "single-choice" else "false"
                    answers = [(100, "2")] if numerical else (
                        [(100, "A"), (0, "B"), (0, "C"), (0, "D")] if mode == "single-choice"
                        else [(50, "A"), (0, "B"), (50, "C"), (0, "D")]
                    )
                    for fraction, text in answers:
                        answer = ET.SubElement(question, "answer", fraction=str(fraction))
                        ET.SubElement(answer, "text").text = text
                        if numerical:
                            ET.SubElement(answer, "tolerance").text = "0"
                    tags = ET.SubElement(question, "tags")
                    ET.SubElement(ET.SubElement(tags, "tag"), "text").text = f"grading-policy:policy-{index}"
                    expected_types.append(
                        "bsconditional" if mode == "conditional-multiple-choice" else
                        "bsnegativenum" if numerical and scoring["incorrect"] < 0 else
                        "numerical" if numerical else "multichoice"
                    )
                    expected_marks.append(float(scoring["correct"]))
            with self.subTest(exam=exam, paper=paper):
                finalized = finalize_generated_grading(root, spec, enforce_counts=True)
                self.assertEqual(len(finalized), sum(subject["total_questions"] for subject in spec["subjects"]))
                self.assertEqual([q.get("type") for q in finalized], expected_types)
                self.assertEqual([float(q.findtext("defaultgrade")) for q in finalized], expected_marks)
                self.assertTrue(all(q.findtext("penalty") == "0.0000000" for q in finalized))

    def test_engineering_chapter_banks_offer_optional_statement_patterns(self):
        for exam in ("jee_main", "jee_advanced", "wbjee"):
            for subject in ("mathematics", "physics", "chemistry"):
                with self.subTest(exam=exam, subject=subject):
                    bank = _read_spec(TEMPLATE_ROOT / exam / f"{subject}_chapter_bank.template.yaml")
                    profile = resolve_adaptive_question_type_profile(bank, QUESTION_TYPES_PATH)
                    weights = {entry["name"]: weight for entry, weight in profile}
                    for count in (4, 5, 6):
                        self.assertEqual(weights[f"statement-based-{count}"], 0.01)
                    existing = next(name for name in weights if not name.startswith("statement-based-"))
                    plan = parse_adaptive_question_type_plan(
                        f'{{"allocations":[{{"type":"{existing}","count":1}}]}}',
                        profile,
                        bank["total_questions"],
                    )
                    self.assertEqual([entry["name"] for entry, _ in plan], [existing])
                    plan = parse_adaptive_question_type_plan(
                        '{"allocations":[{"type":"statement-based-4","count":1},'
                        '{"type":"statement-based-5","count":1},'
                        '{"type":"statement-based-6","count":1}]}',
                        profile,
                        bank["total_questions"],
                    )
                    self.assertEqual({entry["name"] for entry, _ in plan},
                                     {f"statement-based-{count}" for count in (4, 5, 6)})
                    if exam in {"jee_advanced", "wbjee"}:
                        self.assertIn("multiple-correct", weights)
                        self.assertTrue(any("multiple-choice" in rule["mode"]
                                            for rule in bank["grading_profiles"]))

    def test_chapter_practice_overlay_rejects_invalid_definitions(self):
        counts = {"conceptual-mcq": 1}
        names = {"conceptual-mcq", "statement-based-4"}
        valid = {
            "additional_type_weights": {"statement-based-4": 0.01},
            "weight_source_by_subject": {"Physics": "conceptual-mcq"},
        }
        cases = [
            {},
            {**valid, "additional_type_weights": {"unknown": 0.01}},
            {**valid, "additional_type_weights": {"conceptual-mcq": 0.01}},
            {**valid, "additional_type_weights": {"statement-based-4": 0}},
            {**valid, "additional_type_weights": {"statement-based-4": 1.0}},
            {**valid, "additional_type_weights": {"statement-based-4": 0.0000001}},
            {**valid, "weight_source_by_subject": {"Physics": "unknown"}},
        ]
        for practice in cases:
            with self.subTest(practice=practice), self.assertRaises(TemplateValidationError):
                _chapter_practice_weights(counts, practice, "Physics", names)

    def test_statement_patterns_have_exact_generation_contracts(self):
        for name, count in (("statement-based-5", "five"), ("statement-based-6", "six")):
            with self.subTest(name=name):
                contract = build_question_type_contract(
                    {"question_types": {"mode": "exact", "types": [{"type": name, "count": 1}]}},
                    QUESTION_TYPES_PATH, 1,
                )
                self.assertIn(f"exactly {count} statements", contract)
                self.assertIn("single=true", contract)
        with self.assertRaisesRegex(ValueError, "Unknown question type"):
            build_question_type_contract(
                {"question_types": {"mode": "exact", "types": [
                    {"type": "statement-based-multi", "count": 1}]}},
                QUESTION_TYPES_PATH, 1,
            )

    def test_tagging_prompt_covers_canonical_question_types(self):
        catalog = _read_spec(QUESTION_TYPES_PATH)
        expected = {entry["name"] for entry in catalog["question-types"]}
        prompt = (REPOSITORY_ROOT / "prompts/shared/core/naming_and_tags_rules.md").read_text(encoding="utf-8")
        documented = set(re.findall(r"^\| `typology:([a-z0-9-]+)` \|", prompt, re.MULTILINE))
        self.assertEqual(expected, documented)
        templates = (REPOSITORY_ROOT / "prompts/shared/core/moodle_xml_templates.md").read_text(encoding="utf-8")
        referenced = set(re.findall(r"typology:([a-z0-9-]+)", templates))
        self.assertTrue(referenced)
        self.assertLessEqual(referenced, expected)

    def test_jee_main_physics_diagram_allocation(self):
        paper = _read_spec(TEMPLATE_ROOT / "jee_main" / "jee_main.template.yaml")
        for sections in (paper["sections"], paper["instruction_profile"]["sections"]):
            section = next(item for item in sections if item["id"] == "physics_section_a")
            counts = {item["type"]: item["count"] for item in section["question_types"]}
            self.assertEqual(counts["diagram-image"], 7)
            self.assertEqual(counts["conceptual-mcq"] + counts["calculation-mcq"], 8)
            self.assertEqual(sum(counts.values()), 20)
        bank = _read_spec(
            TEMPLATE_ROOT / "jee_main" / "physics_chapter_bank.template.yaml"
        )
        weights = {
            item["type"]: item["weight"] for item in bank["question_types"]["types"]
        }
        self.assertAlmostEqual(weights["diagram-image"], 7 / 25)
        self.assertAlmostEqual(weights["conceptual-mcq"] + weights["calculation-mcq"], 8 / 25)

    def test_physics_diagram_allocations_across_exams(self):
        cases = {
            "neet_ug": ({"neet_ug.template.yaml": (16, 45)}, 16 / 45),
            "jee_main": ({"jee_main.template.yaml": (7, 25)}, 7 / 25),
            "jee_advanced": (
                {"paper1.template.yaml": (3, 16), "paper2.template.yaml": (3, 18)},
                6 / 34,
            ),
            "wbjee": ({"physics_chemistry.template.yaml": (11, 40)}, 11 / 40),
        }
        for exam, (papers, expected_weight) in cases.items():
            with self.subTest(exam=exam):
                for filename, (expected_diagrams, expected_total) in papers.items():
                    paper = _read_spec(TEMPLATE_ROOT / exam / filename)
                    for sections in (
                        paper["sections"],
                        paper["instruction_profile"]["sections"],
                    ):
                        physics_sections = [
                            section for section in sections
                            if section.get("subject", "all") in {"Physics", "all"}
                        ]
                        self.assertEqual(
                            sum(section["question_count"] for section in physics_sections),
                            expected_total,
                        )
                        self.assertEqual(
                            sum(
                                allocation["count"]
                                for section in physics_sections
                                for allocation in section["question_types"]
                                if allocation["type"] == "diagram-image"
                            ),
                            expected_diagrams,
                        )
                bank = _read_spec(TEMPLATE_ROOT / exam / "physics_chapter_bank.template.yaml")
                weights = {
                    item["type"]: item["weight"]
                    for item in bank["question_types"]["types"]
                }
                self.assertAlmostEqual(weights["diagram-image"], expected_weight, places=6)

    def test_instruction_profile_converts_scoring_to_moodle_xml_fields(self):
        profile = {
            "sections": [
                {
                    "name": "Physics",
                    "subject": "Physics",
                    "question_count": 45,
                    "scoring": {
                        "correct": 4,
                        "incorrect": -1,
                        "unanswered": 0,
                    },
                }
            ]
        }

        xml_instructions = format_instruction_profile(profile, output_format="xml")
        pdf_instructions = format_instruction_profile(profile, output_format="pdf")

        self.assertIn(
            "<defaultgrade>4.0000000</defaultgrade>, "
            "<penalty>0.0000000</penalty>",
            xml_instructions,
        )
        self.assertIn(
            "override any generic XML template defaults",
            xml_instructions,
        )
        self.assertIn(
            "do not use a generic defaultgrade value such as 1.0000000",
            xml_instructions,
        )
        self.assertIn(
            "fraction to 100 and every wrong answer fraction to -25.00000",
            xml_instructions,
        )
        self.assertIn("retry penalty, not a wrong-answer deduction", xml_instructions)
        self.assertNotIn("<defaultgrade>", pdf_instructions)

    def test_custom_moodle_types_are_explicit_in_exam_contracts(self):
        for exam, paper, xml_type in (
            ("jee_main", "jee_main.template.yaml", "bsnegativenum"),
            ("jee_advanced", "paper1.template.yaml", "bsconditional"),
            ("jee_advanced", "paper2.template.yaml", "bsconditional"),
        ):
            profile = _read_spec(TEMPLATE_ROOT / exam / paper)["instruction_profile"]
            profile["exam"]["name"] = "Another exam"
            with self.subTest(exam=exam):
                self.assertIn(xml_type, format_instruction_profile(profile, output_format="xml"))
            self.assertIn("STRUCTURED EXAM PROFILE", format_instruction_profile(profile, output_format="pdf"))

    def test_wbjee_multiple_response_grading_contract(self):
        profile = _read_spec(TEMPLATE_ROOT / "wbjee" / "mathematics.template.yaml")["instruction_profile"]
        profile["exam"]["name"] = "Another exam"
        instructions = format_instruction_profile(profile, output_format="xml")
        self.assertIn("divide 100 equally among correct options", instructions)
        self.assertIn("option fraction to -100", instructions)
        profile["sections"][2]["scoring"]["correct"] = 4
        self.assertIn("<defaultgrade>4.0000000</defaultgrade>", format_instruction_profile(profile, output_format="xml"))
        profile["sections"][2]["scoring"]["partial_rules"] = ["A different rule."]
        with self.assertRaisesRegex(ValueError, "Unsupported proportional"):
            format_instruction_profile(profile, output_format="xml")

    def test_chapter_banks_support_explicit_machine_readable_grading(self):
        neet = _read_spec(TEMPLATE_ROOT / "neet_ug" / "physics_chapter_bank.template.yaml")
        neet["exam_name"] = "Another exam"
        self.assertEqual(_validate_chapter_grading_support(neet, "xml")["correct"], 4)
        for exam in ("jee_main", "jee_advanced", "wbjee"):
            bank = _read_spec(TEMPLATE_ROOT / exam / "physics_chapter_bank.template.yaml")
            bank["exam_name"] = "Another exam"
            with self.subTest(exam=exam):
                self.assertIsNone(_validate_chapter_grading_support(bank, "xml"))
            _validate_chapter_grading_support(bank, "pdf")
        with self.assertRaisesRegex(ValueError, "explicit modes"):
            _validate_chapter_grading_support(
                {"grading_profiles": [{"correct": 4, "incorrect": -1, "unanswered": 0}]}, "xml"
            )
        with self.assertRaisesRegex(ValueError, "requires explicit grading_profiles"):
            _validate_chapter_grading_support(
                {"question_types": {"mode": "adaptive", "types": [{"type": "calculation-mcq", "weight": 1.0}]}},
                "xml",
            )
        self.assertIsNone(_validate_chapter_grading_support(
            {"grading_profiles": [
                {"mode": "single-choice", "correct": 4, "incorrect": -1, "unanswered": 0},
                {"mode": "single-choice", "correct": 2, "incorrect": -0.5, "unanswered": 0},
            ]}, "xml"
        ))

    def test_generated_xml_requires_configured_single_choice_grading(self):
        scoring = {"mode": "single-choice", "correct": 4, "incorrect": -1, "unanswered": 0}
        question = """<quiz><question type="multichoice"><name><text>Q</text></name>
          <defaultgrade>4</defaultgrade><penalty>0</penalty><single>true</single>
          <answer fraction="100"/><answer fraction="-25"/><answer fraction="-25"/>
        </question></quiz>"""
        validate_single_choice_xml(ET.fromstring(question), scoring)
        for invalid in (
            question.replace('fraction="-25"', 'fraction="0"', 1),
            question.replace("<penalty>0</penalty>", "<penalty>0.25</penalty>"),
            question.replace("<single>true</single>", "<single>false</single>"),
        ):
            with self.subTest(xml=invalid), self.assertRaises(ValueError):
                validate_single_choice_xml(ET.fromstring(invalid), scoring)
        scaled = {**scoring, "correct": 2, "incorrect": -0.5}
        validate_single_choice_xml(ET.fromstring(question.replace("<defaultgrade>4", "<defaultgrade>2")), scaled)
        with self.assertRaises(ValueError):
            validate_single_choice_xml(ET.fromstring(question), scaled)

    def test_scoring_mode_checks_catalog_ids_and_names(self):
        numerical = {"mode": "numerical", "correct": 4, "incorrect": 0, "unanswered": 0}
        self.assertEqual(grading_rule(numerical, {"numeric-response-001"})[0], "numerical")
        for type_key in ("numeric-response-001", "numerical-answer"):
            with self.subTest(type_key=type_key), self.assertRaisesRegex(ValueError, "do not match"):
                grading_rule({**numerical, "mode": "single-choice"}, {type_key})
        with self.assertRaisesRegex(ValueError, "matching"):
            grading_rule({**numerical, "mode": "single-choice"}, {"match-native-001"})

    def test_current_catalog_distinguishes_calculation_and_numerical_answers(self):
        for name, description in (
            ("calculation-mcq", "Moodle multichoice"),
            ("numerical-answer", "Moodle numerical"),
        ):
            contract = build_question_type_contract(
                {"question_types": {"mode": "exact", "types": [{"type": name, "count": 1}]}},
                QUESTION_TYPES_PATH,
                1,
            )
            self.assertIn(description, contract)
        for legacy in ("MCQ_NUM_001", "MCQ_MULTI_CORRECT_001", "numerical", "multiple_correct"):
            with self.subTest(type=legacy), self.assertRaisesRegex(ValueError, "Unknown question type"):
                grading_rule({"correct": 4}, {legacy})
        automatic = build_question_type_contract({}, QUESTION_TYPES_PATH, 1)
        self.assertIn("conceptual-mcq", automatic)
        self.assertIn("calculation-mcq", automatic)
        self.assertNotIn("standard_mcq", automatic)

    def test_difficulty_contract_explains_ratios_as_exact_subject_quotas(self):
        spec = {}
        subjects = [{"name": "Physics", "total_questions": 45}]

        contract = build_subject_difficulty_contract(spec, subjects)
        fallback = build_global_difficulty_hint(spec)

        self.assertIn(
            "Easy = exactly 9 questions (20%); Medium = exactly 23 questions (50%); "
            "Hard = exactly 13 questions (30%)",
            contract,
        )
        self.assertIn("counts for each subject must sum", contract)
        self.assertIn("percentages as question counts", contract)
        self.assertIn("Fallback proportions (shares of questions", fallback)
        self.assertIn("Easy 20%, Medium 50%, Hard 30%", fallback)

    def test_chapter_difficulty_contract_formats_percentages_and_integer_quotas(self):
        exact_hint = build_chapter_difficulty_hint("easy:0.2,medium:0.5,hard:0.3", exact_total_required=True)
        exact_contract = build_chapter_difficulty_contract(
            14, "easy:0.2,medium:0.5,hard:0.3", exact_total_required=True
        )
        self.assertIn("Easy 20%, Medium 50%, Hard 30%", exact_hint)
        self.assertIn("exact question quotas below take precedence", exact_hint)
        self.assertIn(
            "Chapter Questions (14 questions total): Easy = exactly 3 questions (20%); "
            "Medium = exactly 7 questions (50%); Hard = exactly 4 questions (30%).",
            exact_contract,
        )
        self.assertIn("Difficulty meaning:", exact_contract)
        self.assertIn("counts are authoritative", exact_contract)

        target_hint = build_chapter_difficulty_hint("easy:20,medium:50,hard:30", exact_total_required=False)
        target_contract = build_chapter_difficulty_contract(
            14, "easy:20,medium:50,hard:30", exact_total_required=False
        )
        self.assertIn("Easy 20%, Medium 50%, Hard 30%", target_hint)
        self.assertIn(
            "Chapter Questions (14 target questions): Easy = 3 questions (20%); "
            "Medium = 7 questions (50%); Hard = 4 questions (30%).",
            target_contract,
        )
        self.assertIn("supports fewer than 14 questions", target_contract)

    def test_difficulty_mix_precedence_is_cli_then_spec_then_fallback(self):
        self.assertEqual(resolve_difficulty_mix(None, None), DEFAULT_DIFFICULTY_MIX)
        self.assertEqual(resolve_difficulty_mix("", "easy:0,medium:0.53,hard:0.47"), "")
        self.assertEqual(
            resolve_difficulty_mix(None, "easy:0,medium:0.53,hard:0.47"),
            "easy:0,medium:0.53,hard:0.47",
        )
        self.assertEqual(
            resolve_difficulty_mix(
                "easy:0.1,medium:0.66,hard:0.24",
                "easy:0.2,medium:0.63,hard:0.17",
            ),
            "easy:0.1,medium:0.66,hard:0.24",
        )

    def test_template_generation_and_validator_round_trip(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            output_dir = Path(temporary_directory) / "templates"
            generated = generate_exam_templates(
                manifest_path=DEFAULT_MANIFEST_PATH,
                output_dir=output_dir,
            )
            self.assertEqual(len(generated), 22)
            expected_difficulty_mixes = {
                "jee_main": "easy:0.2,medium:0.5,hard:0.3",
                "jee_advanced": "easy:0,medium:0.53,hard:0.47",
                "wbjee": "easy:0.1,medium:0.66,hard:0.24",
                "neet_ug": "easy:0.2,medium:0.63,hard:0.17",
            }
            subjects_by_exam = {
                "jee_main": ("mathematics", "physics", "chemistry"),
                "jee_advanced": ("mathematics", "physics", "chemistry"),
                "wbjee": ("mathematics", "physics", "chemistry"),
                "neet_ug": ("biology", "physics", "chemistry"),
            }
            for exam, difficulty_mix in expected_difficulty_mixes.items():
                for subject in subjects_by_exam[exam]:
                    bank = _read_spec(output_dir / exam / f"{subject}_chapter_bank.template.yaml")
                    types = {entry["type"] for entry in bank["question_types"]["types"]}
                    if exam != "neet_ug":
                        self.assertTrue({f"statement-based-{count}" for count in (4, 5, 6)} <= types)
                    self.assertEqual(bank["difficulty_mix"], difficulty_mix)
            self.assertEqual(
                validate_exam_templates(
                    manifest_path=DEFAULT_MANIFEST_PATH,
                    template_dir=output_dir,
                ),
                [],
            )

            with self.assertRaises(FileExistsError):
                generate_exam_templates(
                    manifest_path=DEFAULT_MANIFEST_PATH,
                    output_dir=output_dir,
                )

            bank_path = (
                output_dir
                / "neet_ug"
                / "biology_chapter_bank.template.yaml"
            )
            bank = _read_spec(bank_path)
            bank["question_types"]["types"][0]["weight"] += 0.1
            bank_path.write_text(
                __import__("yaml").safe_dump(bank, sort_keys=False),
                encoding="utf-8",
            )
            errors = validate_exam_templates(
                manifest_path=DEFAULT_MANIFEST_PATH,
                template_dir=output_dir,
            )
            self.assertTrue(any("biology_chapter_bank" in error for error in errors))

    def test_difficulty_mix_cli_defaults_to_spec_and_accepts_explicit_override(self):
        parser = argparse.ArgumentParser()
        top = parser.add_subparsers(dest="top_command", required=True)
        agent = top.add_parser("agent")
        tasks = agent.add_subparsers(dest="task", required=True)
        add_task_subparsers(tasks)

        args = parser.parse_args([
            "agent", "generate-questions", "--input-file", "chapter.yaml",
        ])
        self.assertIsNone(args.difficulty_mix)
        args = parser.parse_args([
            "agent", "generate-questions", "--input-file", "chapter.yaml",
            "--difficulty-mix", "easy:0,medium:0.53,hard:0.47",
        ])
        self.assertEqual(args.difficulty_mix, "easy:0,medium:0.53,hard:0.47")
        args = parser.parse_args([
            "agent", "generate-paper", "--spec", "exam.yaml",
        ])
        self.assertIsNone(args.difficulty_mix)

    def test_all_subject_chapter_bank_templates_match_exam_rules(self):
        banks = {
            "neet_ug": {
                "physics": ("physics.md", ["neet_ug.md"]),
                "chemistry": ("chemistry.md", ["neet_ug.md"]),
                "biology": ("biology.md", ["neet_ug.md"]),
            },
            "jee_main": {
                "mathematics": ("mathematics.md", ["jee_main.md"]),
                "physics": ("physics.md", ["jee_main.md"]),
                "chemistry": ("chemistry.md", ["jee_main.md"]),
            },
            "jee_advanced": {
                "mathematics": ("mathematics.md", ["paper1.md", "paper2.md"]),
                "physics": ("physics.md", ["paper1.md", "paper2.md"]),
                "chemistry": ("chemistry.md", ["paper1.md", "paper2.md"]),
            },
            "wbjee": {
                "mathematics": ("mathematics.md", ["mathematics.md"]),
                "physics": ("physics.md", ["physics_chemistry.md"]),
                "chemistry": ("chemistry.md", ["physics_chemistry.md"]),
            },
        }

        for exam, subjects in banks.items():
            for subject, (syllabus_name, instruction_names) in subjects.items():
                with self.subTest(exam=exam, subject=subject):
                    spec_path = (
                        TEMPLATE_ROOT
                        / exam
                        / f"{subject}_chapter_bank.template.yaml"
                    )
                    spec = _read_spec(spec_path)
                    self.assertEqual(spec["total_questions"], 120)
                    profile = spec["question_types"]
                    self.assertEqual(profile["mode"], "adaptive")
                    if exam in {"jee_advanced", "jee_main", "wbjee"} and subject in {
                        "physics",
                        "chemistry",
                    }:
                        configured_types = {
                            item["type"] for item in profile["types"]
                        }
                        self.assertTrue(
                            {
                                "diagram-image",
                                "match-list-multichoice",
                                "statement-based-2",
                            }.issubset(configured_types)
                        )
                    self.assertAlmostEqual(
                        sum(item["weight"] for item in profile["types"]),
                        1.0,
                    )
                    build_question_type_contract(
                        spec,
                        QUESTION_TYPES_PATH,
                        spec["total_questions"],
                    )
                    syllabus_path = (
                        REPOSITORY_ROOT
                        / "prompts"
                        / "exams"
                        / "syllabus"
                        / exam
                        / syllabus_name
                    )
                    self.assertTrue(syllabus_path.is_file(), syllabus_path)
                    for instruction_name in instruction_names:
                        instruction_path = (
                            REPOSITORY_ROOT
                            / "prompts"
                            / "exams"
                            / "instructions"
                            / exam
                            / instruction_name
                        )
                        self.assertTrue(instruction_path.is_file(), instruction_path)

    def test_all_batch_templates_resolve_to_valid_paper_blueprints(self):
        batch_paths = [
            TEMPLATE_ROOT / "neet_ug" / "batch.template.yaml",
            TEMPLATE_ROOT / "jee_main" / "batch.template.yaml",
            TEMPLATE_ROOT / "jee_advanced" / "batch.template.yaml",
            TEMPLATE_ROOT / "wbjee" / "batch.template.yaml",
        ]
        runner = PaperBatchRunner(object())

        for batch_path in batch_paths:
            with self.subTest(batch=batch_path.parent.name):
                batch_spec = _read_spec(batch_path)
                self.assertEqual(batch_spec["test_count"], 50)
                papers = runner._resolve_papers(batch_path, batch_spec)
                self.assertEqual(len(papers), len(batch_spec["papers"]))

                for paper in papers:
                    spec_data = paper["spec_data"]
                    subjects = spec_data["subjects"]
                    total_questions = sum(
                        subject["total_questions"] for subject in subjects
                    )
                    self.assertEqual(paper["question_count"], total_questions)
                    self.assertEqual(
                        sum(
                            allocation["count"]
                            for allocation in spec_data["question_types"]["types"]
                        ),
                        total_questions,
                    )
                    metadata = build_paper_metadata(spec_data, subjects, None)
                    self.assertEqual(
                        metadata["total_marks"],
                        spec_data["total_marks"],
                    )
                    build_question_type_contract(
                        spec_data,
                        QUESTION_TYPES_PATH,
                        total_questions,
                    )

                    for subject in subjects:
                        syllabus = REPOSITORY_ROOT / subject["syllabus_file"]
                        self.assertTrue(syllabus.is_file(), syllabus)

                    section_questions = {}
                    for section in spec_data["sections"]:
                        section_subject = section["subject"]
                        if section_subject == "all":
                            for subject in subjects:
                                section_questions[subject["name"]] = (
                                    section_questions.get(subject["name"], 0)
                                    + section["question_count"]
                                )
                        else:
                            section_questions[section_subject] = (
                                section_questions.get(section_subject, 0)
                                + section["question_count"]
                            )
                    self.assertEqual(
                        section_questions,
                        {
                            subject["name"]: subject["total_questions"]
                            for subject in subjects
                        },
                    )

    def test_templates_match_exam_paper_counts(self):
        expected = {
            "neet_ug": {"full_paper": 180},
            "jee_main": {"paper1": 75},
            "jee_advanced": {"paper1": 48, "paper2": 54},
            "wbjee": {"mathematics": 75, "physics_chemistry": 80},
        }
        runner = PaperBatchRunner(object())

        for exam, paper_counts in expected.items():
            with self.subTest(exam=exam):
                batch_path = TEMPLATE_ROOT / exam / "batch.template.yaml"
                papers = runner._resolve_papers(batch_path, _read_spec(batch_path))
                self.assertEqual(
                    {
                        paper["id"]: paper["question_count"]
                        for paper in papers
                    },
                    paper_counts,
                )

    def test_neet_full_paper_preserves_subject_chapter_bank_type_mix(self):
        neet_dir = TEMPLATE_ROOT / "neet_ug"
        paper = _read_spec(neet_dir / "neet_ug.template.yaml")
        for subject in paper["subjects"]:
            subject_key = subject["name"].casefold()
            chapter_bank = _read_spec(
                neet_dir / f"{subject_key}_chapter_bank.template.yaml"
            )
            total_questions = subject["total_questions"]
            weighted_counts = [
                (
                    allocation["type"],
                    allocation["weight"] * total_questions,
                )
                for allocation in chapter_bank["question_types"]["types"]
            ]
            expected_counts = {
                name: int(count) for name, count in weighted_counts
            }
            remainder = total_questions - sum(expected_counts.values())
            for name, _ in sorted(
                weighted_counts,
                key=lambda item: item[1] - int(item[1]),
                reverse=True,
            )[:remainder]:
                expected_counts[name] += 1

            section = next(
                section
                for section in paper["sections"]
                if section["subject"] == subject["name"]
            )
            self.assertEqual(
                {
                    allocation["type"]: allocation["count"]
                    for allocation in section["question_types"]
                },
                expected_counts,
            )

        self.assertEqual(
            sum(
                allocation["count"]
                for allocation in paper["question_types"]["types"]
            ),
            180,
        )


if __name__ == "__main__":
    unittest.main()
