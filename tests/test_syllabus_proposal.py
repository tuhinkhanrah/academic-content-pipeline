import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from academic_content_pipeline.syllabus_proposal import (
    _download_pdf,
    _read_ocr_cache,
    _SameOriginHTTPSRedirectHandler,
    create_proposal_run,
    ensure_isolated_output,
    select_sources,
    validate_proposal,
)
from academic_content_pipeline.mistral_ocr import MistralOCREngine


class FakeBackend:
    def __init__(self, response):
        self.response = response
        self.call = None

    def generate(self, **kwargs):
        self.call = kwargs
        return json.dumps(self.response)


def proposal(primary_quote, supporting_quote):
    return {
        "chapters": [{
            "class_level": "class11",
            "id": "units-and-measurements",
            "title": "Units and Measurements",
            "existing_chapter_id": "units-and-measurements",
            "topics": [{"title": "Measurement", "subtopics": ["SI units"]}],
            "primary_evidence": [{"quote": primary_quote, "page": None}],
            "supporting_evidence": [{
                "source_id": "cbse-physics",
                "quote": supporting_quote,
                "page": None,
            }],
        }],
        "chapter_structure_proposals": [],
        "unmapped_primary_items": [],
        "review_notes": ["Verify completeness against the source PDF."],
    }


