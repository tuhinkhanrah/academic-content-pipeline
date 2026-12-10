import hashlib
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_path_mirrored_question_generation import (
    build_output_dir,
    build_output_prefix,
    load_separate_question_type_suffixes,
    main as question_batch_main,
)
from run_path_mirrored_tutorial import main as tutorial_batch_main
from academic_content_pipeline.content_processors import (
    QuestionGenerator,
    TutorialGenerator,
    build_tutorial_language_instruction,
)
from academic_content_pipeline.mistral_ocr import MistralOCREngine, OCRResult
from academic_content_pipeline.moodle_categories import build_category_path
from academic_content_pipeline.artifact_translator import translate_assessment_artifact
from academic_content_pipeline.processors.question_requests import (
    QuestionRequestSession,
)
from academic_content_pipeline.chapter_sources import load_chapter_text
import academic_content_pipeline.unified_pipeline as unified_pipeline
from academic_content_pipeline.unified_pipeline import main as pipeline_main


class QuestionGenerationOutputDirTests(unittest.TestCase):
    def test_question_master_prompt_only_reuse_requires_opt_in_and_matching_inputs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            calls = []

            class Communicator:
                model_name = "test-model"

                def generate(self, **kwargs):
                    calls.append(kwargs)
                    return f"generated-{len(calls)}"

            generator = SimpleNamespace(
                communicator=Communicator(),
                translate_to=["bengali"],
                output_format="pdf",
                pdf_engine="html",
                tags="",
                difficulty_mix=None,
                separate_by_question_type=False,
                num_papers=1,
                force_overwrite=False,
                allow_prompt_changes=False,
            )

            def generate(prompt_text, prompt_hash, request_context):
                request = QuestionRequestSession(
                    generator=generator,
                    input_file=root / "chapter.md",
                    paper_dir=root,
                    prompt_dir=root / "prompts",
                    master_cache_dir=root / "masters",
                    generation_question_count=1,
                    markdown_text="unchanged chapter",
                    paper_header="",
                    question_type_contract="",
                    question_count_contract="",
                    system_instruction="unchanged system",
                    validate_generated_xml=lambda artifact, _count: artifact,
                    prompt_sha256={"request_template": prompt_hash},
                    request_context=request_context,
                )
                with patch(
                    "academic_content_pipeline.processors.question_requests.load_prompt_template",
                    return_value=prompt_text,
                ):
                    return request.generate(
                        ["english"], "chapter_english", "english_master"
                    )

            self.assertEqual(
                generate("old request", "old", {"scoring": "same"}),
                "generated-1",
            )
            generator.allow_prompt_changes = True
            self.assertEqual(
                generate("new request", "new", {"scoring": "same"}),
                "generated-1",
            )
            self.assertEqual(len(calls), 1)
            cache_path = root / "masters" / "chapter_english.json"
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cache["prompt_sha256"], {"request_template": "old"})
            self.assertEqual(
                cache["active_prompt_sha256"], {"request_template": "new"}
            )
            self.assertEqual(len(cache["prompt_change_history"]), 1)

            self.assertEqual(
                generate(
                    "changed scoring",
                    "newer",
                    {"scoring": "changed"},
                ),
                "generated-2",
            )
            self.assertEqual(len(calls), 2)

    def test_question_master_prompt_cache_remains_strict_by_default(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            calls = []

            class Communicator:
                model_name = "test-model"

                def generate(self, **kwargs):
                    calls.append(kwargs)
                    return f"generated-{len(calls)}"

            generator = SimpleNamespace(
                communicator=Communicator(),
                translate_to=["hindi"],
                output_format="pdf",
                pdf_engine="html",
                tags="",
                difficulty_mix=None,
                separate_by_question_type=False,
                num_papers=1,
                force_overwrite=False,
                allow_prompt_changes=False,
            )

            def generate(prompt_text, prompt_hash):
                request = QuestionRequestSession(
                    generator,
                    root / "chapter.md",
                    root,
                    root / "prompts",
                    root / "masters",
                    1,
                    "same source",
                    "",
                    "",
                    "",
                    system_instruction="same system",
                    validate_generated_xml=lambda artifact, _count: artifact,
                    prompt_sha256={"template": prompt_hash},
                    request_context={"scoring": "same"},
                )
                with patch(
                    "academic_content_pipeline.processors.question_requests.load_prompt_template",
                    return_value=prompt_text,
                ):
                    return request.generate(
                        ["english"], "chapter_english", "english_master"
                    )

            generate("first prompt", "first")
            generate("second prompt", "second")
            self.assertEqual(len(calls), 2)

    def test_separate_generated_types_finalize_custom_grading_and_reuse_valid_outputs(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Motion", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "total_questions: 2\nquestion_types:\n  mode: exact\n  types:\n"
                "  - type: multiple-correct\n    count: 1\n"
                "  - type: numerical-answer\n    count: 1\n"
                "grading_profiles:\n"
                "- mode: conditional-multiple-choice\n  correct: 4\n  incorrect: -1\n"
                "  unanswered: 0\n  partial: true\n  partial-per-correct: 1\n"
                "- mode: numerical\n  correct: 4\n  incorrect: -1\n  unanswered: 0\n",
                encoding="utf-8",
            )
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                self.assertIn("grading-policy:policy-2", kwargs["system_instruction"])
                if len(calls) == 1:
                    return "<quiz>"
                if "multiple_correct" in kwargs["output_filename"]:
                    return (
                        '<quiz><question type="multichoice"><name><text>Multi</text></name>'
                        '<single>false</single><answer fraction="100"><text>A</text></answer>'
                        '<answer fraction="0"><text>B</text></answer></question></quiz>'
                    )
                return (
                    '<quiz><question type="numerical"><name><text>Numeric</text></name>'
                    '<answer fraction="100"><text>2</text><tolerance>0</tolerance>'
                    '</answer></question></quiz>'
                )

            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(), spec_path=spec,
                separate_by_question_type=True, source_root=root,
            )
            paths = generator.process_file(source, root / "output")
            self.assertEqual(len(calls), 3)
            types = {q.get("type") for path in paths if path.suffix == ".xml"
                     for q in ET.parse(path).getroot() if q.get("type") != "category"}
            self.assertEqual(types, {"bsconditional", "bsnegativenum"})
            self.assertIn("Easy 20%, Medium 50%, Hard 30%", calls[0]["contents"].text)
            self.assertIn(
                "Chapter Questions (1 questions total): Easy = exactly 0 questions (20%); "
                "Medium = exactly 1 questions (50%); Hard = exactly 0 questions (30%).",
                calls[0]["contents"].text,
            )
            generator.process_file(source, root / "output")
            self.assertEqual(len(calls), 3)

    def test_translation_retries_xml_and_structure_errors_before_caching(self):
        source = (
            '<quiz><question type="multichoice"><name><text>One</text></name>'
            '<questiontext><text>Original</text></questiontext>'
            '<answer fraction="100"><text>A</text></answer></question></quiz>'
        )
        responses = iter([
            "<quiz><question>",
            source.replace('fraction="100"', 'fraction="0"'),
            source.replace("Original", "Original translated"),
        ])
        calls = []

        def generate(**kwargs):
            calls.append(kwargs)
            return next(responses)

        with tempfile.TemporaryDirectory() as temporary_directory:
            snapshot = Path(temporary_directory) / "translation.md"
            translated = translate_assessment_artifact(
                SimpleNamespace(generate=generate), source, "bengali", "xml",
                output_filename="translated.xml", prompt_snapshot_path=snapshot,
            )
            self.assertEqual(len(calls), 3)
            self.assertIn("failed XML validation", calls[1]["contents"])
            self.assertIn('fraction="100"', translated)
            translated_again = translate_assessment_artifact(
                SimpleNamespace(generate=lambda **kwargs: self.fail("unexpected generation")),
                source, "bengali", "xml", output_filename="translated.xml",
                prompt_snapshot_path=snapshot,
            )
            self.assertEqual(translated, translated_again)
            cache_path = snapshot.parent / "translation_chunks" / "translated.xml.part_001.json"
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            cache["translated_chunk"] = "<quiz>"
            cache_path.write_text(json.dumps(cache), encoding="utf-8")
            recovered = translate_assessment_artifact(
                SimpleNamespace(generate=lambda **kwargs: source.replace("Original", "Original translated")),
                source, "bengali", "xml", output_filename="translated.xml",
                prompt_snapshot_path=snapshot,
            )
            self.assertEqual(translated, recovered)

    def test_translation_chunk_reuses_only_prompt_changes_and_records_origin(self):
        source = (
            '<quiz><question type="multichoice"><name><text>One</text></name>'
            '<questiontext><text>Original</text></questiontext>'
            '<answer fraction="100"><text>A</text></answer></question></quiz>'
        )
        changed_source = source.replace("Original", "Different")
        responses = []

        def generate(**kwargs):
            responses.append(kwargs)
            return (
                changed_source.replace("Different", "Different translated")
                if len(responses) > 1
                else source.replace("Original", "Original translated")
            )

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            prompt_dir = root / "translator"
            prompt_dir.mkdir()
            template = prompt_dir / "xml.md"
            system = prompt_dir / "system.md"
            template.write_text(
                "Translate {target_language}: {source_artifact}",
                encoding="utf-8",
            )
            system.write_text("System prompt v1", encoding="utf-8")
            snapshot = root / "translation.md"
            communicator = SimpleNamespace(generate=generate, model_name="test")
            with patch(
                "academic_content_pipeline.artifact_translator.TRANSLATOR_PROMPT_DIR",
                prompt_dir,
            ):
                original_translation = translate_assessment_artifact(
                    communicator,
                    source,
                    "bengali",
                    "xml",
                    output_filename="translated.xml",
                    prompt_snapshot_path=snapshot,
                )
                template.write_text(
                    "Revised translation {target_language}: {source_artifact}",
                    encoding="utf-8",
                )
                reused_translation = translate_assessment_artifact(
                    SimpleNamespace(
                        generate=lambda **kwargs: self.fail(
                            "prompt-only cache should be reused"
                        ),
                        model_name="test",
                    ),
                    source,
                    "bengali",
                    "xml",
                    output_filename="translated.xml",
                    prompt_snapshot_path=snapshot,
                    allow_prompt_changes=True,
                )
                self.assertEqual(reused_translation, original_translation)
                self.assertEqual(len(responses), 1)
                cache_path = (
                    snapshot.parent
                    / "translation_chunks"
                    / "translated.xml.part_001.json"
                )
                cache = json.loads(cache_path.read_text(encoding="utf-8"))
                self.assertEqual(len(cache["prompt_change_history"]), 1)
                self.assertNotEqual(
                    cache["result_prompt_sha256"],
                    cache["active_prompt_sha256"],
                )

                changed_result = translate_assessment_artifact(
                    communicator,
                    changed_source,
                    "bengali",
                    "xml",
                    output_filename="translated.xml",
                    prompt_snapshot_path=snapshot,
                    allow_prompt_changes=True,
                )
                self.assertIn("Different translated", changed_result)
                self.assertEqual(len(responses), 2)

    def test_invalid_xml_and_grading_are_retried_before_output(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "total_questions: 1\n"
                "grading_profiles:\n- mode: single-choice\n"
                "  correct: 4\n  incorrect: -1\n  unanswered: 0\n"
                "question_types:\n  mode: exact\n  types:\n"
                "  - type: conceptual-mcq\n    count: 1\n",
                encoding="utf-8",
            )
            valid = (
                '<quiz><question type="multichoice"><name><text>One</text></name>'
                '<defaultgrade>4</defaultgrade><penalty>0</penalty><single>true</single>'
                '<answer fraction="100"/><answer fraction="-25"/></question></quiz>'
            )
            responses = iter([
                '<quiz><question type="multichoice">Broken & text</question></quiz>',
                valid.replace('fraction="-25"', 'fraction="0"'),
                valid,
            ])
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                return next(responses)

            paths = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                spec_path=spec,
                separate_by_question_type=True,
                source_root=root,
            ).process_file(source, root / "output")
            self.assertEqual(len(calls), 3)
            self.assertIn("failed XML validation", calls[1]["contents"].text)
            self.assertIn("configured single-choice grading", calls[2]["contents"].text)
            self.assertEqual(len(list((root / "output" / ".failed").glob("*.xml"))), 2)
            self.assertTrue(any(path.suffix == ".xml" for path in paths))

    def test_non_separate_generation_retries_invalid_structure(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            responses = iter([
                '<quiz><question type="multichoice"/>',
                '<quiz><question type="multichoice"/></quiz>',
            ])
            calls = []
            def generate(**kwargs):
                calls.append(kwargs)
                return next(responses)
            result = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                source_root=root,
            ).process_file(source, root / "output")
            self.assertEqual(len(calls), 2)
            self.assertEqual(result.suffix, ".xml")

    def test_dynamic_generation_accepts_an_empty_quiz_when_no_questions_fit(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                return "<quiz></quiz>"

            output = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                source_root=root,
            ).process_file(source, root / "output")

            self.assertEqual(len(calls), 1)
            quiz = ET.parse(output).getroot()
            self.assertEqual(quiz.tag, "quiz")
            self.assertEqual(
                sum(question.get("type") != "category" for question in quiz.findall("question")),
                0,
            )

    def test_exact_generation_retries_an_empty_quiz(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "total_questions: 1\n"
                "question_types:\n  mode: exact\n  types:\n"
                "  - type: conceptual-mcq\n    count: 1\n",
                encoding="utf-8",
            )
            question = (
                '<quiz><question type="multichoice"><name><text>One</text></name>'
                '<questiontext><text>Question</text></questiontext>'
                '<answer fraction="100"><text>A</text></answer></question></quiz>'
            )
            responses = iter(["<quiz></quiz>", question])
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                return next(responses)

            output = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                spec_path=spec,
                source_root=root,
            ).process_file(source, root / "output")

            self.assertEqual(len(calls), 2)
            self.assertIn("Moodle XML contains no questions", calls[1]["contents"].text)
            quiz = ET.parse(output).getroot()
            self.assertEqual(
                sum(question.get("type") != "category" for question in quiz.findall("question")),
                1,
            )

    def test_syntax_repair_preserves_parseable_questions_or_regenerates(self):
        question = '<question type="multichoice"><name><text>One</text></name></question>'
        broken = '<question type="multichoice"><name><text>Broken & text</text></name></question>'
        malformed = f"<quiz>{question}{broken}</quiz>"
        corrected = malformed.replace("Broken & text", "Broken &amp; text")
        for repair, expected_calls in (
            (corrected, 2),
            (corrected.replace("One", "Changed"), 3),
            (corrected.replace(question, ""), 3),
        ):
            with self.subTest(repair=repair), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                source = root / "chapter.md"
                source.write_text("# Chapter", encoding="utf-8")
                responses = iter([malformed, repair, corrected])
                calls = []

                def generate(**kwargs):
                    calls.append(kwargs)
                    return next(responses)

                output = QuestionGenerator(
                    communicator=SimpleNamespace(generate=generate),
                    ocr_engine=object(), source_root=root, repair_invalid_xml=True,
                ).process_file(source, root / "output")
                self.assertEqual(len(calls), expected_calls)
                self.assertIn(malformed, calls[1]["contents"].text)
                self.assertIn("XML parser error:", calls[1]["contents"].text)
                self.assertEqual(ET.parse(output).getroot().find(".//name/text").text, "One")
                artifacts = list((root / "output" / ".failed").glob("*_repair_*"))
                self.assertEqual(len(artifacts), 2)

    def test_separate_generation_retries_wrong_question_count(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "total_questions: 2\nquestion_types:\n  mode: exact\n  types:\n"
                "  - type: conceptual-mcq\n    count: 2\n", encoding="utf-8",
            )
            question = '<question type="multichoice"><name><text>One</text></name></question>'
            responses = iter([f"<quiz>{question}</quiz>", f"<quiz>{question}{question}</quiz>"])
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                return next(responses)

            paths = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(), spec_path=spec, separate_by_question_type=True,
                source_root=root, repair_invalid_xml=True,
            ).process_file(source, root / "output")
            self.assertEqual(len(calls), 2)
            self.assertIn("expected exactly 2", calls[1]["contents"].text)
            self.assertNotIn("repair malformed XML", calls[1]["purpose"])
            quiz = ET.parse(next(path for path in paths if path.suffix == ".xml")).getroot()
            self.assertEqual(sum(question.get("type") != "category" for question in quiz), 2)

    def test_separate_suffixes_resolve_current_catalog_names_and_ids(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            spec = Path(temporary_directory) / "spec.yaml"
            spec.write_text(
                "question_types:\n  mode: exact\n  types:\n"
                "  - type: mcq-calculation-001\n    count: 1\n"
                "  - type: numerical-answer\n    count: 1\n",
                encoding="utf-8",
            )
            self.assertEqual(["calculation_mcq", "numerical_answer"],
                             load_separate_question_type_suffixes(spec))
            spec.write_text(spec.read_text().replace("numerical-answer", "MCQ_NUM_001"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unknown question type"):
                load_separate_question_type_suffixes(spec)

    def test_mirrored_generation_can_select_one_source_file(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source_root.mkdir()
            (source_root / "one.md").write_text("# One", encoding="utf-8")
            (source_root / "two.md").write_text("# Two", encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                result = question_batch_main([
                    "--source-root", str(source_root), "--output-root", str(root / "output"),
                    "--source-file", "one.md", "--dry-run",
                ])
            self.assertEqual(result, 0)
            self.assertIn(str(source_root / "one.md"), output.getvalue())
            self.assertNotIn(str(source_root / "two.md"), output.getvalue())
            with self.assertRaises(SystemExit):
                question_batch_main([
                    "--source-root", str(source_root), "--output-root", str(root / "output"),
                    "--source-file", "../outside.md",
                ])

    def test_question_generation_without_top_category(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "exam" / "chapter.md"
            source.parent.mkdir()
            source.write_text("# Chapter", encoding="utf-8")
            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: (
                    '<quiz><question type="multichoice"><name><text>One</text></name>'
                    '</question></quiz>'
                )),
                ocr_engine=object(),
                languages=["english"],
                source_root=root,
            )
            result = generator.process_file(source, root / "out")
            path = result[0] if isinstance(result, list) else result
            self.assertEqual(
                ET.parse(path).getroot()[0].findtext("category/text"),
                "$module$/top/exam/chapter/english",
            )

    def test_separate_type_translation_uses_cached_master_without_category(self):
        xml = '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "total_questions: 1\nquestion_types:\n  mode: exact\n"
                "  types:\n  - type: conceptual-mcq\n    count: 1\n",
                encoding="utf-8",
            )
            options = dict(
                communicator=SimpleNamespace(generate=lambda **kwargs: xml),
                ocr_engine=object(),
                languages=["english"],
                spec_path=spec,
                separate_by_question_type=True,
                top_category="Bank",
                source_root=root,
            )
            QuestionGenerator(**options).process_file(source, root / "out")
            seen = []

            def translate(communicator, artifact, *args, **kwargs):
                seen.append(ET.fromstring(artifact))
                return artifact

            with patch("academic_content_pipeline.processors.question_types_workflow.translate_assessment_artifact", side_effect=translate):
                paths = QuestionGenerator(**options, translate_to=["bengali"]).process_file(source, root / "out")
            self.assertEqual(len(seen), 1)
            self.assertEqual([q.get("type") for q in seen[0]], ["multichoice"])
            translated = next(path for path in paths if "english_bengali" in path.name)
            self.assertEqual(
                ET.parse(translated).getroot()[0].findtext("category/text"),
                "$module$/top/Bank/chapter/english_bengali",
            )

    def test_checkpoint_mismatch_identifies_content_and_settings(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.yaml"
            source.write_text(
                "schema_version: 1\ndocument_type: chapter-syllabus\nid: chapter\n"
                "title: Current chapter\norder: 1\nplaceholder: false\n"
                "topics:\n  - title: Topic\n    subtopics: [Detail]\n",
                encoding="utf-8",
            )
            spec = root / "spec.yaml"
            spec_text = (
                "exam_name: NEET UG\n"
                "total_questions: 1\n"
                "grading_profiles:\n  - mode: single-choice\n"
                "    correct: 4\n    incorrect: -1\n    unanswered: 0\n"
                "question_types:\n  mode: adaptive\n  types:\n"
                "  - type: conceptual-mcq\n    weight: 1.0\n"
            )
            spec.write_text(spec_text, encoding="utf-8")
            output = root / "output"
            output.mkdir()
            manifest = output / "chapter_neet_ug_english_question_types.json"
            saved_hash = hashlib.sha256(b"# Old chapter\n").hexdigest()
            current_hash = hashlib.sha256(load_chapter_text(source).encode()).hexdigest()
            self.assertNotEqual(hashlib.sha256(source.read_bytes()).hexdigest(), current_hash)
            checkpoint = {
                "status": "in_progress", "target_questions": 2, "output_integrity": {},
                "languages": ["hindi"], "translate_to": ["bengali"],
                "source_sha256": saved_hash, "spec_sha256": "a" * 64,
                "spec": {"format": "yaml", "content": spec_text},
            }
            manifest.write_text(json.dumps(checkpoint), encoding="utf-8")
            options = dict(
                communicator=SimpleNamespace(generate=lambda **kwargs: self.fail("unexpected generation")),
                ocr_engine=object(), spec_path=spec, separate_by_question_type=True,
                source_root=root,
            )
            generator = QuestionGenerator(**options, adaptive_spec_manifest_path=manifest)
            with self.assertRaises(ValueError) as failure:
                generator.process_file(source, output, output_dir_is_work_dir=True)
            message = str(failure.exception)
            self.assertIn(str(manifest), message)
            self.assertIn(f"chapter content SHA-256 ({source}", message)
            self.assertIn(f"checkpoint={saved_hash}, current={current_hash}", message)
            self.assertIn("target questions: checkpoint=2, current=1", message)
            self.assertIn("languages: checkpoint=['hindi'], current=['english']", message)
            self.assertIn("translations: checkpoint=['bengali'], current=[]", message)
            self.assertNotIn("spec file SHA-256", message)

            checkpoint.update(target_questions=1, languages=["english"], translate_to=[],
                              source_sha256=current_hash)
            manifest.write_text(json.dumps(checkpoint), encoding="utf-8")
            with self.assertRaises(ValueError) as failure:
                QuestionGenerator(**options).process_file(source, output, output_dir_is_work_dir=True)
            self.assertIn(
                f"spec file SHA-256 ({spec}): checkpoint={'a' * 64!r}, "
                f"current={hashlib.sha256(spec_text.encode()).hexdigest()}",
                str(failure.exception),
            )

    def test_question_generator_resumes_using_embedded_spec(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source_text = "# Chapter\nChapter content."
            source.write_text(source_text, encoding="utf-8")
            output_dir = root / "output"
            output_dir.mkdir()
            old_spec = (
                "exam_name: NEET UG\n"
                "total_questions: 1\n"
                "grading_profiles:\n  - mode: single-choice\n"
                "    correct: 4\n    incorrect: -1\n    unanswered: 0\n"
                "question_types:\n"
                "  mode: adaptive\n"
                "  types:\n"
                "  - type: conceptual-mcq\n"
                "    weight: 1.0\n"
            )
            new_spec = root / "new-spec.yaml"
            new_spec.write_text(
                old_spec.replace("NEET UG", "Updated Exam").replace(
                    "total_questions: 1", "total_questions: 2"
                ),
                encoding="utf-8",
            )
            embedded_spec = {"format": "yaml", "content": old_spec}
            manifest = output_dir / "chapter_neet_ug_english_question_types.json"
            manifest.write_text(
                json.dumps({
                    "status": "in_progress",
                    "grading_contract_version": "moodle-grading-v6",
                    "target_questions": 1,
                    "allocated_questions": 1,
                    "question_types": [{"type": "conceptual-mcq", "count": 1}],
                    "files": ["chapter_neet_ug_english_conceptual_mcq.xml"],
                    "completed_files": [],
                    "output_integrity": {},
                    "languages": ["english"],
                    "translate_to": [],
                    "spec_sha256": hashlib.sha256(old_spec.encode()).hexdigest(),
                    "source_sha256": hashlib.sha256(source_text.encode()).hexdigest(),
                    "spec": embedded_spec,
                }),
                encoding="utf-8",
            )
            calls = []
            communicator = SimpleNamespace(
                generate=lambda **kwargs: (
                    calls.append(kwargs)
                    or '<quiz><question type="multichoice"><name><text>One</text></name>'
                       '<defaultgrade>4</defaultgrade><penalty>0</penalty><single>true</single>'
                       '<answer fraction="100"/><answer fraction="-25"/></question></quiz>'
                )
            )
            generator = QuestionGenerator(
                communicator=communicator,
                ocr_engine=object(),
                languages=["english"],
                spec_path=new_spec,
                adaptive_spec_manifest_path=manifest,
                separate_by_question_type=True,
                source_root=root,
            )

            generator.process_file(source, output_dir)

            saved_manifest = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(saved_manifest["spec"], embedded_spec)
            self.assertEqual(saved_manifest["target_questions"], 1)
            self.assertEqual(len(calls), 1)
            self.assertTrue(
                (output_dir / "chapter_neet_ug_english_conceptual_mcq.xml").is_file()
            )

    def test_adaptive_generation_embeds_spec_in_checkpoint(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter\nChapter content.", encoding="utf-8")
            spec = root / "spec.yaml"
            spec_content = (
                "exam_name: NEET UG\n"
                "total_questions: 1\n"
                "grading_profiles:\n  - mode: single-choice\n"
                "    correct: 4\n    incorrect: -1\n    unanswered: 0\n"
                "question_types:\n"
                "  mode: adaptive\n"
                "  types:\n"
                "  - type: conceptual-mcq\n"
                "    weight: 1.0\n"
            )
            spec.write_text(spec_content, encoding="utf-8")
            xml = (
                '<quiz><question type="multichoice"><name><text>One</text></name>'
                '<defaultgrade>4</defaultgrade><penalty>0</penalty><single>true</single>'
                '<answer fraction="100"/><answer fraction="-25"/>'
                "</question></quiz>"
            )
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                if "plan question types" in kwargs["purpose"]:
                    return '{"allocations":[{"type":"conceptual-mcq","count":1}]}'
                return xml

            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                languages=["english"],
                spec_path=spec,
                separate_by_question_type=True,
                source_root=root,
            )

            generator.process_file(source, root / "output")

            manifest = json.loads(
                (root / "output" / "chapter_neet_ug_english_question_types.json")
                .read_text(encoding="utf-8")
            )
            self.assertEqual(
                manifest["spec"],
                {"format": "yaml", "content": spec_content},
            )
            self.assertEqual(len(calls), 2)

    def test_adaptive_generation_rejects_wrong_declared_grading(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "exam_name: Example Exam\n"
                "total_questions: 1\n"
                "grading_profiles:\n  - mode: single-choice\n"
                "    correct: 2\n    incorrect: -1\n    unanswered: 0\n"
                "question_types:\n  mode: adaptive\n  types:\n"
                "  - type: conceptual-mcq\n    weight: 1.0\n",
                encoding="utf-8",
            )
            xml = (
                '<quiz><question type="multichoice"><name><text>One</text></name>'
                '<defaultgrade>2</defaultgrade><penalty>0</penalty><single>true</single>'
                '<answer fraction="100"><text>A</text></answer>'
                '<answer fraction="-50"><text>B</text></answer></question></quiz>'
            )
            for wrong in (True, False):
                artifact = xml.replace('fraction="-50"', 'fraction="0"') if wrong else xml
                calls = []
                def generate(**kwargs):
                    calls.append(kwargs)
                    if "plan question types" in kwargs["purpose"]:
                        return '{"allocations":[{"type":"conceptual-mcq","count":1}]}'
                    return artifact

                generator = QuestionGenerator(
                    communicator=SimpleNamespace(generate=generate),
                    ocr_engine=object(),
                    languages=["english"],
                    spec_path=spec,
                    separate_by_question_type=True,
                    source_root=root,
                )
                output = root / ("wrong" if wrong else "correct")
                if wrong:
                    with self.assertRaisesRegex(ValueError, "configured single-choice grading"):
                        generator.process_file(source, output)
                    self.assertFalse(list(output.glob("*.xml")))
                else:
                    result = generator.process_file(source, output)
                    self.assertTrue(any(path.suffix == ".xml" for path in result))
                    self.assertTrue(any("-50.00000" in call["system_instruction"] for call in calls))

    def test_grading_instructions_do_not_leak_between_chapters(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            requests = []
            def generate(**kwargs):
                requests.append(kwargs)
                grade = 2 if len(requests) == 1 else 4
                wrong = -50 if grade == 2 else -25
                return (
                    '<quiz><question type="multichoice"><name><text>One</text></name>'
                    f'<defaultgrade>{grade}</defaultgrade><penalty>0</penalty><single>true</single>'
                    '<answer fraction="100"><text>A</text></answer>'
                    f'<answer fraction="{wrong}"><text>B</text></answer></question></quiz>'
                )
            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                languages=["english"],
                spec_path=spec,
                source_root=root,
            )
            for grade in (2, 4):
                spec.write_text(
                    "total_questions: 1\n"
                    "grading_profiles:\n  - mode: single-choice\n"
                    f"    correct: {grade}\n    incorrect: -1\n    unanswered: 0\n"
                    "question_types:\n  mode: exact\n  types:\n"
                    "  - type: conceptual-mcq\n    count: 1\n",
                    encoding="utf-8",
                )
                generator.process_file(source, root / f"output-{grade}")
            self.assertIn("-50.00000", requests[0]["system_instruction"])
            self.assertIn("-25.00000", requests[1]["system_instruction"])
            self.assertNotIn("-50.00000", requests[1]["system_instruction"])

    def test_large_question_type_chunks_resume_and_preserve_invalid_xml(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter\nContent.", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "exam_name: Test\n"
                "total_questions: 61\n"
                "question_types:\n"
                "  mode: exact\n"
                "  types:\n"
                "  - type: conceptual-mcq\n"
                "    count: 61\n",
                encoding="utf-8",
            )

            def quiz(count, offset):
                questions = "".join(
                    "<question type=\"multichoice\">"
                    f"<name><text>Question {index}</text></name>"
                    "</question>"
                    for index in range(offset, offset + count)
                )
                return f"<quiz>{questions}</quiz>"

            first_attempt_calls = []

            def fail_second_chunk(**kwargs):
                first_attempt_calls.append(kwargs)
                if len(first_attempt_calls) == 1:
                    return quiz(40, 1)
                return (
                    "<quiz><question type=\"multichoice\"><name>"
                    "<text>Broken & question</text></name></question></quiz>"
                )

            options = dict(
                ocr_engine=object(),
                languages=["english"],
                spec_path=spec,
                separate_by_question_type=True,
                split_large_question_types=True,
                question_type_chunk_size=40,
                source_root=root,
            )
            output_dir = root / "output"
            with self.assertRaisesRegex(
                ValueError, "Failed artifact saved to"
            ):
                QuestionGenerator(
                    communicator=SimpleNamespace(generate=fail_second_chunk),
                    rules_dict={"main_prompt": Path("prompts/generator/xml/question_generator.md")},
                    **options,
                ).process_file(source, output_dir)

            self.assertEqual(len(first_attempt_calls), 4)
            self.assertIn(
                "Exact total question count (required): 40",
                first_attempt_calls[0]["contents"].text,
            )
            self.assertIn(
                "Exact total question count (required): 21",
                first_attempt_calls[1]["contents"].text,
            )
            chunk_files = sorted(
                (output_dir / ".question_type_chunks").rglob("*.xml")
            )
            self.assertEqual(len(chunk_files), 1)
            self.assertIn("part_001", chunk_files[0].name)
            failed_files = list((output_dir / ".failed").glob("*_failed_*.xml"))
            self.assertEqual(len(failed_files), 1)
            self.assertIn("Broken & question", failed_files[0].read_text(encoding="utf-8"))

            retry_calls = []

            def finish_second_chunk(**kwargs):
                retry_calls.append(kwargs)
                return quiz(21, 41)

            paths = QuestionGenerator(
                communicator=SimpleNamespace(generate=finish_second_chunk),
                rules_dict={"main_prompt": Path("prompts/commands/generate-questions/xml/question_generator.md")},
                **options,
            ).process_file(source, output_dir)
            final_xml = next(path for path in paths if path.name.endswith("conceptual_mcq.xml"))
            questions = [
                node for node in ET.parse(final_xml).getroot()
                if node.tag == "question" and node.get("type") != "category"
            ]
            self.assertEqual(len(questions), 61)
            self.assertEqual(len(retry_calls), 1)
            self.assertFalse((output_dir / ".question_type_chunks").exists())
            self.assertTrue(failed_files[0].is_file())

    def test_question_type_chunking_is_opt_in(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            spec = root / "spec.yaml"
            spec.write_text(
                "exam_name: Test\n"
                "total_questions: 41\n"
                "question_types:\n"
                "  mode: exact\n"
                "  types:\n"
                "  - type: conceptual-mcq\n"
                "    count: 41\n",
                encoding="utf-8",
            )
            calls = []

            def generate(**kwargs):
                calls.append(kwargs)
                questions = "".join(
                    '<question type="multichoice"><name><text>Q</text></name></question>'
                    for _ in range(41)
                )
                return f"<quiz>{questions}</quiz>"

            output_dir = root / "output"
            QuestionGenerator(
                communicator=SimpleNamespace(generate=generate),
                ocr_engine=object(),
                languages=["english"],
                spec_path=spec,
                separate_by_question_type=True,
                source_root=root,
            ).process_file(source, output_dir)

            self.assertEqual(len(calls), 1)
            self.assertFalse((output_dir / ".question_type_chunks").exists())

    def test_unified_cli_accepts_embedded_checkpoint_without_spec_path(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            checkpoint = root / "chapter_question_types.json"
            checkpoint.write_text("{}", encoding="utf-8")
            captured = {}

            class Generator:
                def __init__(self, **kwargs):
                    captured.update(kwargs)

                def process_file(self, *args, **kwargs):
                    captured["processed"] = True

            argv = [
                "unified_pipeline",
                "agent",
                "generate-questions",
                "--input-file", str(source),
                "--output-dir", str(root / "output"),
                "--source-root", str(root),
                "--adaptive-spec-manifest", str(checkpoint),
                "--separate-by-question-type",
                "--split-large-question-types",
                "--question-type-chunk-size", "40",
            ]
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"},
            ), patch("sys.argv", argv), patch.object(
                unified_pipeline,
                "setup_logger",
            ), patch.object(
                unified_pipeline,
                "build_communicator",
                return_value=object(),
            ), patch.object(
                unified_pipeline,
                "MistralOCREngine",
                return_value=SimpleNamespace(log_cache_summary=lambda: None),
            ), patch.object(
                unified_pipeline,
                "QuestionGenerator",
                Generator,
            ):
                unified_pipeline.main()

            self.assertIsNone(captured["spec_path"])
            self.assertEqual(captured["adaptive_spec_manifest_path"], checkpoint)
            self.assertTrue(captured["split_large_question_types"])
            self.assertEqual(captured["question_type_chunk_size"], 40)
            self.assertTrue(captured["processed"])

    def test_split_and_translated_outputs_have_language_specific_categories(self):
        xml = (
            '<quiz><question type="multichoice"><name><text>One</text></name></question>'
            '<question type="multichoice"><name><text>Two</text></name></question></quiz>'
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "neet_ug" / "chapter.md"
            source.parent.mkdir()
            source.write_text("# Chapter", encoding="utf-8")
            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: xml),
                ocr_engine=object(),
                languages=["english"],
                num_questions=2,
                num_papers=2,
                translate_to=["Bengali"],
                top_category="Chapterwise Question Bank",
                source_root=root,
            )
            with patch(
                "academic_content_pipeline.processors.questions.translate_assessment_artifact",
                side_effect=lambda communicator, artifact, *args, **kwargs: artifact,
            ):
                paths = generator.process_file(source, root / "out")

            self.assertEqual(len(paths), 4)
            for path, language in zip(paths, ("english", "english", "english_bengali", "english_bengali")):
                quiz = ET.parse(path).getroot()
                self.assertEqual(
                    quiz[0].findtext("category/text"),
                    f"$module$/top/Chapterwise Question Bank/neet_ug/chapter/{language}",
                )
                self.assertEqual([q.get("type") for q in quiz], ["category", "multichoice"])

    def test_chapter_code_inputs_get_a_dedicated_output_directory(self):
        source_root = Path("source")
        input_path = (
            source_root
            / "neet_ug"
            / "ncert"
            / "class11"
            / "biology"
            / "kebo1dd"
            / "kebo101.pdf"
        )

        self.assertEqual(
            Path("output") / "neet_ug" / "ncert" / "class11" / "biology" / "kebo1dd" / "kebo101",
            build_output_dir(source_root, input_path, Path("output")),
        )

    def test_subtree_run_rebuilds_only_its_combined_xml_scope(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source = (
                source_root
                / "neet-ug"
                / "ncert"
                / "class12"
                / "biology"
                / "chapter.md"
            )
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            output_root = root / "output"
            output_dir = build_output_dir(source_root, source, output_root)
            output_dir.mkdir(parents=True)
            prefix = build_output_prefix(source, "neet_ug", "english")
            category = build_category_path(
                "chapterwise-question-bank",
                source_root,
                source,
                ["english"],
            )
            quiz = ET.Element("quiz")
            marker = ET.SubElement(quiz, "question", type="category")
            ET.SubElement(ET.SubElement(marker, "category"), "text").text = category
            ET.SubElement(quiz, "question", type="multichoice")
            ET.ElementTree(quiz).write(
                output_dir / f"{prefix}.xml",
                encoding="utf-8",
                xml_declaration=True,
            )

            with patch(
                "run_path_mirrored_question_generation.rebuild_mirrored_combined_xml"
            ) as rebuild:
                self.assertEqual(
                    question_batch_main([
                        "--source-root", str(source_root),
                        "--subtree", "neet-ug/ncert/class12",
                        "--output-root", str(output_root),
                        "--top-category", "chapterwise-question-bank",
                        "--rebuild-combined-xml",
                    ]),
                    0,
                )

            rebuild.assert_called_once_with(
                output_root / "neet-ug" / "ncert" / "class12"
            )

    def test_verbose_logs_arguments_and_selected_spec_before_checkpoint_validation(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source = source_root / "neet_ug" / "biology" / "chapter.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            output_root = root / "output"
            output_dir = build_output_dir(source_root, source, output_root)
            output_dir.mkdir(parents=True)
            spec = root / "spec.yaml"
            spec.write_text(
                "exam_name: NEET UG\nquestion_types:\n  mode: adaptive\n",
                encoding="utf-8",
            )
            output = StringIO()

            with patch(
                "run_path_mirrored_question_generation.has_valid_adaptive_output_manifest",
                side_effect=ValueError("checkpoint mismatch"),
            ), redirect_stdout(output):
                with self.assertRaisesRegex(ValueError, "checkpoint mismatch"):
                    question_batch_main([
                        "--source-root", str(source_root),
                        "--output-root", str(output_root),
                        "--spec", str(spec),
                        "--separate-by-question-type",
                        "--verbose",
                    ])

            logged = output.getvalue()
            self.assertIn("Arguments:", logged)
            self.assertIn("  verbose=True", logged)
            self.assertIn(f"effective_spec={spec.resolve()}", logged)
            self.assertLess(
                logged.index("Arguments:"),
                logged.index("effective_spec="),
            )

    def test_mirrored_resume_uses_embedded_spec_unless_forced(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source = source_root / "neet_ug" / "biology" / "lebo101.md"
            source.parent.mkdir(parents=True)
            source_text = "# Chapter\nChapter content."
            source.write_text(source_text, encoding="utf-8")
            output_root = root / "output"
            output_dir = build_output_dir(source_root, source, output_root)
            output_dir.mkdir(parents=True)
            old_spec = (
                "exam_name: NEET UG\n"
                "total_questions: 1\n"
                "question_types:\n"
                "  mode: adaptive\n"
                "  types:\n"
                "  - type: conceptual-mcq\n"
                "    weight: 1.0\n"
            )
            new_spec = root / "new-spec.yaml"
            new_spec.write_text(
                old_spec.replace("NEET UG", "Updated Exam").replace(
                    "total_questions: 1", "total_questions: 2"
                ),
                encoding="utf-8",
            )
            manifest = output_dir / "lebo101_neet_ug_english_question_types.json"
            manifest.write_text(
                json.dumps({
                    "status": "in_progress",
                    "target_questions": 1,
                    "allocated_questions": 1,
                    "question_types": [{"type": "conceptual-mcq", "count": 1}],
                    "files": ["lebo101_neet_ug_english_conceptual_mcq.xml"],
                    "completed_files": [],
                    "output_integrity": {},
                    "languages": ["english"],
                    "translate_to": [],
                    "spec_sha256": hashlib.sha256(old_spec.encode()).hexdigest(),
                    "source_sha256": hashlib.sha256(source_text.encode()).hexdigest(),
                    "spec": {"format": "yaml", "content": old_spec},
                }),
                encoding="utf-8",
            )
            base_args = [
                "--source-root", str(source_root),
                "--output-root", str(output_root),
                "--spec", str(new_spec),
                "--separate-by-question-type",
                "--split-large-question-types",
                "--question-type-chunk-size", "40",
            ]

            with patch(
                "run_path_mirrored_question_generation.execute_command",
                return_value=0,
            ) as execute, patch(
                "run_path_mirrored_question_generation.rebuild_mirrored_combined_xml"
            ):
                self.assertEqual(question_batch_main(base_args), 0)
                resume_command = execute.call_args.args[0]
                self.assertIn("--adaptive-spec-manifest", resume_command)
                self.assertIn(str(manifest), resume_command)
                self.assertNotIn(str(new_spec), resume_command)
                self.assertNotIn("--difficulty-mix", resume_command)
                self.assertIn("--split-large-question-types", resume_command)
                self.assertEqual(
                    resume_command[
                        resume_command.index("--question-type-chunk-size") + 1
                    ],
                    "40",
                )

                self.assertEqual(question_batch_main([*base_args, "--force"]), 0)
                forced_command = execute.call_args.args[0]
                self.assertIn("--force", forced_command)
                self.assertNotIn("--adaptive-spec-manifest", forced_command)
                self.assertIn(str(new_spec), forced_command)

                self.assertEqual(question_batch_main(
                    [*base_args, "--difficulty-mix", "easy:0.1,medium:0.66,hard:0.24"]), 0)
                override_command = execute.call_args.args[0]
                self.assertEqual(
                    override_command[override_command.index("--difficulty-mix") + 1],
                    "easy:0.1,medium:0.66,hard:0.24",
                )

                missing_spec = root / "missing-spec.yaml"
                no_new_spec_args = list(base_args)
                no_new_spec_args[no_new_spec_args.index(str(new_spec))] = str(
                    missing_spec
                )
                self.assertEqual(
                    question_batch_main([*no_new_spec_args, "--force"]),
                    0,
                )
                fallback_command = execute.call_args.args[0]
                self.assertIn("--force", fallback_command)
                self.assertIn("--adaptive-spec-manifest", fallback_command)
                self.assertNotIn(str(missing_spec), fallback_command)

    def test_descriptive_inputs_get_a_dedicated_output_directory(self):
        source_root = Path("source")
        input_path = source_root / "neet_ug" / "papers" / "neet_2024.pdf"

        self.assertEqual(
            Path("output") / "neet_ug" / "papers" / "neet_2024",
            build_output_dir(source_root, input_path, Path("output")),
        )

    def test_yaml_chapter_uses_same_work_directory_as_tutorial(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "wbjee"
            source = source_root / "class11" / "chemistry" / "chemical-bonding.yaml"
            source.parent.mkdir(parents=True)
            source.write_text(
                "schema_version: 1\ndocument_type: chapter-syllabus\nid: chemical-bonding\n"
                "title: Chemical Bonding\nplaceholder: false\ntopics:\n- title: Bonding\n",
                encoding="utf-8",
            )
            output_root = root / "output"
            with patch("run_path_mirrored_question_generation.execute_command", return_value=0) as execute:
                self.assertEqual(question_batch_main([
                    "--source-root", str(source_root), "--output-root", str(output_root),
                ]), 0)
            command = execute.call_args.args[0]
            output_dir = output_root / "class11" / "chemistry" / "chemical-bonding"
            self.assertEqual(str(output_dir), command[command.index("--output-dir") + 1])
            self.assertIn("--output-dir-is-work-dir", command)

            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: (
                    '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'
                )),
                ocr_engine=object(), languages=["english"], standards="wbjee",
            )
            result = generator.process_file(source, output_dir, output_dir_is_work_dir=True)
            self.assertEqual(output_dir / "chemical-bonding_wbjee_english.xml", result)
            self.assertTrue(result.is_file())
            self.assertFalse((output_dir / "chemical-bonding").exists())

    def test_legacy_question_outputs_are_reused_and_conflicts_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "wbjee"
            source = source_root / "class11" / "chemistry" / "chapter.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            output_root = root / "output"
            legacy = output_root / "class11" / "chemistry"
            legacy.mkdir(parents=True)
            category = build_category_path(None, source_root, source, ["english"])
            xml = (
                f'<quiz><question type="category"><category><text>{category}</text></category></question>'
                '<question type="multichoice"><name><text>One</text></name></question></quiz>'
            )
            (legacy / "chapter_wbjee_english.xml").write_text(xml, encoding="utf-8")
            args = ["--source-root", str(source_root), "--output-root", str(output_root)]
            with patch("run_path_mirrored_question_generation.execute_command") as execute:
                self.assertEqual(question_batch_main(args), 0)
                execute.assert_not_called()
                with self.assertRaisesRegex(ValueError, "old location"):
                    question_batch_main([*args, "--force"])
                chapter = legacy / "chapter"
                chapter.mkdir()
                (chapter / "chapter_wbjee_english.xml").write_text(xml, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "both"):
                    question_batch_main(args)

    def test_old_incomplete_adaptive_checkpoint_resumes_in_original_directory(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source = source_root / "wbjee" / "class11" / "chemistry" / "chapter.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            legacy = root / "output" / "wbjee" / "class11" / "chemistry"
            legacy.mkdir(parents=True)
            spec = "exam_name: WBJEE\nquestion_types:\n  mode: adaptive\n"
            manifest = legacy / "chapter_wbjee_english_question_types.json"
            manifest.write_text(json.dumps({
                "status": "in_progress", "languages": ["english"], "translate_to": [],
                "spec": {"format": "yaml", "content": spec},
            }), encoding="utf-8")
            with patch("run_path_mirrored_question_generation.execute_command", return_value=0) as execute:
                self.assertEqual(question_batch_main([
                    "--source-root", str(source_root), "--output-root", str(root / "output"),
                    "--separate-by-question-type",
                ]), 0)
            command = execute.call_args.args[0]
            self.assertEqual(str(legacy), command[command.index("--output-dir") + 1])
            self.assertIn(str(manifest), command)
            self.assertNotIn("--output-dir-is-work-dir", command)

    def test_old_exact_type_chunks_resume_in_original_directory(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "wbjee"
            source = source_root / "class11" / "chemistry" / "chapter.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            legacy = root / "output" / "class11" / "chemistry"
            (legacy / ".question_type_chunks" / "chapter_wbjee_english_conceptual_mcq").mkdir(parents=True)
            spec = root / "spec.yaml"
            spec.write_text(
                "exam_name: WBJEE\nquestion_types:\n  mode: exact\n"
                "  types:\n  - type: conceptual-mcq\n    count: 1\n",
                encoding="utf-8",
            )
            with patch("run_path_mirrored_question_generation.execute_command", return_value=0) as execute:
                self.assertEqual(question_batch_main([
                    "--source-root", str(source_root), "--output-root", str(root / "output"),
                    "--spec", str(spec), "--separate-by-question-type",
                ]), 0)
            command = execute.call_args.args[0]
            self.assertEqual(str(legacy), command[command.index("--output-dir") + 1])
            self.assertNotIn("--output-dir-is-work-dir", command)

    def test_question_pdf_cannot_overwrite_tutorial_pdf(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter", encoding="utf-8")
            output = root / "out" / "chapter"
            output.mkdir(parents=True)
            tutorial = output / "chapter_wbjee_english.pdf"
            tutorial.write_bytes(b"tutorial")
            generator = QuestionGenerator(
                communicator=SimpleNamespace(generate=lambda **kwargs: "<html>Questions</html>"),
                ocr_engine=object(), output_format="pdf", standards="wbjee",
            )

            def render(raw, directory, stem, image_map):
                result = directory / f"{stem}.pdf"
                result.write_bytes(b"questions")
                return result

            with patch.object(generator.renderer, "render", side_effect=render):
                result = generator.process_file(source, output, output_dir_is_work_dir=True)
            self.assertEqual(output / "chapter_wbjee_english_questions.pdf", result)
            self.assertEqual(b"tutorial", tutorial.read_bytes())

    def test_existing_question_pdf_reuse_and_ambiguous_old_pdf(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "wbjee"
            source = source_root / "class11" / "chemistry" / "chapter.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Chapter", encoding="utf-8")
            output_root = root / "output"
            chapter = output_root / "class11" / "chemistry" / "chapter"
            chapter.mkdir(parents=True)
            old_pdf = chapter / "chapter_wbjee_english.pdf"
            old_pdf.write_bytes(b"old")
            args = ["--source-root", str(source_root), "--output-root", str(output_root),
                    "--output-format", "pdf"]
            with patch("run_path_mirrored_question_generation.execute_command") as execute:
                with self.assertRaisesRegex(ValueError, "may be an older question output"):
                    question_batch_main(args)
                prompts = chapter / ".tmp" / "prompts"
                prompts.mkdir(parents=True)
                (prompts / "chapter_wbjee_english_tutorial_prompt.md").write_text("tutorial", encoding="utf-8")
                execute.return_value = 0
                self.assertEqual(question_batch_main(args), 0)
                self.assertIn("--output-dir-is-work-dir", execute.call_args.args[0])
                execute.reset_mock()
                (chapter / "chapter_wbjee_english_questions.pdf").write_bytes(b"questions")
                self.assertEqual(question_batch_main(args), 0)
                execute.assert_not_called()
                self.assertEqual(b"old", old_pdf.read_bytes())

    def test_mirrored_question_generation_reuses_existing_ocr_cache(self):
        xml = '<quiz><question type="multichoice"><name><text>One</text></name></question></quiz>'
        for stem in ("kebo101", "chapter_notes"):
            with self.subTest(stem=stem), tempfile.TemporaryDirectory() as temporary_directory:
                root = Path(temporary_directory)
                source_root = root / "source"
                source = source_root / "books" / f"{stem}.pdf"
                source.parent.mkdir(parents=True)
                source.write_bytes(b"PDF fixture; live OCR must not run")
                output_root = root / "output"
                output = output_root / "books" / stem
                work_dir = output
                cache_dir = work_dir / "ocr" / "cache"
                with patch("academic_content_pipeline.mistral_ocr.Mistral"):
                    ocr = MistralOCREngine(api_key="test")
                ocr.client.files.list.side_effect = AssertionError("Unexpected live OCR")
                ocr.save_cached_result(source, None, OCRResult("Chapter concepts", {}, []), cache_dir)

                with patch("run_path_mirrored_question_generation.execute_command", return_value=0) as execute:
                    self.assertEqual(question_batch_main([
                        "--source-root", str(source_root),
                        "--output-root", str(output_root),
                        "--mode", "agent",
                    ]), 0)
                command = execute.call_args.args[0]
                with patch("sys.argv", command[2:]), \
                     patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                     patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                     patch("academic_content_pipeline.unified_pipeline.build_communicator") as communicator, \
                     patch("academic_content_pipeline.unified_pipeline.MistralOCREngine", return_value=ocr):
                    communicator.return_value.generate.return_value = xml
                    pipeline_main()

                self.assertEqual(ocr.cache_stats["hit"], 1)
                ocr.client.files.list.assert_not_called()
                self.assertEqual(len(list(output.glob(f"{stem}_*.xml"))), 1)
                self.assertTrue((work_dir / ".tmp" / "prompts").is_dir())
                self.assertFalse((work_dir / stem).exists())

    def test_question_and_tutorial_prompt_names_include_languages(self):
        class Communicator:
            def __init__(self):
                self.requests = []

            def generate(self, **kwargs):
                self.requests.append(kwargs)
                return '<quiz><question type="multichoice"/></quiz>'

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("# Chapter\nContent", encoding="utf-8")
            output = root / "output"
            for languages, suffix in (
                (["english"], "english"),
                (["english", "bengali"], "english_bengali"),
                (["english", "hindi"], "english_hindi"),
            ):
                for generator_class, label in (
                    (QuestionGenerator, "generation"),
                    (TutorialGenerator, "tutorial"),
                ):
                    communicator = Communicator()
                    generator = generator_class(
                        communicator=communicator,
                        ocr_engine=object(),
                        languages=languages,
                        standards="neet_ug",
                    )
                    generator.renderer = SimpleNamespace(
                        render=lambda result, directory, stem, *args, **kwargs: directory / f"{stem}.pdf",
                        render_html=lambda result, directory, stem, *args, **kwargs: directory / f"{stem}.html",
                    )
                    generator.process_file(source, output)
                    snapshot = communicator.requests[0]["prompt_snapshot_path"]
                    self.assertEqual(
                        snapshot.name, f"chapter_neet_ug_{suffix}_{label}_prompt.md"
                    )
                    self.assertTrue(snapshot.is_file())
            prompt_dir = output / "chapter" / ".tmp" / "prompts"
            self.assertEqual(len(list(prompt_dir.glob("*_prompt.md"))), 6)

    def test_tutorial_originality_guidance_reaches_model_for_pdf_and_markdown(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            image = root / "figure.png"
            image.write_bytes(b"reference image")
            for suffix, languages in (
                (".pdf", ["bengali"]),
                (".md", ["english"]),
                (".md", ["english", "bengali"]),
            ):
                with self.subTest(suffix=suffix, languages=languages):
                    source = root / f"chapter{suffix}"
                    source.write_text("Chapter concepts", encoding="utf-8")
                    requests = []
                    ocr = SimpleNamespace(
                        process_pdf=lambda **kwargs: SimpleNamespace(
                            full_markdown="Chapter concepts",
                            all_images={"figure": str(image)},
                        )
                    )
                    generator = TutorialGenerator(
                        communicator=SimpleNamespace(
                            generate=lambda **kwargs: requests.append(kwargs) or "<html></html>"
                        ),
                        ocr_engine=ocr,
                        languages=languages,
                    )
                    generator.renderer = SimpleNamespace(
                        render=lambda result, directory, stem, *args, **kwargs: directory / f"{stem}.pdf",
                        render_html=lambda result, directory, stem, *args, **kwargs: directory / f"{stem}.html",
                    )
                    generator.process_file(source, root / "output")

                    request = requests[0]
                    system = request["system_instruction"]
                    batch = request["contents"]
                    self.assertIn("[ORIGINALITY AND SOURCE USE]", system)
                    self.assertIn("do not trace or imitate", system)
                    self.assertNotIn("# Originality and Source Use", batch.text)
                    self.assertIn("new scenarios and numerical values", system)
                    self.assertIn("Chapter concepts", batch.text)
                    self.assertEqual(len(batch.images), 1 if suffix == ".pdf" else 0)
                    if suffix == ".pdf":
                        self.assertEqual(batch.images[0].reference_id, "figure")
                        self.assertIn("use an independent tutorial structure", batch.text)
                        self.assertNotIn("preserve the chapter structure", batch.text)

    def test_single_language_tex_tutorial_keeps_existing_structure_instruction(self):
        instruction = build_tutorial_language_instruction(["bengali"], "tex")
        self.assertIn("preserve the chapter structure", instruction)

    def test_multilingual_tutorial_rules_apply_to_every_requested_language(self):
        for languages in (["english", "hindi"], ["english", "hindi", "bengali"]):
            with self.subTest(languages=languages):
                instruction = build_tutorial_language_instruction(languages, "html")
                self.assertIn(f"Requested languages: {', '.join(languages)}.", instruction)
                self.assertIn("blocks in each other requested language", instruction)
                self.assertNotIn("each other Hindi language", instruction)

    def test_tutorial_is_rendered_in_source_work_directory(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "source"
            source = source_root / "biology" / "kebo1dd" / "kebo101.md"
            source.parent.mkdir(parents=True)
            source.write_text("Chapter concepts", encoding="utf-8")
            output = root / "output"
            work_dir = output / "biology" / "kebo1dd" / "kebo101"
            for render_pdf, extension in ((False, "html"), (True, "pdf")):
                with self.subTest(render_pdf=render_pdf):
                    generator = TutorialGenerator(
                        communicator=SimpleNamespace(generate=lambda **kwargs: "<html></html>"),
                        ocr_engine=object(),
                        languages=["english"],
                        standards="neet_ug",
                        generate_pdf=render_pdf,
                    )
                    rendered = []
                    generator.renderer = SimpleNamespace(
                        render=lambda result, directory, stem, *args, **kwargs: rendered.append("pdf") or directory / f"{stem}.pdf",
                        render_html=lambda result, directory, stem, *args, **kwargs: rendered.append("html") or directory / f"{stem}.html",
                    )

                    path = generator.process_file(source, output, input_root=source_root)

                    self.assertEqual(path, work_dir / f"kebo101_neet_ug_english.{extension}")
                    self.assertEqual(rendered, [extension])
            self.assertTrue((work_dir / ".tmp" / "prompts").is_dir())
            self.assertTrue((work_dir / "markdown").is_dir())
            self.assertFalse((work_dir / "kebo101").exists())

    def test_tutorial_batch_skips_only_output_in_chapter_directory(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "neet_ug"
            source = source_root / "biology" / "kebo101.md"
            source.parent.mkdir(parents=True)
            source.write_text("Chapter concepts", encoding="utf-8")
            output = root / "output"
            output_parent = output / "biology"
            output_parent.mkdir(parents=True)
            (output_parent / "kebo101_neet_ug_english.pdf").write_bytes(b"old")
            args = ["--source-root", str(source_root), "--output-root", str(output)]

            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args), 0)
                self.assertEqual(execute.call_count, 1)
                command = execute.call_args.args[0]
                self.assertNotIn("--generate-pdf", command)

            target = output_parent / "kebo101" / "kebo101_neet_ug_english.html"
            target.parent.mkdir()
            target.write_bytes(b"existing")
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args), 0)
                execute.assert_not_called()
                self.assertEqual(tutorial_batch_main(args + ["--force"]), 0)
                self.assertEqual(execute.call_count, 1)

            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args + ["--generate-pdf"]), 0)
                self.assertEqual(execute.call_count, 1)
                self.assertIn("--generate-pdf", execute.call_args.args[0])

            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args + ["--force", "--review-tutorial"]), 0)
                self.assertIn("--review-tutorial", execute.call_args.args[0])

            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args + ["--force", "--mode", "agent", "--fix-tutorial"]), 0)
                self.assertIn("--fix-tutorial", execute.call_args.args[0])

            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args + ["--force", "--skip-html-mathjax-validation"]), 0)
                self.assertIn("--skip-html-mathjax-validation", execute.call_args.args[0])

            (output_parent / "kebo101" / "kebo101_neet_ug_english.pdf").write_bytes(b"pdf")
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args + ["--generate-pdf"]), 0)
                execute.assert_not_called()

    def test_html_renderer_writes_html_without_pdf_compilation(self):
        from academic_content_pipeline.output_renderers import OutputRenderer

        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory)
            renderer = OutputRenderer("pdf", "html")

            with patch("academic_content_pipeline.pipeline_utils.subprocess.run") as run:
                path = renderer.render_html(
                    "<!DOCTYPE html><html><body>ok</body></html>",
                    output,
                    "tutorial",
                )

            self.assertEqual(path, output / "tutorial.html")
            self.assertIn("ok", path.read_text(encoding="utf-8"))
            self.assertFalse((output / "tutorial.pdf").exists())
            run.assert_not_called()

    def test_tutorial_batch_fix_existing_matches_only_requested_language_and_source(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_root = root / "jee-advanced" / "class11"
            source = source_root / "physics" / "unit.yaml"
            source.parent.mkdir(parents=True)
            source.write_text(
                "schema_version: 1\ndocument_type: chapter-syllabus\nid: unit\ntitle: Unit\n"
                "order: 1\nplaceholder: false\ntopics:\n- title: Units\n  subtopics: [SI units]\n",
                encoding="utf-8",
            )
            target = root / "output" / "physics" / "unit" / "unit_jee_advanced_english.html"
            target.parent.mkdir(parents=True)
            target.write_text("existing", encoding="utf-8")
            other = target.with_name("unit_jee_advanced_english_hindi.html")
            other.write_text("other", encoding="utf-8")
            args = ["--source-root", str(source_root), "--output-root", str(root / "output"),
                    "--mode", "agent", "--fix-existing-tutorial", "--skip-html-mathjax-validation"]
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args), 0)
                command = execute.call_args.args[0]
                self.assertEqual(command[command.index("--input-file") + 1], str(source))
                self.assertEqual(command[command.index("--fix-existing-html") + 1], str(target))
                self.assertIn("--skip-html-mathjax-validation", command)
                self.assertNotIn("--force", command)
            duplicate = source.with_suffix(".md")
            duplicate.write_text("# Unit", encoding="utf-8")
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute, \
                 patch("sys.stderr", new_callable=StringIO), self.assertRaises(SystemExit):
                tutorial_batch_main(args)
            execute.assert_not_called()
            duplicate.unlink()
            target.unlink()
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(args), 0)
                execute.assert_not_called()

    def test_unified_cli_routes_existing_tutorial_to_correction(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "unit.yaml"
            source.write_text("source", encoding="utf-8")
            html = root / "unit.html"
            html.write_text("html", encoding="utf-8")
            argv = ["pipeline", "agent", "generate-tutorial", "--input-file", str(source),
                    "--fix-existing-html", str(html), "--skip-html-mathjax-validation"]
            with patch("sys.argv", argv), \
                 patch.dict("os.environ", {"GEMINI_API_KEY": "test"}, clear=True), \
                 patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                 patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                 patch("academic_content_pipeline.unified_pipeline.MistralOCREngine") as ocr, \
                 patch("academic_content_pipeline.unified_pipeline.TutorialGenerator") as generator_class:
                pipeline_main()
            ocr.assert_not_called()
            self.assertTrue(generator_class.call_args.kwargs["fix_tutorial"])
            self.assertTrue(generator_class.call_args.kwargs["skip_html_mathjax_validation"])
            generator_class.return_value.fix_existing_html.assert_called_once_with(source, html)
            generator_class.return_value.process_file.assert_not_called()

            checkpoint = root / "review.resume.json"
            argv.extend(["--resume-tutorial-review", str(checkpoint)])
            with patch("sys.argv", argv), \
                 patch.dict("os.environ", {"GEMINI_API_KEY": "test"}, clear=True), \
                 patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                 patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                 patch("academic_content_pipeline.unified_pipeline.TutorialGenerator") as generator_class:
                pipeline_main()
            generator_class.return_value.fix_existing_html.assert_called_once_with(
                source, html, resume_review=checkpoint,
            )

            argv = ["pipeline", "agent", "generate-tutorial", "--input-file", str(source),
                    "--resume-tutorial-review", str(checkpoint)]
            with patch("sys.argv", argv), patch("sys.stderr", new_callable=StringIO), \
                 self.assertRaises(SystemExit):
                pipeline_main()

    def test_pdf_renderer_still_saves_html_and_invokes_pdf_compiler(self):
        from academic_content_pipeline.output_renderers import OutputRenderer

        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory)
            renderer = OutputRenderer("pdf", "html")
            with patch("academic_content_pipeline.pipeline_utils.subprocess.run") as run:
                path = renderer.render("<!DOCTYPE html><html><body>ok</body></html>", output, "tutorial")

            self.assertEqual(path, output / "tutorial.pdf")
            self.assertTrue((output / "tutorial.html").is_file())
            self.assertEqual(run.call_count, 1)

    def test_unified_tutorial_cli_forwards_generate_pdf_option(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter.md"
            source.write_text("Chapter concepts", encoding="utf-8")
            for generate_pdf, review, fix in ((False, False, False), (True, True, False), (False, False, True)):
                with self.subTest(generate_pdf=generate_pdf, review=review, fix=fix):
                    argv = [
                        "pipeline",
                        "agent" if fix else "context",
                        "generate-tutorial",
                        "--input-file",
                        str(source),
                        "--output-dir",
                        str(root / "output"),
                    ]
                    if generate_pdf:
                        argv.append("--generate-pdf")
                    if review:
                        argv.append("--review-tutorial")
                    if fix:
                        argv.append("--fix-tutorial")
                    if review:
                        argv.append("--skip-html-mathjax-validation")
                    with patch("sys.argv", argv), \
                         patch.dict("os.environ", {"GEMINI_API_KEY": "test", "MISTRAL_API_KEY": "test"}), \
                         patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                         patch("academic_content_pipeline.unified_pipeline.build_communicator"), \
                         patch("academic_content_pipeline.unified_pipeline.MistralOCREngine"), \
                         patch("academic_content_pipeline.unified_pipeline.TutorialGenerator") as generator_class:
                        pipeline_main()

                    self.assertEqual(
                        generator_class.call_args.kwargs["generate_pdf"],
                        generate_pdf,
                    )
                    self.assertEqual(generator_class.call_args.kwargs["review_tutorial"], review)
                    self.assertEqual(generator_class.call_args.kwargs["fix_tutorial"], fix)
                    self.assertEqual(generator_class.call_args.kwargs["skip_html_mathjax_validation"], review)

    def test_tutorial_batch_render_pdf_keeps_output_beside_html(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            html = root / "chapter" / "tutorial.html"
            html.parent.mkdir()
            html.write_text("<html></html>", encoding="utf-8")
            with patch("run_path_mirrored_tutorial.execute_command", return_value=0) as execute:
                self.assertEqual(tutorial_batch_main(["--source-root", str(root), "--render-pdf"]), 0)
            command, input_path = execute.call_args.args
            self.assertEqual(input_path, html)
            self.assertIn("--render-pdf", command)
            self.assertNotIn("--output-dir", command)

    def test_translation_command_writes_language_specific_chunk_prompts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source = root / "chapter_english.xml"
            source_xml = (
                '<quiz><question type="multichoice"><name><text>Q</text></name>'
                '<questiontext><text>Question</text></questiontext>'
                '<generalfeedback><text>Solution</text></generalfeedback>'
                '<answer fraction="100"><text>A</text></answer></question></quiz>'
            )
            source.write_text(source_xml, encoding="utf-8")
            requests = []
            communicator = SimpleNamespace(
                generate=lambda **kwargs: requests.append(kwargs) or source_xml
            )
            argv = [
                "pipeline", "translate-artifacts", "--input-file", str(source),
                "--output-dir", str(root / "output"), "--translate-to", "bengali,hindi",
            ]
            with patch("sys.argv", argv), \
                 patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                 patch("academic_content_pipeline.unified_pipeline.setup_logger"), \
                 patch("academic_content_pipeline.unified_pipeline.build_communicator", return_value=communicator):
                pipeline_main()

            self.assertEqual(
                [request["prompt_snapshot_path"].name for request in requests],
                [
                    "chapter_english_bengali_translation_prompt_part_001_of_001.md",
                    "chapter_english_hindi_translation_prompt_part_001_of_001.md",
                ],
            )
            self.assertTrue(all(request["prompt_snapshot_path"].is_file() for request in requests))


if __name__ == "__main__":
    unittest.main()
