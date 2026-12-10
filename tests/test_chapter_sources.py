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
from academic_content_pipeline.tutorial_quality import (
    tutorial_guidance, validate_syllabus_html, validate_tutorial_math_html,
)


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


def tutorial_html(languages=("english",), item_count=1):
    blocks = []
    for language in languages:
        def block(kind, identifier, content, items=""):
            return (f'<section data-tutorial-kind="{kind}" data-tutorial-id="{identifier}" '
                    f'data-tutorial-language="{language}"{items}>{content}</section>')
        for index in range(item_count):
            blocks.append(block("concept", f"c{index}", "Concept", f' data-syllabus-items="{index + 1}"'))
        for index in range(6):
            blocks.append(block("example", f"e{index}", "Worked example"))
        for index in range(max(15, item_count)):
            blocks.append(block(
                "question", f"q{index}",
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>',
                f' data-syllabus-items="{index % item_count + 1}"',
            ))
    return "<!DOCTYPE html><html><head></head><body>" + "".join(blocks) + "</body></html>"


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

    def test_index_reads_question_files_from_chapter_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            chapter_dir = manifest.parent / source.stem
            chapter_dir.mkdir()
            for path in list(manifest.parent.glob("unit_jee_main_english*")):
                path.rename(chapter_dir / path.name)
            variant = build_index(sources, artifacts, [["english"]])["chapters"][0]["variants"][0]
            self.assertEqual("ready", variant["status"])
            self.assertEqual(1, variant["question_count"])
            self.assertIn("/unit/", variant["question_files"][0]["path"])

    def test_index_reports_duplicate_question_manifests_across_layouts(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, manifest = self.fixture(Path(temp))
            chapter_dir = manifest.parent / source.stem
            chapter_dir.mkdir()
            (chapter_dir / manifest.name).write_bytes(manifest.read_bytes())
            variant = build_index(sources, artifacts, [["english"]])["chapters"][0]["variants"][0]
            self.assertIn(f"ambiguous-artifact:{manifest.name}", variant["issues"])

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

    def test_syllabus_without_order_uses_manifest_or_reports_missing_order(self):
        with tempfile.TemporaryDirectory() as temp:
            sources, artifacts, source, _ = self.fixture(Path(temp))
            source.write_text(SYLLABUS.replace("order: 1\n", ""), encoding="utf-8")
            text = load_chapter_text(source)
            self.assertIsNone(chapter_metadata(source, text)["order"])
            chapter = build_index(sources, artifacts, [["english"]])["chapters"][0]
            self.assertIsNone(chapter["order"])
            self.assertIn("missing-chapter-order", chapter["issues"])

            manifest = source.parent / "chapter-order.yaml"
            manifest.write_text(
                "schema_version: 1\ndocument_type: chapter-order\nchapters: [stable-unit]\n",
                encoding="utf-8")
            chapter = build_index(sources, artifacts, [["english"]])["chapters"][0]
            self.assertEqual(1, chapter["order"])
            self.assertNotIn("missing-chapter-order", chapter["issues"])

    def test_invalid_optional_order_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "chapter.yaml"
            for value in ("0", "null", "true", "'1'"):
                with self.subTest(value=value):
                    path.write_text(SYLLABUS.replace("order: 1", f"order: {value}"), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "metadata"):
                        load_syllabus(path)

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
                    if generator_type is TutorialGenerator:
                        return tutorial_html()
                    return '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'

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
                communicator=SimpleNamespace(generate=lambda **kwargs: tutorial_html()),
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

    def test_tutorial_exam_profiles_and_general_guidance(self):
        root = Path(__file__).resolve().parents[1] / "prompts/generator"
        for standard, expected in (("wbjee", "WBJEE"), ("JEE Main", "JEE Main"),
                                   ("jee-advanced", "JEE Advanced"), ("neet-ug", "NEET UG")):
            with self.subTest(standard=standard):
                guidance = tutorial_guidance(root, standard)
                self.assertIn(f"# {expected} tutorial profile", guidance)
                self.assertIn("every listed syllabus item", guidance)
                self.assertIn("do not use generic question formats that conflict", guidance)
                self.assertIn("# Suggested content order", guidance)
                self.assertIn("Coverage checklist", guidance)
                self.assertNotIn("before publication", guidance)
                self.assertNotIn("subject-expert review", guidance)
        general = tutorial_guidance(root, "general")
        self.assertIn("No exam-specific tutorial profile", general)
        self.assertNotIn("before publication", general)

    def test_exam_calibration_reaches_chapter_question_requests(self):
        from academic_content_pipeline.content_processors import QuestionGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            for standard, title in (("jee-advanced", "JEE Advanced"), ("jee_main", "JEE Main"),
                                    ("wbjee", "WBJEE"), ("neet_ug", "NEET UG")):
                with self.subTest(standard=standard):
                    requests = []
                    generator = QuestionGenerator(
                        communicator=SimpleNamespace(generate=lambda **kwargs: requests.append(kwargs) or
                            '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'),
                        ocr_engine=object(), languages=["english"], standards=standard,
                    )
                    def render(result, directory, stem, *args, **kwargs):
                        path = directory / (stem + ".xml")
                        path.write_text(result, encoding="utf-8")
                        return path
                    generator.renderer = SimpleNamespace(render=render)
                    generator.process_file(source, root / standard)
                    prompt = requests[0]["system_instruction"]
                    self.assertIn(f"# {title} tutorial profile", prompt)
                    self.assertIn(f"Difficulty is relative to {title}", prompt)
                    self.assertIn("runtime question types, counts and grading contracts take precedence", prompt)

    def test_expanded_exam_tutorial_guidance_reaches_generation(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            for standard, title in (("jee-advanced", "JEE Advanced"), ("jee_main", "JEE Main"),
                                    ("wbjee", "WBJEE"), ("neet_ug", "NEET UG")):
                for languages in (["english"], ["english", "bengali"], ["bengali"]):
                    with self.subTest(standard=standard, languages=languages):
                        requests = []
                        generator = TutorialGenerator(
                            communicator=SimpleNamespace(generate=lambda **kwargs: requests.append(kwargs) or
                                tutorial_html(languages)),
                            ocr_engine=object(), languages=languages, standards=standard,
                        )
                        def render(result, directory, stem, *args, **kwargs):
                            path = directory / (stem + ".html")
                            path.write_text(result, encoding="utf-8")
                            return path
                        generator.renderer = SimpleNamespace(render_html=render)
                        generator.process_file(source, root / standard)
                        prompt = requests[0]["contents"].text
                        system = requests[0]["system_instruction"]
                        combined = system + "\n" + prompt
                        self.assertIn(f"Difficulty is relative to {title}", prompt)
                        self.assertEqual(combined.count("# Tutorial teaching contract"), 1)
                        self.assertEqual(combined.count("at least six substantive worked examples and fifteen"), 1)
                        self.assertEqual(combined.count("STRICT NEGATIVE RULE"), 1)
                        self.assertIn(r"\(5\,\mathrm{kg}\)", system)
                        self.assertIn(r"\(\mathrm{CO_2}\)", system)
                        self.assertIn("translated unit names", system)
                        self.assertEqual(combined.count("[ORIGINALITY AND SOURCE USE]"), 1)
                        self.assertNotIn("# Originality and Source Use", prompt)
                        self.assertNotIn("LANGUAGE & FORMAT LAWS", prompt)
                        self.assertIn('data-tutorial-kind="concept"', prompt)
                        self.assertIn('data-tutorial-part="answer"', prompt)
                        self.assertIn('data-tutorial-part="solution"', prompt)
                        self.assertIn("- Generated Document: HTML\n- Final Artifacts: HTML", prompt)
                        self.assertEqual("Compare each translated block claim by claim" in prompt, len(languages) > 1)
                        if languages == ["english"]:
                            self.assertEqual(prompt.count("Write the entire tutorial in English only."), 1)
                            self.assertNotIn("বিকর্ষণ", combined)

    def test_chapter_question_exam_spec_selects_profile_and_rejects_conflict(self):
        from academic_content_pipeline.content_processors import QuestionGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text("exam_name: WBJEE\n", encoding="utf-8")
            requests = []
            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: requests.append(kwargs) or
                    '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'),
                ocr_engine=object(), languages=["english"], standards="general", spec_path=spec,
            )
            def render(result, directory, stem, *args, **kwargs):
                path = directory / (stem + ".xml")
                path.write_text(result, encoding="utf-8")
                return path
            generator.renderer = SimpleNamespace(render=render)
            generator.process_file(source, root / "output")
            self.assertIn("# WBJEE tutorial profile", requests[0]["system_instruction"])
            self.assertIn("Target Standards: WBJEE", requests[0]["contents"].text)
            conflict = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: self.fail("must not generate")),
                ocr_engine=object(), languages=["english"], standards="jee-main", spec_path=spec,
            )
            with self.assertRaisesRegex(ValueError, "standard conflicts"):
                conflict.process_file(source, root / "conflict")

    def test_tutorial_html_audit_checks_coverage_answers_and_language_pairs(self):
        html = tutorial_html(("english", "bengali"))
        validate_syllabus_html(html, ["Units"], ["english", "bengali"])
        cases = (
            (html.replace('data-syllabus-items="1"', 'data-syllabus-items="2"', 1), "Unknown syllabus item"),
            (html.replace('data-tutorial-part="solution">Reasoning', 'data-tutorial-part="solution">', 1),
             "Missing solution"),
            (html.replace('data-tutorial-id="q3" data-tutorial-language="bengali"',
                          'data-tutorial-id="different" data-tutorial-language="bengali"'),
             "block IDs or item mappings differ"),
            (html.replace('data-tutorial-id="e1"', 'data-tutorial-id="e0"', 1), "Duplicate tutorial block"),
            (html.replace('data-tutorial-id="q14" data-tutorial-language="english"',
                          'data-tutorial-id="q13" data-tutorial-language="english"'), "fewer than 15 question"),
            (html.replace('data-tutorial-id="e5" data-tutorial-language="english"',
                          'data-tutorial-id="e4" data-tutorial-language="english"'), "fewer than 6 example"),
            (html.replace("</html>", ""), "complete HTML5"),
        )
        for invalid, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate_syllabus_html(invalid, ["Units"], ["english", "bengali"])
        with self.assertRaisesRegex(ValueError, "coverage missing items \\[2\\]"):
            validate_syllabus_html(html, ["Units", "Measurements"], ["english", "bengali"])

    def test_tutorial_math_rejects_translated_text_inside_math_but_not_prose_or_code(self):
        validate_tutorial_math_html(
            r"<p>বন্ধন \(x = 2\)</p><script>var label = '\(বাংলা\)';</script>"
            r"<code>\(বাংলা\)</code><p>\(5\,\mathrm{kg}\), \(\mathrm{CO_2}\)</p>"
        )
        for expression in (r"\(\text{বন্ধন} = x\)", r"\[x = \mathrm{हिंदी}\]",
                           r"\(\text{பிணைப்பு} = x\)",
                           r"\(\text{&#2476;&#2494;&#2434;&#2482;&#2494;} = x\)"):
            with self.subTest(expression=expression), self.assertRaisesRegex(ValueError, "translated text"):
                validate_tutorial_math_html(f"<p>{expression}</p>")

    def test_tutorial_math_reports_each_offending_expression_with_line_number(self):
        html = (
            "<html>\n<body>\n"
            r"<p>\(\mu_{\text{পর্যবেক্ষিত}}\)</p>" "\n"
            r"<p>\[\text{বন্ধন ক্রম} = x\]</p>" "\n"
            "</body></html>"
        )
        with self.assertRaises(ValueError) as error:
            validate_tutorial_math_html(html)
        message = str(error.exception)
        self.assertIn("2 MathJax expression(s)", message)
        self.assertIn(r"line 3: \(\mu_{\text{পর্যবেক্ষিত}}\)", message)
        self.assertIn(r"line 4: \[\text{বন্ধন ক্রম} = x\]", message)

    def test_tutorial_review_saves_findings_and_preserves_failed_responses(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            requests = []
            responses = [tutorial_html(), '{"findings":[{"location":"q1","issue":"Check reasoning"}]}']
            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
                languages=["english"], standards="wbjee", review_tutorial=True,
            )
            def render(result, directory, stem, *args, **kwargs):
                path = directory / (stem + ".html")
                path.write_text(result, encoding="utf-8")
                return path
            generator.renderer = SimpleNamespace(render_html=render)
            output = generator.process_file(source, root / "output")
            report_path = next((root / "output").rglob("*_tutorial_review_*.json"))
            self.assertEqual(".reviews", report_path.parent.name)
            self.assertEqual(".tmp", report_path.parent.parent.name)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["findings"][0]["location"], "q1")
            self.assertEqual(report["draft_sha256"], hashlib.sha256(tutorial_html().encode()).hexdigest())
            self.assertTrue(output.exists())
            self.assertTrue(requests[1]["reset_session"])
            self.assertIn("tutorial_draft", requests[1]["contents"].text)
            self.assertIn("# WBJEE tutorial profile", requests[1]["system_instruction"])
            self.assertIn("suitable depth and difficulty", requests[1]["system_instruction"])

            responses.extend([tutorial_html(), '{"findings":[]}'])
            generator.process_file(source, root / "clean-output")
            clean_report = next((root / "clean-output").rglob("*_tutorial_review_*.json"))
            self.assertEqual([], json.loads(clean_report.read_text(encoding="utf-8"))["findings"])

            responses.extend([tutorial_html(), '{"findings":[{"location":"q1"}]}'])
            generator.renderer = SimpleNamespace(render_html=lambda *args: self.fail("must not render without review"))
            with self.assertRaisesRegex(ValueError, "Invalid tutorial review findings"):
                generator.process_file(source, root / "second-output")
            self.assertEqual(1, len(list((root / "second-output").rglob("*_response.txt"))))
            self.assertEqual(1, len(list((root / "second-output").rglob("*_draft.html"))))

            responses.extend([tutorial_html(), '{"findings":[{"location":"q1","issue":"bad","severity":"unknown"}]}'])
            with self.assertRaisesRegex(ValueError, "Invalid tutorial review findings"):
                generator.process_file(source, root / "bad-severity")

            responses.extend([tutorial_html(), 'not json'])
            with self.assertRaisesRegex(ValueError, "Invalid tutorial review JSON"):
                generator.process_file(source, root / "third-output")
            self.assertEqual(1, len(list((root / "third-output").rglob("*_response.txt"))))

            restarted_review = (
                '{"findings":[{"location":"q1","issue":"{\n'
                '  "findings": [{"location": "q1", "issue": "Recovered after restart"}]\n}'
            )
            responses.extend([tutorial_html(), restarted_review])
            generator.renderer = SimpleNamespace(render_html=render)
            generator.process_file(source, root / "restarted-review")
            recovered_report = next((root / "restarted-review").rglob("*_tutorial_review_*.json"))
            self.assertEqual(
                [{"location": "q1", "issue": "Recovered after restart"}],
                json.loads(recovered_report.read_text(encoding="utf-8"))["findings"],
            )

    def test_tutorial_fix_reviews_correction_before_rendering(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            original = tutorial_html()
            old_q0 = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            new_q0 = old_q0.replace("Reasoning", "Corrected reasoning", 1)
            corrected = original.replace(old_q0, new_q0, 1)
            patch_response = json.dumps({"edits": [{"old": old_q0, "new": new_q0}]})
            finding = '{"findings":[{"location":"q0","issue":"Incorrect calculation"}]}'
            responses = [original, finding, patch_response, '{"findings":[]}']
            requests = []

            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)

            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
                languages=["english"], standards="wbjee", fix_tutorial=True,
            )
            def render(result, directory, stem, *args, **kwargs):
                path = directory / (stem + ".html")
                path.write_text(result, encoding="utf-8")
                return path
            generator.renderer = SimpleNamespace(render_html=render)
            output = generator.process_file(source, root / "output")
            self.assertEqual(output.read_text(), corrected)
            self.assertEqual(len(requests), 4)
            self.assertTrue(all(request["use_code_execution"] for request in requests))
            self.assertTrue(requests[1]["reset_session"])
            self.assertFalse(requests[2]["reset_session"])
            self.assertFalse(requests[3]["reset_session"])
            self.assertEqual(requests[1]["system_instruction"], requests[2]["system_instruction"])
            self.assertEqual(requests[2]["system_instruction"], requests[3]["system_instruction"])
            self.assertIn("Incorrect calculation", requests[2]["contents"].text)
            self.assertNotIn("tutorial_draft", requests[2]["contents"].text)
            self.assertIn("previous_findings", requests[3]["contents"].text)
            self.assertIn("applied_edits", requests[3]["contents"].text)
            self.assertIn("## Fix the following issues\n\n1. **Location:** q0\n   **Issue:** Incorrect calculation",
                          requests[2]["contents"].text)
            self.assertIn("beyond screen or A4 print margins", requests[1]["system_instruction"])
            self.assertIn("content stays within the available screen width and the A4 printable area",
                          requests[2]["system_instruction"])
            self.assertIn("Do not hide, clip or omit content", requests[2]["system_instruction"])
            self.assertIn('"edits"', requests[2]["system_instruction"])
            self.assertEqual(2, len(list((root / "output").rglob("*_tutorial_review_*.json"))))
            self.assertEqual(1, len(list((root / "output").rglob("*_tutorial_fix_*_response.html"))))
            self.assertEqual(1, len(list((root / "output").rglob("*_tutorial_fix_*_edits.txt"))))

            advisory_only = '{"findings":[{"severity":"advisory","location":"style","issue":"Optional wrapper"}]}'
            responses.extend([original, advisory_only])
            generator.process_file(source, root / "advisory-clean")
            self.assertEqual(len(requests), 6)
            self.assertEqual(0, len(list((root / "advisory-clean").rglob("*_tutorial_fix_*_response.html"))))

            responses.extend([original, finding, patch_response, advisory_only])
            advisory_after_fix = generator.process_file(source, root / "advisory-after-fix")
            self.assertEqual(advisory_after_fix.read_text(), corrected)
            self.assertEqual(len(requests), 10)

            responses.extend([original, finding, patch_response, finding])
            generator.renderer = SimpleNamespace(render_html=lambda *args: self.fail("unresolved findings must not render"))
            with self.assertRaisesRegex(ValueError, "still has findings"):
                generator.process_file(source, root / "unresolved")
            self.assertEqual(2, len(list((root / "unresolved").rglob("*_tutorial_review_*.json"))))

            responses.extend([original, finding, json.dumps({"edits": [{"old": "missing target", "new": "x"}]})])
            with self.assertRaisesRegex(ValueError, "target not found"):
                generator.process_file(source, root / "missing-target")
            self.assertEqual(1, len(list((root / "missing-target").rglob("*_tutorial_fix_*_edits.txt"))))

            responses.extend([original, finding, json.dumps({"edits": [{"old": "Reasoning", "new": "Ambiguous"}]})])
            with self.assertRaisesRegex(ValueError, "must be unique"):
                generator.process_file(source, root / "ambiguous-target")

            responses.extend([original, finding, "<p>incomplete</p>"])
            with self.assertRaisesRegex(ValueError, "Invalid tutorial correction edits JSON"):
                generator.process_file(source, root / "invalid")
            self.assertEqual(1, len(list((root / "invalid").rglob("*_tutorial_fix_*_edits.txt"))))

            responses.extend([
                original,
                finding,
                json.dumps({"edits": [{"old": 'data-tutorial-id="q0"', "new": 'data-tutorial-id="new"'}]}),
            ])
            with self.assertRaisesRegex(ValueError, "changed block IDs"):
                generator.process_file(source, root / "changed-blocks")

    def test_fix_existing_tutorial_reviews_corrects_and_preserves_original(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            html = root / "unit.html"
            original = tutorial_html()
            old_q0 = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            new_q0 = old_q0.replace("Reasoning", "Corrected reasoning", 1)
            corrected = original.replace(old_q0, new_q0, 1)
            patch_response = json.dumps({"edits": [{"old": old_q0, "new": new_q0}]})
            html.write_text(original, encoding="utf-8")
            pdf = html.with_suffix(".pdf")
            pdf.write_bytes(b"existing pdf")
            requests = []
            responses = [json.dumps({"findings": [{"location": "q0", "issue": "wrong answer"}]}),
                         patch_response, '{"findings":[]}']
            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
                languages=["english"], standards="wbjee", fix_tutorial=True,
            )
            self.assertEqual(generator.fix_existing_html(source, html), html)
            self.assertEqual(html.read_text(), corrected)
            self.assertEqual(pdf.read_bytes(), b"existing pdf")
            self.assertEqual(len(requests), 3)
            self.assertTrue(all(request["use_code_execution"] for request in requests))
            self.assertEqual([request["reset_session"] for request in requests], [True, False, False])
            self.assertEqual(requests[0]["system_instruction"], requests[1]["system_instruction"])
            self.assertEqual(requests[1]["system_instruction"], requests[2]["system_instruction"])
            self.assertIn("wrong answer", requests[1]["contents"].text)
            self.assertIn("SI units", requests[1]["system_instruction"])
            self.assertIn("beyond screen or A4 print margins", requests[0]["system_instruction"])
            self.assertIn("content stays within the available screen width and the A4 printable area",
                          requests[1]["system_instruction"])
            drafts = list((root / ".tmp" / ".reviews").glob("*_draft.html"))
            self.assertIn(original, [path.read_text() for path in drafts])

            responses.append('{"findings":[]}')
            generator.fix_existing_html(source, html)
            self.assertEqual(html.read_text(), corrected)
            self.assertEqual(len(requests), 4)
            self.assertTrue(requests[3]["reset_session"])

    def test_fix_existing_tutorial_handles_invalid_or_concurrently_changed_html(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            html = root / "unit.html"
            invalid = "<html>old incomplete tutorial</html>"
            corrected = tutorial_html()
            html.write_text(invalid, encoding="utf-8")
            requests = []
            responses = ['{"findings":[]}', json.dumps({"edits": [{"old": invalid, "new": corrected}]}), '{"findings":[]}']
            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate), fix_tutorial=True,
            )
            generator.fix_existing_html(source, html)
            self.assertIn("Structural validation", requests[1]["contents"].text)
            self.assertEqual(html.read_text(), corrected)

            responses.extend(['{"findings":[{"location":"q1","issue":"wrong"}]}',
                              json.dumps({"edits": [{"old": "</html>", "new": ""}]})])
            with self.assertRaisesRegex(ValueError, "complete HTML5"):
                generator.fix_existing_html(source, html)
            self.assertEqual(html.read_text(), corrected)

            old_q0 = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            new_q0 = old_q0.replace("Reasoning", "New reasoning", 1)
            responses.extend(['{"findings":[{"location":"q1","issue":"still wrong"}]}',
                              json.dumps({"edits": [{"old": old_q0, "new": new_q0}]}),
                              '{"findings":[{"location":"q1","issue":"still wrong"}]}'])
            with self.assertRaisesRegex(ValueError, "still has findings"):
                generator.fix_existing_html(source, html)
            self.assertEqual(html.read_text(), corrected)

            def concurrent_change(**kwargs):
                html.write_text("changed by another process", encoding="utf-8")
                return '{"findings":[]}'
            generator.communicator = SimpleNamespace(generate=concurrent_change)
            with self.assertRaisesRegex(ValueError, "changed during review"):
                generator.fix_existing_html(source, html)
            self.assertEqual(html.read_text(), "changed by another process")

    def test_tutorial_correction_multiple_rounds_and_limit(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = tutorial_html()
            q0_base = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            q0_rounds = [q0_base.replace("Reasoning", f"Reasoning round {i}", 1) for i in range(1, 4)]
            corrected = [original.replace(q0_base, q0_rounds[i], 1) for i in range(3)]
            patches = [
                json.dumps({"edits": [{"old": q0_base if i == 0 else q0_rounds[i - 1], "new": q0_rounds[i]}]})
                for i in range(3)
            ]
            findings = [
                json.dumps({"findings": [{"location": f"q{i}", "issue": f"issue {i}"}]})
                for i in range(4)
            ]
            requests = []
            responses = [findings[0], patches[0], findings[1], patches[1], '{"findings":[]}']

            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)

            generator = TutorialGenerator(communicator=SimpleNamespace(generate=generate), fix_tutorial=True)
            result = generator._review_and_fix(original, "source", [], None, root, "tutorial")
            self.assertEqual(result, corrected[1])
            self.assertEqual([request["reset_session"] for request in requests], [True, False, False, False, False])
            self.assertIn("Reasoning round 1", requests[2]["contents"].text)
            self.assertIn("**Location:** q1", requests[3]["contents"].text)
            self.assertNotIn("tutorial_draft", requests[3]["contents"].text)
            responses.extend([findings[0], patches[0], findings[1], patches[1], findings[2],
                              patches[2], findings[3]])
            with self.assertRaisesRegex(ValueError, "correction limit reached"):
                generator._review_and_fix(original, "source", [], None, root, "limited")
            self.assertEqual(len(responses), 0)

            responses.extend([findings[0], patches[0], findings[0]])
            with self.assertRaisesRegex(ValueError, "findings unchanged"):
                generator._review_and_fix(original, "source", [], None, root, "unchanged")
            self.assertEqual(len(responses), 0)

    def test_existing_tutorial_resume_checks_identity_and_uses_saved_findings(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            html = root / "unit.html"
            original = tutorial_html()
            q0_base = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            q0_first = q0_base.replace("Reasoning", "First revision", 1)
            q0_second = q0_base.replace("Reasoning", "Final revision", 1)
            first = original.replace(q0_base, q0_first, 1)
            second = original.replace(q0_base, q0_second, 1)
            html.write_text(original, encoding="utf-8")
            finding = '{"findings":[{"location":"q1","issue":"wrong answer"}]}'
            responses = [finding, json.dumps({"edits": [{"old": q0_base, "new": q0_first}]}), finding]
            requests = []

            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)

            generator = TutorialGenerator(communicator=SimpleNamespace(generate=generate), fix_tutorial=True)
            with self.assertRaisesRegex(ValueError, "findings unchanged"):
                generator.fix_existing_html(source, html)
            checkpoints = list((root / ".tmp" / ".reviews").glob("*.resume.json"))
            checkpoint = next(
                path for path in checkpoints
                if json.loads((path.parent / json.loads(path.read_text())["report"]).read_text())["draft_sha256"]
                == hashlib.sha256(first.encode()).hexdigest()
            )
            legacy_dir = root / ".tmp" / "reviews"
            checkpoint.parent.rename(legacy_dir)
            checkpoint = legacy_dir / checkpoint.name
            self.assertEqual(html.read_text(), original)
            source.write_text(SYLLABUS + "\n# changed\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match"):
                generator.fix_existing_html(source, html, resume_review=checkpoint)
            source.write_text(SYLLABUS, encoding="utf-8")
            html.write_text(original + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match"):
                generator.fix_existing_html(source, html, resume_review=checkpoint)
            html.write_text(original, encoding="utf-8")
            generator.languages = ["hindi"]
            with self.assertRaisesRegex(ValueError, "does not match"):
                generator.fix_existing_html(source, html, resume_review=checkpoint)
            generator.languages = ["english"]
            report_name = json.loads(checkpoint.read_text())["report"]
            report_path = checkpoint.parent / report_name
            report_contents = report_path.read_text()
            report_path.write_text(report_contents + "\n")
            with self.assertRaisesRegex(ValueError, "review report has changed"):
                generator.fix_existing_html(source, html, resume_review=checkpoint)
            report_path.write_text(report_contents)
            draft_path = checkpoint.parent / (report_path.stem + "_draft.html")
            draft_path.write_text(first + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid or has changed"):
                generator.fix_existing_html(source, html, resume_review=checkpoint)
            draft_path.write_text(first, encoding="utf-8")
            responses.extend([json.dumps({"edits": [{"old": q0_first, "new": q0_second}]}), '{"findings":[]}'])
            generator.fix_existing_html(source, html, resume_review=checkpoint)
            self.assertTrue(list((root / ".tmp" / ".reviews").glob("*_tutorial_review_*.json")))
            self.assertEqual(html.read_text(), second)
            self.assertEqual(len(requests), 5)
            self.assertTrue(requests[3]["reset_session"])
            self.assertFalse(requests[4]["reset_session"])
            self.assertIn("First revision", requests[3]["contents"].text)
            self.assertIn("wrong answer", requests[3]["contents"].text)

    def test_tutorial_review_prompt_change_is_opt_in_and_keeps_checkpoint_provenance(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            html = root / "unit.html"
            original = tutorial_html()
            q0_base = (
                'data-tutorial-id="q0" data-tutorial-language="english" data-syllabus-items="1">'
                '<p>Question</p><p data-tutorial-part="answer">A</p>'
                '<p data-tutorial-part="solution">Reasoning</p>'
            )
            q0_first = q0_base.replace("Reasoning", "First revision", 1)
            q0_final = q0_base.replace("Reasoning", "Final revision", 1)
            first = original.replace(q0_base, q0_first, 1)
            final = original.replace(q0_base, q0_final, 1)
            html.write_text(original, encoding="utf-8")
            finding = '{"findings":[{"location":"q1","issue":"wrong answer"}]}'
            responses = [
                finding,
                json.dumps(
                    {"edits": [{"old": q0_base, "new": q0_first}]}
                ),
                finding,
            ]

            def generate(**_kwargs):
                return responses.pop(0)

            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
                fix_tutorial=True,
            )
            with self.assertRaisesRegex(ValueError, "findings unchanged"):
                generator.fix_existing_html(source, html)
            checkpoint = next(
                (root / ".tmp" / ".reviews").glob("*.resume.json")
            )
            with patch.object(
                generator,
                "_build_review_instruction",
                return_value="changed review system prompt",
            ):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    generator.fix_existing_html(
                        source, html, resume_review=checkpoint
                    )

                generator.allow_prompt_changes = True
                responses.extend([
                    json.dumps(
                        {
                            "edits": [
                                {
                                    "old": "First revision",
                                    "new": "Final revision",
                                }
                            ]
                        }
                    ),
                    '{"findings":[]}',
                ])
                generator.fix_existing_html(
                    source, html, resume_review=checkpoint
                )
            saved_checkpoint = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(len(saved_checkpoint["prompt_change_history"]), 1)
            self.assertNotEqual(
                saved_checkpoint["prompt_change_history"][0]["old_prompts"],
                saved_checkpoint["prompt_change_history"][0]["new_prompts"],
            )
            self.assertEqual(html.read_text(encoding="utf-8"), final)

    def test_invalid_tutorial_math_is_saved_before_rendering_for_markdown(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: r"<p>\(\text{বাংলা}\)</p>"),
            )
            generator.renderer = SimpleNamespace(render_html=lambda *args: self.fail("must not render invalid math"))
            with self.assertRaisesRegex(ValueError, "translated text"):
                generator.process_file(source, root / "output")
            self.assertEqual(1, len(list((root / "output").rglob("*_tutorial_failed_*.html"))))

    def test_multilingual_tutorial_math_is_repaired_before_rendering(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            responses = [
                r"<p>\(\text{বাংলা}\)</p>",
                r"<p>বাংলা লেখা: \(\mu\)</p>",
            ]
            requests = []
            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)

            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
            )
            rendered = []
            def render(result, directory, stem, *args, **kwargs):
                rendered.append(result)
                path = directory / f"{stem}.html"
                path.write_text(result, encoding="utf-8")
                return path
            generator.renderer = SimpleNamespace(render_html=render)
            output = generator.process_file(source, root / "output")
            self.assertTrue(output.is_file())
            self.assertEqual(len(requests), 2)
            self.assertTrue(any("Repair only prohibited" in str(request["system_instruction"])
                                for request in requests))
            self.assertEqual(len(list((root / "output").rglob("*_tutorial_math_repair_*.html"))), 1)
            self.assertEqual(len(list((root / "output").rglob("*_tutorial_math_original_*.html"))), 1)

    def test_skip_math_validation_preserves_other_generation_checks(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "chapter.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            math = r"\(\text{मोलर द्रव्यमान}\)"
            valid_html = tutorial_html().replace("Concept", f"Concept {math}", 1)
            responses = [valid_html, valid_html.replace('data-tutorial-part="answer"', "")]
            requests = []

            def generate(**kwargs):
                requests.append(kwargs)
                return responses.pop(0)

            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=generate),
                skip_html_mathjax_validation=True,
            )
            rendered = []
            generator.renderer = SimpleNamespace(
                render_html=lambda result, directory, stem, *args, **kwargs:
                    rendered.append(result) or directory / f"{stem}.html",
            )
            generator.process_file(source, root / "output")
            self.assertEqual(rendered, [valid_html])
            self.assertEqual(len(requests), 1)
            with self.assertRaisesRegex(ValueError, "Missing answer"):
                generator.process_file(source, root / "output")
            self.assertEqual(len(requests), 2)

    def test_skip_math_validation_during_review_and_correction(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = tutorial_html().replace("Concept", r"Concept \(\text{मोल}\)", 1)
            corrected = original.replace("Reasoning", "Corrected reasoning", 1)
            finding = {"severity": "blocking", "location": "q0", "issue": "wrong reasoning"}
            generator = TutorialGenerator(
                communicator=SimpleNamespace(), fix_tutorial=True,
                skip_html_mathjax_validation=True,
            )
            for resume in (None, (original, [finding])):
                with self.subTest(resume=resume is not None), \
                     patch.object(generator, "_review_draft", side_effect=[([finding], root / "report.json"), ([], root / "clean.json")] if resume is None else [([], root / "clean.json")]), \
                     patch.object(generator, "_fix_reviewed_tutorial", return_value=(corrected, [])):
                    result = generator._review_and_fix(
                        original, "source", [], None, root, "tutorial",
                        check_original=True, resume=resume,
                    )
                self.assertEqual(result, corrected)

    def test_syllabus_tutorial_prompt_and_audit_are_applied_before_rendering(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "unit.yaml"
            source.write_text(SYLLABUS, encoding="utf-8")
            requests = []
            generator = TutorialGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: requests.append(kwargs) or tutorial_html()),
                languages=["english"], standards="wbjee",
            )
            def render(result, directory, stem, *args, **kwargs):
                path = directory / (stem + ".html")
                path.write_text(result, encoding="utf-8")
                return path
            generator.renderer = SimpleNamespace(render_html=render)
            generator.process_file(source, root / "output")
            prompt = requests[0]["contents"].text
            self.assertIn("# WBJEE tutorial profile", prompt)
            self.assertIn("1. SI units", prompt)
            self.assertIn('data-tutorial-kind="concept"', prompt)
            self.assertIn("state the assumptions and range of validity", prompt)
            self.assertIn("only when answering it actually assesses that item", prompt)
            self.assertIn("STRICT NEGATIVE RULE", requests[0]["system_instruction"])
            self.assertIn("Never place natural-language words", requests[0]["system_instruction"])
            self.assertIn("- Generated Document: HTML\n- Final Artifacts: HTML", prompt)
            self.assertNotIn("numerical, assertion-reason, or matching", prompt)

            generator.communicator = SimpleNamespace(generate=lambda **kwargs: "<html>incomplete</html>")
            generator.renderer = SimpleNamespace(render_html=lambda *args: self.fail("must not render invalid output"))
            with self.assertRaisesRegex(ValueError, "complete HTML5"):
                generator.process_file(source, root / "output")
            self.assertEqual(1, len(list((root / "output").rglob("*_tutorial_failed_*.html"))))

    def test_tutorial_bilingual_multiple_item_coverage(self):
        for item_count in (3, 22):
            with self.subTest(item_count=item_count):
                items = [f"Concept {number}" for number in range(1, item_count + 1)]
                html = tutorial_html(("english", "bengali"), item_count=item_count)
                validate_syllabus_html(html, items, ["english", "bengali"])
                invalid = html.replace(f'data-syllabus-items="{item_count}"', 'data-syllabus-items="2"')
                with self.assertRaisesRegex(ValueError, rf"coverage missing items \[{item_count}\]"):
                    validate_syllabus_html(invalid, items, ["english", "bengali"])

    def test_tutorial_metadata_matches_html_and_tex_final_artifacts(self):
        from academic_content_pipeline.content_processors import TutorialGenerator

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "chapter.md"
            source.write_text("# Chapter\nContent", encoding="utf-8")
            for engine, generate_pdf, document, artifacts in (
                ("html", False, "HTML", "HTML"),
                ("html", True, "HTML", "HTML and PDF"),
                ("tex", True, "XeLaTeX", "PDF"),
            ):
                with self.subTest(engine=engine, generate_pdf=generate_pdf):
                    requests = []
                    generator = TutorialGenerator(
                        communicator=SimpleNamespace(generate=lambda **kwargs: requests.append(kwargs) or "draft"),
                        languages=["english"], standards="wbjee", pdf_engine=engine, generate_pdf=generate_pdf,
                    )
                    def render(result, directory, stem, *args, **kwargs):
                        path = directory / (stem + (".pdf" if generate_pdf else ".html"))
                        path.write_text(result, encoding="utf-8")
                        return path
                    generator.renderer = SimpleNamespace(render=render, render_html=render)
                    generator.process_file(source, root / f"{engine}-{generate_pdf}")
                    prompt = requests[0]["contents"].text
                    self.assertIn(f"- Generated Document: {document}\n- Final Artifacts: {artifacts}", prompt)
                    self.assertEqual(1, prompt.count("# Suggested content order"))


if __name__ == "__main__":
    unittest.main()
