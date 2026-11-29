import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from academic_content_pipeline import exemplar_crosswalk


class ExemplarCrosswalkTests(unittest.TestCase):
    def fixture(self, root):
        chapters, exemplars = root / "chapters", root / "exemplars"
        source = chapters / "neet-ug/ncert/class11/physics/book/keph101.pdf"
        exemplar = exemplars / "class11/physics/keep302.pdf"
        excluded = exemplars / "class11/physics/keep399.pdf"
        for path in (source, exemplar, excluded):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"%PDF local fixture")
        data = {
            "schema_version": 1, "document_type": "ncert-exemplar-crosswalk", "source_set": "ncert",
            "scope": "chapter-association",
            "mappings": [{"chapter": "neet-ug:ncert:class11:physics:keph101", "title": "Units and Measurement",
                          "exemplar_sources": ["class11:physics:keep302"],
                          "exemplar_title": "Units and Measurements", "status": "matched"}],
            "unmapped_exemplars": [{"exemplar": "class11:physics:keep399", "title": "Legacy Topic",
                                   "reason": "No standalone counterpart"}],
        }
        crosswalk = root / "crosswalk.yaml"
        crosswalk.write_text(yaml.safe_dump(data), encoding="utf-8")
        return crosswalk, chapters, exemplars, data

    def text(self, path):
        return {
            "keph101": "CHAPTER ONE\nUNITS AND MEASUREMENT\n",
            "keep302": "Chapter Two\nUNITS AND MEASUREMENTS\n",
            "keep399": "Legacy Topic\n",
        }[path.stem]

    def test_explicit_crosswalk_resolves_different_numbering_without_question_counts(self):
        with tempfile.TemporaryDirectory() as temp:
            crosswalk, chapters, exemplars, _ = self.fixture(Path(temp))
            with patch.object(exemplar_crosswalk, "pdf_text", side_effect=self.text):
                first = exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)
                self.assertEqual(first, exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars))
            self.assertEqual({"chapters": 1, "exemplar_sources": 2, "matched": 1, "unmapped_exemplars": 1},
                             first["summary"])
            mapping = first["mappings"][0]
            self.assertEqual("class11:physics:keep302", mapping["exemplar_sources"][0]["id"])
            self.assertTrue(mapping["source"]["title_found_in_pdf_text"])
            self.assertEqual(64, len(mapping["source"]["sha256"]))
            self.assertNotIn(str(Path(temp)), json.dumps(first))

    def test_missing_title_evidence_requires_review_not_false_matching(self):
        with tempfile.TemporaryDirectory() as temp:
            crosswalk, chapters, exemplars, _ = self.fixture(Path(temp))
            with patch.object(exemplar_crosswalk, "pdf_text", return_value="Unrelated chapter"):
                result = exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)
            self.assertEqual("review-required", result["mappings"][0]["status"])
            self.assertIn("evidence_issue", result["mappings"][0])

    def test_existing_review_required_decision_is_never_upgraded_by_matching_titles(self):
        with tempfile.TemporaryDirectory() as temp:
            crosswalk, chapters, exemplars, data = self.fixture(Path(temp))
            data["mappings"][0].update(status="review-required", reason="Edition decision pending")
            crosswalk.write_text(yaml.safe_dump(data), encoding="utf-8")
            with patch.object(exemplar_crosswalk, "pdf_text", side_effect=self.text):
                result = exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)
            self.assertEqual("review-required", result["mappings"][0]["status"])
            self.assertEqual("Edition decision pending", result["mappings"][0]["reason"])

    def test_rejects_unaccounted_sources_and_duplicate_mappings(self):
        with tempfile.TemporaryDirectory() as temp:
            crosswalk, chapters, exemplars, data = self.fixture(Path(temp))
            (exemplars / "class11/physics/keep398.pdf").write_bytes(b"%PDF additional")
            with patch.object(exemplar_crosswalk, "pdf_text", side_effect=self.text):
                with self.assertRaisesRegex(ValueError, "unaccounted Exemplars"):
                    exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)
            data["mappings"].append(copy.deepcopy(data["mappings"][0]))
            crosswalk.write_text(yaml.safe_dump(data), encoding="utf-8")
            with patch.object(exemplar_crosswalk, "pdf_text", side_effect=self.text):
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)

    def test_rejects_cross_class_subject_matches_and_source_escape(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            crosswalk, chapters, exemplars, data = self.fixture(root)
            other = exemplars / "class12/physics/leep302.pdf"
            other.parent.mkdir(parents=True)
            other.write_bytes(b"%PDF other class")
            data["mappings"][0]["exemplar_sources"] = ["class12:physics:leep302"]
            crosswalk.write_text(yaml.safe_dump(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "cross-class"):
                exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)
            other.unlink()
            outside = root / "outside.pdf"
            outside.write_bytes(b"%PDF outside")
            exemplar = exemplars / "class11/physics/keep302.pdf"
            exemplar.unlink()
            exemplar.symlink_to(outside)
            with self.assertRaises(ValueError):
                exemplar_crosswalk.resolve_crosswalk(crosswalk, chapters, exemplars)

    def test_cli_is_deterministic_and_refuses_overwrite_or_source_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            crosswalk, chapters, exemplars, _ = self.fixture(root)
            args = ["--crosswalk", str(crosswalk), "--chapter-root", str(chapters),
                    "--exemplar-root", str(exemplars)]
            first, second = root / "first.json", root / "second.json"
            with patch.object(exemplar_crosswalk, "pdf_text", side_effect=self.text):
                self.assertEqual(0, exemplar_crosswalk.main(args + ["--output", str(first)]))
                self.assertEqual(0, exemplar_crosswalk.main(args + ["--output", str(second)]))
                self.assertEqual(first.read_bytes(), second.read_bytes())
                self.assertEqual(1, exemplar_crosswalk.main(args + ["--output", str(first)]))
                self.assertEqual(1, exemplar_crosswalk.main(args + ["--output", str(chapters / "map.json")]))
            self.assertFalse((chapters / "map.json").exists())


if __name__ == "__main__":
    unittest.main()
