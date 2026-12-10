import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from academic_content_pipeline import grading_profiles as runner


class GradingProfileTests(unittest.TestCase):
    def test_validate_policy_against_bilingual_ocr(self):
        from academic_content_pipeline.grading_policy import validate_paper

        policy = {"identity": "B Tech", "year": 2025, "sections": [
            {"heading": "Mathematics Section A", "questions": "1-2"},
            {"heading": "Physics Section A", "questions": "3"},
        ]}
        markdown = (
            "| Question Paper Name : | B Tech |\n"
            "| **Creation Date :** | 2025-04-08 |\n"
            "## Mathematics Section A\n"
            "**Question Number :** 1 **Question Id :** 101\n"
            "Question Number : 1 Question Id : 101\n"
            "# Options\nQuestion Number : 2 Question Id : 102\n"
            "Physics Section A\nQuestion Number : 3 Question Id : 103\n"
        )
        validate_paper(policy, markdown)
        for invalid in (
            markdown.replace("Question Number : 1 Question Id : 101", "Question Number : 1 Question Id : 999"),
            markdown.replace("Question Number : 2 Question Id : 102", "Question Number : 2 Question Id : 101"),
            markdown.replace("Question Number : 3", "Question Number : 4"),
        ):
            with self.assertRaises(ValueError):
                validate_paper(policy, invalid)

    def test_discover_year_policy_is_bounded_and_rejects_ambiguous_years(self):
        from academic_content_pipeline.grading_policy import discover_year_policy

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "vault"
            year = root / "jee-main" / "2026"
            paper = year / "shift" / "paper.pdf"
            paper.parent.mkdir(parents=True)
            paper.write_bytes(b"pdf")
            self.assertIsNone(discover_year_policy(paper, root))
            policy = year / "grading-policy.yaml"
            policy.write_text("draft", encoding="utf-8")
            self.assertEqual(discover_year_policy(paper, root), policy)
            self.assertIsNone(discover_year_policy(paper, paper.parent))
            with self.assertRaisesRegex(ValueError, "outside"):
                discover_year_policy(paper, root / "other")
            nested = year / "2025" / "paper.pdf"
            nested.parent.mkdir()
            nested.write_bytes(b"pdf")
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                discover_year_policy(nested, root)
            policy.unlink()
            policy.symlink_to(root / "outside.yaml")
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                discover_year_policy(paper, root)

    def test_standalone_discovers_policy_per_year(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            output.mkdir()
            for year in ("2025", "2026"):
                paper_dir = source / year / "shift"
                paper_dir.mkdir(parents=True)
                (paper_dir / "paper.pdf").write_bytes(b"pdf")
            policy = source / "2026" / "grading-policy.yaml"
            policy.write_text("draft", encoding="utf-8")
            stdout = StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(runner.main([
                    "--source-root", str(source), "--ocr-root", str(output),
                    "--discover-grading-policy", "--dry-run",
                ]), 0)
            self.assertIn(f"grading policy: {policy}", stdout.getvalue())
            self.assertIn("grading policy: none", stdout.getvalue())

    def test_policy_matches_unsigned_wrong_marks_and_flags_conflicts(self):
        from academic_content_pipeline.grading_policy import resolve_policy

        policy = {"sections": [
            {"subject": "Math", "section": "A", "questions": "1-2",
             "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0}},
            {"subject": "Math", "section": "B", "questions": "3-4",
             "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0}},
        ]}
        profile = {"scheme_status": "found", "schemes": [
            {"subject": "All", "section": "All", "question_ranges": ["1-4"],
             "scheme": "correct 4, incorrect -1",
             "evidence": ["correct 4, incorrect -1"]},
            {"subject": "Math", "section": "B", "question_ranges": ["4"],
             "scheme": "correct 5", "evidence": ["correct 5"]},
        ]}
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual([entry["question_ranges"] for entry in resolved], [["1-2"], ["3"], ["4"]])
        self.assertEqual([entry["origin"] for entry in resolved], ["policy", "policy", "policy"])
        self.assertIn("correct +4", resolved[2]["scheme"])
        self.assertIn("conflicts", resolved[2]["conflicts"][0])
        self.assertEqual(resolved[0]["field_sources"]["correct"], ["policy", "paper"])
        self.assertEqual(resolved[0]["field_sources"]["unanswered"], ["policy"])
        profile["schemes"][0]["evidence"] = ["correct 4, Wrong Marks : 1"]
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual(resolved[0]["field_sources"]["incorrect"], ["policy", "paper"])
        self.assertFalse(resolved[0]["conflicts"])
        profile["schemes"][0]["scheme"] = "Correct Marks : 4 Wrong Marks : 1"
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual(resolved[0]["field_sources"]["incorrect"], ["policy", "paper"])
        self.assertFalse(resolved[0]["conflicts"])
        profile["schemes"][0]["scheme"] = "Single-choice options: correct 4, incorrect -1"
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual(resolved[0]["field_sources"]["incorrect"], ["policy", "paper"])
        self.assertFalse(resolved[0]["conflicts"])
        for evidence in ("correct 4, Wrong Marks : 2", "correct 4, Wrong Marks : +1",
                         "correct 4, wrong 1"):
            profile["schemes"][0]["evidence"] = [evidence]
            ambiguous = resolve_policy(profile, policy)["schemes"]
            self.assertTrue(all(entry["origin"] == "policy" and entry["conflicts"] for entry in ambiguous))
        profile["schemes"][0]["scheme"] = "partial credit for any correct option"
        self.assertTrue(all(entry["origin"] == "unknown"
                            for entry in resolve_policy(profile, policy)["schemes"]))

    def test_complete_matching_ai_rule_retains_paper_provenance(self):
        from academic_content_pipeline.grading_policy import resolve_policy

        policy = {"sections": [{"subject": "Math", "section": "A", "questions": "1-2",
                                "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0}}]}
        profile = {"scheme_status": "found", "schemes": [
            {"subject": "All", "section": "All", "question_ranges": ["1-2"],
             "scheme": "correct 4, incorrect -1, unanswered 0",
             "evidence": ["correct 4, incorrect -1, unanswered 0"]},
        ]}
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual([entry["origin"] for entry in resolved], ["paper-policy"])
        self.assertEqual(resolved[0]["question_ranges"], ["1-2"])
        prompt = runner.render_extraction_profile_prompt(runner.render_profile_markdown(
            {**profile, "schemes": resolved}
        ))
        self.assertIn("- Moodle defaultgrade: 4", prompt)
        self.assertTrue(all(entry["field_sources"]["unanswered"] == ["policy", "paper"] for entry in resolved))

    def test_grouping_preserves_provenance_and_question_exceptions(self):
        from academic_content_pipeline.grading_policy import resolve_policy

        policy = {"sections": [{"subject": "Math", "section": "A", "questions": "1-5",
                                "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0}}]}
        profile = {"scheme_status": "found", "schemes": [
            {"subject": "Math", "section": "A", "question_ranges": ["1-2"],
             "scheme": "correct 4, incorrect -1, unanswered 0",
             "evidence": ["correct 4, incorrect -1, unanswered 0"]},
            {"subject": "Math", "section": "A", "question_ranges": ["4"],
             "scheme": "bonus for all candidates", "evidence": ["bonus for all candidates"]},
        ]}
        resolved = resolve_policy(profile, policy)["schemes"]
        self.assertEqual([entry["question_ranges"] for entry in resolved],
                         [["1-2"], ["3"], ["4"], ["5"]])
        self.assertEqual([entry["origin"] for entry in resolved],
                         ["paper-policy", "policy", "unknown", "policy"])
        self.assertIsNone(resolved[2]["defaultgrade"])

    def test_conflicting_ai_marks_use_policy_and_record_warning(self):
        import yaml

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text(
                "B Tech\nCreation Date : 2026-04-08\n"
                "# Math A\nQuestion Number : 1\ncorrect 5\n", encoding="utf-8",
            )
            policy_path = root / "policy.yaml"
            policy_path.write_text(yaml.safe_dump({
                "schema-version": 1, "exam": "jee-main", "paper": "b-tech", "year": 2026,
                "reviewed": True, "identity": "B Tech",
                "source": {"title": "Bulletin", "url": "https://example.org/bulletin"},
                "sections": [{"subject": "Math", "section": "A", "heading": "Math A",
                              "questions": "1", "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0}}],
            }), encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.return_value = json.dumps({
                "scheme_status": "found", "schemes": [
                    {"subject": "Math", "section": "A", "question_ranges": ["1"],
                     "scheme": "correct 5", "evidence": ["correct 5"]},
                ],
            })
            stderr = StringIO()
            with patch.object(runner, "SingleShotBackend", return_value=backend), redirect_stderr(stderr):
                result = runner.ensure_profile(pdf, work, policy_path=policy_path)
            self.assertIn("correct +4, incorrect -1, unanswered 0", result.read_text())
            self.assertIn("reviewed policy applied", result.read_text())
            self.assertIn("review required", stderr.getvalue())
            metadata = json.loads((work / "grading-profile.meta.json").read_text())
            self.assertTrue(metadata["grading_policy"]["resolution"][0]["conflicts"])

    def test_reviewed_policy_is_scoped_and_invalidates_cached_profile(self):
        import yaml

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text(
                "B Tech\nCreation Date : 2026-04-08\n"
                "# Mathematics Section A\nQuestion Number : 1\nQuestion Number : 2\n",
                encoding="utf-8",
            )
            policy_path = root / "policy.yaml"
            policy = {
                "schema-version": 1, "exam": "jee-main", "paper": "b-tech",
                "year": 2026, "reviewed": True, "identity": "B Tech",
                "source": {"title": "Bulletin", "url": "https://example.org/bulletin"},
                "sections": [{
                    "subject": "Mathematics", "section": "A", "heading": "Mathematics Section A",
                    "questions": "1-2", "scoring": {"correct": 4, "incorrect": -1, "unanswered": 0},
                }],
            }
            policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.return_value = '{"scheme_status":"missing","schemes":[]}'
            with patch.object(runner, "SingleShotBackend", return_value=backend):
                result = runner.ensure_profile(pdf, work, policy_path=policy_path)
                self.assertIn("correct +4, incorrect -1, unanswered 0", result.read_text())
                self.assertIn("Origin: `policy`", result.read_text())
                self.assertIn("- Moodle defaultgrade: 4", result.read_text())
                runner.ensure_profile(pdf, work, policy_path=policy_path)
                with self.assertRaisesRegex(ValueError, "requires its original policy"):
                    runner.ensure_profile(pdf, work)
                policy["sections"][0]["scoring"]["correct"] = 5
                policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Stale grading policy"):
                    runner.ensure_profile(pdf, work, policy_path=policy_path)
                policy["reviewed"] = False
                policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "reviewed"):
                    runner.ensure_profile(pdf, work, policy_path=policy_path, force=True)
                policy["reviewed"] = True
                policy["year"] = 2025
                policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "year"):
                    runner.ensure_profile(pdf, work, policy_path=policy_path, force=True)
                self.assertEqual(backend.generate.call_count, 1)

    def test_dry_run_lists_profile_outputs_without_generating_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            (source / "nested").mkdir()
            (source / "nested" / "paper.pdf").write_bytes(b"pdf")
            stdout = StringIO()

            with patch.object(runner, "SingleShotBackend") as backend, redirect_stdout(stdout):
                result = runner.main([
                    "--source-root", str(source), "--ocr-root", str(output), "--dry-run",
                ])

            self.assertEqual(result, 0)
            self.assertIn("Would process 1 PDF(s)", stdout.getvalue())
            expected_profile = output / "nested" / "paper" / "grading-profile.md"
            self.assertIn(str(expected_profile), stdout.getvalue())
            backend.assert_not_called()
            self.assertEqual(list(output.iterdir()), [])

    def test_extraction_prompt_keeps_scoring_but_omits_provenance_and_evidence(self):
        markdown = (
            "# Grading scheme profile\n\n"
            "- Source PDF SHA-256: `source-hash`\n"
            "- OCR Markdown SHA-256: `ocr-hash`\n"
            "- AI model: `profile-model`\n"
            "- Scheme status: `found`\n"
            "- Review status: `unreviewed`\n"
            "- AI response JSON repaired: `false`\n"
            "- Manual corrections: Applied to this Markdown profile.\n\n"
            "## Scoped marking schemes\n\n"
            "### Scheme 1: Mathematics — Category-I\n"
            "- Questions: 1-60\n"
            "- Origin: `paper`\n"
            "- Marking scheme: +1 correct, -1/3 incorrect.\n"
            "- Evidence:\n"
            "  > Category-I carries one mark each.\n"
        )

        prompt = runner.render_extraction_profile_prompt(markdown)

        self.assertIn("- Questions: 1-60", prompt)
        self.assertIn("- Marking scheme: +1 correct, -1/3 incorrect.", prompt)
        self.assertNotIn("SHA-256", prompt)
        self.assertNotIn("Scheme status", prompt)
        self.assertNotIn("Review status", prompt)
        self.assertNotIn("profile-model", prompt)
        self.assertNotIn("JSON repaired", prompt)
        self.assertNotIn("Manual corrections", prompt)
        self.assertNotIn("Evidence", prompt)

    def test_scoped_question_exception_survives_profile_generation(self):
        source = "Section 2: +4 for correct answers. Q12: all candidates receive +4."
        response = json.dumps({
            "scheme_status": "found",
            "schemes": [
                {"subject": "Physics", "section": "Section 2", "question_ranges": ["7-12"],
                 "scheme": "+4 for correct answers", "evidence": ["Section 2: +4 for correct answers."]},
                {"subject": "Physics", "section": "Section 2", "question_ranges": ["12"],
                 "scheme": "Q12 overrides section rule: all candidates receive +4",
                 "evidence": ["Q12: all candidates receive +4."]},
            ],
        })
        profile = runner.build_profile(response, None, source)
        prompt = runner.render_extraction_profile_prompt(runner.render_profile_markdown(profile))
        self.assertIn("- Questions: 7-12", prompt)
        self.assertIn("- Questions: 12", prompt)
        self.assertIn("Q12 overrides section rule: all candidates receive +4", prompt)

    def test_runner_continues_after_exhausted_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            for name in ("bad", "good"):
                (source / f"{name}.pdf").write_bytes(b"pdf")
                markdown_dir = output / name / "markdown"
                markdown_dir.mkdir(parents=True)
                (markdown_dir / f"{name}.md").write_text("OCR", encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.side_effect = [
                "invalid first", "invalid second", "invalid third", "invalid fourth",
                '{"scheme_status":"missing","schemes":[]}',
            ]
            errors = StringIO()
            with patch.object(runner, "SingleShotBackend", return_value=backend), redirect_stderr(errors):
                result = runner.main([
                    "--source-root", str(source), "--ocr-root", str(output),
                ])
            self.assertEqual(result, 1)
            self.assertEqual(backend.generate.call_count, 5)
            self.assertFalse((output / "bad" / "grading-profile.md").exists())
            self.assertTrue((output / "good" / "grading-profile.md").exists())
            self.assertEqual((output / "bad" / "grading-response.txt").read_text(), "invalid fourth")
            self.assertIn("Retrying (3/3)", errors.getvalue())
            self.assertIn("1 succeeded/reused, 1 failed", errors.getvalue())

    def test_valid_fourth_response_saves_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text("OCR", encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.side_effect = [
                "invalid", "invalid", "invalid",
                '{"scheme_status":"missing","schemes":[]}',
            ]
            with patch.object(runner, "SingleShotBackend", return_value=backend), redirect_stderr(StringIO()):
                path = runner.ensure_profile(pdf, work)
            self.assertTrue(path.is_file())
            self.assertTrue((work / "grading-profile.meta.json").is_file())
            self.assertNotIn("SHA-256", path.read_text())
            self.assertEqual(backend.generate.call_count, 4)

    def test_standalone_default_scheme_can_be_overridden(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            (source / "paper.pdf").write_bytes(b"pdf")
            work = output / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text("No scheme.", encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.return_value = '{"scheme_status":"missing","schemes":[]}'
            args = ["--source-root", str(source), "--ocr-root", str(output)]
            with patch.object(runner, "SingleShotBackend", return_value=backend):
                runner.main(args)
                self.assertIn(
                    "- Marking scheme: correct +1, incorrect 0, unanswered 0",
                    (work / "grading-profile.md").read_text(),
                )
                runner.main(args + ["--force", "--default-scheme", "correct +4, incorrect -1, unanswered 0"])
                self.assertIn(
                    "- Marking scheme: correct +4, incorrect -1, unanswered 0",
                    (work / "grading-profile.md").read_text(),
                )

    def test_ensure_reuses_profiles_and_rejects_stale_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            markdown = work / "markdown" / "paper.md"
            markdown.write_text("No marking instructions.", encoding="utf-8")
            backend = Mock(client=object(), model_name="profile-model")
            backend.generate.return_value = json.dumps({"scheme_status": "missing", "schemes": []})
            with patch.object(runner, "SingleShotBackend", return_value=backend) as factory:
                path = runner.ensure_profile(
                    pdf, work, default_scheme="+1/-1/3", model_name="profile-model",
                )
                original = path.read_text()
                self.assertEqual(runner.ensure_profile(pdf, work), path)
                self.assertEqual(factory.call_count, 1)
                runner.ensure_profile(
                    pdf, work, default_scheme="+2/-2/3", force=True,
                )
                self.assertEqual(factory.call_count, 2)
                self.assertNotEqual(path.read_text(), original)
                metadata = json.loads((work / "grading-profile.meta.json").read_text())
                self.assertEqual(metadata["source_pdf_sha256"], runner.sha256(pdf))
                self.assertEqual(
                    metadata["ocr_markdown_sha256"], runner.sha256(markdown),
                )
                self.assertNotIn("OCR Markdown SHA-256", path.read_text())
                markdown.write_text("Changed OCR.", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Stale or invalid"):
                    runner.ensure_profile(pdf, work)
                self.assertEqual(factory.call_count, 2)

    def test_legacy_profile_metadata_moves_to_sidecar_on_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            markdown_path = work / "markdown" / "paper.md"
            markdown_path.write_text("OCR", encoding="utf-8")
            source_hash = runner.sha256(pdf)
            ocr_hash = runner.sha256(markdown_path)
            profile_path = work / "grading-profile.md"
            profile_path.write_text(
                "# Grading scheme profile\n\n"
                f"- Source PDF SHA-256: `{source_hash}`\n"
                f"- OCR Markdown SHA-256: `{ocr_hash}`\n"
                "- AI model: `legacy-model`\n"
                "- Scheme status: `found`\n"
                "- Review status: `unreviewed`\n"
                "- AI response JSON repaired: `false`\n"
                "- Manual corrections: Applied to this Markdown profile.\n\n"
                "## Scoped marking schemes\n\n"
                "### Scheme 1: Physics — Category 1\n"
                "- Questions: 1-10\n"
                "- Origin: `paper`\n"
                "- Marking scheme: +1 correct, -0.25 incorrect.\n"
                "- Evidence:\n"
                "  > Correct answer +1, incorrect answer -0.25.\n",
                encoding="utf-8",
            )

            runner.ensure_profile(pdf, work)

            metadata = json.loads((work / "grading-profile.meta.json").read_text())
            cleaned_profile = profile_path.read_text(encoding="utf-8")
            self.assertEqual(metadata["source_pdf_sha256"], source_hash)
            self.assertEqual(metadata["ocr_markdown_sha256"], ocr_hash)
            self.assertEqual(metadata["ai_model"], "legacy-model")
            self.assertEqual(
                metadata["manual_corrections"],
                "Applied to this Markdown profile.",
            )
            self.assertNotIn("SHA-256", cleaned_profile)
            self.assertNotIn("Review status", cleaned_profile)
            self.assertNotIn("Manual corrections", cleaned_profile)
            self.assertIn("- Marking scheme: +1 correct, -0.25 incorrect.", cleaned_profile)

    def test_failed_forced_generation_preserves_previous_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = root / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text("OCR", encoding="utf-8")
            profile_path = work / "grading-profile.md"
            profile_path.write_text("previous profile", encoding="utf-8")
            backend = Mock(client=object(), model_name="test")
            backend.generate.return_value = "invalid"
            with patch.object(runner, "SingleShotBackend", return_value=backend):
                with self.assertRaisesRegex(ValueError, "Raw response saved"):
                    runner.ensure_profile(pdf, work, force=True)
            self.assertEqual(profile_path.read_text(), "previous profile")
            backend.close.assert_called_once()

    def test_missing_scheme_needs_explicit_default(self):
        with self.assertRaisesRegex(ValueError, "supply --default-scheme"):
            runner.build_profile(
                '{"scheme_status":"missing","schemes":[]}', None, "OCR",
            )

    def test_builds_scoped_ranges_without_expanding_per_question(self):
        markdown = (
            "Category-1 Q1-30 and Q41-70: Each correct answer earns 1 mark; "
            "incorrect answers lose 1/4 mark.\n"
            "Category-2 Q31-35: Correct +2, incorrect -1/2."
        )
        response = json.dumps({
            "scheme_status": "found",
            "schemes": [
                {
                    "subject": "Physics",
                    "section": "Category-1",
                    "question_ranges": ["1-30", "41-70"],
                    "scheme": "+1 correct, -1/4 incorrect",
                    "evidence": ["Each correct answer earns 1 mark; incorrect answers lose 1/4 mark."],
                },
                {
                    "subject": "Physics",
                    "section": "Category-2",
                    "question_ranges": ["31-35"],
                    "scheme": "+2 correct, -1/2 incorrect",
                    "evidence": ["Correct +2, incorrect -1/2."],
                },
            ],
        })
        profile = runner.build_profile(response, "+4/-1", markdown)
        self.assertEqual(len(profile["schemes"]), 2)
        self.assertEqual(profile["schemes"][0]["question_ranges"], ["1-30", "41-70"])
        self.assertEqual(profile["schemes"][0]["origin"], "paper")
        self.assertEqual(profile["schemes"][1]["question_ranges"], ["31-35"])

    def test_missing_paper_scheme_applies_default_once_to_all(self):
        response = json.dumps({"scheme_status": "missing", "schemes": []})
        profile = runner.build_profile(response, "+4/-1; unanswered 0", "Q1 Q2")
        self.assertEqual(profile["schemes"], [{
            "subject": "All",
            "section": "All questions",
            "question_ranges": ["all"],
            "scheme": "+4/-1; unanswered 0",
            "origin": "default",
            "evidence": None,
        }])

    def test_unknown_range_does_not_inherit_default(self):
        response = json.dumps({
            "scheme_status": "found",
            "schemes": [
                {
                    "subject": "Physics",
                    "section": "Category 1",
                    "question_ranges": ["1-20"],
                    "scheme": "+1/-0.25",
                    "evidence": ["Correct answer +1, incorrect answer -0.25."],
                },
                {
                    "subject": "Physics",
                    "section": "Category 2",
                    "question_ranges": ["21-25"],
                    "scheme": None,
                    "evidence": None,
                },
            ],
        })
        profile = runner.build_profile(
            response, "+4/-1", "Correct answer +1, incorrect answer -0.25."
        )
        self.assertEqual(profile["schemes"][1]["origin"], "unknown")
        self.assertIsNone(profile["schemes"][1]["scheme"])

    def test_uncertain_without_scopes_creates_unknown_all_scope(self):
        response = json.dumps({"scheme_status": "uncertain", "schemes": []})
        profile = runner.build_profile(response, "+4/-1", "Q1")
        self.assertEqual(profile["schemes"][0]["origin"], "unknown")
        self.assertIsNone(profile["schemes"][0]["scheme"])
        self.assertEqual(profile["schemes"][0]["question_ranges"], ["all"])

    def test_rejects_bad_ranges_duplicate_scopes_and_invented_evidence(self):
        entry = {
            "subject": "Physics",
            "section": "Category 1",
            "question_ranges": ["30-1"],
            "scheme": "+1/-0.25",
            "evidence": ["Correct answer +1, incorrect answer -0.25."],
        }
        response = json.dumps({"scheme_status": "found", "schemes": [entry]})
        with self.assertRaisesRegex(ValueError, "Invalid question range"):
            runner.build_profile(response, "+4/-1", "Correct answer +1, incorrect answer -0.25.")

        entry["question_ranges"] = ["1-30"]
        response = json.dumps({"scheme_status": "found", "schemes": [entry, entry]})
        with self.assertRaisesRegex(ValueError, "Duplicate scheme scope"):
            runner.build_profile(response, "+4/-1", "Correct answer +1, incorrect answer -0.25.")

        entry["question_ranges"] = ["1-30"]
        entry["evidence"] = ["Invented marks."]
        response = json.dumps({"scheme_status": "found", "schemes": [entry]})
        with self.assertRaisesRegex(ValueError, "not found in the OCR text"):
            runner.build_profile(response, "+4/-1", "Different source text.")

    def test_repairs_literal_latex_backslashes_in_invalid_json(self):
        markdown = r"marks \(= 2 \times a \div b\)"
        response = r'''{"scheme_status":"found","schemes":[{"subject":"All","section":"Category 3","question_ranges":["1-4"],"scheme":"2 \times a \div b","evidence":["marks \(= 2 \times a \div b\)"]}]}'''
        profile = runner.build_profile(response, "+4/-1", markdown)
        self.assertTrue(profile["response_json_repaired"])
        self.assertEqual(profile["schemes"][0]["evidence"], [markdown])
        self.assertEqual(profile["schemes"][0]["scheme"], r"2 \times a \div b")

    def test_evidence_matching_ignores_formatting_and_category_hyphen_spacing(self):
        markdown = (
            "# Category -1 (Q. 1 to 30)\n\n"
            "(Carry 1 mark each. Only one option is correct. Negative mark: -¼)"
        )
        response = json.dumps({
            "scheme_status": "found",
            "schemes": [{
                "subject": "Physics",
                "section": "Category-1",
                "question_ranges": ["1-30"],
                "scheme": "single choice, +1 / -1/4",
                "evidence": [
                    "Category-1 (Q. 1 to 30)",
                    "(Carry 1 mark each. Only one option is correct. Negative mark: -1/4)",
                ],
            }],
        })
        profile = runner.build_profile(response, "+4/-1", markdown)
        self.assertEqual(profile["schemes"][0]["origin"], "paper")

    def test_rejects_broad_or_oversized_evidence(self):
        long_excerpt = "A" * 401
        response = json.dumps({
            "scheme_status": "found",
            "schemes": [{
                "subject": "Physics",
                "section": "Category 1",
                "question_ranges": ["1-30"],
                "scheme": "+1/-0.25",
                "evidence": [long_excerpt],
            }],
        })
        with self.assertRaisesRegex(ValueError, "exceeds 400 characters"):
            runner.build_profile(response, "+4/-1", long_excerpt)

        response_data = json.loads(response)
        response_data["schemes"][0]["evidence"] = long_excerpt
        with self.assertRaisesRegex(ValueError, "nonempty list of excerpts"):
            runner.build_profile(json.dumps(response_data), "+4/-1", long_excerpt)

    def test_script_saves_grouped_markdown_and_raw_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "pdfs"
            ocr = root / "ocr"
            pdf = source / "exam" / "paper.pdf"
            pdf.parent.mkdir(parents=True)
            pdf.write_bytes(b"pdf")
            work = ocr / "exam" / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text(
                "Category 1 Q1-2: correct +1, incorrect -0.25.", encoding="utf-8"
            )
            response = json.dumps({
                "scheme_status": "found",
                "schemes": [{
                    "subject": "Physics",
                    "section": "Category 1",
                    "question_ranges": ["1-2"],
                    "scheme": "+1/-0.25",
                    "evidence": ["Category 1 Q1-2: correct +1, incorrect -0.25."],
                }],
            })
            backend = Mock(client=object(), model_name="test-model")
            backend.generate.return_value = response
            with patch.object(runner, "SingleShotBackend", return_value=backend):
                self.assertEqual(runner.main([
                    "--source-root", str(source), "--ocr-root", str(ocr),
                    "--default-scheme", "+4/-1, unanswered 0",
                ]), 0)
            profile_path = work / "grading-profile.md"
            self.assertEqual((work / "grading-response.txt").read_text(), response)
            profile_text = profile_path.read_text()
            self.assertIn("### Scheme 1: Physics — Category 1", profile_text)
            self.assertIn("- Questions: 1-2", profile_text)
            self.assertIn("- Marking scheme: +1/-0.25", profile_text)
            self.assertNotIn("correct-options", profile_text)
            self.assertIn("question_ranges", backend.generate.call_args.kwargs["system_instruction"])
            self.assertIn("shortest\nverbatim OCR excerpts", backend.generate.call_args.kwargs["system_instruction"])
            self.assertIn("Never paste an entire instruction section", backend.generate.call_args.kwargs["system_instruction"])
            backend.close.assert_called_once()
            with self.assertRaises(FileExistsError):
                runner.create_profile(pdf, source, ocr, "+4/-1", backend)

    def test_invalid_response_is_saved_without_creating_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, ocr = root / "pdfs", root / "ocr"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = ocr / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text("Q1", encoding="utf-8")
            backend = Mock(model_name="test-model")
            backend.generate.return_value = "not json"
            with self.assertRaisesRegex(ValueError, "Raw response saved"):
                runner.create_profile(pdf, source, ocr, "+4/-1", backend)
            self.assertEqual((work / "grading-response.txt").read_text(), "not json")
            self.assertFalse((work / "grading-profile.md").exists())
            self.assertEqual(backend.generate.call_count, 4)

    def test_missing_ocr_error_explains_mirrored_output_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, ocr = root / "pdfs", root / "ocr"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"pdf")
            with self.assertRaisesRegex(FileNotFoundError, "mirrored output root"):
                runner.create_profile(pdf, source, ocr, "+4/-1", Mock())

    def test_invalid_evidence_is_retried_with_validation_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, ocr = root / "pdfs", root / "ocr"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = ocr / "paper"
            (work / "markdown").mkdir(parents=True)
            markdown = "Each question carries **4** marks. Incorrect response: -1.\n1. ...\n2. ..."
            (work / "markdown" / "paper.md").write_text(markdown, encoding="utf-8")
            invalid = json.dumps({
                "scheme_status": "found",
                "schemes": [{
                    "subject": "All",
                    "section": "All questions",
                    "question_ranges": ["all"],
                    "scheme": "+4/-1",
                    "evidence": ["Each question carries +9 marks."],
                }],
            })
            valid = json.dumps({
                "scheme_status": "found",
                "schemes": [{
                    "subject": "All",
                    "section": "All questions",
                    "question_ranges": ["all"],
                    "scheme": "+4/-1",
                    "evidence": ["Each question carries **4** marks. Incorrect response: -1."],
                }],
            })
            backend = Mock(model_name="test-model")
            backend.generate.side_effect = [invalid, valid]
            stderr = StringIO()
            with redirect_stderr(stderr):
                path = runner.create_profile(pdf, source, ocr, "+1/0", backend)
            self.assertEqual(backend.generate.call_count, 2)
            self.assertIn("not found in the OCR text", backend.generate.call_args.kwargs["system_instruction"])
            self.assertIn(markdown, backend.generate.call_args.kwargs["contents"])
            self.assertIn(invalid, backend.generate.call_args.kwargs["contents"])
            self.assertIn("Retrying (1/3)", stderr.getvalue())
            self.assertEqual((work / "grading-response.txt").read_text(), valid)
            self.assertTrue(path.exists())

    def test_unknown_scopes_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, ocr = root / "pdfs", root / "ocr"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"pdf")
            work = ocr / "paper"
            (work / "markdown").mkdir(parents=True)
            (work / "markdown" / "paper.md").write_text("Q1", encoding="utf-8")
            backend = Mock(model_name="test-model")
            backend.generate.return_value = json.dumps({
                "scheme_status": "uncertain",
                "schemes": [{
                    "subject": "Unspecified",
                    "section": "Section 1",
                    "question_ranges": ["1-10"],
                    "scheme": None,
                    "evidence": None,
                }],
            })
            stderr = StringIO()
            with redirect_stderr(stderr):
                runner.create_profile(pdf, source, ocr, "+4/-1", backend)
            self.assertIn("1 scope(s) with unknown marking rules", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
