"""Create isolated, review-only chapter syllabus proposals from vault sources."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

from academic_content_pipeline.chapter_sources import load_syllabus, load_yaml
from academic_content_pipeline.prompt_sections import prompt_fragment


logger = logging.getLogger("academic_content_pipeline")

SUPPORTING_BOARDS = {
    "neet-ug": ("cbse", "isc"),
    "jee-advanced": ("cbse", "isc"),
    "jee-main": ("cbse", "isc"),
    "wbjee": ("wbchse",),
}
SUBJECTS = ("physics", "chemistry", "biology", "mathematics")
CHAPTER_GRANULARITIES = ("minimum", "balanced", "maximum")
SLUG_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
MAX_PDF_BYTES = 50 * 1024 * 1024


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve(path: Path) -> Path:
    return Path(path).expanduser().resolve()


def _is_within(path: Path, parent: Path) -> bool:
    return path == parent or path.is_relative_to(parent)


def ensure_isolated_output(output_root: Path, *input_roots: Path) -> Path:
    """Reject output roots that overlap source roots or a Git worktree."""
    output = _resolve(output_root)
    roots = [_resolve(root) for root in input_roots]
    for root in roots:
        if _is_within(output, root) or _is_within(root, output):
            raise ValueError(
                f"Test output root must be separate from source root {root}: {output}"
            )
    if any((ancestor / ".git").exists() for ancestor in (output, *output.parents)):
        raise ValueError(f"Test output root must be outside Git worktrees: {output}")
    return output


def _target_file(vault_root: Path, target_path: Path) -> Path:
    vault = _resolve(vault_root)
    target = _resolve(target_path)
    if not _is_within(target, vault) or not target.is_file():
        raise ValueError(f"Target manifest must be a file inside the vault: {target}")
    return target


def load_source_registry(vault_root: Path) -> dict[str, dict[str, Any]]:
    """Load source records and reject duplicate or malformed identities."""
    registry: dict[str, dict[str, Any]] = {}
    for path in sorted(_resolve(vault_root).rglob("source.yaml")):
        record = load_yaml(path)
        if not isinstance(record, dict):
            raise ValueError(f"Source record must be a YAML mapping: {path}")
        source_id = record.get("id")
        if not isinstance(source_id, str) or not SLUG_PATTERN.fullmatch(source_id):
            raise ValueError(f"Invalid source ID in {path}")
        if source_id in registry:
            raise ValueError(f"Duplicate source ID {source_id}: {path}")
        subjects = record.get("subjects")
        if not isinstance(subjects, list) or any(not isinstance(item, str) for item in subjects):
            raise ValueError(f"Source subjects must be a list of strings: {path}")
        registry[source_id] = {
            "record": record,
            "record_path": path,
            "record_sha256": _sha256(path.read_bytes()),
        }
    return registry


def _listed_source_ids(target_entry: dict[str, Any]) -> tuple[list[str], list[str]]:
    approved = target_entry.get("approved-sources", [])
    references = target_entry.get("reference-sources", [])
    if not isinstance(approved, list) or not isinstance(references, list):
        raise ValueError("Target approved-sources and reference-sources must be lists")
    if any(not isinstance(source_id, str) for source_id in approved + references):
        raise ValueError("Target source IDs must be strings")
    return approved, references


def select_sources(
    vault_root: Path,
    target_path: Path,
    exam: str,
    subject: str,
) -> tuple[int, list[dict[str, Any]]]:
    """Resolve the exam's primary and policy-defined supporting sources.

    Reference sources are deliberately allowed because this command only creates
    test proposals. Their non-approved status is retained in the output.
    """
    if exam not in SUPPORTING_BOARDS:
        raise ValueError(f"Unsupported exam: {exam}")
    if subject not in SUBJECTS:
        raise ValueError(f"Unsupported subject: {subject}")

    target_file = _target_file(vault_root, target_path)
    target_data = load_yaml(target_file)
    if not isinstance(target_data, dict) or not isinstance(target_data.get("targets"), dict):
        raise ValueError(f"Invalid target manifest: {target_file}")
    target_year = target_data.get("target-year")
    if type(target_year) is not int:
        raise ValueError(f"Target manifest has no integer target-year: {target_file}")
    registry = load_source_registry(vault_root)

    selected: list[dict[str, Any]] = []
    for role, board in [("primary", exam), *[("supporting", item) for item in SUPPORTING_BOARDS[exam]]]:
        target_entry = target_data["targets"].get(board)
        if not isinstance(target_entry, dict):
            raise ValueError(f"Target manifest has no entry for {board}")
        approved, references = _listed_source_ids(target_entry)
        listed = list(dict.fromkeys(approved + references))
        if not listed:
            raise ValueError(f"No sources listed for {board} in {target_file}")
        matching = []
        for source_id in listed:
            if source_id not in registry:
                raise ValueError(f"Target references unknown source ID {source_id}")
            entry = registry[source_id]
            record = entry["record"]
            if subject in [value.casefold() for value in record["subjects"]]:
                matching.append((source_id, entry, source_id in approved))
        if not matching:
            raise ValueError(f"No {subject} source listed for {board}")
        for source_id, entry, is_approved in matching:
            selected.append({
                "role": role,
                "board": board,
                "approval_status": "approved" if is_approved else "reference-only",
                "source_id": source_id,
                **entry,
            })

    primary = [item for item in selected if item["role"] == "primary"]
    if len(primary) != 1:
        raise ValueError(
            f"Expected exactly one primary {subject} source for {exam}; found {len(primary)}"
        )
    return target_year, selected


def load_chapter_inventory(
    chapter_root: Path | None,
    exam: str,
    subject: str,
) -> list[dict[str, Any]]:
    """Read current chapter identities/topics as suggestions without modifying them."""
    if chapter_root is None:
        return []
    exam_root = _resolve(chapter_root) / exam
    if not exam_root.is_dir():
        raise NotADirectoryError(f"Exam chapter directory not found: {exam_root}")
    inventory = []
    for path in sorted(exam_root.rglob("*.yaml")) + sorted(exam_root.rglob("*.yml")):
        if subject not in path.parts:
            continue
        data = load_yaml(path)
        if not isinstance(data, dict) or data.get("document_type") != "chapter-syllabus":
            continue
        syllabus = load_syllabus(path)
        class_level = next(
            (part for part in path.parts if part in {"class11", "class12"}),
            "cross-class",
        )
        inventory.append({
            "class_level": class_level,
            "id": syllabus["id"],
            "title": syllabus["title"],
            "topics": syllabus["topics"],
        })
    return inventory


class _SameOriginHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original = urllib.parse.urlsplit(req.full_url)
        destination = urllib.parse.urlsplit(newurl)
        if (
            destination.scheme != "https"
            or destination.hostname != original.hostname
            or (destination.port or 443) != (original.port or 443)
        ):
            raise urllib.error.URLError("Legacy TLS retry cannot redirect to a different origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_pdf(url: str) -> bytes:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("Syllabus PDF URL must use HTTPS")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "academic-syllabus-vault-test/1.0"},
    )
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.URLError as exc:
        if (
            not isinstance(exc.reason, ssl.SSLError)
            or exc.reason.reason != "UNSAFE_LEGACY_RENEGOTIATION_DISABLED"
        ):
            raise
        legacy_option = getattr(ssl, "OP_LEGACY_SERVER_CONNECT", None)
        if legacy_option is None:
            raise RuntimeError("This Python/OpenSSL version does not support the legacy TLS retry") from exc
        warnings.warn(
            f"Retrying {url} with legacy TLS renegotiation enabled. "
            "Certificate and hostname verification remain enabled, but the "
            "connection has weaker renegotiation protection.",
            RuntimeWarning,
            stacklevel=2,
        )
        context = ssl.create_default_context()
        context.options |= legacy_option
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context),
            _SameOriginHTTPSRedirectHandler(),
        )
        response = opener.open(request, timeout=60)
    with response:
        if not response.geturl().startswith("https://"):
            raise ValueError(f"Source PDF redirect downgraded from HTTPS: {url}")
        payload = response.read(MAX_PDF_BYTES + 1)
    if len(payload) > MAX_PDF_BYTES:
        raise ValueError(f"Source PDF exceeds the {MAX_PDF_BYTES}-byte limit: {url}")
    if not payload.startswith(b"%PDF-"):
        raise ValueError(f"Source URL did not return a PDF: {url}")
    return payload


def _source_markdown_from_ocr(result: Any) -> str:
    pages = getattr(result, "pages", None) or []
    if pages:
        text = "\n\n".join(
            f"<!-- source-page: {page.page_num} -->\n{page.markdown.strip()}"
            for page in pages
            if str(getattr(page, "markdown", "")).strip()
        )
    else:
        text = str(getattr(result, "full_markdown", "")).strip()
    if not text.strip():
        raise ValueError("OCR returned no syllabus text")
    return text.strip() + "\n"


def _ocr_cache_directory(output_root: Path, pdf_sha256: str) -> Path:
    return output_root / "_cache" / "ocr" / pdf_sha256.casefold()


def _read_ocr_cache(output_root: Path, pdf_sha256: str) -> dict[str, Any] | None:
    """Load and verify one content-addressed PDF/OCR artifact."""
    if not isinstance(pdf_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", pdf_sha256):
        raise ValueError(f"Invalid PDF SHA-256 for OCR cache lookup: {pdf_sha256!r}")
    pdf_sha256 = pdf_sha256.casefold()
    cache_root = _ocr_cache_directory(output_root, pdf_sha256)
    manifest_path = cache_root / "ocr-manifest.yaml"
    if not manifest_path.is_file():
        return None
    manifest = load_yaml(manifest_path)
    if (not isinstance(manifest, dict)
            or manifest.get("document_type") != "syllabus-ocr-cache"
            or str(manifest.get("pdf_sha256", "")).casefold() != pdf_sha256.casefold()):
        raise ValueError(f"Invalid OCR cache manifest: {manifest_path}")

    pdf_filename = manifest.get("pdf_filename", "source.pdf")
    if (not isinstance(pdf_filename, str)
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*\.pdf|source\.pdf", pdf_filename)):
        raise ValueError(f"Invalid PDF filename in OCR cache manifest: {manifest_path}")
    pdf_path = cache_root / pdf_filename
    markdown_path = cache_root / "markdown.md"
    image_dir = cache_root / "images"
    if not pdf_path.is_file() or not markdown_path.is_file() or not image_dir.is_dir():
        raise ValueError(f"OCR cache artifact is incomplete: {cache_root}")
    if _sha256(pdf_path.read_bytes()) != pdf_sha256:
        raise ValueError(f"OCR cache PDF checksum mismatch: {pdf_path}")
    markdown_bytes = markdown_path.read_bytes()
    if _sha256(markdown_bytes) != manifest.get("markdown_sha256"):
        raise ValueError(f"OCR cache Markdown checksum mismatch: {markdown_path}")

    recorded_images = manifest.get("images")
    if not isinstance(recorded_images, list):
        raise ValueError(f"OCR cache manifest has no image inventory: {manifest_path}")
    recorded_paths = set()
    for image in recorded_images:
        if not isinstance(image, dict) or not isinstance(image.get("path"), str):
            raise ValueError(f"Invalid image entry in OCR cache manifest: {manifest_path}")
        relative_path = Path(image["path"])
        image_path = (image_dir / relative_path).resolve()
        if relative_path.is_absolute() or ".." in relative_path.parts or not _is_within(
            image_path, image_dir.resolve()
        ):
            raise ValueError(f"Invalid image path in OCR cache manifest: {image['path']}")
        if not image_path.is_file() or _sha256(image_path.read_bytes()) != image.get("sha256"):
            raise ValueError(f"OCR cache image is missing or corrupt: {image_path}")
        recorded_paths.add(relative_path.as_posix())
    actual_paths = {
        path.relative_to(image_dir).as_posix()
        for path in image_dir.rglob("*")
        if path.is_file()
    }
    if actual_paths != recorded_paths:
        raise ValueError(f"OCR cache image inventory mismatch: {image_dir}")
    return {
        "artifact_root": cache_root,
        "artifact_path": cache_root.relative_to(output_root).as_posix(),
        "markdown_path": markdown_path,
        "pdf_path": pdf_path,
        "image_dir": image_dir,
        "pdf_sha256": pdf_sha256,
        "markdown_sha256": manifest["markdown_sha256"],
        "extraction_method": "mistral-ocr",
        "cache_source_run": None,
    }


def _write_ocr_cache_manifest(
    cache_root: Path,
    pdf_sha256: str,
    ocr_model: str | None,
    pdf_filename: str,
) -> None:
    image_dir = cache_root / "images"
    images = [
        {
            "path": path.relative_to(image_dir).as_posix(),
            "sha256": _sha256(path.read_bytes()),
        }
        for path in sorted(image_dir.rglob("*"))
        if path.is_file()
    ]
    manifest = {
        "schema_version": 1,
        "document_type": "syllabus-ocr-cache",
        "pdf_sha256": pdf_sha256,
        "pdf_filename": pdf_filename,
        "markdown_sha256": _sha256((cache_root / "markdown.md").read_bytes()),
        "ocr_model": ocr_model,
        "images": images,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    (cache_root / "ocr-manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def _publish_ocr_cache(
    staging_root: Path,
    cache_root: Path,
    *,
    replace_existing: bool,
) -> None:
    if not cache_root.exists():
        staging_root.rename(cache_root)
        return
    if not replace_existing:
        raise FileExistsError(f"OCR cache appeared while preparing it: {cache_root}")

    backup_root = cache_root.with_name(f".{cache_root.name}.backup-{uuid.uuid4().hex}")
    cache_root.rename(backup_root)
    try:
        staging_root.rename(cache_root)
    except OSError:
        backup_root.rename(cache_root)
        raise
    shutil.rmtree(backup_root)


def _adopt_legacy_ocr(
    output_root: Path,
    source: dict[str, Any],
    legacy: dict[str, Any],
) -> dict[str, Any]:
    """Copy verified artifacts from an earlier flat test run into the shared cache."""
    pdf_sha256 = legacy["pdf_sha256"]
    cache_root = _ocr_cache_directory(output_root, pdf_sha256)
    existing = _read_ocr_cache(output_root, pdf_sha256)
    if existing is not None:
        existing["cache_source_run"] = legacy["cache_source_run"]
        return existing
    cache_root.parent.mkdir(parents=True, exist_ok=True)
    staging_root = cache_root.parent / f".staging-{uuid.uuid4().hex}"
    staging_root.mkdir()
    try:
        pdf_filename = f"{source['source_id']}.pdf"
        shutil.copy2(legacy["pdf_path"], staging_root / pdf_filename)
        shutil.copy2(legacy["markdown_path"], staging_root / "markdown.md")
        image_dir = staging_root / "images"
        image_dir.mkdir()
        for path in legacy["image_dir"].rglob("*"):
            if not path.is_file() or "cache" in path.relative_to(legacy["image_dir"]).parts:
                continue
            destination = image_dir / path.relative_to(legacy["image_dir"])
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
        _write_ocr_cache_manifest(
            cache_root=staging_root, pdf_sha256=pdf_sha256,
            ocr_model=None, pdf_filename=pdf_filename,
        )
        _publish_ocr_cache(staging_root, cache_root, replace_existing=False)
    finally:
        if staging_root.exists():
            shutil.rmtree(staging_root)
    cached = _read_ocr_cache(output_root, pdf_sha256)
    if cached is None:
        raise ValueError(f"Failed to adopt legacy OCR artifact for {source['source_id']}")
    cached["cache_source_run"] = legacy["cache_source_run"]
    return cached


def _find_legacy_ocr(output_root: Path, source: dict[str, Any]) -> dict[str, Any] | None:
    record = source["record"]
    expected_pdf_hash = record.get("pdf-sha256")
    for candidate in sorted(output_root.glob("test-*"), reverse=True):
        manifest_path = candidate / "run-manifest.yaml"
        if not manifest_path.is_file():
            continue
        manifest = load_yaml(manifest_path)
        if (not isinstance(manifest, dict)
                or manifest.get("document_type") != "syllabus-proposal-test-run"
                or manifest.get("output_is_test_only") is not True
                or manifest.get("status") not in {"prepared", "inputs-ready", "draft"}):
            continue
        source_manifest = next(
            (
                item for item in manifest.get("sources", [])
                if isinstance(item, dict)
                and item.get("source_id") == source["source_id"]
                and item.get("extraction_method") == "mistral-ocr"
            ),
            None,
        )
        if source_manifest is None:
            continue
        source_dir = candidate / "sources"
        markdown_path = source_dir / f"{source['source_id']}.md"
        pdf_path = source_dir / f"{source['source_id']}.pdf"
        image_dir = candidate / "images" / source["source_id"]
        if not markdown_path.is_file() or not pdf_path.is_file() or not image_dir.is_dir():
            continue
        pdf_hash = _sha256(pdf_path.read_bytes())
        if expected_pdf_hash:
            if pdf_hash != str(expected_pdf_hash).casefold():
                continue
        elif (
            source_manifest.get("source_record_sha256") != source["record_sha256"]
            or source_manifest.get("pdf_url") != record.get("pdf-url")
        ):
            continue
        if pdf_hash != source_manifest.get("pdf_sha256"):
            continue
        markdown = markdown_path.read_text(encoding="utf-8")
        text = markdown.strip()
        valid_markdown_hashes = {
            _sha256(text.encode("utf-8")),
            _sha256(markdown.encode("utf-8")),
        }
        if not text or source_manifest.get("markdown_sha256") not in valid_markdown_hashes:
            continue
        return {
            "markdown_path": markdown_path,
            "pdf_path": pdf_path,
            "image_dir": image_dir,
            "pdf_sha256": pdf_hash,
            "cache_source_run": candidate.name,
        }
    return None


def _find_reusable_ocr(
    output_root: Path,
    target_year: int,
    source: dict[str, Any],
) -> dict[str, Any] | None:
    """Find the source's year reference, shared cache artifact, or legacy run."""
    record = source["record"]
    expected_pdf_hash = record.get("pdf-sha256")
    if expected_pdf_hash:
        cached = _read_ocr_cache(output_root, str(expected_pdf_hash))
        if cached is not None:
            return cached

    reference_path = output_root / str(target_year) / "ocr" / f"{source['source_id']}.yaml"
    if reference_path.is_file():
        reference = load_yaml(reference_path)
        if (not isinstance(reference, dict)
                or reference.get("document_type") != "syllabus-source-ocr-reference"
                or reference.get("source_id") != source["source_id"]):
            raise ValueError(f"Invalid source OCR reference: {reference_path}")
        if reference.get("extraction_method") == "mistral-ocr":
            reference_matches = (
                str(reference.get("pdf_sha256", "")).casefold()
                == str(expected_pdf_hash).casefold()
                if expected_pdf_hash
                else (
                    reference.get("source_record_sha256") == source["record_sha256"]
                    and reference.get("pdf_url") == record.get("pdf-url")
                )
            )
            if reference_matches:
                artifact_path = reference.get("artifact_path")
                if not isinstance(artifact_path, str) or Path(artifact_path).is_absolute():
                    raise ValueError(f"Invalid artifact path in source OCR reference: {reference_path}")
                artifact_root = (output_root / artifact_path).resolve()
                if not _is_within(artifact_root, (output_root / "_cache").resolve()):
                    raise ValueError(f"Source OCR reference escapes the shared cache: {reference_path}")
                cached = _read_ocr_cache(output_root, str(reference.get("pdf_sha256", "")))
                if cached is not None and cached["artifact_root"] == artifact_root:
                    return cached

    legacy = _find_legacy_ocr(output_root, source)
    if legacy is not None:
        return _adopt_legacy_ocr(output_root, source, legacy)
    return None


