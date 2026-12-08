import hashlib
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_path_mirrored_extraction as runner


class ExtractionSelectionTests(unittest.TestCase):
    def test_discovers_year_policy_per_pdf_in_mixed_year_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "jee-main"
            for year in ("2025", "2026"):
                paper_dir = source / year / "shift"
                paper_dir.mkdir(parents=True)
                (paper_dir / f"paper-{year}.pdf").write_bytes(b"pdf")
            policy = source / "2026" / "grading-policy.yaml"
            policy.write_text("draft", encoding="utf-8")
            args = ["--source-root", str(source), "--output-root", str(root / "output"),
                    "--discover-grading-policy", "--use-grading-profile", "--dry-run"]
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(runner.main(args), 0)
            lines = output.getvalue().splitlines()
            line_2026 = next(line for line in lines if "paper-2026.pdf" in line)
            line_2025 = next(line for line in lines if "paper-2025.pdf" in line)
            self.assertIn(f"--grading-policy {policy}", line_2026)
            self.assertNotIn("--grading-policy", line_2025)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runner.main(args + ["--grading-policy", str(policy)])
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runner.main([arg for arg in args if arg != "--use-grading-profile"])

    def test_policy_is_forwarded_only_with_grading_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "paper.pdf").write_bytes(b"pdf")
            policy = root / "policy.yaml"
            args = ["--source-root", str(source), "--output-root", str(root / "output"),
                    "--grading-policy", str(policy), "--dry-run"]
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runner.main(args)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(runner.main(args + ["--use-grading-profile"]), 0)
            self.assertIn(f"--grading-policy {policy}", output.getvalue())

    def test_selected_files_only_and_unselected_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            for name in ("one.pdf", "two.pdf"):
                (source / name).write_bytes(name.encode())
            manifest = source / "selection.yaml"
            manifest.write_text(yaml.safe_dump({
                "schema-version": 1, "reviewed": True,
                "papers": [{"path": "one.pdf", "sha256": hashlib.sha256(b"one.pdf").hexdigest()}],
            }))
            common = ["--source-root", str(source), "--output-root", str(root / "output"), "--dry-run"]
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(runner.main(common + ["--selection-manifest", str(manifest)]), 0)
            self.assertIn("one.pdf", output.getvalue())
            self.assertNotIn("two.pdf", output.getvalue())
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(runner.main(common), 0)
            self.assertIn("one.pdf", output.getvalue())
            self.assertIn("two.pdf", output.getvalue())

    def test_invalid_selection_fails_before_output_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"paper")
            digest = hashlib.sha256(b"paper").hexdigest()
            manifest = source / "selection.yaml"
            entry = {"path": "paper.pdf", "sha256": digest}
            cases = [
                {"schema-version": 1, "reviewed": False, "papers": [entry]},
                {"schema-version": True, "reviewed": True, "papers": [entry]},
                {"schema-version": 1, "reviewed": True, "papers": [entry, entry]},
                {"schema-version": 1, "reviewed": True, "papers": [{"path": "paper.pdf", "sha256": "0" * 64}]},
                {"schema-version": 1, "reviewed": True, "papers": [{"path": "../outside.pdf", "sha256": digest}]},
            ]
            for case in cases:
                with self.subTest(case=case):
                    manifest.write_text(yaml.safe_dump(case))
                    with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                        runner.main([
                            "--source-root", str(source), "--output-root", str(root / "output"),
                            "--selection-manifest", str(manifest), "--dry-run",
                        ])
                    self.assertFalse((root / "output").exists())

    def test_selected_pdf_output_collision_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            entries = []
            for name in ("paper.pdf", "paper.PDF"):
                (source / name).write_bytes(name.encode())
                entries.append({"path": name, "sha256": hashlib.sha256(name.encode()).hexdigest()})
            manifest = source / "selection.yaml"
            manifest.write_text(yaml.safe_dump({"schema-version": 1, "reviewed": True, "papers": entries}))
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                runner.main([
                    "--source-root", str(source), "--output-root", str(root / "output"),
                    "--selection-manifest", str(manifest), "--dry-run",
                ])
            self.assertFalse((root / "output").exists())

    def test_selected_combiner_requires_every_selected_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            pdf = source / "paper.pdf"
            pdf.write_bytes(b"paper")
            manifest = source / "selection.yaml"
            manifest.write_text(yaml.safe_dump({
                "schema-version": 1, "reviewed": True,
                "papers": [{"path": "paper.pdf", "sha256": hashlib.sha256(b"paper").hexdigest()}],
            }))
            with patch.object(runner, "execute_pdf_command", return_value=0), redirect_stdout(StringIO()):
                with self.assertRaisesRegex(ValueError, "missing output"):
                    runner.main([
                        "--source-root", str(source), "--output-root", str(root / "output"),
                        "--selection-manifest", str(manifest), "--rebuild-combined-xml",
                    ])

    def test_selected_rebuild_combines_only_requested_language_and_papers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            for name in ("one.pdf", "two.pdf"):
                (source / name).write_bytes(name.encode())
            output = root / "output"
            output.mkdir()
            for name in ("one_english.xml", "one_english_bengali.xml", "two_english.xml"):
                (output / name).write_text(
                    '<quiz><question type="category"><category><text>category</text></category></question>'
                    f'<question type="multichoice"><name><text>{name}</text></name></question></quiz>',
                    encoding="utf-8",
                )
            manifest = source / "selection.yaml"
            manifest.write_text(yaml.safe_dump({
                "schema-version": 1, "reviewed": True,
                "papers": [{"path": "one.pdf", "sha256": hashlib.sha256(b"one.pdf").hexdigest()}],
            }))
            with redirect_stdout(StringIO()):
                self.assertEqual(runner.main([
                    "--source-root", str(source), "--output-root", str(output),
                    "--selection-manifest", str(manifest), "--rebuild-combined-xml",
                ]), 0)
            combined = output / "output_combined_moodle.xml"
            names = [
                q.findtext("name/text") for q in ET.parse(combined).getroot()
                if q.get("type") != "category"
            ]
            self.assertEqual(names, ["one_english.xml"])


if __name__ == "__main__":
    unittest.main()
