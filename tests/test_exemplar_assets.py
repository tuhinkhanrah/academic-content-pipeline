import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from academic_content_pipeline.chapter_index import build_index, digest


class ExemplarAssetsTests(unittest.TestCase):
    def fixture(self, root):
        chapter_root, output_root = root / "chapters", root / "output"
        source_root, exemplar_output = root / "exemplars", root / "exemplar-output"
        chapter = chapter_root / "neet-ug/ncert/class11/physics/book/keph101.pdf"
        pdf = source_root / "class11/physics/keep302.pdf"
        chapter.parent.mkdir(parents=True)
        chapter.write_bytes(b"%PDF chapter")
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF exemplar")
        output_root.mkdir()
        (exemplar_output / "class11/physics").mkdir(parents=True)
        mapping = root / "map.json"
        mapping.write_text(json.dumps({
            "schema_version": 1, "document_type": "ncert-exemplar-map", "scope": "chapter-association",
            "mappings": [{"chapter": "neet-ug:ncert:class11:physics:keph101",
                          "title": "Units and Measurement", "status": "matched",
                          "source": {"path": chapter.relative_to(chapter_root).as_posix(), "sha256": digest(chapter)},
                          "exemplar_sources": [{"id": "class11:physics:keep302", "title": "Units and Measurements",
                                                "path": pdf.relative_to(source_root).as_posix(), "sha256": digest(pdf)}]}],
        }))
        for langs, count in ((["english"], 2), (["english", "bengali"], 3)):
            filename = "keep302_neet_ug_" + "_".join(langs) + ".xml"
            category = "$module$/top/ncert-exemplar-question-bank/class11/physics/keep302/" + "_".join(langs)
            raw = ('<quiz><question type="category"><category><text>' + category + '</text></category></question>'
                   + '<question type="multichoice"><defaultgrade>4</defaultgrade></question>' * count + '</quiz>').encode()
            xml = exemplar_output / "class11/physics" / filename
            xml.write_bytes(raw)
            xml.with_suffix(".extract.json").write_text(json.dumps({
                "schema_version": 1, "source_pdf": pdf.name, "source_sha256": digest(pdf),
                "output_file": filename, "status": "completed",
                "final_sha256": hashlib.sha256(raw).hexdigest(),
                "configuration": {"languages": langs, "standards": "neet_ug", "category_path": category},
            }))
        return chapter_root, output_root, mapping, source_root, exemplar_output

    def build(self, fixture, languages=None):
        chapters, output, mapping, source, exemplar_output = fixture
        return build_index(chapters, output, languages or [["english"]], exemplar_map=mapping,
                           exemplar_source_root=source, exemplar_output_root=exemplar_output)

    def test_maps_renumbered_exemplar_and_preserves_different_language_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fixture(Path(temp))
            result = self.build(fixture, [["english"], ["english", "bengali"]])
            chapter = result["chapters"][0]
            self.assertEqual("Units and Measurement", chapter["title"])
            self.assertEqual("reviewed-exemplar-crosswalk", chapter["title_origin"])
            self.assertNotIn("missing-title", chapter["issues"])
            quizzes = [v["exemplar"] for v in chapter["variants"]]
            self.assertEqual([2, 3], [q["question_count"] for q in quizzes])
            self.assertTrue(all(q["status"] == "ready" for q in quizzes))
            self.assertEqual("class11:physics:keep302", quizzes[0]["question_files"][0]["source_id"])
            self.assertEqual(result, self.build(fixture, [["english"], ["english", "bengali"]]))

    def test_checksum_drift_and_stale_crosswalk_are_explicit_not_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fixture(Path(temp))
            source = fixture[0] / "neet-ug/ncert/class11/physics/book/keph101.pdf"
            source.write_bytes(b"%PDF changed")
            xml = fixture[-1] / "class11/physics/keep302_neet_ug_english.xml"
            xml.write_bytes(xml.read_bytes() + b"\n")
            chapter = self.build(fixture)["chapters"][0]
            quiz = chapter["variants"][0]["exemplar"]
            self.assertEqual("incomplete", quiz["status"])
            self.assertIn("stale-chapter-crosswalk", quiz["issues"])
            self.assertTrue(any("checksum-mismatch" in i for i in quiz["issues"]))
            self.assertEqual("incomplete", quiz["question_files"][0]["status"])
            self.assertIsNone(chapter["title"])

    def test_wrong_language_missing_files_and_review_mapping_remain_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fixture(Path(temp))
            checkpoint = fixture[-1] / "class11/physics/keep302_neet_ug_english.extract.json"
            data = json.loads(checkpoint.read_text())
            data["configuration"]["languages"] = ["english", "hindi"]
            checkpoint.write_text(json.dumps(data))
            quiz = self.build(fixture)["chapters"][0]["variants"][0]["exemplar"]
            self.assertTrue(any("language-or-exam-mismatch" in i for i in quiz["issues"]))
            mapping = json.loads(fixture[2].read_text())
            mapping["mappings"][0]["status"] = "review-required"
            fixture[2].write_text(json.dumps(mapping))
            checkpoint.unlink()
            quiz = self.build(fixture)["chapters"][0]["variants"][0]["exemplar"]
            self.assertEqual([], quiz["question_files"])
            self.assertIn("exemplar-mapping-review-required", quiz["issues"])
            self.assertTrue(any("missing-artifact" in i for i in quiz["issues"]))

    def test_unsafe_map_and_cross_subject_mapping_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fixture(Path(temp))
            data = json.loads(fixture[2].read_text())
            data["mappings"][0]["exemplar_sources"][0]["path"] = "../outside.pdf"
            fixture[2].write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "unsafe"):
                self.build(fixture)
            data["mappings"][0]["exemplar_sources"][0].update(
                id="class11:chemistry:keep302", path="class11/chemistry/keep302.pdf")
            fixture[2].write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "cross-class/subject"):
                self.build(fixture)

    def test_partial_configuration_and_unmapped_chapters_are_not_silently_resolved(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fixture(Path(temp))
            with self.assertRaisesRegex(ValueError, "together"):
                build_index(fixture[0], fixture[1], [["english"]], exemplar_map=fixture[2])
            data = json.loads(fixture[2].read_text())
            data["mappings"] = []
            fixture[2].write_text(json.dumps(data))
            quiz = self.build(fixture)["chapters"][0]["variants"][0]["exemplar"]
            self.assertEqual("unmapped", quiz["status"])
            self.assertEqual(["exemplar-unmapped"], quiz["issues"])


if __name__ == "__main__":
    unittest.main()