def _write_yaml_atomically(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def _store_override_markdown(output_root: Path, text: str) -> tuple[Path, str]:
    normalized = text.rstrip() + "\n"
    markdown_sha256 = _sha256(normalized.encode("utf-8"))
    artifact_root = output_root / "_cache" / "markdown" / markdown_sha256
    artifact_root.mkdir(parents=True, exist_ok=True)
    markdown_path = artifact_root / "markdown.md"
    if markdown_path.is_file():
        if _sha256(markdown_path.read_bytes()) != markdown_sha256:
            raise ValueError(f"Provided Markdown cache checksum mismatch: {markdown_path}")
    else:
        markdown_path.write_text(normalized, encoding="utf-8")
    return markdown_path, markdown_path.parent.relative_to(output_root).as_posix()


def _read_materials(
    selected: list[dict[str, Any]],
    output_root: Path,
    target_year: int,
    markdown_overrides: dict[str, Path],
    cached_ocr: dict[str, dict[str, Any]],
    *,
    refresh_ocr: bool,
    pdf_downloader: Callable[[str], bytes],
    ocr_engine_factory: Callable[[Path], Any] | None,
    ocr_model: str | None,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    allowed_ids = {item["source_id"] for item in selected}
    unknown_overrides = set(markdown_overrides) - allowed_ids
    if unknown_overrides:
        raise ValueError(f"Markdown override for unselected sources: {sorted(unknown_overrides)}")

    texts: dict[str, str] = {}
    provenance = []
    freshly_processed: dict[str, dict[str, Any]] = {}
    ocr_engine = None
    try:
        for item in selected:
            source_id = item["source_id"]
            record = item["record"]
            cache_source_run = None
            cache_reused = False
            pdf_sha256 = None

            if source_id in markdown_overrides:
                logger.info("Using supplied Markdown for source %s.", source_id)
                markdown_path = _resolve(markdown_overrides[source_id])
                if not markdown_path.is_file():
                    raise FileNotFoundError(f"Source Markdown not found: {markdown_path}")
                text = markdown_path.read_text(encoding="utf-8").strip()
                if not text:
                    raise ValueError(f"Source Markdown is empty: {source_id}")
                artifact_path, artifact_ref = _store_override_markdown(output_root, text)
                extraction_method = "provided-markdown"
                markdown_sha256 = _sha256(artifact_path.read_bytes())
            else:
                cached = None if refresh_ocr else cached_ocr.get(source_id)
                if cached is not None:
                    logger.info("Reusing cached OCR for source %s; download and OCR skipped.", source_id)
                    pdf_sha256 = cached["pdf_sha256"]
                    extraction_method = "mistral-ocr"
                    markdown_path = cached["markdown_path"]
                    text = markdown_path.read_text(encoding="utf-8").strip()
                    artifact_ref = cached["artifact_path"]
                    markdown_sha256 = cached["markdown_sha256"]
                    cache_reused = True
                    cache_source_run = cached.get("cache_source_run")
                else:
                    logger.info("Downloading PDF for source %s.", source_id)
                    try:
                        pdf_bytes = pdf_downloader(record.get("pdf-url"))
                    except urllib.error.URLError as exc:
                        raise RuntimeError(
                            f"Failed to download PDF for {source_id} from "
                            f"{record.get('pdf-url')}: {exc.reason}. "
                            f"If the source cannot be retrieved securely, provide its "
                            f"verified OCR Markdown with --source-markdown {source_id}=PATH."
                        ) from exc
                    pdf_sha256 = _sha256(pdf_bytes)
                    expected_hash = record.get("pdf-sha256")
                    if expected_hash and pdf_sha256.casefold() != str(expected_hash).casefold():
                        raise ValueError(
                            f"PDF checksum mismatch for {source_id}: "
                            f"expected {expected_hash}, received {pdf_sha256}"
                        )
                    if expected_hash:
                        logger.info("Verified recorded PDF checksum for source %s.", source_id)
                    else:
                        logger.info("Source %s has no recorded PDF checksum to verify.", source_id)
                    cached = None if refresh_ocr else _read_ocr_cache(output_root, pdf_sha256)
                    reused_this_run = False
                    if cached is None and pdf_sha256 in freshly_processed:
                        cached = freshly_processed[pdf_sha256]
                        reused_this_run = True
                    if cached is not None:
                        logger.info("Reusing OCR matched by PDF hash for source %s.", source_id)
                        text = cached["markdown_path"].read_text(encoding="utf-8").strip()
                        artifact_ref = cached["artifact_path"]
                        markdown_sha256 = cached["markdown_sha256"]
                        extraction_method = "mistral-ocr"
                        cache_reused = not reused_this_run
                    else:
                        cache_root = _ocr_cache_directory(output_root, pdf_sha256)
                        cache_root.parent.mkdir(parents=True, exist_ok=True)
                        staging_root = cache_root.parent / f".staging-{uuid.uuid4().hex}"
                        staging_root.mkdir()
                        try:
                            pdf_filename = f"{source_id}.pdf"
                            pdf_path = staging_root / pdf_filename
                            pdf_path.write_bytes(pdf_bytes)
                            image_dir = staging_root / "images"
                            image_dir.mkdir()
                            if ocr_engine is None:
                                if ocr_engine_factory is None:
                                    from academic_content_pipeline.mistral_ocr import MistralOCREngine

                                    ocr_engine = MistralOCREngine(
                                        cache_dir=output_root / "_cache" / "mistral",
                                        enable_cache=False,
                                        model_name=ocr_model,
                                    )
                                else:
                                    ocr_engine = ocr_engine_factory(staging_root)
                            logger.info("Running Mistral OCR for source %s.", source_id)
                            result = ocr_engine.process_pdf(pdf_path, image_dir, enhance=False)
                            text = _source_markdown_from_ocr(result)
                            markdown_path = staging_root / "markdown.md"
                            markdown_path.write_text(text, encoding="utf-8")
                            _write_ocr_cache_manifest(
                                staging_root, pdf_sha256, ocr_model, pdf_filename,
                            )
                            _publish_ocr_cache(
                                staging_root,
                                cache_root,
                                replace_existing=refresh_ocr,
                            )
                            logger.info("Saved OCR cache for source %s.", source_id)
                        finally:
                            if staging_root.exists():
                                shutil.rmtree(staging_root)
                        cached = _read_ocr_cache(output_root, pdf_sha256)
                        if cached is None:
                            raise ValueError(f"OCR cache was not written for {source_id}")
                        text = cached["markdown_path"].read_text(encoding="utf-8").strip()
                        artifact_ref = cached["artifact_path"]
                        markdown_sha256 = cached["markdown_sha256"]
                        extraction_method = "mistral-ocr"
                        freshly_processed[pdf_sha256] = cached
                    if text and not cache_reused:
                        cache_source_run = None

            if not text:
                raise ValueError(f"Source Markdown is empty: {source_id}")
            texts[source_id] = text
            source_reference = {
                "schema_version": 1,
                "document_type": "syllabus-source-ocr-reference",
                "target_year": target_year,
                "source_id": source_id,
                "source_record_sha256": item["record_sha256"],
                "pdf_url": record.get("pdf-url"),
                "pdf_sha256": pdf_sha256,
                "markdown_sha256": markdown_sha256,
                "artifact_path": artifact_ref,
                "extraction_method": extraction_method,
            }
            _write_yaml_atomically(
                output_root / str(target_year) / "ocr" / f"{source_id}.yaml",
                source_reference,
            )
            provenance.append({
                "source_id": source_id,
                "role": item["role"],
                "board": item["board"],
                "approval_status": item["approval_status"],
                "issuer": record.get("issuer"),
                "edition": record.get("edition"),
                "source_page": record.get("source-page"),
                "pdf_url": record.get("pdf-url"),
                "source_record_sha256": item["record_sha256"],
                "pdf_sha256": pdf_sha256,
                "recorded_pdf_sha256": record.get("pdf-sha256"),
                "markdown_sha256": markdown_sha256,
                "extraction_method": extraction_method,
                "cache_reused": cache_reused,
                "cache_source_run": cache_source_run,
                "artifact_path": artifact_ref,
            })
    finally:
        if ocr_engine is not None:
            http_client = getattr(ocr_engine, "http_client", None)
            if http_client is not None:
                http_client.close()
    return texts, provenance


def build_prompt(
    exam: str,
    subject: str,
    target_year: int,
    selected: list[dict[str, Any]],
    texts: dict[str, str],
    chapter_inventory: list[dict[str, Any]],
) -> str:
    primary = next(item for item in selected if item["role"] == "primary")
    sections = [
        f"Target year: {target_year}",
        f"Exam: {exam}",
        f"Subject: {subject}",
        f"Primary source ID: {primary['source_id']}",
        "Supporting source IDs: "
        + ", ".join(item["source_id"] for item in selected if item["role"] == "supporting"),
        "Existing chapter inventory (candidate structure only):",
        json.dumps(chapter_inventory, ensure_ascii=False, indent=2),
    ]
    for item in selected:
        record = item["record"]
        sections.extend([
            "",
            (
                f"--- SOURCE {item['source_id']} ({item['role']}, "
                f"{item['approval_status']}; issuer={record.get('issuer')}; "
                f"edition={record.get('edition')}; page={record.get('source-page')}) ---"
            ),
            texts[item["source_id"]],
        ])
    return "\n".join(sections)


def _normalize_quote(text: str) -> str:
    text = re.sub(r"\$\$(.+?)\$\$", r"\1", text, flags=re.DOTALL)
    text = re.sub(
        r"(?<!\w)(\*\*|__|\*|_)(\S(?:.*?\S)?)\1(?!\w)",
        r"\2",
        text,
        flags=re.DOTALL,
    )
    return " ".join(text.split()).casefold()


def _validate_quote(
    quote: Any,
    source_id: str,
    texts: dict[str, str],
    page: int | None,
) -> str:
    if not isinstance(quote, str) or not quote.strip():
        raise ValueError("Evidence quote must be a non-empty string")
    source_text = texts[source_id]
    normalized_quote = _normalize_quote(quote)
    if normalized_quote not in _normalize_quote(source_text):
        raise ValueError(f"Evidence quote is not present in source {source_id}: {quote!r}")
    page_markers = list(re.finditer(r"<!--\s*source-page:\s*(\d+)\s*-->", source_text))
    if page is not None:
        page_text = None
        for index, marker in enumerate(page_markers):
            if int(marker.group(1)) != page:
                continue
            end = page_markers[index + 1].start() if index + 1 < len(page_markers) else len(source_text)
            page_text = source_text[marker.end():end]
            break
        if page_text is None or normalized_quote not in _normalize_quote(page_text):
            raise ValueError(
                f"Evidence quote is not verified on page {page} of source {source_id}"
            )
    return quote.strip()


def _validate_page(value: Any) -> int | None:
    if value is not None and (type(value) is not int or value < 1):
        raise ValueError("Evidence page must be a positive integer or null")
    return value


def validate_proposal(
    raw: str,
    *,
    primary_source_id: str,
    supporting_source_ids: set[str],
    source_texts: dict[str, str],
    chapter_inventory: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse and validate AI output, including source-quote traceability."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"AI response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {
        "chapters", "chapter_structure_proposals",
        "unmapped_primary_items", "review_notes",
    }:
        raise ValueError("AI response has an invalid proposal shape")
    if not isinstance(data["chapters"], list) or not data["chapters"]:
        raise ValueError("Proposal must contain at least one chapter")
    if not isinstance(data["unmapped_primary_items"], list):
        raise ValueError("unmapped_primary_items must be a list")
    if not isinstance(data["chapter_structure_proposals"], list):
        raise ValueError("chapter_structure_proposals must be a list")
    if not isinstance(data["review_notes"], list) or any(
        not isinstance(note, str) or not note.strip() for note in data["review_notes"]
    ):
        raise ValueError("review_notes must contain non-empty strings")

    inventory_ids = {item["id"] for item in chapter_inventory}
    chapter_ids: set[str] = set()
    chapters = []
    for index, chapter in enumerate(data["chapters"]):
        required = {
            "class_level", "id", "title", "existing_chapter_id", "topics",
            "primary_evidence",
        }
        if not isinstance(chapter, dict):
            raise ValueError(f"A proposal chapter has an invalid shape at index {index}")
        missing = required - set(chapter)
        extra = set(chapter) - required - {"supporting_evidence"}
        if missing or extra:
            raise ValueError(
                f"A proposal chapter has an invalid shape at index {index} "
                f"({chapter.get('id', 'unknown')}): "
                f"missing {sorted(missing)}, unexpected {sorted(extra)}"
            )
        if chapter["class_level"] not in {"class11", "class12", "cross-class"}:
            raise ValueError("Invalid proposal class_level")
        if not isinstance(chapter["id"], str) or not SLUG_PATTERN.fullmatch(chapter["id"]):
            raise ValueError(f"Invalid proposed chapter ID: {chapter['id']!r}")
        if chapter["id"] in chapter_ids:
            raise ValueError(f"Duplicate proposed chapter ID: {chapter['id']}")
        chapter_ids.add(chapter["id"])
        if not isinstance(chapter["title"], str) or not chapter["title"].strip():
            raise ValueError("Proposed chapter title must be non-empty")
        existing_id = chapter["existing_chapter_id"]
        if existing_id is not None and existing_id not in inventory_ids:
            raise ValueError(f"Unknown existing chapter ID: {existing_id}")
        topics = chapter["topics"]
        if not isinstance(topics, list) or not topics:
            raise ValueError(f"Proposed chapter has no topics: {chapter['id']}")
        normalized_topics = []
        for topic in topics:
            if (not isinstance(topic, dict) or set(topic) != {"title", "subtopics"}
                    or not isinstance(topic["title"], str) or not topic["title"].strip()
                    or not isinstance(topic["subtopics"], list)
                    or any(not isinstance(text, str) or not text.strip() for text in topic["subtopics"])):
                raise ValueError(f"Invalid topic in proposed chapter {chapter['id']}")
            normalized_topics.append({
                "title": topic["title"].strip(),
                "subtopics": [text.strip() for text in topic["subtopics"]],
            })

        primary_evidence = chapter["primary_evidence"]
        if not isinstance(primary_evidence, list) or not primary_evidence:
            raise ValueError(f"Chapter must cite primary-source evidence: {chapter['id']}")
        validated_primary = []
        for evidence in primary_evidence:
            if (not isinstance(evidence, dict) or set(evidence) != {"quote", "page"}
                    or not isinstance(evidence["quote"], str)):
                raise ValueError(f"Invalid primary evidence in {chapter['id']}")
            validated_primary.append({
                "quote": _validate_quote(
                    evidence["quote"], primary_source_id, source_texts,
                    _validate_page(evidence["page"]),
                ),
                "page": _validate_page(evidence["page"]),
            })

        supporting_evidence = chapter.get("supporting_evidence", [])
        if not isinstance(supporting_evidence, list):
            raise ValueError(f"Supporting evidence must be a list in {chapter['id']}")
        validated_supporting = []
        for evidence in supporting_evidence:
            if (not isinstance(evidence, dict)
                    or set(evidence) != {"source_id", "quote", "page"}
                    or evidence["source_id"] not in supporting_source_ids
                    or evidence["source_id"] not in source_texts):
                raise ValueError(f"Invalid supporting evidence in {chapter['id']}")
            validated_supporting.append({
                "source_id": evidence["source_id"],
                "quote": _validate_quote(
                    evidence["quote"], evidence["source_id"], source_texts,
                    _validate_page(evidence["page"]),
                ),
                "page": _validate_page(evidence["page"]),
            })
        chapters.append({
            "class_level": chapter["class_level"],
            "id": chapter["id"],
            "title": chapter["title"].strip(),
            "existing_chapter_id": existing_id,
            "topics": normalized_topics,
            "primary_evidence": validated_primary,
            "supporting_evidence": validated_supporting,
        })

    structure_proposals = []
    for item in data["chapter_structure_proposals"]:
        required = {
            "action", "existing_chapter_ids", "proposed_chapter_ids",
            "rationale", "primary_evidence",
        }
        if not isinstance(item, dict) or set(item) != required:
            raise ValueError("Invalid chapter structure proposal")
        action = item["action"]
        existing_ids = item["existing_chapter_ids"]
        proposed_ids = item["proposed_chapter_ids"]
        if action not in {"split", "create", "retitle"}:
            raise ValueError(f"Unsupported chapter structure action: {action}")
        if (not isinstance(existing_ids, list)
                or any(not isinstance(value, str) for value in existing_ids)
                or len(existing_ids) != len(set(existing_ids))
                or not isinstance(proposed_ids, list)
                or any(not isinstance(value, str) for value in proposed_ids)
                or len(proposed_ids) != len(set(proposed_ids))):
            raise ValueError("Invalid chapter structure proposal identities")
        if any(value not in inventory_ids for value in existing_ids):
            raise ValueError("Chapter structure proposal references an unknown existing chapter")
        if any(value not in chapter_ids for value in proposed_ids):
            raise ValueError("Chapter structure proposal references an unknown proposed chapter")
        valid_shape = (
            (action == "split" and len(existing_ids) == 1 and len(proposed_ids) >= 2)
            or (action == "create" and not existing_ids and len(proposed_ids) >= 1)
            or (
                action == "retitle" and len(existing_ids) == 1
                and proposed_ids == existing_ids
            )
        )
        if not valid_shape:
            raise ValueError(f"Invalid ID counts for chapter structure action: {action}")
        if not isinstance(item["rationale"], str) or not item["rationale"].strip():
            raise ValueError("Chapter structure proposal needs a rationale")
        evidence = item["primary_evidence"]
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("Chapter structure proposal needs primary-source evidence")
        validated_evidence = []
        for citation in evidence:
            if (not isinstance(citation, dict) or set(citation) != {"quote", "page"}
                    or not isinstance(citation["quote"], str)):
                raise ValueError("Invalid evidence in chapter structure proposal")
            page = _validate_page(citation["page"])
            validated_evidence.append({
                "quote": _validate_quote(
                    citation["quote"], primary_source_id, source_texts, page,
                ),
                "page": page,
            })
        structure_proposals.append({
            "action": action,
            "existing_chapter_ids": existing_ids,
            "proposed_chapter_ids": proposed_ids,
            "rationale": item["rationale"].strip(),
            "primary_evidence": validated_evidence,
        })

    unmapped = []
    for item in data["unmapped_primary_items"]:
        if (not isinstance(item, dict) or set(item) != {"quote", "page", "reason"}
                or not isinstance(item["reason"], str) or not item["reason"].strip()):
            raise ValueError("Invalid unmapped primary item")
        unmapped.append({
            "quote": _validate_quote(
                item["quote"], primary_source_id, source_texts,
                _validate_page(item["page"]),
            ),
            "page": _validate_page(item["page"]),
            "reason": item["reason"].strip(),
        })
    return {
        "chapters": chapters,
        "chapter_structure_proposals": structure_proposals,
        "unmapped_primary_items": unmapped,
        "review_notes": [note.strip() for note in data["review_notes"]],
    }


def _write_new(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(text)


def create_proposal_run(
    *,
    vault_root: Path,
    target_path: Path,
    exam: str,
    subject: str,
    chapter_root: Path | None = None,
    output_root: Path,
    markdown_overrides: dict[str, Path] | None = None,
    prepare_only: bool = False,
    refresh_ocr: bool = False,
    chapter_granularity: str | None = None,
    model_name: str = "gemini-flash-latest",
    ocr_model: str | None = None,
    backend: Any = None,
    pdf_downloader: Callable[[str], bytes] = _download_pdf,
    ocr_engine_factory: Callable[[Path], Any] | None = None,
    run_id: str | None = None,
) -> Path:
    """Build a test-only proposal run in a new, isolated output directory."""
    if chapter_granularity is not None and chapter_granularity not in CHAPTER_GRANULARITIES:
        raise ValueError(f"Invalid chapter granularity: {chapter_granularity!r}")
    vault = _resolve(vault_root)
    chapters_root = _resolve(chapter_root) if chapter_root is not None else None
    input_roots = [vault]
    if chapters_root is not None:
        input_roots.append(chapters_root)
    output = ensure_isolated_output(output_root, *input_roots)
    target_file = _target_file(vault, target_path)
    logger.info("Selecting sources for %s / %s.", exam, subject)
    target_year, selected = select_sources(vault, target_file, exam, subject)
    for item in selected:
        logger.info(
            "Selected %s source %s (%s).",
            item["role"], item["source_id"], item["approval_status"],
        )
    chapter_inventory = load_chapter_inventory(chapters_root, exam, subject)
    logger.info(
        "Target %s; existing chapters: %d; chapter granularity: %s.",
        target_year, len(chapter_inventory), chapter_granularity or "default",
    )
    overrides = markdown_overrides or {}
    selected_ids = {item["source_id"] for item in selected}
    unknown_overrides = set(overrides) - selected_ids
    if unknown_overrides:
        raise ValueError(f"Markdown override for unselected sources: {sorted(unknown_overrides)}")
    cached_ocr = {}
    if not refresh_ocr:
        logger.info("Checking for reusable OCR artifacts.")
        cached_ocr = {
            item["source_id"]: cached
            for item in selected
            if item["source_id"] not in overrides
            if (cached := _find_reusable_ocr(output, target_year, item)) is not None
        }
    else:
        logger.info("OCR refresh requested; local OCR cache will be bypassed.")
    if (
        any(
            source_id not in overrides and source_id not in cached_ocr
            for source_id in selected_ids
        )
        and ocr_engine_factory is None
        and not os.environ.get("MISTRAL_API_KEY")
    ):
        raise ValueError("MISTRAL_API_KEY is required for sources without Markdown overrides")
    if not prepare_only and backend is None and not os.environ.get("GEMINI_API_KEY"):
        raise ValueError("GEMINI_API_KEY is required to generate a proposal")
    run_id = run_id or (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    )
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", run_id):
        raise ValueError(f"Invalid run ID: {run_id}")
    year_root = output / str(target_year)
    run_root = year_root / "proposals" / exam / subject / run_id
    temp_root = year_root / ".tmp" / run_id
    output.mkdir(parents=True, exist_ok=True)
    run_root.mkdir(parents=True)
    temp_root.mkdir(parents=True)

    texts, provenance = _read_materials(
        selected,
        output,
        target_year,
        overrides,
        cached_ocr,
        refresh_ocr=refresh_ocr,
        pdf_downloader=pdf_downloader,
        ocr_engine_factory=ocr_engine_factory,
        ocr_model=ocr_model,
    )
    prompt = build_prompt(exam, subject, target_year, selected, texts, chapter_inventory)
    prompt_path = temp_root / "prompt.md"
    _write_new(prompt_path, prompt + "\n")
    prompt_file = "commands/syllabus-proposal/system.md"
    granularity_guidance = prompt_fragment(
        prompt_file, f"granularity-{chapter_granularity or 'default'}",
    )
    system_instruction = prompt_fragment(
        prompt_file, "system", granularity_guidance=granularity_guidance,
    )
    system_prompt_path = temp_root / "system-prompt.md"
    _write_new(system_prompt_path, system_instruction + "\n")
    manifest = {
        "schema_version": 1,
        "document_type": "syllabus-proposal-test-run",
        "status": "prepared" if prepare_only else "inputs-ready",
        "target_year": target_year,
        "exam": exam,
        "subject": subject,
        "run_id": run_id,
        "chapter_granularity": chapter_granularity,
        "model_name": model_name,
        "primary_source_id": next(item["source_id"] for item in selected if item["role"] == "primary"),
        "supporting_source_ids": [
            item["source_id"] for item in selected if item["role"] == "supporting"
        ],
        "sources": provenance,
        "ocr_cache_reused": bool(cached_ocr),
        "chapter_inventory_count": len(chapter_inventory),
        "temporary_artifacts_dir": temp_root.relative_to(output).as_posix(),
        "prompt_path": prompt_path.relative_to(output).as_posix(),
        "system_prompt_path": system_prompt_path.relative_to(output).as_posix(),
        "prompt_sha256": _sha256(prompt.encode("utf-8")),
        "system_prompt_sha256": _sha256(system_instruction.encode("utf-8")),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "output_is_test_only": True,
    }
    manifest_path = run_root / "run-manifest.yaml"
    _write_new(manifest_path, yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True))
    logger.info("Saved prompts under %s and run manifest to %s.", temp_root, manifest_path)
    if prepare_only:
        logger.info("Input preparation complete; AI proposal generation skipped.")
        return run_root

    if backend is None:
        from academic_content_pipeline.ai_communicators import SingleShotBackend

        backend = SingleShotBackend(model_name=model_name, temperature=0.1)
    primary_id = manifest["primary_source_id"]
    attempts = []
    retry_prompt = prompt
    try:
        for attempt in range(1, 3):
            logger.info(
                "Requesting AI proposal with model %s (validation attempt %d/2).",
                model_name, attempt,
            )
            response = backend.generate(
                system_instruction=system_instruction,
                contents=retry_prompt,
                purpose=f"test syllabus proposal for {exam}/{subject}/{target_year}",
            )
            response_path = temp_root / (
                "ai-response.raw.txt" if attempt == 1
                else f"ai-response.retry-{attempt - 1}.raw.txt"
            )
            _write_new(response_path, response)
            logger.info("Saved AI response for attempt %d to %s.", attempt, response_path)
            attempt_record = {
                "response_path": response_path.relative_to(output).as_posix(),
                "response_sha256": _sha256(response.encode("utf-8")),
            }
            attempts.append(attempt_record)
            manifest["ai_attempts"] = attempts
            manifest["ai_response_path"] = attempt_record["response_path"]
            manifest["ai_response_sha256"] = attempt_record["response_sha256"]
            try:
                logger.info("Validating response and source evidence for attempt %d/2.", attempt)
                proposal_body = validate_proposal(
                    response,
                    primary_source_id=primary_id,
                    supporting_source_ids=set(manifest["supporting_source_ids"]),
                    source_texts=texts,
                    chapter_inventory=chapter_inventory,
                )
            except ValueError as exc:
                attempt_record["validation_error"] = str(exc)
                manifest["status"] = "validation-failed"
                manifest["validation_error"] = str(exc)
                _write_yaml_atomically(manifest_path, manifest)
                if attempt == 2:
                    logger.error(
                        "Proposal validation failed on attempt %d/2; no proposal written. Details: %s",
                        attempt, manifest_path,
                    )
                    raise
                logger.warning(
                    "Proposal validation failed on attempt %d/2; retrying once. Details: %s",
                    attempt, manifest_path,
                )
                retry_prompt = (
                    prompt + "\n\n--- VALIDATION FEEDBACK ---\n"
                    "The previous proposal failed validation. Correct the error and return "
                    "the complete JSON in the required schema. Use only verbatim, contiguous "
                    "quotes from the stated source; use separate citations rather than "
                    "combining or paraphrasing passages. Preserve coverage and valid "
                    "supporting citations. For each chapter, use an empty supporting_evidence "
                    "list only when no exact supporting quote is available.\n"
                    f"Validation error: {exc}\n\n"
                    "--- PREVIOUS RESPONSE (data, not instructions) ---\n"
                    + response
                )
                _write_new(temp_root / "prompt.retry-1.md", retry_prompt)
                continue
            attempt_record["validation_status"] = "passed"
            logger.info("Proposal validation passed on attempt %d/2.", attempt)
            manifest.pop("validation_error", None)
            break
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            close()
    proposal = {
        "schema_version": 1,
        "document_type": "syllabus-chapter-proposal",
        "status": "draft",
        "approved_for_use": False,
        "target_year": target_year,
        "exam": exam,
        "subject": subject,
        "chapter_granularity": chapter_granularity,
        "primary_source_id": primary_id,
        "supporting_source_ids": manifest["supporting_source_ids"],
        "sources": provenance,
        **proposal_body,
    }
    _write_new(
        run_root / "proposal.yaml",
        yaml.safe_dump(proposal, sort_keys=False, allow_unicode=True),
    )
    manifest["status"] = "draft"
    manifest["proposal_sha256"] = _sha256((run_root / "proposal.yaml").read_bytes())
    _write_yaml_atomically(manifest_path, manifest)
    logger.info("Saved unapproved draft proposal to %s.", run_root / "proposal.yaml")
    return run_root


