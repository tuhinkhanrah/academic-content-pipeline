import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from academic_content_pipeline.ai_communicators import RemoteSandboxBackend
from academic_content_pipeline.grading_rules import moodle_grading_instructions
from academic_content_pipeline.pipeline_utils import assemble_prompt_files
from academic_content_pipeline.processors.extractor import QuestionPaperExtractor
from academic_content_pipeline.prompt_sections import (
    load_prompt_section, load_prompt_template, prompt_fingerprints, prompt_fragment,
)


class PromptSectionTests(unittest.TestCase):
    def test_processor_compatibility_facade_exports_original_class_objects(self):
        from academic_content_pipeline import content_processors
        from academic_content_pipeline.processors.paper import PaperGenerator
        from academic_content_pipeline.processors.questions import QuestionGenerator
        from academic_content_pipeline.processors.tutorial import TutorialGenerator

        self.assertIs(content_processors.PaperGenerator, PaperGenerator)
        self.assertIs(content_processors.QuestionGenerator, QuestionGenerator)
        self.assertIs(content_processors.QuestionPaperExtractor, QuestionPaperExtractor)
        self.assertIs(content_processors.TutorialGenerator, TutorialGenerator)

    def test_fragment_preserves_whitespace_and_does_not_expand_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "prompt.md").write_text(
                "<!-- prompt: example -->\n\n{{source}} {{other}}\n\n<!-- end prompt -->\n",
                encoding="utf-8",
            )
            with patch("academic_content_pipeline.prompt_sections.PROMPT_ROOT", root):
                result = prompt_fragment(
                    "prompt.md", "example", source="{{other}}", other="replacement"
                )
        self.assertEqual(result, "\n{{other}} replacement\n")

    def test_missing_values_and_malformed_fragment_fail_explicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "prompt.md"
            with patch("academic_content_pipeline.prompt_sections.PROMPT_ROOT", root):
                path.write_text(
                    "<!-- prompt: first -->\n{{needed}}\n<!-- end prompt -->\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "needed"):
                    prompt_fragment("prompt.md", "first")
                path.write_text(
                    "<!-- prompt: first -->\nunfinished\n"
                    "<!-- prompt: second -->\ntext\n<!-- end prompt -->\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "Unterminated"):
                    prompt_fragment("prompt.md", "first")

    def test_templates_and_sections_share_strict_single_pass_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prompt.md"
            path.write_text(
                "### Example\n{{source}} {{other}}\n", encoding="utf-8"
            )
            expected = "{{other}} replaced"
            self.assertEqual(
                load_prompt_template(path, source="{{other}}", other="replaced"),
                "### Example\n" + expected,
            )
            self.assertEqual(
                load_prompt_section(path, "Example", source="{{other}}", other="replaced"),
                expected,
            )
            with self.assertRaisesRegex(ValueError, "other"):
                load_prompt_template(path, source="text")

    def test_explicit_missing_rule_file_is_not_silently_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.md"
            with self.assertRaisesRegex(FileNotFoundError, "Prompt file not found"):
                assemble_prompt_files({"main_prompt": missing}, mode="generate-questions")

    def test_grading_uses_edited_template_and_runtime_marks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "shared" / "grading").mkdir(parents=True)
            path = root / "shared" / "grading" / "runtime_fragments.md"
            template = (
                "<!-- prompt: required-elements -->\nmark={{correct}}\n<!-- end prompt -->\n"
                "<!-- prompt: required-elements-placement -->\nplacement\n<!-- end prompt -->\n"
                "<!-- prompt: moodle-penalty -->\npenalty\n<!-- end prompt -->\n"
                "<!-- prompt: single-choice -->\nwrong={{wrong_fraction}}\n<!-- end prompt -->\n"
            )
            path.write_text(template, encoding="utf-8")
            scoring = {"mode": "single-choice", "correct": 4, "incorrect": -1, "unanswered": 0}
            with patch("academic_content_pipeline.prompt_sections.PROMPT_ROOT", root):
                self.assertEqual(
                    moodle_grading_instructions(scoring),
                    ["mark=4.0000000", "placement", "penalty", "wrong=-25.00000"],
                )
                path.write_text(template.replace("\nplacement\n", "\nupdated\n"), encoding="utf-8")
                self.assertEqual(moodle_grading_instructions(scoring)[1], "updated")

    def test_extraction_checkpoint_tracks_prompt_changes_and_warns_for_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prompt.md"
            path.write_text("first", encoding="utf-8")
            saved = {"prompt_sha256": prompt_fingerprints({"prompt": path}), "format": "xml"}
            path.write_text("second", encoding="utf-8")
            current = {"prompt_sha256": prompt_fingerprints({"prompt": path}), "format": "xml"}
            self.assertFalse(QuestionPaperExtractor._checkpoint_configuration_matches(saved, current))
            with self.assertLogs("academic_content_pipeline", level="WARNING") as logs:
                self.assertTrue(
                    QuestionPaperExtractor._checkpoint_configuration_matches({"format": "xml"}, current)
                )
            self.assertIn("without prompt fingerprints", "\n".join(logs.output))

    def test_remote_upload_token_is_runtime_only_and_snapshot_is_redacted(self):
        requests = []
        client = SimpleNamespace(
            interactions=SimpleNamespace(
                create=lambda **kwargs: requests.append(kwargs)
                or SimpleNamespace(output_text="result", environment_id="env")
            ),
            environments=SimpleNamespace(delete=lambda **kwargs: None),
        )
        backend = RemoteSandboxBackend(client=client, bucket_name="bucket", attempt_limit=1)
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot.md"
            with patch.object(backend, "get_gcloud_access_token", return_value="secret-token"), \
                    patch.object(backend, "download_from_gcs"):
                backend.generate(
                    "rules", "literal {{gcp_token}}", output_filename="prompt-test.xml",
                    prompt_snapshot_path=snapshot,
                )
            recorded = snapshot.read_text(encoding="utf-8")
        remote_prompt = requests[0]["input"][0]["text"]
        self.assertIn("literal {{gcp_token}}", remote_prompt)
        self.assertIn("Bearer secret-token", remote_prompt)
        self.assertIn("[REDACTED_GCP_TOKEN]", recorded)
        self.assertNotIn("secret-token", recorded)


if __name__ == "__main__":
    unittest.main()
