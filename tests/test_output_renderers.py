import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from academic_content_pipeline.output_renderers import OutputRenderer
from academic_content_pipeline.pipeline_utils import format_moodle_xml


class MoodleXmlFormattingTests(unittest.TestCase):
    def test_renderer_formats_question_boundaries_and_grading_after_categories(self):
        source = (
            '<quiz><question type="bsconditional"><name><text>First</text></name>'
            '<partialfraction>0.2500000</partialfraction>'
            '<wrongfraction>-0.2500000</wrongfraction><exactonly>0</exactonly>'
            '</question><question type="multichoice"><name><text>Second</text>'
            '</name></question></quiz>'
        )
        for category in (None, "$module$/top/Bank & Questions"):
            with self.subTest(category=category), tempfile.TemporaryDirectory() as directory:
                path = OutputRenderer("xml").render(
                    source, Path(directory), "questions", category_path=category,
                )
                result = path.read_text(encoding="utf-8")
                self.assertIn('  </question>\n  <question type="multichoice">', result)
                self.assertIn(
                    "    <partialfraction>0.2500000</partialfraction>\n"
                    "    <wrongfraction>-0.2500000</wrongfraction>\n"
                    "    <exactonly>0</exactonly>\n  </question>",
                    result,
                )
                quiz = ET.fromstring(result)
                if category:
                    self.assertEqual(quiz[0].findtext("category/text"), category)
                self.assertEqual(
                    [q.findtext("partialfraction") for q in quiz if q.get("type") == "bsconditional"],
                    ["0.2500000"],
                )

    def test_preserves_text_cdata_svg_files_and_mixed_content(self):
        source = (
            '<quiz><question type="multichoice">'
            '<questiontext format="html"><text><![CDATA[\n<p>हिन्दी & English '
            r'\(\sigma\)</p><svg><text x="1">A</text></svg>'
            '\n]]></text><file name="image.png" encoding="base64">  YWJj\nZA==  </file>'
            '</questiontext><answer fraction="100"><text>  &lt;p&gt;A &amp; B&lt;/p&gt;\n'
            '</text></answer><generalfeedback><text>   \n  </text></generalfeedback>'
            '<custom>before <b>bold</b> after</custom>'
            '<preserved xml:space="preserve"> <a/>  <b/> </preserved>'
            '</question></quiz>'
        )
        result = format_moodle_xml(source)
        original, formatted = ET.fromstring(source), ET.fromstring(result)
        for path in (
            "./question/questiontext/text", "./question/questiontext/file",
            "./question/answer/text", "./question/generalfeedback/text",
        ):
            with self.subTest(path=path):
                self.assertEqual(original.findtext(path), formatted.findtext(path))
        self.assertIn("<![CDATA[\n<p>हिन्दी & English", result)
        self.assertIn('<svg><text x="1">A</text></svg>', result)
        self.assertIn("<custom>before <b>bold</b> after</custom>", result)
        self.assertIn('<preserved xml:space="preserve"> <a/>  <b/> </preserved>', result)
        self.assertEqual(format_moodle_xml(result), result)

    def test_rejects_invalid_xml_before_overwriting_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "questions.xml"
            path.write_text("existing output", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "malformed Moodle XML"):
                OutputRenderer("xml").render(
                    "<quiz><question></quiz>", Path(directory), "questions",
                )
            self.assertEqual(path.read_text(encoding="utf-8"), "existing output")
        with self.assertRaisesRegex(ValueError, "root must be <quiz>"):
            format_moodle_xml("<other/>")


if __name__ == "__main__":
    unittest.main()
