import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from academic_content_pipeline.extraction_grading import apply_extraction_grading, load_extraction_grading
from academic_content_pipeline.assessment_grading import finalize_generated_grading, generation_grading_contract


class ExtractionGradingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "paper.yaml"
        self.data = {
            "source-sha256": "0" * 64,
            "sections": {
                "single": {"mode": "single-choice", "correct": 2, "incorrect": -0.5, "unanswered": 0},
                "multi": {"mode": "proportional-multiple-choice", "correct": 2, "incorrect": 0,
                          "unanswered": 0, "partial": True},
                "numeric": {"mode": "numerical", "correct": 4, "incorrect": 0, "unanswered": 0},
            },
            "questions": {
                "1": {"section": "single", "correct-options": [2]},
                "2": {"section": "multi", "correct-options": [1, 3]},
                "3": {"section": "numeric", "answers": [{"value": "3.14", "tolerance": "0.01"}]},
            },
        }

    def profile(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
        return load_extraction_grading(self.path)

    @staticmethod
    def choice(question_id):
        return (
            f'<question type="multichoice"><idnumber>{question_id}</idnumber>'
            '<name><text>Question</text></name><single>true</single>'
            '<answer fraction="100"><text>A</text></answer>'
            '<answer fraction="0"><text>B</text></answer>'
            '<answer fraction="0"><text>C</text></answer></question>'
        )

    def test_reviewed_key_and_different_section_rules_are_applied(self):
        numeric = ('<question type="numerical"><idnumber>3</idnumber>'
                   '<answer fraction="0"><text>3.14</text><tolerance>0</tolerance></answer></question>')
        result = apply_extraction_grading([self.choice("1"), self.choice("2"), numeric], self.profile(), complete=True)
        first, multi, numerical = map(ET.fromstring, result)
        self.assertEqual(first.findtext("defaultgrade"), "2.0000000")
        self.assertEqual(first.findtext("penalty"), "0.0000000")
        self.assertEqual([x.get("fraction") for x in first.findall("answer")],
                         ["-25.0000000", "100.0000000", "-25.0000000"])
        self.assertEqual(multi.findtext("single"), "false")
        self.assertEqual([x.get("fraction") for x in multi.findall("answer")],
                         ["50.0000000", "-100.0000000", "50.0000000"])
        self.assertEqual(numerical.findtext("answer/tolerance"), "0.01")
        self.assertEqual(numerical.find("answer").get("fraction"), "100")
        self.assertEqual(numerical.findtext("showunits"), "3")
        self.assertEqual(numerical.findtext("unitgradingtype"), "0")

    def test_proportional_rule_zeroes_mixed_selection_with_thirds(self):
        self.data["questions"]["2"]["correct-options"] = [1, 2, 3]
        node = self.choice("2").replace(
            "</question>", '<answer fraction="0"><text>D</text></answer></question>'
        )
        question = ET.fromstring(apply_extraction_grading([node], self.profile())[0])
        fractions = [float(answer.get("fraction")) / 100 for answer in question.findall("answer")]
        score = lambda positions: 2 * min(1, max(0, sum(fractions[p - 1] for p in positions)))
        self.assertAlmostEqual(score([1, 2, 3]), 2, places=6)
        self.assertAlmostEqual(score([1]), 2 / 3, places=6)
        self.assertEqual(score([1, 2, 3, 4]), 0)
        self.assertEqual(score([]), 0)

    def test_ambiguous_mappings_and_mismatched_keys_are_rejected(self):
        profile = self.profile()
        for nodes, complete, message in [
            ([self.choice("1"), self.choice("1")], False, "duplicate"),
            ([self.choice("4")], False, "No reviewed"),
            ([self.choice("1")], True, "missing"),
            ([self.choice("3")], False, "must be numerical"),
            (['<question type="numerical"><idnumber>3</idnumber>'
              '<answer><text>5</text></answer></question>'], False, "do not match"),
            (['<question type="numerical"><idnumber>3</idnumber>'
              '<answer><text>3.14</text><fraction>0</fraction></answer></question>'],
             False, "unsupported numerical fraction"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                apply_extraction_grading(nodes, profile, complete=complete)

    def test_unsupported_or_invalid_rules_fail_before_extraction(self):
        self.data["sections"]["multi"]["mode"] = "conditional-multiple-choice"
        self.data["sections"]["multi"]["partial_rules"] = ["source rule"]
        with self.assertRaisesRegex(ValueError, "partial-per-correct"):
            self.profile()
        self.data["sections"]["multi"]["mode"] = "proportional-multiple-choice"
        del self.data["sections"]["multi"]["partial_rules"]
        self.data["questions"]["1"]["correct-options"] = [True]
        with self.assertRaisesRegex(ValueError, "invalid option"):
            self.profile()
        self.data["questions"]["1"]["correct-options"] = [1]
        self.data["questions"]["3"]["answers"][0]["value"] = "1e-500"
        with self.assertRaisesRegex(ValueError, "numerical range"):
            self.profile()

    def test_negative_numeric_and_conditional_grading_are_explicit(self):
        self.data["sections"]["numeric"]["incorrect"] = -1
        self.data["sections"]["multi"].update({
            "mode": "conditional-multiple-choice", "correct": 4,
            "incorrect": -1, "partial-per-correct": 1,
        })
        numeric = ('<question type="numerical"><idnumber>3</idnumber>'
                   '<answer fraction="100"><text>3.14</text><tolerance>0</tolerance></answer></question>')
        multi, numeric = map(ET.fromstring, apply_extraction_grading(
            [self.choice("2"), numeric], self.profile()
        ))
        self.assertEqual(multi.get("type"), "bsconditional")
        self.assertEqual(multi.findtext("partialfraction"), "0.2500000")
        self.assertEqual(multi.findtext("wrongfraction"), "-0.2500000")
        self.assertEqual([a.get("fraction") for a in multi.findall("answer")],
                         ["50.0000000", "0.0000000", "50.0000000"])
        self.assertEqual(numeric.get("type"), "bsnegativenum")
        self.assertEqual(numeric.findall("answer")[-1].findtext("text"), "*")
        self.assertEqual(numeric.findall("answer")[-1].get("fraction"), "-25.0000000")

    def test_nonstandard_fraction_and_excess_partial_credit_fail_closed(self):
        self.data["sections"]["single"]["incorrect"] = -0.74
        with self.assertRaisesRegex(ValueError, "not supported by Moodle XML"):
            self.profile()
        self.data["sections"]["single"]["incorrect"] = -0.5
        self.data["sections"]["multi"].update({
            "mode": "conditional-multiple-choice", "correct": 2,
            "incorrect": -0.5, "partial-per-correct": 1,
        })
        self.data["questions"]["2"]["correct-options"] = [1, 2, 3]
        with self.assertRaisesRegex(ValueError, "partial credit must be less"):
            self.profile()

    def test_duplicate_yaml_keys_are_rejected(self):
        self.path.write_text("questions:\n  '1': {}\n  '1': {}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "distinct strings"):
            load_extraction_grading(self.path)

    def test_all_multiple_response_answer_combinations_for_generation_and_extraction(self):
        for mode, full, wrong in (
            ("conditional-multiple-choice", 4, -1),
            ("proportional-multiple-choice", 2, 0),
        ):
            scoring = {"mode": mode, "correct": full, "incorrect": wrong, "unanswered": 0, "partial": True}
            if wrong:
                scoring["partial-per-correct"] = 1
            for correct_mask in range(1, 16):
                correct = {position for position in range(1, 5) if correct_mask & (1 << (position - 1))}
                xml = (
                    '<question type="multichoice"><idnumber>2</idnumber><single>false</single>'
                    + "".join(
                        f'<answer fraction="{100 / len(correct) if p in correct else 0}"><text>{p}</text></answer>'
                        for p in range(1, 5)
                    ) + '</question>'
                )
                self.data["sections"]["multi"] = scoring
                self.data["questions"]["2"]["correct-options"] = sorted(correct)
                extracted = ET.fromstring(apply_extraction_grading([xml], self.profile())[0])
                generated = finalize_generated_grading(
                    ET.fromstring(f"<quiz>{xml}</quiz>"), {"grading_profiles": [scoring]}
                )[0]
                self.assertEqual(generated.get("type"), extracted.get("type"))
                for question in (generated, extracted):
                    fractions = [float(answer.get("fraction")) / 100 for answer in question.findall("answer")]
                    for selected_mask in range(16):
                        selected = {p for p in range(1, 5) if selected_mask & (1 << (p - 1))}
                        if mode == "conditional-multiple-choice":
                            actual = (0 if not selected else wrong if selected - correct else
                                      full if selected == correct else
                                      full * len(selected) * float(question.findtext("partialfraction")))
                            expected = (0 if not selected else -1 if selected - correct else
                                        4 if selected == correct else len(selected))
                        else:
                            actual = full * min(1, max(0, sum(fractions[p - 1] for p in selected)))
                            expected = 0 if selected - correct else 2 * len(selected) / len(correct)
                        with self.subTest(mode=mode, correct=correct, selected=selected, qtype=question.get("type")):
                            self.assertAlmostEqual(actual, expected, places=6)

    def test_generated_policies_require_unambiguous_assignment_and_enforce_section_counts(self):
        sections = [
            {"id": "large", "question_count": 1,
             "scoring": {"mode": "single-choice", "correct": 4, "incorrect": -1, "unanswered": 0}},
            {"id": "small", "question_count": 1,
             "scoring": {"mode": "single-choice", "correct": 2, "incorrect": -0.5, "unanswered": 0}},
        ]
        spec = {"sections": sections}
        root = ET.fromstring(f"<quiz>{self.choice('1')}</quiz>")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            finalize_generated_grading(root, spec)
        tags = ET.SubElement(root[0], "tags")
        ET.SubElement(ET.SubElement(tags, "tag"), "text").text = "grading-policy:policy-2"
        with self.assertRaisesRegex(ValueError, "expected 1"):
            finalize_generated_grading(root, spec, enforce_counts=True)
        graded = finalize_generated_grading(root, spec)
        self.assertEqual(graded[0].findtext("defaultgrade"), "2.0000000")
        self.assertEqual(graded[0].findtext("idnumber"), "1")
        self.assertEqual(ET.tostring(graded), ET.tostring(finalize_generated_grading(graded, spec)))
        ET.SubElement(ET.SubElement(tags, "tag"), "text").text = "grading-policy:policy-1"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            finalize_generated_grading(root, spec)
        self.assertIn("grading-policy:policy-2", generation_grading_contract(spec))

    def test_generated_negative_numerical_grading_and_invalid_correctness(self):
        scoring = {"mode": "numerical", "correct": 4, "incorrect": -1, "unanswered": 0}
        spec = {"grading_profiles": [scoring]}
        xml = ('<quiz><question type="numerical"><answer fraction="100"><text>3.14</text>'
               '<tolerance>0.01</tolerance></answer></question></quiz>')
        graded = finalize_generated_grading(ET.fromstring(xml), spec)
        self.assertEqual(graded[0].get("type"), "bsnegativenum")
        self.assertEqual(graded[0].findall("answer")[-1].get("fraction"), "-25.0000000")
        self.assertEqual(ET.tostring(graded), ET.tostring(finalize_generated_grading(graded, spec)))
        for bad in (xml.replace("0.01", "-1"), xml.replace("3.14", "NaN"),
                    xml.replace('fraction="100"', 'fraction="0"')):
            with self.subTest(xml=bad), self.assertRaises(ValueError):
                finalize_generated_grading(ET.fromstring(bad), spec)
        multi = {"grading_profiles": [{"mode": "conditional-multiple-choice", "correct": 4,
                                      "incorrect": -1, "unanswered": 0, "partial": True,
                                      "partial-per-correct": 1}]}
        for fraction in ("NaN", "inf", "0", "50"):
            bad = self.choice("1").replace("<single>true", "<single>false").replace('fraction="100"', f'fraction="{fraction}"')
            with self.subTest(fraction=fraction), self.assertRaises(ValueError):
                finalize_generated_grading(ET.fromstring(f"<quiz>{bad}</quiz>"), multi)
