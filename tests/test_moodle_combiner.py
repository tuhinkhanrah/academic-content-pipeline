import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from academic_content_pipeline.moodle_combiner import (
    OWNER,
    combined_name_for_directory,
    rebuild_combined_xml,
)
from academic_content_pipeline.unified_pipeline import main as pipeline_main

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_path_mirrored_extraction as extraction
import run_path_mirrored_paper_generation as papers
import run_path_mirrored_question_generation as questions


def question_xml(category, name):
    return (
        f'<quiz><question type="category"><category><text>{category}</text></category></question>'
        f'<question type="multichoice"><name><text>{name}</text></name>'
        '<questiontext><text><![CDATA[<p>A &amp; B</p>]]></text></questiontext>'
        '</question></quiz>'
    )


def combined_path(directory):
    return directory / combined_name_for_directory(directory)


class MoodleCombinerTests(unittest.TestCase):
    def test_formats_compact_sources_and_rebuilds_legacy_owned_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "questions.xml"
            original = (
                '<quiz><question type="category"><category><text>Bank</text></category>'
                '</question><question type="bsconditional"><questiontext><text>'
                '<![CDATA[\n<p>A &amp; B</p>\n]]></text>'
                '<file name="image.png" encoding="base64"> YWJj\nZA== </file>'
                '</questiontext><partialfraction>0.2500000</partialfraction>'
                '<wrongfraction>-0.2500000</wrongfraction><exactonly>0</exactonly>'
                '</question></quiz>'
            )
            source.write_text(original, encoding="utf-8")
            destination = combined_path(root)
            destination.write_text(
                f'<?xml version="1.0" encoding="UTF-8"?>\n<quiz>\n<!-- {OWNER} -->\n</quiz>\n',
                encoding="utf-8",
            )

            rebuild_combined_xml(root)
            result = destination.read_text(encoding="utf-8")
            self.assertIn('  </question>\n  <question type="bsconditional">', result)
            self.assertIn(
                "    <partialfraction>0.2500000</partialfraction>\n"
                "    <wrongfraction>-0.2500000</wrongfraction>\n"
                "    <exactonly>0</exactonly>\n  </question>",
                result,
            )
            self.assertIn("<![CDATA[\n<p>A &amp; B</p>\n]]>", result)
            quiz = ET.fromstring(result)
            self.assertEqual(quiz[0].findtext("category/text"), "Bank")
            self.assertEqual(quiz[1].findtext("questiontext/file"), " YWJj\nZA== ")
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            rebuild_combined_xml(root)
            self.assertEqual(destination.read_text(encoding="utf-8"), result)

    def test_selected_rebuild_excludes_other_languages_and_leaves_other_branches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected_dir = root / "selected"
            other_dir = root / "other"
            selected_dir.mkdir()
            other_dir.mkdir()
            chosen = selected_dir / "english.xml"
            chosen.write_text(question_xml("english", "Chosen"), encoding="utf-8")
            (selected_dir / "bengali.xml").write_text(question_xml("bengali", "Other language"), encoding="utf-8")
            (other_dir / "old.xml").write_text(question_xml("other", "Other paper"), encoding="utf-8")
            rebuild_combined_xml(root)
            old_combined = combined_path(other_dir).read_bytes()
            rebuild_combined_xml(root, source_paths=[chosen])
            names = [
                q.findtext("name/text") for q in ET.parse(combined_path(root)).getroot()
                if q.get("type") != "category"
            ]
            self.assertEqual(names, ["Chosen"])
            self.assertEqual(combined_path(other_dir).read_bytes(), old_combined)

    def test_combined_filename_uses_containing_directory(self):
        self.assertEqual(
            combined_name_for_directory(Path("2013")),
            "2013_combined_moodle.xml",
        )
        self.assertEqual(
            combined_name_for_directory(Path("English 1E")),
            "english_1e_combined_moodle.xml",
        )

    def test_combines_each_level_preserves_categories_and_ignores_combined_files(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            biology = root / "class11" / "biology"
            physics = root / "class11" / "physics"
            biology.mkdir(parents=True)
            physics.mkdir()
            (biology / "one_english.xml").write_text(question_xml("$module$/top/Bank/one/english", "One"), encoding="utf-8")
            (physics / "two_english_bengali.xml").write_text(question_xml("$module$/top/Bank/two/english_bengali", "Two"), encoding="utf-8")
            (biology / "legacy_combined_moodle.xml").write_text(question_xml("duplicate", "Duplicate"), encoding="utf-8")
            old_combined = biology / "combined_moodle.xml"
            old_combined.write_text(
                f'<?xml version="1.0" encoding="UTF-8"?>\n<quiz>\n<!-- {OWNER} -->\n</quiz>\n',
                encoding="utf-8",
            )
            (biology / "ocr.xml").write_text("<ocr_result/>", encoding="utf-8")
            (biology / "categories.xml").write_text(
                '<quiz><question type="category"/><question type="category"/></quiz>',
                encoding="utf-8",
            )
            hidden = biology / ".checkpoints"
            hidden.mkdir()
            (hidden / "batch.xml").write_text(question_xml("hidden", "Hidden"), encoding="utf-8")

            paths = rebuild_combined_xml(root)
            self.assertEqual(
                set(paths),
                {
                    combined_path(root),
                    combined_path(root / "class11"),
                    combined_path(biology),
                    combined_path(physics),
                },
            )
            self.assertFalse(old_combined.exists())
            quiz = ET.parse(combined_path(root)).getroot()
            self.assertEqual(
                [q.findtext("category/text") for q in quiz if q.get("type") == "category"],
                ["$module$/top/Bank/one/english", "$module$/top/Bank/two/english_bengali"],
            )
            self.assertEqual([q.findtext("name/text") for q in quiz if q.get("type") != "category"], ["One", "Two"])
            self.assertIn(
                "<![CDATA[<p>A &amp; B</p>]]>",
                combined_path(root).read_text(encoding="utf-8"),
            )
            before = {path: path.read_bytes() for path in paths}
            self.assertEqual(set(rebuild_combined_xml(root)), set(paths))
            self.assertEqual(before, {path: path.read_bytes() for path in paths})
            (physics / "two_english_bengali.xml").unlink()
            rebuild_combined_xml(root)
            self.assertEqual(len(ET.parse(combined_path(physics)).getroot()), 0)
            self.assertEqual(
                [
                    q.findtext("name/text")
                    for q in ET.parse(combined_path(root)).getroot()
                    if q.get("type") != "category"
                ],
                ["One"],
            )

    def test_uncategorized_or_unowned_files_fail_before_any_combined_write(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            chapter = root / "chapter"
            chapter.mkdir()
            xml = chapter / "questions.xml"
            xml.write_text(question_xml("$module$/top/Bank/chapter/english", "Q"), encoding="utf-8")
            destination = combined_path(root)
            destination.write_text("<quiz/>", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unrelated combined"):
                rebuild_combined_xml(root)
            self.assertEqual(destination.read_text(encoding="utf-8"), "<quiz/>")
            self.assertFalse(combined_path(chapter).exists())
            destination.unlink()
            xml.write_text('<quiz><question type="multichoice"/></quiz>', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "leading category"):
                rebuild_combined_xml(root)
            self.assertFalse(destination.exists())

    def test_rejects_modified_and_incomplete_checkpoints(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            xml = root / "chapter_english.xml"
            xml.write_text(question_xml("$module$/top/Bank/chapter/english", "Q"), encoding="utf-8")
            checkpoint = xml.with_suffix(".extract.json")
            manifest = {
                "schema_version": 1, "status": "in_progress", "output_file": xml.name,
                "final_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
            }
            checkpoint.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "incomplete or does not match"):
                rebuild_combined_xml(root)
            manifest["status"] = "completed"
            manifest["final_sha256"] = "wrong"
            checkpoint.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "incomplete or does not match"):
                rebuild_combined_xml(root)
            self.assertFalse(combined_path(root).exists())
            checkpoint.unlink()
            manifest = {
                "schema_version": 2, "status": "completed", "items": [
                    {"status": "completed", "output_file": xml.name, "output_sha256": hashlib.sha256(xml.read_bytes()).hexdigest()},
                    {"status": "completed", "output_file": "missing.xml", "output_sha256": "missing"},
                ],
            }
            (root / "exam_batch_generation.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing or changed"):
                rebuild_combined_xml(root)
            self.assertFalse(combined_path(root).exists())
            (root / "exam_batch_generation.json").unlink()
            adaptive = root / "chapter_english_question_types.json"
            adaptive.write_text(json.dumps({
                "status": "in_progress", "files": [xml.name, "missing.xml"],
                "completed_files": [xml.name],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Question-generation checkpoint is incomplete"):
                rebuild_combined_xml(root)
            self.assertFalse(combined_path(root).exists())

    def test_existing_lock_blocks_combination_without_modification(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "chapter.xml").write_text(question_xml("$module$/top/Bank/chapter/english", "Q"), encoding="utf-8")
            lock = root / ".moodle-combiner.lock"
            lock.write_text("another process", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stale lock"):
                rebuild_combined_xml(root)
            self.assertFalse(combined_path(root).exists())
            self.assertEqual(lock.read_text(encoding="utf-8"), "another process")

    def test_all_direct_commands_rebuild_after_success(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.pdf"
            source.write_bytes(b"pdf")
            spec = root / "batch.yaml"
            spec.write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")
            single_spec = root / "single.yaml"
            single_spec.write_text("exam_name: Test\nsubjects: []\n", encoding="utf-8")
            for task, batch_spec in (("extract", False), ("generate-questions", False), ("generate-paper", True), ("generate-papers", True), ("generate-paper", False)):
                output = root / (task + ("-batch" if batch_spec else "-single"))
                argv = [
                    "pipeline", "agent", task, "--source-root", str(root),
                    "--top-category", "Bank", "--output-dir", str(output), "--repair-invalid-xml",
                ]
                argv.extend(["--spec", str(spec if batch_spec else single_spec)] if "paper" in task else ["--input-file", str(source)])

                def write_output(*args, **kwargs):
                    output.mkdir(parents=True, exist_ok=True)
                    path = output / "result.xml"
                    path.write_text(question_xml("$module$/top/Bank/source/english", task), encoding="utf-8")
                    return path

                with self.subTest(task=task), \
                     patch("sys.argv", argv), \
                     patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                     patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                     patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                     patch("academic_content_pipeline.unified_pipeline.SingleShotBackend"), \
                     patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
                     patch("academic_content_pipeline.unified_pipeline.QuestionPaperExtractor") as extractor, \
                     patch("academic_content_pipeline.unified_pipeline.QuestionGenerator") as generator, \
                     patch("academic_content_pipeline.unified_pipeline.PaperGenerator") as paper_generator, \
                     patch("academic_content_pipeline.unified_pipeline.PaperBatchRunner") as batch:
                    extractor.return_value.process_file.side_effect = write_output
                    generator.return_value.process_file.side_effect = write_output
                    paper_generator.return_value.process_spec.side_effect = write_output
                    batch.return_value.run.side_effect = write_output
                    pipeline_main()
                    constructor = extractor if task == "extract" else generator if task == "generate-questions" else paper_generator
                    self.assertTrue(constructor.call_args.kwargs["repair_invalid_xml"])
                    quiz = ET.parse(combined_path(output)).getroot()
                    self.assertEqual(quiz[1].findtext("name/text"), task)

    def test_mirrored_runners_forward_opt_in_repair(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            source.mkdir()
            (source / "chapter.pdf").write_bytes(b"pdf")
            (source / "batch.yaml").write_text(
                "exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8"
            )
            for runner, method in ((extraction, "execute_pdf_command"), (questions, "execute_command"), (papers, "execute_command")):
                output = root / runner.__name__
                captured = []
                with self.subTest(runner=runner.__name__), \
                     contextlib.redirect_stdout(io.StringIO()), \
                     patch.object(runner, method, side_effect=lambda command, path: captured.append(command) or 0):
                    self.assertEqual(runner.main([
                        "--source-root", str(source), "--output-root", str(output),
                        "--repair-invalid-xml",
                    ]), 0)
                    self.assertTrue(captured)
                    self.assertTrue(all("--repair-invalid-xml" in command for command in captured))

    def test_direct_repair_option_rejects_pdf_output_in_both_cli_forms(self):
        for task in ("extract", "generate-questions", "generate-paper", "generate-papers"):
            for syntax in (["agent", task], [task, "--mode", "agent"]):
                with self.subTest(syntax=syntax), \
                     contextlib.redirect_stderr(io.StringIO()), \
                     patch("sys.argv", ["pipeline", *syntax, "--output-format", "pdf", "--repair-invalid-xml"]):
                    with self.assertRaises(SystemExit) as exc:
                        pipeline_main()
                    self.assertEqual(exc.exception.code, 2)

    def test_extract_grading_options_reach_extractor_in_both_cli_forms(self):
        for syntax in (["agent", "extract"], ["extract", "--mode", "agent"]):
            for custom_options in (False, True):
                with self.subTest(syntax=syntax, custom_options=custom_options), \
                     tempfile.TemporaryDirectory() as directory:
                    self._check_extract_grading_options(syntax, custom_options, Path(directory))

    def _check_extract_grading_options(self, syntax, custom_options, root):
        arguments = [
            "pipeline", *syntax, "--input-file", str(root / "paper.pdf"),
            "--output-dir", str(root / "out"), "--output-format", "pdf",
        ]
        if custom_options:
            arguments += [
                "--grading-profile", str(root / "profile.yaml"),
                "--use-grading-profile", "--force-grading-profile",
                "--grading-profile-model", "test-model", "--default-scheme", "+4/-1",
            ]
        with patch("sys.argv", arguments), \
             patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
             patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
             patch("academic_content_pipeline.unified_pipeline.build_communicator",
                   return_value=SimpleNamespace(client=object())), \
             patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
             patch("academic_content_pipeline.unified_pipeline.SingleShotBackend"), \
             patch("academic_content_pipeline.unified_pipeline.QuestionPaperExtractor") as extractor:
            pipeline_main()
        options = extractor.call_args.kwargs
        self.assertEqual(options["grading_profile"], root / "profile.yaml" if custom_options else None)
        self.assertEqual(options["use_grading_profile"], custom_options)
        self.assertEqual(options["force_grading_profile"], custom_options)
        if custom_options:
            self.assertEqual(options["grading_profile_model"], "test-model")
            self.assertEqual(options["default_scheme"], "+4/-1")
        extractor.return_value.process_file.assert_called_once_with(root / "paper.pdf", root / "out")

    def test_mirrored_runners_rebuild_combined_xml_only_when_requested(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "source"
            for folder in ("first", "second"):
                directory = source / folder
                directory.mkdir(parents=True)
                (directory / f"{folder}.pdf").write_bytes(b"pdf")
                (directory / "batch.yaml").write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")

            def execute(command, path):
                self.assertIn("--defer-combined-xml", command)
                output_dir = Path(command[command.index("--output-dir") + 1])
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / f"{path.stem}.xml").write_text(
                    question_xml(f"$module$/top/Bank/{path.parent.name}/english", path.stem),
                    encoding="utf-8",
                )
                return 0

            for runner, method in ((extraction, "execute_pdf_command"), (questions, "execute_command"), (papers, "execute_command")):
                output = root / runner.__name__
                args = ["--source-root", str(source), "--output-root", str(output), "--top-category", "Bank", "--parallel-workers", "2"]
                with self.subTest(runner=runner.__name__), \
                     contextlib.redirect_stdout(io.StringIO()), \
                     contextlib.redirect_stderr(io.StringIO()), \
                     patch.object(runner, method, side_effect=execute):
                    self.assertEqual(runner.main(args + ["--dry-run"]), 0)
                    self.assertFalse(combined_path(output).exists())
                    self.assertEqual(runner.main(args), 0)
                    self.assertFalse(combined_path(output).exists())
                    if runner is papers:
                        self.assertEqual(runner.main(args + ["--defer-combined-xml"]), 0)
                        self.assertFalse(combined_path(output).exists())
                        with self.assertRaises(SystemExit):
                            runner.main(args + ["--rebuild-combined-xml", "--defer-combined-xml"])
                    self.assertEqual(runner.main(args + ["--rebuild-combined-xml"]), 0)
                    quiz = ET.parse(combined_path(output)).getroot()
                    self.assertEqual(len([q for q in quiz if q.get("type") != "category"]), 2)
                    self.assertTrue(combined_path(output / "first").exists())
                    self.assertTrue(combined_path(output / "second").exists())
                    before = combined_path(output).read_bytes()
                    if runner is papers:
                        self.assertEqual(runner.main(args + ["--defer-combined-xml"]), 0)
                        self.assertEqual(combined_path(output).read_bytes(), before)
                    with patch.object(runner, method, return_value=1):
                        self.assertNotEqual(runner.main(args + ["--force", "--rebuild-combined-xml"]), 0)
                    self.assertEqual(combined_path(output).read_bytes(), before)

    def test_manual_combiner_cli_can_target_output_subtree(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import rebuild_combined_moodle_xml

        with tempfile.TemporaryDirectory() as temporary_directory:
            output_root = Path(temporary_directory)
            subtree = output_root / "class12"
            chapter = subtree / "biology"
            chapter.mkdir(parents=True)
            (chapter / "questions.xml").write_text(
                question_xml("$module$/top/Bank/class12/biology", "Q"), encoding="utf-8"
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    rebuild_combined_moodle_xml.main([
                        "--output-root", str(output_root), "--subtree", "class12"
                    ]),
                    0,
                )
            self.assertTrue(combined_path(chapter).exists())
            self.assertTrue(combined_path(subtree).exists())
            self.assertFalse(combined_path(output_root).exists())


if __name__ == "__main__":
    unittest.main()