class SyllabusProposalTests(unittest.TestCase):
    def fixture(self, root):
        vault = root / "vault"
        chapters = root / "chapters"
        output = root / "test-output"
        target = vault / "targets/2028.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(
            """target-year: 2028
targets:
  jee-main:
    approved-sources: []
    reference-sources: [jee-main-2027]
  cbse:
    approved-sources: []
    reference-sources: [cbse-physics]
  isc:
    approved-sources: []
    reference-sources: [isc-physics]
  wbchse:
    approved-sources: []
    reference-sources: [wbchse-physics]
""",
            encoding="utf-8",
        )
        records = [
            ("jee-main", "jee-main-2027", ["physics"]),
            ("cbse", "cbse-physics", ["physics"]),
            ("isc", "isc-physics", ["physics"]),
            ("wbchse", "wbchse-physics", ["physics"]),
        ]
        for folder, source_id, subjects in records:
            source_path = vault / folder / "source.yaml"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_text(yaml.safe_dump({
                "id": source_id,
                "issuer": folder,
                "edition": "2027",
                "subjects": subjects,
                "source-page": f"https://example.org/{source_id}",
                "pdf-url": f"https://example.org/{source_id}.pdf",
                "pdf-sha256": None,
            }), encoding="utf-8")
        chapter = chapters / "jee-main/class11/physics/units-and-measurements.yaml"
        chapter.parent.mkdir(parents=True)
        chapter.write_text(
            """schema_version: 1
document_type: chapter-syllabus
id: units-and-measurements
title: Units and Measurements
placeholder: false
topics:
  - title: Units
    subtopics: [SI units]
""",
            encoding="utf-8",
        )
        return vault, target, chapters, output, chapter

    def test_selects_exam_primary_and_board_supports_from_references(self):
        with tempfile.TemporaryDirectory() as temp:
            vault, target, _, _, _ = self.fixture(Path(temp))
            year, selected = select_sources(vault, target, "jee-main", "physics")
            self.assertEqual(2028, year)
            self.assertEqual(["jee-main-2027"], [
                item["source_id"] for item in selected if item["role"] == "primary"
            ])
            self.assertEqual({"cbse-physics", "isc-physics"}, {
                item["source_id"] for item in selected if item["role"] == "supporting"
            })
            self.assertTrue(all(item["approval_status"] == "reference-only" for item in selected))

    def test_output_root_must_not_overlap_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "must be separate"):
                ensure_isolated_output(root / "vault" / "test", root / "vault")
            with self.assertRaisesRegex(ValueError, "must be separate"):
                ensure_isolated_output(root, root / "vault")

    def test_output_root_cannot_be_inside_a_git_worktree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repository"
            (root / ".git").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "outside Git worktrees"):
                ensure_isolated_output(root / "test-output")

    def test_proposal_validation_checks_quotes_against_their_source(self):
        texts = {
            "jee-main-2027": "UNIT 1\nSI units and measurements.",
            "cbse-physics": "Measurement of physical quantities.",
        }
        validated = validate_proposal(
            json.dumps(proposal("SI units and measurements.", "Measurement of physical quantities.")),
            primary_source_id="jee-main-2027",
            supporting_source_ids={"cbse-physics"},
            source_texts=texts,
            chapter_inventory=[{"id": "units-and-measurements"}],
        )
        self.assertEqual("units-and-measurements", validated["chapters"][0]["id"])

        formatted_quote = (
        "Ray Optics: Reflection of light, spherical mirrors, mirror formula, "
        "refraction of light, total internal reflection and optical fibers, "
        "refraction at spherical surfaces, lenses, thin lens formula, lens "
        "maker's formula, magnification, power of a lens, combination of thin "
        "lenses in contact, refraction of light through a prism.\n\n"
        "Optical instruments: Microscopes and astronomical telescopes "
        "(reflecting and refracting) and their magnifying powers."
        )
        formatted_source = (
        "**Ray Optics:** Reflection of light, spherical mirrors, mirror formula, "
        "refraction of light, total internal reflection and optical fibers, "
        "refraction at spherical surfaces, lenses, thin lens formula, lens "
        "maker's formula, magnification, power of a lens, combination of thin "
        "lenses in contact, refraction of light through a prism.\n\n"
        "Optical instruments: Microscopes and astronomical telescopes "
        "(reflecting and refracting) and their magnifying powers."
        )
        validate_proposal(
        json.dumps(proposal("SI units and measurements.", formatted_quote)),
        primary_source_id="jee-main-2027",
        supporting_source_ids={"cbse-physics"},
        source_texts={
            "jee-main-2027": "UNIT 1\nSI units and measurements.",
            "cbse-physics": formatted_source,
        },
        chapter_inventory=[{"id": "units-and-measurements"}],
        )

        with self.assertRaisesRegex(ValueError, "not present in source"):
            validate_proposal(
                json.dumps(proposal("invented syllabus requirement", "Measurement of physical quantities.")),
                primary_source_id="jee-main-2027",
                supporting_source_ids={"cbse-physics"},
                source_texts=texts,
                chapter_inventory=[{"id": "units-and-measurements"}],
            )

    def test_structure_proposal_can_recommend_splitting_without_applying_it(self):
        candidate = proposal("SI units and measurements.", "Measurement of physical quantities.")
        candidate["chapters"].append({
            "class_level": "class11",
            "id": "measurement-errors",
            "title": "Measurement Errors",
            "existing_chapter_id": "units-and-measurements",
            "topics": [{"title": "Errors", "subtopics": ["Errors in measurement"]}],
            "primary_evidence": [{"quote": "SI units and measurements.", "page": None}],
            "supporting_evidence": [],
        })
        candidate["chapter_structure_proposals"] = [{
            "action": "split",
            "existing_chapter_ids": ["units-and-measurements"],
            "proposed_chapter_ids": ["units-and-measurements", "measurement-errors"],
            "rationale": "The source distinguishes units from measurement error.",
            "primary_evidence": [{"quote": "SI units and measurements.", "page": None}],
        }]
        result = validate_proposal(
            json.dumps(candidate),
            primary_source_id="jee-main-2027",
            supporting_source_ids={"cbse-physics"},
            source_texts={
                "jee-main-2027": "SI units and measurements.",
                "cbse-physics": "Measurement of physical quantities.",
            },
            chapter_inventory=[{"id": "units-and-measurements"}],
        )
        self.assertEqual("split", result["chapter_structure_proposals"][0]["action"])
        self.assertEqual(
            ["units-and-measurements", "measurement-errors"],
            result["chapter_structure_proposals"][0]["proposed_chapter_ids"],
        )

    def test_missing_optional_supporting_evidence_becomes_empty_list(self):
        candidate = proposal("SI units and measurements.", "Measurement of physical quantities.")
        del candidate["chapters"][0]["supporting_evidence"]
        arguments = {
            "primary_source_id": "jee-main-2027",
            "supporting_source_ids": {"cbse-physics"},
            "source_texts": {"jee-main-2027": "SI units and measurements."},
            "chapter_inventory": [{"id": "units-and-measurements"}],
        }
        result = validate_proposal(json.dumps(candidate), **arguments)
        self.assertEqual([], result["chapters"][0]["supporting_evidence"])

        candidate["chapters"][0]["supporting_evidence"] = None
        with self.assertRaisesRegex(ValueError, "Supporting evidence must be a list"):
            validate_proposal(json.dumps(candidate), **arguments)

        del candidate["chapters"][0]["supporting_evidence"]
        del candidate["chapters"][0]["topics"]
        with self.assertRaisesRegex(ValueError, r"units-and-measurements.*missing \['topics'\]"):
            validate_proposal(json.dumps(candidate), **arguments)

    def test_evidence_accepts_display_math_delimiters_but_not_changed_math(self):
        quote = r"Series: \sum x, \sum x^2 and \sum x^3."
        candidate = proposal("SI units and measurements.", quote)
        candidate["chapters"][0]["supporting_evidence"][0]["page"] = 3
        arguments = {
            "primary_source_id": "jee-main-2027",
            "supporting_source_ids": {"cbse-physics"},
            "source_texts": {
                "jee-main-2027": "SI units and measurements.",
                "cbse-physics": (
                    "<!-- source-page: 3 -->\n"
                    r"Series: $$\sum x, \sum x^2$$ and $$\sum x^3$$."
                ),
            },
            "chapter_inventory": [{"id": "units-and-measurements"}],
        }
        result = validate_proposal(json.dumps(candidate), **arguments)
        self.assertEqual(quote, result["chapters"][0]["supporting_evidence"][0]["quote"])

        candidate["chapters"][0]["supporting_evidence"][0]["quote"] = quote.replace("x^3", "x^4")
        with self.assertRaisesRegex(ValueError, "not present in source"):
            validate_proposal(json.dumps(candidate), **arguments)

    def test_structure_proposal_rejects_merge(self):
        candidate = proposal("SI units and measurements.", "Measurement of physical quantities.")
        candidate["chapter_structure_proposals"] = [{
            "action": "merge",
            "existing_chapter_ids": ["units-and-measurements", "measurement-errors"],
            "proposed_chapter_ids": ["units-and-measurements"],
            "rationale": "Combine existing chapters.",
            "primary_evidence": [{"quote": "SI units and measurements.", "page": None}],
        }]
        with self.assertRaisesRegex(ValueError, "Unsupported chapter structure action: merge"):
            validate_proposal(
                json.dumps(candidate),
                primary_source_id="jee-main-2027",
                supporting_source_ids={"cbse-physics"},
                source_texts={
                    "jee-main-2027": "SI units and measurements.",
                    "cbse-physics": "Measurement of physical quantities.",
                },
                chapter_inventory=[
                    {"id": "units-and-measurements"},
                    {"id": "measurement-errors"},
                ],
            )

    def test_run_writes_only_draft_artifacts_outside_canonical_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, chapter_file = self.fixture(root)
            before_target = hashlib.sha256(target.read_bytes()).hexdigest()
            before_chapter = hashlib.sha256(chapter_file.read_bytes()).hexdigest()
            primary = root / "primary.md"
            cbse = root / "cbse.md"
            isc = root / "isc.md"
            primary.write_text("SI units and measurements.", encoding="utf-8")
            cbse.write_text("Measurement of physical quantities.", encoding="utf-8")
            isc.write_text("Use SI units for measurements.", encoding="utf-8")
            backend = FakeBackend(proposal(
                "SI units and measurements.",
                "Measurement of physical quantities.",
            ))

            run_root = create_proposal_run(
                vault_root=vault,
                target_path=target,
                exam="jee-main",
                subject="physics",
                chapter_root=chapters,
                output_root=output,
                markdown_overrides={
                    "jee-main-2027": primary,
                    "cbse-physics": cbse,
                    "isc-physics": isc,
                },
                backend=backend,
                run_id="test-case",
            )
            result = yaml.safe_load((run_root / "proposal.yaml").read_text(encoding="utf-8"))
            manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text(encoding="utf-8"))

            self.assertEqual("draft", result["status"])
            self.assertFalse(result["approved_for_use"])
            self.assertTrue(manifest["output_is_test_only"])
            self.assertIsNone(manifest["chapter_granularity"])
            self.assertIsNone(result["chapter_granularity"])
            self.assertIn("Prioritize identifying distinct, substantial conceptual areas",
                          backend.call["system_instruction"])
            self.assertNotIn("Selected chapter granularity:", backend.call["system_instruction"])
            source_artifact = output / manifest["sources"][0]["artifact_path"]
            self.assertTrue((source_artifact / "markdown.md").is_file())
            self.assertTrue((output / manifest["prompt_path"]).is_file())
            self.assertEqual(
                backend.call["system_instruction"],
                (output / manifest["system_prompt_path"]).read_text(encoding="utf-8").strip(),
            )
            self.assertEqual(
                json.dumps(backend.response),
                (output / manifest["ai_response_path"]).read_text(encoding="utf-8"),
            )
            self.assertEqual(before_target, hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertEqual(before_chapter, hashlib.sha256(chapter_file.read_bytes()).hexdigest())
            self.assertIn("primary source", backend.call["system_instruction"].lower())

    def test_raw_ai_response_is_preserved_when_validation_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            markdown = root / "source.md"
            markdown.write_text("Official syllabus item.", encoding="utf-8")
            backend = FakeBackend({"unexpected": "shape"})
            with self.assertRaisesRegex(ValueError, "invalid proposal shape"):
                create_proposal_run(
                    vault_root=vault,
                    target_path=target,
                    exam="jee-main",
                    subject="physics",
                    chapter_root=chapters,
                    output_root=output,
                    markdown_overrides={
                        "jee-main-2027": markdown,
                        "cbse-physics": markdown,
                        "isc-physics": markdown,
                    },
                    backend=backend,
                    run_id="validation-failed",
                )

            run_root = output / "2028/proposals/jee-main/physics/validation-failed"
            manifest = yaml.safe_load(
                (run_root / "run-manifest.yaml").read_text(encoding="utf-8")
            )
            response_path = output / manifest["ai_response_path"]
            self.assertEqual("validation-failed", manifest["status"])
            self.assertEqual(json.dumps(backend.response), response_path.read_text(encoding="utf-8"))
            self.assertEqual(2, len(manifest["ai_attempts"]))
            self.assertTrue((output / manifest["ai_attempts"][0]["response_path"]).is_file())
            self.assertFalse((run_root / "proposal.yaml").exists())
            self.assertTrue((output / "2028/.tmp/validation-failed/prompt.md").is_file())

    def test_bad_evidence_is_retried_and_only_corrected_response_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            primary = root / "primary.md"
            cbse = root / "cbse.md"
            primary.write_text(
                "Semiconductors, semiconductor diode: I-V characteristics in forward and "
                "reverse bias, diode as a rectifier", encoding="utf-8"
            )
            cbse.write_text(
                "Semiconductor diode - I-V characteristics in forward and reverse bias, "
                "application of junction diode -diode as a rectifier.", encoding="utf-8"
            )
            bad = proposal(primary.read_text(), primary.read_text())
            good = proposal(primary.read_text(), cbse.read_text())

            class RetryBackend:
                def __init__(self):
                    self.calls = []

                def generate(self, **kwargs):
                    self.calls.append(kwargs)
                    return json.dumps(bad if len(self.calls) == 1 else good)

            backend = RetryBackend()
            with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
                run = create_proposal_run(
                    vault_root=vault, target_path=target, exam="jee-main", subject="physics",
                    chapter_root=chapters, output_root=output,
                    markdown_overrides={"jee-main-2027": primary, "cbse-physics": cbse, "isc-physics": cbse},
                    backend=backend, run_id="retry-evidence", chapter_granularity="maximum",
                )
            output_logs = "\n".join(logs.output)
            self.assertIn("validation attempt 1/2", output_logs)
            self.assertIn("Validating response and source evidence for attempt 1/2", output_logs)
            self.assertIn("validation failed on attempt 1/2; retrying once", output_logs)
            self.assertIn("validation attempt 2/2", output_logs)
            self.assertIn("validation passed on attempt 2/2", output_logs)
            self.assertNotIn(primary.read_text(), output_logs)
            self.assertNotIn(cbse.read_text(), output_logs)
            manifest = yaml.safe_load((run / "run-manifest.yaml").read_text())
            self.assertEqual(2, len(backend.calls))
            self.assertEqual(backend.calls[0]["system_instruction"], backend.calls[1]["system_instruction"])
            self.assertIn("Selected chapter granularity: maximum", backend.calls[1]["system_instruction"])
            self.assertIn("cbse-physics", backend.calls[1]["contents"])
            self.assertIn("not present in source", backend.calls[1]["contents"])
            self.assertIn("Preserve coverage and valid supporting citations", backend.calls[1]["contents"])
            self.assertIn("validation_error", manifest["ai_attempts"][0])
            self.assertEqual("passed", manifest["ai_attempts"][1]["validation_status"])
            self.assertNotIn("validation_error", manifest)
            self.assertEqual(json.dumps(bad), (output / manifest["ai_attempts"][0]["response_path"]).read_text())
            self.assertEqual(json.dumps(good), (output / manifest["ai_response_path"]).read_text())
            self.assertTrue((output / "2028/.tmp/retry-evidence/prompt.retry-1.md").is_file())
            saved = yaml.safe_load((run / "proposal.yaml").read_text())
            self.assertEqual(cbse.read_text(), saved["chapters"][0]["supporting_evidence"][0]["quote"])

    def test_chapter_granularity_controls_prompt_and_is_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            primary = root / "primary.md"
            cbse = root / "cbse.md"
            primary.write_text("SI units and measurements.", encoding="utf-8")
            cbse.write_text("Measurement of physical quantities.", encoding="utf-8")
            for mode in ("minimum", "balanced", "maximum"):
                with self.subTest(mode=mode):
                    backend = FakeBackend(proposal(primary.read_text(), cbse.read_text()))
                    run_root = create_proposal_run(
                        vault_root=vault, target_path=target, exam="jee-main", subject="physics",
                        chapter_root=chapters, output_root=output,
                        markdown_overrides={
                            "jee-main-2027": primary,
                            "cbse-physics": cbse,
                            "isc-physics": cbse,
                        },
                        chapter_granularity=mode, backend=backend, run_id=f"granularity-{mode}",
                    )
                    manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text())
                    result = yaml.safe_load((run_root / "proposal.yaml").read_text())
                    prompt = (output / manifest["system_prompt_path"]).read_text()
                    self.assertEqual(mode, manifest["chapter_granularity"])
                    self.assertEqual(mode, result["chapter_granularity"])
                    self.assertEqual(prompt.strip(), backend.call["system_instruction"])
                    self.assertIn(f"Selected chapter granularity: {mode}", prompt)
                    for other in {"minimum", "balanced", "maximum"} - {mode}:
                        self.assertNotIn(f"Selected chapter granularity: {other}", prompt)
                    self.assertIn("not the primary-syllabus coverage", prompt)
                    self.assertNotIn("Prioritize identifying distinct, substantial conceptual areas", prompt)

    def test_chapter_granularity_cli_and_invalid_option(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, _, output, _ = self.fixture(root)
            markdown = root / "source.md"
            markdown.write_text("Official syllabus text.", encoding="utf-8")
            script = Path(__file__).resolve().parents[1] / "scripts/run_syllabus_proposal.py"
            command = [
                sys.executable, str(script), "--vault-root", str(vault), "--target", str(target),
                "--exam", "jee-main", "--subject", "physics", "--output-root", str(output),
                "--source-markdown", f"jee-main-2027={markdown}",
                "--source-markdown", f"cbse-physics={markdown}",
                "--source-markdown", f"isc-physics={markdown}",
                "--chapter-granularity", "balanced", "--prepare-only",
            ]
            completed = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertIn("Selected primary source jee-main-2027", completed.stderr)
            self.assertIn("Using supplied Markdown for source cbse-physics", completed.stderr)
            self.assertIn("AI proposal generation skipped", completed.stderr)
            self.assertTrue(completed.stdout.startswith("Prepared test inputs: "))
            run_root = Path(completed.stdout.strip().split(": ", 1)[1])
            manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text())
            self.assertEqual("balanced", manifest["chapter_granularity"])
            self.assertIn(
                "Selected chapter granularity: balanced",
                (output / manifest["system_prompt_path"]).read_text(),
            )
            command[command.index("balanced")] = "unknown"
            invalid = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(0, invalid.returncode)
            self.assertIn("invalid choice", invalid.stderr)

    def test_invalid_chapter_granularity_is_rejected_by_runner(self):
        with self.assertRaisesRegex(ValueError, "Invalid chapter granularity"):
            create_proposal_run(
                vault_root=Path("/not-used"), target_path=Path("/not-used"),
                exam="jee-main", subject="physics", output_root=Path("/not-used"),
                chapter_granularity="unknown",
            )

    def test_prepare_only_skips_model_call_and_records_reference_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            markdown = root / "source.md"
            markdown.write_text("Official primary syllabus item.", encoding="utf-8")
            run_root = create_proposal_run(
                vault_root=vault,
                target_path=target,
                exam="jee-main",
                subject="physics",
                chapter_root=chapters,
                output_root=output,
                markdown_overrides={
                    "jee-main-2027": markdown,
                    "cbse-physics": markdown,
                    "isc-physics": markdown,
                },
                prepare_only=True,
                run_id="prepared",
            )
            manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text(encoding="utf-8"))
            self.assertEqual("prepared", manifest["status"])
            self.assertFalse((run_root / "proposal.yaml").exists())
            self.assertTrue((output / manifest["prompt_path"]).is_file())
            self.assertFalse("ai_response_path" in manifest)

    def test_chapter_root_is_optional_for_source_only_proposals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, _, output, _ = self.fixture(root)
            markdown = root / "source.md"
            markdown.write_text("Official syllabus text.", encoding="utf-8")
            run_root = create_proposal_run(
                vault_root=vault,
                target_path=target,
                exam="jee-main",
                subject="physics",
                output_root=output,
                markdown_overrides={
                    "jee-main-2027": markdown,
                    "cbse-physics": markdown,
                    "isc-physics": markdown,
                },
                prepare_only=True,
                run_id="no-chapter-root",
            )
            manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text(encoding="utf-8"))
            self.assertEqual(0, manifest["chapter_inventory_count"])
            self.assertIn("Existing chapter inventory (candidate structure only):\n[]",
                          (output / manifest["prompt_path"]).read_text(encoding="utf-8"))

    @unittest.skipUnless(
        hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"),
        "Python does not expose the legacy server connect option",
    )
    def test_legacy_tls_retry_keeps_certificate_checks(self):
        error = ssl.SSLError("legacy handshake")
        error.reason = "UNSAFE_LEGACY_RENEGOTIATION_DISABLED"
        response = MagicMock()
        response.geturl.return_value = "https://example.org/source.pdf"
        response.read.return_value = b"%PDF-1.4 fixture"
        opener = MagicMock()
        opener.open.return_value = response
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError(error)
        ), patch("urllib.request.build_opener", return_value=opener) as build:
            with self.assertWarnsRegex(RuntimeWarning, "weaker renegotiation protection"):
                result = _download_pdf("https://example.org/source.pdf")
        self.assertEqual(b"%PDF-1.4 fixture", result)
        context = build.call_args.args[0]._context
        self.assertEqual(ssl.CERT_REQUIRED, context.verify_mode)
        self.assertTrue(context.check_hostname)
        self.assertTrue(context.options & ssl.OP_LEGACY_SERVER_CONNECT)
        opener.open.assert_called_once()

    def test_legacy_tls_retry_reports_unavailable_ssl_option(self):
        error = ssl.SSLError("legacy handshake")
        error.reason = "UNSAFE_LEGACY_RENEGOTIATION_DISABLED"
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError(error)
        ), patch.object(ssl, "OP_LEGACY_SERVER_CONNECT", None, create=True):
            with self.assertRaisesRegex(RuntimeError, "does not support the legacy TLS retry"):
                _download_pdf("https://example.org/source.pdf")

    def test_other_tls_errors_do_not_trigger_legacy_retry(self):
        error = ssl.SSLCertVerificationError("certificate verification failed")
        error.reason = "CERTIFICATE_VERIFY_FAILED"
        with patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError(error)
        ), patch("urllib.request.build_opener") as build:
            with self.assertRaises(urllib.error.URLError):
                _download_pdf("https://example.org/source.pdf")
        build.assert_not_called()

    def test_legacy_tls_redirects_cannot_leave_https_origin(self):
        handler = _SameOriginHTTPSRedirectHandler()
        request = urllib.request.Request("https://example.org/source.pdf")
        redirect = handler.redirect_request(
            request, None, 302, "Found", {}, "https://example.org/new.pdf",
        )
        self.assertEqual("https://example.org/new.pdf", redirect.full_url)
        for destination in ("http://example.org/new.pdf", "https://other.example/new.pdf",
                            "https://example.org:8443/new.pdf"):
            with self.subTest(destination=destination):
                with self.assertRaisesRegex(urllib.error.URLError, "different origin"):
                    handler.redirect_request(request, None, 302, "Found", {}, destination)

    def test_pdf_download_error_identifies_source_and_preserves_cause(self):
        with tempfile.TemporaryDirectory() as temp:
            vault, target, chapters, output, _ = self.fixture(Path(temp))
            error = urllib.error.URLError("TLS handshake failed")

            def failing_download(url):
                raise error

            with self.assertRaisesRegex(
                RuntimeError,
                r"jee-main-2027.*TLS handshake failed.*--source-markdown jee-main-2027=PATH",
            ) as raised:
                create_proposal_run(
                    vault_root=vault,
                    target_path=target,
                    exam="jee-main",
                    subject="physics",
                    chapter_root=chapters,
                    output_root=output,
                    prepare_only=True,
                    pdf_downloader=failing_download,
                    ocr_engine_factory=lambda root: self.fail("OCR should not start"),
                    run_id="download-failed",
                )
            self.assertIs(error, raised.exception.__cause__)

    def test_pdf_download_and_ocr_are_staged_with_page_traceability(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            pdf_bytes = b"%PDF-1.4 test fixture"

            class FakeOCR:
                def process_pdf(self, pdf_path, image_dir, enhance):
                    self.assert_pdf_path = pdf_path
                    image_dir.mkdir(parents=True, exist_ok=True)
                    (image_dir / "diagram.jpeg").write_bytes(b"fixture image")
                    return SimpleNamespace(
                        full_markdown="Syllabus clause",
                        pages=[SimpleNamespace(page_num=4, markdown="Syllabus clause")],
                    )

            engines = []

            def make_engine(run_root):
                engine = FakeOCR()
                engines.append(engine)
                return engine

            with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
                run_root = create_proposal_run(
                    vault_root=vault,
                    target_path=target,
                    exam="jee-main",
                    subject="physics",
                    chapter_root=chapters,
                    output_root=output,
                    prepare_only=True,
                    pdf_downloader=lambda url: pdf_bytes,
                    ocr_engine_factory=make_engine,
                    run_id="ocr-case",
                )
            output_logs = "\n".join(logs.output)
            self.assertIn("Downloading PDF for source jee-main-2027", output_logs)
            self.assertIn("Running Mistral OCR for source jee-main-2027", output_logs)
            self.assertIn("Saved OCR cache for source jee-main-2027", output_logs)
            manifest = yaml.safe_load((run_root / "run-manifest.yaml").read_text(encoding="utf-8"))
            self.assertEqual(1, len(engines))
            artifact = output / manifest["sources"][0]["artifact_path"]
            self.assertTrue((artifact / "jee-main-2027.pdf").is_file())
            self.assertIn("<!-- source-page: 4 -->", (artifact / "markdown.md").read_text())
            self.assertEqual(hashlib.sha256(pdf_bytes).hexdigest(), manifest["sources"][0]["pdf_sha256"])
            self.assertEqual("mistral-ocr", manifest["sources"][0]["extraction_method"])

    def test_next_run_reuses_matching_ocr_markdown_pdf_and_images(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            pdf_bytes = b"%PDF-1.4 cache fixture"
            engines = []

            class FakeOCR:
                calls = 0

                def process_pdf(self, pdf_path, image_dir, enhance):
                    self.calls += 1
                    image_dir.mkdir(parents=True, exist_ok=True)
                    (image_dir / "diagram.jpeg").write_bytes(b"reusable image")
                    return SimpleNamespace(
                        full_markdown="Cached syllabus item",
                        pages=[SimpleNamespace(page_num=2, markdown="Cached syllabus item")],
                    )

            def make_engine(run_root):
                engine = FakeOCR()
                engines.append(engine)
                return engine

            first_run = create_proposal_run(
                vault_root=vault,
                target_path=target,
                exam="jee-main",
                subject="physics",
                chapter_root=chapters,
                output_root=output,
                prepare_only=True,
                pdf_downloader=lambda url: pdf_bytes,
                ocr_engine_factory=make_engine,
                run_id="first-cache-run",
            )
            self.assertEqual(1, engines[0].calls)
            first_manifest = yaml.safe_load(
                (first_run / "run-manifest.yaml").read_text(encoding="utf-8")
            )
            artifact_paths = {source["artifact_path"] for source in first_manifest["sources"]}
            self.assertEqual(1, len(artifact_paths))
            cache_artifact = output / artifact_paths.pop()

            with patch.dict(os.environ, {}, clear=True), self.assertLogs(
                "academic_content_pipeline", level="INFO"
            ) as logs:
                second_run = create_proposal_run(
                    vault_root=vault,
                    target_path=target,
                    exam="jee-main",
                    subject="physics",
                    chapter_root=chapters,
                    output_root=output,
                    prepare_only=True,
                    pdf_downloader=lambda url: self.fail("Cached PDFs should be reused"),
                    run_id="second-cache-run",
                )
            output_logs = "\n".join(logs.output)
            self.assertIn("Reusing cached OCR for source jee-main-2027", output_logs)
            self.assertNotIn("Downloading PDF", output_logs)
            self.assertNotIn("Running Mistral OCR", output_logs)
            manifest = yaml.safe_load((second_run / "run-manifest.yaml").read_text(encoding="utf-8"))
            self.assertTrue(manifest["ocr_cache_reused"])
            self.assertEqual(3, sum(source["cache_reused"] for source in manifest["sources"]))
            self.assertEqual(1, len(engines))
            self.assertEqual(
                b"reusable image",
                (cache_artifact / "images/diagram.jpeg").read_bytes(),
            )
            self.assertEqual(
                pdf_bytes,
                (cache_artifact / "jee-main-2027.pdf").read_bytes(),
            )
            for source in manifest["sources"]:
                reference = yaml.safe_load(
                    (output / "2028" / "ocr" / f"{source['source_id']}.yaml").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(source["artifact_path"], reference["artifact_path"])

            refreshed_run = create_proposal_run(
                vault_root=vault,
                target_path=target,
                exam="jee-main",
                subject="physics",
                chapter_root=chapters,
                output_root=output,
                prepare_only=True,
                refresh_ocr=True,
                pdf_downloader=lambda url: pdf_bytes,
                ocr_engine_factory=make_engine,
                run_id="refresh-cache-run",
            )
            refreshed_manifest = yaml.safe_load(
                (refreshed_run / "run-manifest.yaml").read_text(encoding="utf-8")
            )
            self.assertFalse(refreshed_manifest["ocr_cache_reused"])
            self.assertTrue(all(not source["cache_reused"] for source in refreshed_manifest["sources"]))
            self.assertEqual(2, len(engines))
            self.assertEqual(1, engines[1].calls)

    def test_existing_cache_with_source_pdf_remains_readable(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            pdf_bytes = b"%PDF-1.4 old cache"
            pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
            artifact = output / "_cache" / "ocr" / pdf_hash
            (artifact / "images").mkdir(parents=True)
            (artifact / "source.pdf").write_bytes(pdf_bytes)
            markdown = b"Earlier OCR text.\n"
            (artifact / "markdown.md").write_bytes(markdown)
            (artifact / "ocr-manifest.yaml").write_text(yaml.safe_dump({
                "document_type": "syllabus-ocr-cache",
                "pdf_sha256": pdf_hash,
                "markdown_sha256": hashlib.sha256(markdown).hexdigest(),
                "images": [],
            }))
            cached = _read_ocr_cache(output, pdf_hash)
            self.assertEqual(artifact / "source.pdf", cached["pdf_path"])

    def test_legacy_flat_run_artifacts_are_imported_into_shared_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            _, selected = select_sources(vault, target, "jee-main", "physics")
            legacy_run = output / "test-2028-jee-main-physics-old"
            source_dir = legacy_run / "sources"
            source_dir.mkdir(parents=True)
            pdf_bytes = b"%PDF-1.4 legacy cached fixture"
            pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
            source_provenance = []
            for item in selected:
                source_id = item["source_id"]
                markdown = f"Legacy text for {source_id}.\n"
                (source_dir / f"{source_id}.pdf").write_bytes(pdf_bytes)
                (source_dir / f"{source_id}.md").write_text(markdown, encoding="utf-8")
                image_dir = legacy_run / "images" / source_id
                image_dir.mkdir(parents=True)
                (image_dir / "diagram.jpeg").write_bytes(b"legacy image")
                source_provenance.append({
                    "source_id": source_id,
                    "pdf_url": item["record"].get("pdf-url"),
                    "source_record_sha256": item["record_sha256"],
                    "pdf_sha256": pdf_sha256,
                    "markdown_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
                    "extraction_method": "mistral-ocr",
                })
            (legacy_run / "run-manifest.yaml").write_text(
                yaml.safe_dump({
                    "document_type": "syllabus-proposal-test-run",
                    "status": "prepared",
                    "output_is_test_only": True,
                    "sources": source_provenance,
                }),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {}, clear=True):
                run_root = create_proposal_run(
                    vault_root=vault,
                    target_path=target,
                    exam="jee-main",
                    subject="physics",
                    chapter_root=chapters,
                    output_root=output,
                    prepare_only=True,
                    pdf_downloader=lambda url: self.fail("Legacy OCR should be adopted"),
                    run_id="adopted-legacy-cache",
                )
            manifest = yaml.safe_load(
                (run_root / "run-manifest.yaml").read_text(encoding="utf-8")
            )
            self.assertTrue(manifest["ocr_cache_reused"])
            self.assertTrue(all(source["cache_reused"] for source in manifest["sources"]))
            self.assertTrue(all(
                source["cache_source_run"] == legacy_run.name
                for source in manifest["sources"]
            ))
            for source in manifest["sources"]:
                artifact = output / source["artifact_path"]
                cache_manifest = yaml.safe_load((artifact / "ocr-manifest.yaml").read_text())
                self.assertEqual(
                    pdf_sha256,
                    hashlib.sha256((artifact / cache_manifest["pdf_filename"]).read_bytes()).hexdigest(),
                )
                reference = yaml.safe_load(
                    (output / "2028/ocr" / f"{source['source_id']}.yaml").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(source["artifact_path"], reference["artifact_path"])

    def test_missing_api_keys_fail_before_creating_a_run(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            vault, target, chapters, output, _ = self.fixture(root)
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "MISTRAL_API_KEY"):
                    create_proposal_run(
                        vault_root=vault,
                        target_path=target,
                        exam="jee-main",
                        subject="physics",
                        chapter_root=chapters,
                        output_root=output,
                        run_id="no-keys",
                    )
            self.assertFalse(output.exists())

    def test_page_citations_must_match_ocr_page_markers(self):
        page_source = "<!-- source-page: 3 -->\nExact source clause.\n"
        invalid = proposal("Exact source clause.", "Measurement of physical quantities.")
        invalid["chapters"][0]["primary_evidence"][0]["page"] = 2
        with self.assertRaisesRegex(ValueError, "not verified on page"):
            validate_proposal(
                json.dumps(invalid),
                primary_source_id="jee-main-2027",
                supporting_source_ids={"cbse-physics"},
                source_texts={
                    "jee-main-2027": page_source,
                    "cbse-physics": "Measurement of physical quantities.",
                },
                chapter_inventory=[{"id": "units-and-measurements"}],
            )

    def test_mistral_client_uses_tls_certificate_verification(self):
        with patch("academic_content_pipeline.mistral_ocr.httpx.Client") as http_client, \
                patch("academic_content_pipeline.mistral_ocr.Mistral"):
            MistralOCREngine(api_key="test-key")
        self.assertTrue(http_client.call_args.kwargs["verify"])

    def test_mistral_upload_deduplication_uses_pdf_hash_not_local_filename(self):
        pdf_hash = "a" * 64
        files = [
            SimpleNamespace(id="stored-pdf", filename=f"{pdf_hash}_old-source-name.pdf"),
            SimpleNamespace(id="other-pdf", filename=f"{'b' * 64}_source.pdf"),
        ]
        self.assertEqual(
            "stored-pdf",
            MistralOCREngine._find_uploaded_file_id(files, pdf_hash),
        )


if __name__ == "__main__":
    unittest.main()
