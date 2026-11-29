"""Resolve reviewed NCERT/Exemplar associations offline, without generating content."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from .chapter_index import digest, source_scope
from .chapter_sources import load_yaml


def compact(text):
    text = unicodedata.normalize("NFKD", text).lower()
    return re.sub(r"[^a-z]", "", text)


def pdf_text(path):
    try:
        result = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True,
                                text=True, encoding="utf-8", check=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cannot extract local PDF text for {path.name}: {exc}") from exc
    if not result.stdout.strip():
        raise ValueError(f"No embedded text in {path.name}; review existing OCR Markdown instead")
    return result.stdout


def inventory(chapter_root, exemplar_root, source_set):
    chapters, exemplars = {}, {}
    for path in sorted((chapter_root / "neet-ug" / source_set).rglob("*.pdf")):
        path.resolve().relative_to(chapter_root)
        scope = source_scope(path.relative_to(chapter_root))
        key = f"neet-ug:{source_set}:class{scope['class']}:{scope['subject']}:{path.stem}"
        if key in chapters:
            raise ValueError(f"Duplicate chapter identity: {key}")
        chapters[key] = path
    for path in sorted(exemplar_root.rglob("*.pdf")):
        path.resolve().relative_to(exemplar_root)
        parts = path.relative_to(exemplar_root).parts
        if (len(parts) != 3 or parts[0] not in ("class11", "class12")
                or parts[1] not in ("physics", "chemistry", "biology")):
            raise ValueError(f"Invalid Exemplar source hierarchy: {path.relative_to(exemplar_root)}")
        key = ":".join([parts[0], parts[1], path.stem])
        if key in exemplars:
            raise ValueError(f"Duplicate Exemplar identity: {key}")
        exemplars[key] = path
    if not chapters or not exemplars:
        raise ValueError("Both configured repositories must contain chapter PDFs")
    return chapters, exemplars


def resolve_crosswalk(crosswalk_path, chapter_root, exemplar_root):
    chapter_root, exemplar_root = chapter_root.resolve(strict=True), exemplar_root.resolve(strict=True)
    if (not chapter_root.is_dir() or not exemplar_root.is_dir()
            or chapter_root.is_relative_to(exemplar_root) or exemplar_root.is_relative_to(chapter_root)):
        raise ValueError("Chapter and Exemplar source roots must be separate non-nested directories")
    data = load_yaml(crosswalk_path)
    required = {"schema_version", "document_type", "source_set", "scope", "mappings", "unmapped_exemplars"}
    if (not isinstance(data, dict) or not required <= set(data) or set(data) - required - {"notes"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or data["document_type"] != "ncert-exemplar-crosswalk" or data["scope"] != "chapter-association"
            or data["source_set"] not in ("ncert", "ncert-old")
            or not isinstance(data["mappings"], list) or not isinstance(data["unmapped_exemplars"], list)):
        raise ValueError("Invalid version-1 NCERT Exemplar crosswalk")
    chapters, exemplars = inventory(chapter_root, exemplar_root, data["source_set"])
    seen_chapters, seen_exemplars = set(), set()
    mappings, unmapped = [], []

    def evidence(path, root, title):
        text = pdf_text(path)
        return {"path": path.relative_to(root).as_posix(), "sha256": digest(path),
                "title": title, "title_found_in_pdf_text": compact(title) in compact(text)}

    for row in data["mappings"]:
        required_row = {"chapter", "title", "exemplar_sources", "status"}
        if (not isinstance(row, dict) or not required_row <= set(row)
                or set(row) - required_row - {"exemplar_title", "reason"}
                or not isinstance(row["chapter"], str) or row["chapter"] not in chapters
                or row["chapter"] in seen_chapters or not isinstance(row["title"], str) or not row["title"].strip()
                or row["status"] not in ("matched", "review-required")
                or not isinstance(row["exemplar_sources"], list) or not row["exemplar_sources"]
                or any(not isinstance(key, str) for key in row["exemplar_sources"])
                or len(set(row["exemplar_sources"])) != len(row["exemplar_sources"])
                or not isinstance(row.get("exemplar_title", row["title"]), str)
                or not row.get("exemplar_title", row["title"]).strip()
                or (row["status"] == "review-required" and
                    (not isinstance(row.get("reason"), str) or not row["reason"].strip()))):
            raise ValueError(f"Invalid, duplicate or unknown mapped chapter: {row.get('chapter') if isinstance(row, dict) else row}")
        seen_chapters.add(row["chapter"])
        class_subject = ":".join(row["chapter"].split(":")[2:4])
        resolved_sources = []
        for key in row["exemplar_sources"]:
            if key not in exemplars or not key.startswith(class_subject + ":") or key in seen_exemplars:
                raise ValueError(f"Unknown, reused or cross-class/subject Exemplar: {key}")
            seen_exemplars.add(key)
            resolved_sources.append({"id": key, **evidence(exemplars[key], exemplar_root,
                                                         row.get("exemplar_title", row["title"]))})
        source = evidence(chapters[row["chapter"]], chapter_root, row["title"])
        title_verified = source["title_found_in_pdf_text"] and all(item["title_found_in_pdf_text"]
                                                                 for item in resolved_sources)
        item = {"chapter": row["chapter"], "title": row["title"],
                "status": row["status"] if title_verified else "review-required",
                "source": source, "exemplar_sources": resolved_sources}
        if row.get("reason"):
            item["reason"] = row["reason"]
        if not title_verified:
            item["evidence_issue"] = "title-not-found-in-embedded-text:inspect-local-markdown-or-pdf"
        mappings.append(item)
    for row in data["unmapped_exemplars"]:
        if (not isinstance(row, dict) or set(row) != {"exemplar", "title", "reason"}
                or not isinstance(row["exemplar"], str) or row["exemplar"] not in exemplars
                or row["exemplar"] in seen_exemplars or any(not isinstance(row[field], str) or not row[field].strip()
                                                          for field in ("title", "reason"))):
            raise ValueError("Invalid, duplicate or unknown unmapped Exemplar")
        seen_exemplars.add(row["exemplar"])
        unmapped.append({"exemplar": row["exemplar"], "reason": row["reason"],
                         **evidence(exemplars[row["exemplar"]], exemplar_root, row["title"])})
    if seen_chapters != set(chapters) or seen_exemplars != set(exemplars):
        raise ValueError(f"Incomplete crosswalk: {len(set(chapters) - seen_chapters)} unaccounted chapters, "
                         f"{len(set(exemplars) - seen_exemplars)} unaccounted Exemplars")
    mappings.sort(key=lambda item: item["chapter"])
    unmapped.sort(key=lambda item: item["exemplar"])
    return {
        "schema_version": 1, "document_type": "ncert-exemplar-map", "scope": "chapter-association",
        "source_set": data["source_set"], "crosswalk_sha256": digest(crosswalk_path),
        "evidence_method": "Reviewed local chapter titles/content; embedded PDF title text and source SHA-256 checks.",
        "limitations": ["Association is not question-level current-syllabus approval.",
                        "Language-specific question counts are not mapping criteria.",
                        "Review-required associations must not be automatically deployed."],
        "summary": {"chapters": len(chapters), "exemplar_sources": len(exemplars),
                    **dict(Counter(item["status"] for item in mappings)), "unmapped_exemplars": len(unmapped)},
        "mappings": mappings, "unmapped_exemplars": unmapped,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crosswalk", type=Path, required=True)
    parser.add_argument("--chapter-root", type=Path, required=True, help="competitive-exams-chapters root")
    parser.add_argument("--exemplar-root", type=Path, required=True, help="ncert-exemplar-question-bank input root")
    parser.add_argument("--output", type=Path, required=True, help="New resolved JSON map; never overwritten")
    args = parser.parse_args(argv)
    try:
        result = resolve_crosswalk(args.crosswalk, args.chapter_root, args.exemplar_root)
        if (args.output.resolve().is_relative_to(args.chapter_root.resolve())
                or args.output.resolve().is_relative_to(args.exemplar_root.resolve())):
            raise ValueError("Resolved output must remain outside source repositories")
        content = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(content)
        print(json.dumps(result["summary"], sort_keys=True))
        return 0
    except (OSError, ValueError) as exc:
        print(f"Crosswalk validation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
