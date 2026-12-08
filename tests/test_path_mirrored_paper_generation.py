import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_path_mirrored_paper_generation import (
    build_output_dir,
    command_for_spec,
    discover_batch_specs,
    infer_standard_from_path,
    main,
)
from academic_content_pipeline.unified_pipeline import main as pipeline_main
from run_path_mirrored_extraction import infer_metadata_from_path as infer_extraction_metadata
from run_path_mirrored_question_generation import infer_metadata_from_path as infer_question_metadata
from run_path_mirrored_tutorial import infer_metadata_from_path as infer_tutorial_metadata


class PathMirroredPaperGenerationTests(unittest.TestCase):
    def test_discovers_batch_specs_but_not_referenced_paper_specs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            spec_root = Path(temporary_directory)
            exam_dir = spec_root / "wbjee"
            exam_dir.mkdir()
            (exam_dir / "batch.yaml").write_text(
                "exam_name: WBJEE\ntest_count: 100\npapers:\n"
                "  - id: mathematics\n    spec: mathematics.yaml\n",
                encoding="utf-8",
            )
            (exam_dir / "mathematics.yaml").write_text(
                "exam_name: WBJEE\nchapter_generation:\n"
                "  enabled: true\nsubjects: []\n",
                encoding="utf-8",
            )

            self.assertEqual(
                [exam_dir / "batch.yaml"],
                discover_batch_specs(spec_root),
            )

    def test_build_output_dir_mirrors_spec_parent(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec_root = root / "specs"
            spec_path = spec_root / "wbjee" / "batch.yaml"

            self.assertEqual(
                root / "outputs" / "wbjee",
                build_output_dir(spec_root, spec_path, root / "outputs"),
            )

    def test_build_output_dir_uses_canonical_exam_folder_names(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec_root = root / "specs"
            cases = {
                "neet_ug": "neet-ug",
                "jee_main": "jee-main",
                "jee_advanced": "jee-advanced",
                "wbjee": "wbjee",
            }

            for exam_id, output_name in cases.items():
                with self.subTest(exam_id=exam_id):
                    spec_path = spec_root / exam_id / "2026" / "batch.yaml"
                    self.assertEqual(
                        root / "outputs" / output_name / "2026",
                        build_output_dir(spec_root, spec_path, root / "outputs"),
                    )

    def test_infers_standard_from_spec_path(self):
        cases = {
            "jee_main/batch.template.yaml": "jee_main",
            "jee_advanced/paper1.template.yaml": "jee_advanced",
            "neet_ug/neet_ug.template.yaml": "neet_ug",
            "wbjee/mathematics.template.yaml": "wbjee",
            "other/custom_exam.yaml": "general",
            "2026/21-06-2026/paper.yaml": "general",
            "wbjee/2026/21-06-2026/paper.yaml": "wbjee",
            "neet_ug/2027/01-01-2027/paper.yaml": "neet_ug",
        }
        for relative_path, expected_standard in cases.items():
            with self.subTest(relative_path=relative_path):
                self.assertEqual(
                    expected_standard,
                    infer_standard_from_path(Path(relative_path)),
                )

    def test_year_selects_exam_year_output_and_forwards_category_year(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec_root = root / "specs"
            spec = spec_root / "neet_ug" / "batch.yaml"
            spec.parent.mkdir(parents=True)
            spec.write_text("exam_name: NEET UG\ntest_count: 1\npapers: []\n", encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([
                    "--spec-root", str(spec_root), "--output-root", str(root / "out"),
                    "--subtree", "neet_ug", "--year", "2027", "--resume", "--dry-run",
                ]), 0)
            self.assertIn(str(root / "out" / "neet-ug" / "2027"), output.getvalue())
            self.assertIn("--category-year 2027", output.getvalue())
            self.assertIn("--resume", output.getvalue())
            self.assertNotIn("--top-category", output.getvalue())
            self.assertFalse((root / "out").exists())

            for bad_year in ("27", "2027/other", "２０２７"):
                with self.subTest(year=bad_year), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit):
                        main([
                            "--spec-root", str(spec_root), "--output-root", str(root / "out"),
                            "--year", bad_year, "--dry-run",
                        ])

    def test_metadata_inference_retains_year_tags_and_ignores_date_components(self):
        cases = [
            (Path("2026/21-06-2026/paper.pdf"), "general", ["year:2026"]),
            (Path("wbjee/2026/21-06-2026/paper.pdf"), "wbjee", ["year:2026"]),
            (Path("neet_ug/2027/01-01-2027/paper.pdf"), "neet_ug", ["year:2027"]),
        ]
        for path, standard, years in cases:
            for infer in (
                lambda p: infer_extraction_metadata(p, Path(".")),
                infer_question_metadata,
                infer_tutorial_metadata,
            ):
                with self.subTest(path=path, infer=infer):
                    self.assertEqual(infer(path), (standard, years))

    def test_infers_neet_standard_from_reorganized_ncert_exemplar_path(self):
        self.assertEqual(
            infer_extraction_metadata(
                Path("ncert-exemplar-question-bank/class11/biology/keep401.pdf"),
                Path("."),
            ),
            ("neet_ug", []),
        )

    def test_metadata_inference_ignores_years_above_source_root(self):
        source_root = Path("7418") / "source"
        pdf_path = source_root / "ncert-exemplar-question-bank" / "class11" / "biology" / "keep401.pdf"
        self.assertEqual(
            infer_extraction_metadata(pdf_path, source_root),
            ("neet_ug", []),
        )

    def test_command_includes_batch_options(self):
        command = command_for_spec(
            Path("paper.yaml"),
            Path("output"),
            "agent",
            model_name="gemini-test",
            languages="english",
            standards="wbjee",
            tags="",
            difficulty_mix="easy:0.2,medium:0.5,hard:0.3",
            num_tests=1,
            max_paper_attempts=2,
            sample_pdf=None,
            exam_duration_minutes=None,
            resume=True,
            force=False,
        )

        self.assertIn("generate-paper", command)
        self.assertIn("--spec", command)
        self.assertEqual("1", command[command.index("--num-tests") + 1])
        self.assertEqual("2", command[command.index("--max-paper-attempts") + 1])
        self.assertEqual("easy:0.2,medium:0.5,hard:0.3", command[command.index("--difficulty-mix") + 1])
        self.assertIn("--resume", command)
        self.assertNotIn("--force", command)

    def test_command_omits_num_tests_when_using_batch_spec_default(self):
        command = command_for_spec(
            Path("paper.yaml"),
            Path("output"),
            "agent",
            model_name=None,
            languages="english",
            standards="wbjee",
            tags="",
            difficulty_mix="easy:0.2,medium:0.5,hard:0.3",
            num_tests=None,
            max_paper_attempts=3,
            sample_pdf=None,
            exam_duration_minutes=None,
            resume=False,
            force=False,
        )

        self.assertNotIn("--num-tests", command)

    def test_dry_run_previews_batch_without_creating_output_root(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec_root = root / "specs"
            exam_dir = spec_root / "neet"
            exam_dir.mkdir(parents=True)
            (exam_dir / "batch.yaml").write_text(
                "exam_name: NEET UG\ntest_count: 100\npapers: []\n",
                encoding="utf-8",
            )
            output_root = root / "output"
            output = StringIO()

            with redirect_stdout(output):
                result = main(
                    [
                        "--spec-root",
                        str(spec_root),
                        "--top-category", "Question Bank",
                        "--output-root",
                        str(output_root),
                        "--dry-run",
                    ]
                )

            self.assertEqual(result, 0)
            self.assertIn("Prepared 1 spec(s)", output.getvalue())
            self.assertNotIn("--num-tests", output.getvalue())
            self.assertNotIn("--difficulty-mix", output.getvalue())
            self.assertFalse(output_root.exists())

    def test_explicit_difficulty_mix_is_forwarded_in_dry_run(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "batch.yaml"
            spec.write_text("exam_name: NEET UG\ntest_count: 1\npapers: []\n", encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                result = main([
                    "--spec-root", str(root), "--output-root", str(root / "out"),
                    "--difficulty-mix", "easy:0.1,medium:0.6,hard:0.3", "--dry-run",
                ])
            self.assertEqual(result, 0)
            self.assertIn("--difficulty-mix easy:0.1,medium:0.6,hard:0.3", output.getvalue())

    def test_reference_paper_is_forwarded_in_dry_run(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            exam_dir = root / "specs" / "neet"
            exam_dir.mkdir(parents=True)
            (exam_dir / "batch.yaml").write_text(
                "exam_name: NEET UG\ntest_count: 1\npapers: []\n",
                encoding="utf-8",
            )
            output = StringIO()
            with redirect_stdout(output):
                result = main([
                    "--spec-root", str(root / "specs"), "--output-root", str(root / "out"),
                    "--top-category", "Question Bank",
                    "--reference-paper", str(root / "reference.md"),
                    "--reference-analysis-mode", "full",
                    "--reference-analysis-model-name", "analysis-model",
                    "--dry-run",
                ])
            self.assertEqual(result, 0)
            self.assertIn("--reference-paper", output.getvalue())
            self.assertIn("reference.md", output.getvalue())
            self.assertIn("--reference-analysis-mode full", output.getvalue())
            self.assertIn("--reference-analysis-model-name analysis-model", output.getvalue())
            self.assertNotIn("--reference-batch-pages", output.getvalue())
            self.assertNotIn("--reference-batch-questions", output.getvalue())

    def test_multiple_paper_references_are_forwarded_in_dry_run(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "batch.yaml"
            spec.write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main([
                    "--spec", str(spec), "--output-root", str(root / "out"),
                    "--top-category", "Question Bank",
                    "--reference-paper", "paper1=first.pdf",
                    "--reference-paper", "paper2=second.md", "--dry-run",
                ]), 0)
            self.assertEqual(output.getvalue().count("--reference-paper"), 2)
            self.assertIn("paper1=first.pdf", output.getvalue())
            self.assertIn("paper2=second.md", output.getvalue())

    def test_removed_reference_batch_options_are_rejected(self):
        for option in ("--reference-batch-pages", "--reference-batch-questions"):
            with self.subTest(option=option), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as error:
                    main([option, "20", "--dry-run"])
                self.assertEqual(error.exception.code, 2)

    def test_template_reference_mode_and_disable_are_forwarded(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "batch.yaml"
            spec.write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")
            for disabled in (False, True):
                output = StringIO()
                args = [
                    "--spec", str(spec), "--output-root", str(root / "out"),
                    "--top-category", "Question Bank",
                    "--reference-analysis-mode", "full", "--dry-run",
                ]
                if disabled:
                    args.append("--no-reference-paper")
                with self.subTest(disabled=disabled), redirect_stdout(output):
                    self.assertEqual(main(args), 0)
                    self.assertIn("--reference-analysis-mode full", output.getvalue())
                    self.assertEqual("--no-reference-paper" in output.getvalue(), disabled)

    def test_disable_conflicts_with_explicit_reference(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            main(["--reference-paper", "reference.md", "--no-reference-paper"])
        self.assertEqual(error.exception.code, 2)

    def test_pipeline_cli_forwards_disable_and_analysis_mode(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "batch.yaml"
            spec.write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")
            for prefix, analysis_model in (
                (prefix, model)
                for prefix in (["generate-paper"], ["agent", "generate-paper"], ["generate-papers"], ["agent", "generate-papers"])
                for model in (None, "analysis-model")
            ):
                with self.subTest(prefix=prefix, analysis_model=analysis_model):
                    argv = [
                        "pipeline", *prefix, "--spec", str(spec), "--output-dir", str(root / "out"),
                        "--top-category", "Question Bank", "--source-root", str(root),
                        "--no-reference-paper", "--reference-analysis-mode", "full",
                        "--model-name", "generation-model",
                    ]
                    if analysis_model:
                        argv.extend(["--reference-analysis-model-name", analysis_model])
                    with patch("sys.argv", argv), \
                         patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                         patch("academic_content_pipeline.unified_pipeline.logger"), \
                         patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                         patch("academic_content_pipeline.unified_pipeline.build_communicator") as build, \
                         patch("academic_content_pipeline.unified_pipeline.SingleShotBackend") as analysis, \
                         patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
                         patch("academic_content_pipeline.unified_pipeline.PaperGenerator") as generator, \
                         patch("academic_content_pipeline.unified_pipeline.PaperBatchRunner") as runner:
                        pipeline_main()
                    self.assertEqual(generator.call_args.kwargs["reference_analysis_mode"], "full")
                    self.assertIs(generator.call_args.kwargs["communicator"], build.return_value)
                    self.assertIs(generator.call_args.kwargs["analysis_communicator"], analysis.return_value)
                    self.assertEqual(analysis.call_args.kwargs["model_name"], analysis_model or "generation-model")
                    self.assertTrue(runner.return_value.run.call_args.kwargs["no_reference_papers"])
                    self.assertTrue(runner.return_value.run.call_args.kwargs["separate_language_dir"])
                    self.assertEqual(
                        generator.return_value.renderer.category_path,
                        "$module$/top/Question Bank/batch/english",
                    )

    def test_pipeline_paper_category_without_top_category(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "neet_ug" / "batch.yaml"
            spec.parent.mkdir()
            spec.write_text("exam_name: Test\ntest_count: 1\npapers: []\n", encoding="utf-8")
            argv = [
                "pipeline", "agent", "generate-papers", "--spec", str(spec),
                "--output-dir", str(root / "out"), "--source-root", str(root),
            ]
            with patch("sys.argv", argv), \
                 patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                 patch("academic_content_pipeline.unified_pipeline.logger"), \
                 patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                 patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                 patch("academic_content_pipeline.unified_pipeline.SingleShotBackend"), \
                 patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
                 patch("academic_content_pipeline.unified_pipeline.PaperGenerator") as generator, \
                 patch("academic_content_pipeline.unified_pipeline.PaperBatchRunner"):
                pipeline_main()
            self.assertEqual(
                generator.return_value.renderer.category_path,
                "$module$/top/neet_ug/batch/english",
            )

    def test_pipeline_paper_year_category_for_both_cli_forms(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            spec = root / "neet_ug" / "batch.yaml"
            spec.parent.mkdir()
            spec.write_text("exam_name: NEET UG\ntest_count: 1\npapers: []\n", encoding="utf-8")
            for prefix in (["generate-paper"], ["agent", "generate-papers"]):
                for top in (None, "Practice Papers"):
                    argv = [
                        "pipeline", *prefix, "--spec", str(spec), "--source-root", str(root),
                        "--output-dir", str(root / "out"), "--category-year", "2027",
                        "--languages", "english,bengali",
                    ]
                    if top is not None:
                        argv.extend(["--top-category", top])
                    with self.subTest(prefix=prefix, top=top), \
                         patch("sys.argv", argv), \
                         patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                         patch("academic_content_pipeline.unified_pipeline.logger"), \
                         patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                         patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                         patch("academic_content_pipeline.unified_pipeline.SingleShotBackend"), \
                         patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
                         patch("academic_content_pipeline.unified_pipeline.PaperGenerator") as generator, \
                         patch("academic_content_pipeline.unified_pipeline.PaperBatchRunner"):
                        pipeline_main()
                    expected_prefix = f"{top}/" if top else ""
                    self.assertEqual(
                        generator.return_value.renderer.category_path,
                        f"$module$/top/{expected_prefix}neet-ug/2027/english_bengali",
                    )


if __name__ == "__main__":
    unittest.main()
