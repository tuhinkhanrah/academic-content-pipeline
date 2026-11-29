import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from academic_content_pipeline.chapter_sources import (
    chapter_metadata, is_chapter_source, load_chapter_text, load_syllabus, record_chapter_outputs,
)
from academic_content_pipeline.chapter_index import build_index, main as index_main


SYLLABUS = """schema_version: 1
document_type: chapter-syllabus
id: stable-unit
title: Units and Measurement
order: 1
placeholder: false
topics:
  - title: Units
    subtopics: [SI units]
"""


class ChapterSourceTests(unittest.TestCase):
    def fixture(self, root):
        source_root = root / "sources"
        output_root = root / "artifacts"
        source = source_root / "jee-main/class11/physics/unit.yaml"
        source.parent.mkdir(parents=True)
        source.write_text(SYLLABUS, encoding="utf-8")
        output = output_root / "jee-main/class11/physics"
        output.mkdir(parents=True)
        text = load_chapter_text(source)
        prefix = "unit_jee_main_english"
        paths = []
        for extension, content in (
            ("html", "<html>Tutorial</html>"), ("pdf", "%PDF-1.4 fixture"),
            ("standard_mcq.xml", '<quiz><question type="category"><category><text>$module$/top/Units</text>'
             '</category></question><question type="multichoice"><name><text>One</text></name></question></quiz>'),
        ):
            path = output / f"{prefix}.{extension}" if extension in ("html", "pdf") else output / f"{prefix}_{extension}"
            path.write_text(content, encoding="utf-8")
            paths.append(path)
        record_chapter_outputs(source, text, paths)
        xml = paths[-1]
        manifest = {
            "status": "completed", "target_questions": 1, "languages": ["english"],
            "files": [xml.name], "completed_files": [xml.name],
            "source_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "output_integrity": {xml.name: {"sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                                          "category_path": "$module$/top/Units"}},
        }
        manifest_path = output / f"{prefix}_question_types.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        return source_root, output_root, source, manifest_path

    def test_yaml_uses_explicit_identity_and_title_not_filename(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "renamed-file.yaml"
            path.write_text(SYLLABUS, encoding="utf-8")
            text = load_chapter_text(path)
            self.assertTrue(text.startswith("# Units and Measurement\n"))
            self.assertIn("## Units\n- SI units", text)
            metadata = chapter_metadata(path, text)
            self.assertEqual("stable-unit", metadata["id"])
            path.write_text(SYLLABUS.replace("Units and Measurement", "Reviewed title"), encoding="utf-8")
            self.assertEqual(metadata["id"], chapter_metadata(path, load_chapter_text(path))["id"])

    def test_discovery_ignores_specs_but_validates_syllabus_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "spec.yaml"
            path.write_text("schema_version: '1.0'\nexam_name: JEE Main\n", encoding="utf-8")
            self.assertFalse(is_chapter_source(path))
            path.write_text(SYLLABUS + "title: Duplicate\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "distinct"):
                load_syllabus(path)
            path.write_text(SYLLABUS.replace("placeholder: false", "placeholder: 'false'"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "metadata"):
                load_syllabus(path)

    def test_index_is_deterministic_and_complete_variant_has_checksums(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            first = build_index(sources, artifacts, [["english"]])
            self.assertEqual(first, build_index(sources, artifacts, [["english"]]))
            chapter = first["chapters"][0]
            self.assertEqual("jee-main:syllabus:class11:physics:stable-unit", chapter["id"])
            self.assertEqual("ready", chapter["variants"][0]["status"])
            self.assertEqual(1, chapter["variants"][0]["question_count"])
            self.assertNotIn(str(Path(temp)), json.dumps(first))

    def test_missing_planned_questions_and_stale_sources_are_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            data = json.loads(manifest.read_text())
            data.update(status="in_progress", target_questions=2)
            data["files"].append("missing.xml")
            manifest.write_text(json.dumps(data), encoding="utf-8")
            source.write_text(SYLLABUS.replace("SI units", "Changed content"), encoding="utf-8")
            variant = build_index(sources, artifacts, [["english"]])["chapters"][0]["variants"][0]
            self.assertEqual(["missing.xml"], variant["missing_question_files"])
            self.assertEqual(1, variant["question_count"])
            self.assertIn("question-generation-incomplete", variant["issues"])
            self.assertTrue(any(issue.startswith("stale-source:") for issue in variant["issues"]))

    def test_completed_checkpoint_accepts_actual_count_below_requested_target(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            data = json.loads(manifest.read_text())
            data["target_questions"] = 120
            manifest.write_text(json.dumps(data), encoding="utf-8")
            variant = build_index(sources, artifacts, [["english"]])["chapters"][0]["variants"][0]
            self.assertEqual("ready", variant["status"])
            self.assertEqual(1, variant["question_count"])
            self.assertEqual(120, variant["target_questions"])
            self.assertEqual([], variant["issues"])

    def test_manifest_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            data = json.loads(manifest.read_text())
            data["files"] = ["../outside.xml"]
            data["completed_files"] = []
            data["output_integrity"] = {}
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsafe filename"):
                build_index(sources, artifacts, [["english"]])

    def test_duplicate_scoped_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            source.with_name("another-name.yaml").write_text(SYLLABUS, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate scoped chapter identity"):
                build_index(sources, artifacts, [["english"]])

    def test_explicit_chapter_order_is_scoped_and_requires_complete_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, _ = self.fixture(Path(temp))
            second = source.with_name("second.yaml")
            second.write_text(SYLLABUS.replace("stable-unit", "second-unit").replace(
                "order: 1", "order: 2"), encoding="utf-8")
            manifest = source.parent / "chapter-order.yaml"
            manifest.write_text(
                "schema_version: 1\ndocument_type: chapter-order\nchapters: [second-unit, stable-unit]\n",
                encoding="utf-8")
            index = build_index(sources, artifacts, [["english"]])
            self.assertEqual({"stable-unit": 2, "second-unit": 1},
                             {c["chapter_key"]: c["order"] for c in index["chapters"]})
            self.assertEqual(hashlib.sha256(manifest.read_bytes()).hexdigest(),
                             index["chapter_order_sources"][0]["sha256"])
            manifest.write_text(
                "schema_version: 1\ndocument_type: chapter-order\nchapters: [stable-unit]\n",
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "every chapter"):
                build_index(sources, artifacts, [["english"]])
            manifest.write_text(
                "schema_version: 1\ndocument_type: chapter-order\nchapters: [stable-unit, stable-unit]\n",
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid chapter order"):
                build_index(sources, artifacts, [["english"]])

    def test_changed_question_xml_checksum_prevents_readiness(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            xml = manifest.parent / json.loads(manifest.read_text())["completed_files"][0]
            xml.write_text(xml.read_text() + "\n", encoding="utf-8")
            variant = build_index(sources, artifacts, [["english"]])["chapters"][0]["variants"][0]
            self.assertEqual("incomplete", variant["status"])
            self.assertIn(f"question-checksum-mismatch:{xml.name}", variant["issues"])

    def test_existing_pdf_title_comes_from_mapped_markdown_without_ocr(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sources, artifacts = root / "sources", root / "artifacts"
            relative = Path("neet-ug/ncert-old/class11/physics/keph1dd/keph101.pdf")
            source = sources / relative
            source.parent.mkdir(parents=True)
            source.write_bytes(b"PDF fixture, not parseable by an OCR client")
            markdown = artifacts / relative.parent / "keph101/markdown/keph101.md"
            markdown.parent.mkdir(parents=True)
            markdown.write_text("# CHAPTER ONE\n\n# UNITS AND MEASUREMENT\n\nContent\n\n"
                                "# Example 1.3\n\nExample\n\n# SUMMARY\n", encoding="utf-8")
            chapter = build_index(sources, artifacts, [["english"]])["chapters"][0]
            self.assertEqual("UNITS AND MEASUREMENT", chapter["title"])
            self.assertEqual("keph101", chapter["chapter_key"])
            self.assertFalse(chapter["issues"])
            self.assertEqual("incomplete", chapter["variants"][0]["status"])

    def test_placeholder_is_retained_and_index_file_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sources, artifacts, source, manifest = self.fixture(root)
            source.write_text(SYLLABUS.replace("placeholder: false", "placeholder: true"), encoding="utf-8")
            index = build_index(sources, artifacts, [["english"]])
            self.assertIn("placeholder-syllabus", index["chapters"][0]["issues"])
            output = root / "existing.json"
            output.write_text("preserve", encoding="utf-8")
            self.assertEqual(1, index_main(["--source-root", str(sources), "--output-root", str(artifacts),
                                          "--output", str(output)]))
            self.assertEqual("preserve", output.read_text())

    def test_title_only_chapter_requires_placeholder(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "chapter.yaml"
            title_only = SYLLABUS.replace("placeholder: false", "placeholder: true").replace(
                "topics:\n  - title: Units\n    subtopics: [SI units]\n", "topics: []\n")
            path.write_text(title_only, encoding="utf-8")
            self.assertEqual([], load_syllabus(path)["topics"])
            self.assertIn("PLACEHOLDER SYLLABUS", load_chapter_text(path))
            path.write_text(title_only.replace("placeholder: true", "placeholder: false"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "metadata"):
                load_syllabus(path)

    def test_yaml_reaches_existing_tutorial_and_question_generators(self):
        from academic_content_pipeline.content_processors import QuestionGenerator, TutorialGenerator
        from run_path_mirrored_question_generation import iter_source_files as question_sources
        from run_path_mirrored_tutorial import iter_source_files as tutorial_sources

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            self.assertEqual([source], list(question_sources(root)))
            self.assertEqual([source], list(tutorial_sources(root)))
            for generator_type in (QuestionGenerator, TutorialGenerator):
                requests = []

                def generate(**kwargs):
                    requests.append(kwargs)
                    return "<quiz />"

                generator = generator_type(communicator=SimpleNamespace(generate=generate),
                                           ocr_engine=object(), languages=["english"])
                def render(result, directory, stem, *args, **kwargs):
                    path = directory / (stem + ".html")
                    path.write_text(result, encoding="utf-8")
                    return path
                generator.renderer = SimpleNamespace(render=render, render_html=render)
                result = generator.process_file(source, root / generator_type.__name__)
                self.assertIn("Units and Measurement", str(requests[0]["contents"]))
                outputs = result if isinstance(result, list) else [result]
                self.assertTrue(outputs)
                self.assertTrue(all(path.with_name(path.name + ".source.json").is_file() for path in outputs))

    def test_html_pdf_pair_both_receive_provenance(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: "<html>Tutorial</html>"),
                ocr_engine=object(), languages=["english"], generate_pdf=True,
            )

            def compile_pdf(content, output, **kwargs):
                output.write_text("%PDF fixture", encoding="utf-8")
                output.with_suffix(".html").write_text(content, encoding="utf-8")
                return output

            with patch("academic_content_pipeline.output_renderers.compile_html_to_pdf", side_effect=compile_pdf):
                output = generator.process_file(source, root / "output")
            pdf_metadata = json.loads(output.with_name(output.name + ".source.json").read_text())
            html = output.with_suffix(".html")
            self.assertEqual(pdf_metadata, json.loads(html.with_name(html.name + ".source.json").read_text()))


if __name__ == "__main__":
    unittest.main()
