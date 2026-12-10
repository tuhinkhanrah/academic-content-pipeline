import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from academic_content_pipeline.extraction_grading import (
    apply_extraction_grading, apply_markdown_grading, extraction_grading_instructions, load_extraction_grading,
)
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

    def test_reviewed_editorial_option_receives_full_credit(self):
        self.data["questions"]["1"]["correct-options"] = [5]
        node = self.choice("1").replace(
            "</question>",
            '<answer fraction="0"><text>D</text></answer>'
            '<answer fraction="0"><text>None of the original options is correct.</text></answer>'
            '</question>',
        )
        question = ET.fromstring(apply_extraction_grading([node], self.profile())[0])
        self.assertEqual(
            [answer.get("fraction") for answer in question.findall("answer")],
            ["-25.0000000", "-25.0000000", "-25.0000000", "-25.0000000", "100.0000000"],
        )
        with self.assertRaisesRegex(ValueError, "absent option"):
            apply_extraction_grading([self.choice("1")], self.profile())

    def test_manual_review_placeholder_is_not_overwritten_by_reviewed_key(self):
        node = self.choice("1").replace(
            "</question>",
            '<answer fraction="100"><text>Requires manual review</text></answer>'
            '<tags><tag><text>review:required</text></tag></tags></question>',
        )
        with self.assertRaisesRegex(ValueError, "requires manual review"):
            apply_extraction_grading([node], self.profile())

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

    def test_exact_set_is_emitted_for_reviewed_key(self):
        self.data["sections"]["multi"] = {
            "mode": "exact-multiple-choice", "correct": 4, "incorrect": -2, "unanswered": 0,
        }
        question = ET.fromstring(apply_extraction_grading([self.choice("2")], self.profile())[0])
        self.assertEqual(question.get("type"), "bsconditional")
        self.assertEqual(question.findtext("exactonly"), "1")
        self.assertEqual(question.findtext("partialfraction"), "0.0000000")
        self.assertEqual(question.findtext("wrongfraction"), "-0.5000000")
        self.assertEqual([a.get("fraction") for a in question.findall("answer")],
                         ["50.0000000", "0.0000000", "50.0000000"])
        self.data["sections"]["multi"]["partial-per-correct"] = 1
        with self.assertRaisesRegex(ValueError, "valid only for conditional"):
            self.profile()

    def test_exact_alternative_sets_require_valid_reviewed_positions(self):
        self.data["sections"]["multi"] = {
            "mode": "exact-multiple-choice", "correct": 4, "incorrect": -2, "unanswered": 0,
        }
        self.data["questions"]["2"] = {"section": "multi", "accepted-sets": [[1], [1, 3]]}
        question = ET.fromstring(apply_extraction_grading([self.choice("2")], self.profile())[0])
        self.assertEqual(question.findtext("acceptedsets"), "[[1],[1,3]]")
        self.assertEqual([a.get("fraction") for a in question.findall("answer")],
                         ["50.0000000", "0.0000000", "50.0000000"])
        for invalid in [[], [[3, 1]], [[1], [1]], [[1, True]]]:
            self.data["questions"]["2"]["accepted-sets"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.profile()
        self.data["questions"]["2"]["accepted-sets"] = [[1], [1, 4]]
        with self.assertRaisesRegex(ValueError, "absent option"):
            apply_extraction_grading([self.choice("2")], self.profile())

    def test_bonus_rules_require_full_marks_for_every_response(self):
        self.data["sections"]["bonus"] = {
            "mode": "bonus-all", "correct": 4, "incorrect": 4, "unanswered": 4,
        }
        self.data["questions"]["1"] = {"section": "bonus"}
        self.data["questions"]["3"] = {"section": "bonus"}
        numeric = ('<question type="numerical"><idnumber>3</idnumber>'
                   '<answer fraction="100"><text>3.14</text><tolerance>0</tolerance></answer></question>')
        choice, numerical = map(ET.fromstring, apply_extraction_grading([self.choice("1"), numeric], self.profile()))
        self.assertEqual(choice.get("type"), "bsbonuschoice")
        self.assertEqual(numerical.get("type"), "bsbonusnum")
        self.assertEqual(choice.findtext("defaultgrade"), "4.0000000")
        self.data["sections"]["bonus"]["unanswered"] = 0
        with self.assertRaisesRegex(ValueError, "including unanswered"):
            self.profile()

    def test_policy_only_grading_routes_without_id_and_keeps_review_flag(self):
        self.data.pop("questions")
        self.data["answer-key"] = "unreviewed"
        self.data["sections"]["multi"] = {
            "mode": "conditional-multiple-choice", "correct": 4, "incorrect": -1,
            "unanswered": 0, "partial": True, "partial-per-correct": 1,
        }
        node = (
            '<question type="multichoice"><single>false</single>'
            '<answer fraction="50"><text>A</text></answer>'
            '<answer fraction="0"><text>B</text></answer>'
            '<answer fraction="50"><text>C</text></answer>'
            '<tags><tag><text>grading-policy:policy-1</text></tag></tags></question>'
        )
        profile = self.profile()
        self.assertIn('policy-1: section="multi"', extraction_grading_instructions(profile))
        question = ET.fromstring(apply_extraction_grading([node], profile, complete=True)[0])
        self.assertIsNone(question.find("idnumber"))
        self.assertEqual(question.get("type"), "bsconditional")
        self.assertEqual(question.findtext("partialfraction"), "0.2500000")
        self.assertEqual(question.findtext("wrongfraction"), "-0.2500000")
        self.assertIn("review:required", [tag.text for tag in question.findall("tags/tag/text")])
        for bad, message in [
            (node.replace("grading-policy:policy-1", "grading-policy:policy-99"), "Unknown"),
            (node.replace("grading-policy:policy-1", "other"), "Missing"),
            (node.replace("<single>false", "<single>true"), "response format"),
            (node.replace('fraction="50"', 'fraction="0"'), "total 100"),
            (node.replace("</tags>", "<tag><text>grading-policy:policy-1</text></tag></tags>"), "Duplicate"),
            (node.replace("</tags>", "<tag><text>grading:unsupported</text></tag></tags>"), "Unsupported"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                apply_extraction_grading([bad], profile)
        self.data["answer-key"] = "verified"
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            self.profile()

    def test_reviewed_key_uses_source_tags_and_checks_policy(self):
        self.data["questions"] = {
            "physics:5": {"section": "single", "correct-options": [2]},
            "chemistry:5": {"section": "multi", "correct-options": [1, 3]},
        }
        profile = self.profile()
        def tagged(identity, policy, single):
            return (f'<question type="multichoice"><single>{single}</single>'
                    '<answer fraction="100"><text>A</text></answer>'
                    '<answer fraction="0"><text>B</text></answer>'
                    '<answer fraction="0"><text>C</text></answer>'
                    f'<tags><tag><text>source-question:{identity}</text></tag>'
                    f'<tag><text>grading-policy:policy-{policy}</text></tag></tags></question>')
        physics = tagged("physics:5", 3, "true")
        chemistry = tagged("chemistry:5", 1, "false")
        result = [ET.fromstring(item) for item in apply_extraction_grading([physics, chemistry], profile, complete=True)]
        self.assertEqual([q.findtext("defaultgrade") for q in result], ["2.0000000", "2.0000000"])
        self.assertEqual(result[0].findall("answer")[1].get("fraction"), "100.0000000")
        self.assertIsNone(result[0].find("idnumber"))
        with self.assertRaisesRegex(ValueError, "does not match"):
            apply_extraction_grading([tagged("physics:5", 1, "false")], profile)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            apply_extraction_grading([physics, physics], profile)
        with self.assertRaisesRegex(ValueError, "missing"):
            apply_extraction_grading([physics], profile, complete=True)

    def test_policy_only_numeric_and_bonus_modes(self):
        self.data.pop("questions")
        self.data["answer-key"] = "unreviewed"
        self.data["sections"] = {
            "a-numeric": {"mode": "numerical", "correct": 4, "incorrect": -1, "unanswered": 0},
            "b-bonus": {"mode": "bonus-all", "correct": 3, "incorrect": 3, "unanswered": 3},
        }
        numeric = ('<question type="numerical"><answer fraction="100"><text>3</text><tolerance>0</tolerance>'
                   '</answer><tags><tag><text>grading-policy:policy-1</text></tag></tags></question>')
        bonus = ('<question type="numerical"><answer fraction="100"><text>5</text><tolerance>0</tolerance>'
                 '</answer><tags><tag><text>grading-policy:policy-2</text></tag></tags></question>')
        result = [ET.fromstring(item) for item in apply_extraction_grading([numeric, bonus], self.profile())]
        self.assertEqual([q.get("type") for q in result], ["bsnegativenum", "bsbonusnum"])
        self.assertTrue(all(q.findtext("tags/tag[last()]/text") == "review:required" for q in result))

    def test_reviewed_policy_checks_question_scope(self):
        markdown = (
            "## Scoped marking schemes\n"
            "### Scheme 1: Mathematics — A\n- Questions: 1\n- Origin: `policy`\n"
            "- Marking scheme: Single-choice options or numerical: correct +4, incorrect -1, unanswered 0.\n"
        )
        def node(number):
            tags = ["subject:mathematics", f"source-question:{number}", "grading-policy:policy-1",
                    "grading-mode:single-choice", "grading-correct:4", "grading-incorrect:-1",
                    "grading-unanswered:0"]
            return ('<question type="multichoice"><single>true</single>'
                    '<answer fraction="100"><text>A</text></answer>'
                    '<answer fraction="0"><text>B</text></answer><tags>'
                    + "".join(f"<tag><text>{tag}</text></tag>" for tag in tags)
                    + '</tags></question>')
        good = ET.fromstring(apply_markdown_grading([node(1)], markdown)[0])
        self.assertEqual(good.findtext("defaultgrade"), "4.0000000")
        paper_matched = markdown.replace("Origin: `policy`", "Origin: `paper-policy`")
        good = ET.fromstring(apply_markdown_grading([node(1)], paper_matched)[0])
        self.assertEqual(good.findtext("defaultgrade"), "4.0000000")
        bad = ET.fromstring(apply_markdown_grading([node(2)], paper_matched)[0])
        self.assertIn("grading:unsupported", [tag.text for tag in bad.findall("tags/tag/text")])
        bad = ET.fromstring(apply_markdown_grading([node(2)], markdown)[0])
        self.assertIn("grading:unsupported", [tag.text for tag in bad.findall("tags/tag/text")])
        wrong_marks = node(1).replace("grading-incorrect:-1", "grading-incorrect:0")
        bad = ET.fromstring(apply_markdown_grading([wrong_marks], markdown)[0])
        self.assertIn("grading:unsupported", [tag.text for tag in bad.findall("tags/tag/text")])
        for origin in ("policy", "paper-policy"):
            grouped = markdown.replace("Questions: 1\n", "Questions: 1-3, 5\n").replace(
                "Origin: `policy`", f"Origin: `{origin}`"
            )
            for number in (1, 2, 3, 5):
                good = ET.fromstring(apply_markdown_grading([node(number)], grouped)[0])
                self.assertEqual(good.findtext("defaultgrade"), "4.0000000")
            for number in (0, 4, 6, "1-3"):
                bad = ET.fromstring(apply_markdown_grading([node(number)], grouped)[0])
                self.assertIn("grading:unsupported", [tag.text for tag in bad.findall("tags/tag/text")])
            wrong_subject = node(2).replace("subject:mathematics", "subject:physics")
            bad = ET.fromstring(apply_markdown_grading([wrong_subject], grouped)[0])
            self.assertIn("grading:unsupported", [tag.text for tag in bad.findall("tags/tag/text")])

    def test_normalized_simple_markdown_scoring_requires_complete_evidence(self):
        markdown = (
            "## Scoped marking schemes\n### Scheme 1: Mathematics — A\n"
            "- Origin: `paper`\n"
            "- Marking scheme: Single-choice options: correct +4, incorrect -1, unanswered 0.\n"
        )
        node = ('<question type="multichoice"><single>true</single>'
                '<answer fraction="100"><text>A</text></answer>'
                '<answer fraction="0"><text>B</text></answer><tags>'
                + "".join(f"<tag><text>{tag}</text></tag>" for tag in [
                    "grading-policy:policy-1", "grading-mode:single-choice", "grading-correct:4",
                    "grading-incorrect:-1", "grading-unanswered:0",
                ]) + '</tags></question>')
        result = ET.fromstring(apply_markdown_grading([node], markdown)[0])
        self.assertEqual(result.findtext("defaultgrade"), "4.0000000")
        self.assertEqual(result.findall("answer")[1].get("fraction"), "-25.0000000")
        self.assertIn("review:required", [item.text for item in result.findall("tags/tag/text")])
        incomplete = markdown.replace(", unanswered 0", "")
        result = ET.fromstring(apply_markdown_grading([node], incomplete)[0])
        self.assertIn("grading:unsupported", [item.text for item in result.findall("tags/tag/text")])

    def test_markdown_policy_routes_and_marks_unsupported_cases(self):
        markdown = (
            "# Profile\n## Scoped marking schemes\n"
            "### Scheme 1: Physics — SECTION 2\n- Questions: 5-9\n- Origin: `paper`\n"
            "- Marking scheme: Full Marks : +4 ONLY if (all) the correct option(s) is(are) chosen; "
            "Partial Marks : +3 If all the four options are correct but ONLY three options are chosen; "
            "Partial Marks : +2 If three or more options are correct but ONLY two options are chosen, both of which are correct; "
            "Partial Marks : +1 If two or more options are correct but ONLY one option is chosen and it is a correct option; "
            "Zero Marks : 0 If none of the options is chosen (i.e. the question is unanswered); "
            "Negative Marks : -1 in all other cases.\n"
            "### Scheme 2: All — Unclear\n- Questions: all\n- Origin: `default`\n"
            "- Marking scheme: correct +4, incorrect -1, unanswered 0\n"
        )
        tags = [
            "standard:jee-advanced", "grading-policy:policy-1", "grading-mode:conditional-multiple-choice",
            "grading-correct:4", "grading-incorrect:-1", "grading-unanswered:0",
            "grading-partial-per-correct:1", "grading-mode-extra:keep",
        ]
        def node(values):
            return ('<question type="multichoice"><single>false</single>'
                    '<answer fraction="50"><text>A</text></answer>'
                    '<answer fraction="0"><text>B</text></answer>'
                    '<answer fraction="50"><text>C</text></answer>'
                    '<answer fraction="0"><text>D</text></answer><tags>'
                    + "".join(f"<tag><text>{tag}</text></tag>" for tag in values)
                    + '</tags></question>')
        result = ET.fromstring(apply_markdown_grading([node(tags)], markdown)[0])
        self.assertEqual(result.get("type"), "bsconditional")
        self.assertEqual(result.findtext("defaultgrade"), "4.0000000")
        self.assertEqual(result.findtext("partialfraction"), "0.2500000")
        self.assertEqual(result.findtext("wrongfraction"), "-0.2500000")
        self.assertEqual(result.findtext("exactonly"), "0")
        self.assertIsNone(result.find("idnumber"))
        self.assertEqual([item.text for item in result.findall("tags/tag/text")], [
            "standard:jee-advanced", "grading-policy:policy-1", "grading-mode-extra:keep", "review:required",
        ])
        for bad in [
            [tag for tag in tags if not tag.startswith("grading-partial-per-correct:")],
            [tag.replace("policy-1", "policy-2") for tag in tags],
            [tag.replace("grading-incorrect:-1", "grading-incorrect:-2") for tag in tags],
            ["grading:unsupported"],
        ]:
            question = ET.fromstring(apply_markdown_grading([node(bad)], markdown)[0])
            self.assertEqual(question.get("type"), "multichoice")
            self.assertIn("grading:unsupported", [item.text for item in question.findall("tags/tag/text")])
            self.assertIn("review:required", [item.text for item in question.findall("tags/tag/text")])
            self.assertFalse(any(
                item.text.startswith(("grading-mode:", "grading-correct:", "grading-incorrect:",
                                      "grading-unanswered:", "grading-partial-per-correct:"))
                for item in question.findall("tags/tag/text")
            ))
        conflict = [tag.replace("grading-incorrect:-1", "grading-incorrect:0") for tag in tags]
        questions = [ET.fromstring(item) for item in apply_markdown_grading([node(tags), node(conflict)], markdown)]
        self.assertTrue(all(q.get("type") == "multichoice" for q in questions))
        self.assertTrue(all("grading:unsupported" in [tag.text for tag in q.findall("tags/tag/text")]
                            for q in questions))
        ambiguous = markdown.replace(
            "If all the four options are correct but ONLY three options are chosen",
            "for any three options",
        )
        question = ET.fromstring(apply_markdown_grading([node(tags)], ambiguous)[0])
        self.assertEqual(question.get("type"), "multichoice")
        self.assertIn("grading:unsupported", [tag.text for tag in question.findall("tags/tag/text")])
        four_option_rule = markdown.replace("Negative Marks : -1", "Negative Marks : -2")
        two_mark_penalty = [tag.replace("grading-incorrect:-1", "grading-incorrect:-2") for tag in tags]
        question = ET.fromstring(apply_markdown_grading([node(two_mark_penalty)], four_option_rule)[0])
        self.assertEqual(question.get("type"), "bsconditional")
        self.assertEqual(question.findtext("wrongfraction"), "-0.5000000")
        three_options = node(tags).replace('<answer fraction="0"><text>D</text></answer>', "")
        question = ET.fromstring(apply_markdown_grading([three_options], markdown)[0])
        self.assertIn("grading:unsupported", [tag.text for tag in question.findall("tags/tag/text")])

    def test_markdown_numerical_and_unsupported_special_rules(self):
        markdown = (
            "## Scoped marking schemes\n### Scheme 1: All — Section 3\n"
            "- Origin: `paper`\n"
            "- Marking scheme: Full Marks : +4 for the correct numerical value; "
            "Zero Marks : 0 in all other cases.\n"
        )
        tags = ["grading-policy:policy-1", "grading-mode:numerical",
                "grading-correct:4", "grading-incorrect:0", "grading-unanswered:0"]
        node = ('<question type="numerical"><answer fraction="100"><text>42</text>'
                '<tolerance>0</tolerance></answer><tags>'
                + "".join(f"<tag><text>{tag}</text></tag>" for tag in tags)
                + '</tags></question>')
        result = ET.fromstring(apply_markdown_grading([node], markdown)[0])
        self.assertEqual(result.get("type"), "numerical")
        self.assertEqual(result.findtext("defaultgrade"), "4.0000000")
        self.assertIn("review:required", [item.text for item in result.findall("tags/tag/text")])
        for extra in (" Alternative answers are accepted.", " A matrix rule applies."):
            result = ET.fromstring(apply_markdown_grading([node], markdown.replace(
                "in all other cases.", "in all other cases." + extra))[0])
            self.assertIn("grading:unsupported", [item.text for item in result.findall("tags/tag/text")])

    def test_markdown_bonus_requires_explicit_blank_award(self):
        markdown = (
            "## Scoped marking schemes\n### Scheme 1: All — Question 1\n"
            "- Origin: `paper`\n- Marking scheme: +4 marks for all candidates, including blank responses.\n"
        )
        tags = ["grading-policy:policy-1", "grading-mode:bonus-all", "grading-correct:4",
                "grading-incorrect:4", "grading-unanswered:4"]
        node = ('<question type="numerical"><answer fraction="100"><text>42</text>'
                '<tolerance>0</tolerance></answer><tags>'
                + "".join(f"<tag><text>{tag}</text></tag>" for tag in tags)
                + '</tags></question>')
        result = ET.fromstring(apply_markdown_grading([node], markdown)[0])
        self.assertEqual(result.get("type"), "bsbonusnum")
        unclear = markdown.replace(", including blank responses", "")
        result = ET.fromstring(apply_markdown_grading([node], unclear)[0])
        self.assertEqual(result.get("type"), "numerical")
        self.assertIn("grading:unsupported", [item.text for item in result.findall("tags/tag/text")])

    def test_nonstandard_fraction_and_excess_partial_credit_fail_closed(self):
        self.data["sections"]["single"]["incorrect"] = -0.74
        with self.assertRaisesRegex(ValueError, "not supported by Moodle XML"):
            self.profile()
        self.data["sections"]["single"]["incorrect"] = -0.5
        self.data["sections"]["multi"].update({
            "mode": "conditional-multiple-choice", "correct": 2,
            "incorrect": -0.5, "partial-per-correct": 1.5,
        })
        self.data["questions"]["2"]["correct-options"] = [1, 2, 3]
        with self.assertRaisesRegex(ValueError, "partial credit must not exceed"):
            self.profile()

    def test_conditional_full_mark_for_either_of_two_correct_options(self):
        self.data["sections"]["multi"].update({
            "mode": "conditional-multiple-choice", "correct": 4,
            "incorrect": -2, "partial-per-correct": 4,
        })
        question = ET.fromstring(apply_extraction_grading([self.choice("2")], self.profile())[0])
        self.assertEqual(question.findtext("partialfraction"), "1.0000000")
        self.assertEqual(question.findtext("wrongfraction"), "-0.5000000")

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
