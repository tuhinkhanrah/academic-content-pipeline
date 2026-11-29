"""Build a deterministic, offline chapter/artifact inventory without AI or Moodle."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from xml.etree import ElementTree

from .chapter_sources import chapter_metadata, is_chapter_source, load_chapter_text, load_yaml

EXAMS = {"neet-ug", "jee-main", "jee-advanced", "wbjee"}
SUBJECTS = {"physics", "chemistry", "biology", "mathematics"}


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def source_scope(relative: Path) -> dict:
    parts = relative.parts
    classes = [i for i, part in enumerate(parts[:-1]) if part in {"class11", "class12"}]
    if len(classes) != 1 or parts[0] not in EXAMS:
        raise ValueError(f"Expected exam/[source-set/]class11|class12/subject/.../chapter: {relative}")
    position = classes[0]
    if position not in (1, 2) or position + 1 >= len(parts) - 1 or parts[position + 1] not in SUBJECTS:
        raise ValueError(f"Invalid source hierarchy: {relative}")
    return {
        "exam": parts[0], "source_set": parts[1] if position == 2 else "syllabus",
        "class": int(parts[position].removeprefix("class")), "subject": parts[position + 1],
    }


def language_list(value: str) -> list[str]:
    languages = value.split(",")
    if (not languages or languages[0] != "english" or len(set(languages)) != len(languages)
            or any(language not in {"english", "bengali", "hindi"} for language in languages)):
        raise ValueError("Language variants must start with english and contain distinct english,bengali,hindi tokens")
    return languages


def find_artifact(directories: list[Path], name: str, issues: list[str]) -> Path | None:
    if not isinstance(name, str) or not name or Path(name).name != name or "\\" in name or name in {".", ".."}:
        raise ValueError(f"Artifact manifest contains an unsafe filename: {name!r}")
    matches = sorted({directory / name for directory in directories if (directory / name).is_file()})
    if len(matches) > 1:
        issues.append(f"ambiguous-artifact:{name}")
        return None
    if not matches:
        issues.append(f"missing-artifact:{name}")
        return None
    return matches[0]


def artifact_record(path: Path, root: Path, metadata: dict, issues: list[str]) -> dict:
    relative = path.resolve().relative_to(root).as_posix()
    record = {"path": relative, "sha256": digest(path)}
    provenance = path.with_name(path.name + ".source.json")
    if not provenance.is_file():
        issues.append(f"unverified-source:{relative}")
    else:
        saved = json.loads(provenance.read_text(encoding="utf-8"))
        if (not isinstance(saved, dict) or saved.get("schema_version") != 1
                or saved.get("source_sha256") != metadata["source_sha256"]
                or saved.get("id") != metadata["id"]
                or saved.get("placeholder") != metadata["placeholder"]
                or saved.get("content_sha256") != metadata["content_sha256"]):
            issues.append(f"stale-source:{relative}")
    return record


def index_variant(source: Path, relative: Path, root: Path, scope: dict, metadata: dict, languages: list[str]) -> dict:
    issues = []
    prefix = "_".join([source.stem, scope["exam"].replace("-", "_"), *languages])
    directories = [root / relative.parent / source.stem, root / relative.parent]
    tutorials = {}
    for extension in ("html", "pdf"):
        path = find_artifact(directories, prefix + "." + extension, issues)
        if path:
            tutorials[extension] = artifact_record(path, root, metadata, issues)
    manifest_path = find_artifact(directories, prefix + "_question_types.json", issues)
    questions = []
    missing = []
    target = None
    status = "missing"
    if manifest_path:
        manifest_path.resolve().relative_to(root)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError(f"Invalid question manifest: {manifest_path}")
        planned = manifest.get("files")
        completed = manifest.get("completed_files")
        integrity = manifest.get("output_integrity")
        target = manifest.get("target_questions")
        if (not isinstance(planned, list) or not planned or any(not isinstance(name, str) for name in planned)
                or len(set(planned)) != len(planned) or not isinstance(completed, list)
                or any(not isinstance(name, str) for name in completed)
                or len(set(completed)) != len(completed) or not set(completed) <= set(planned)
                or not isinstance(integrity, dict) or set(integrity) != set(completed)
                or type(target) is not int or target < 1):
            raise ValueError(f"Invalid question manifest inventory: {manifest_path}")
        status = manifest.get("status")
        if status != "completed":
            issues.append("question-generation-incomplete")
        if manifest.get("languages") != languages:
            issues.append("question-language-mismatch")
        if not metadata["content_sha256"] or manifest.get("source_sha256") != metadata["content_sha256"]:
            issues.append("question-source-text-unverified")
        for name in planned:
            path = find_artifact([manifest_path.parent], name, issues)
            if not path:
                missing.append(name)
                continue
            if name not in completed:
                issues.append(f"unconfirmed-question-file:{name}")
            record = artifact_record(path, root, metadata, issues)
            expected = integrity.get(name)
            if not isinstance(expected, dict) or expected.get("sha256") != record["sha256"]:
                issues.append(f"question-checksum-mismatch:{name}")
            xml = path.read_bytes()
            if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                raise ValueError(f"XML entities/DOCTYPE are not supported: {path}")
            document = ElementTree.fromstring(xml)
            if document.tag != "quiz" or any(q.tag != "question" for q in document):
                raise ValueError(f"Invalid question XML: {path}")
            markers = [q.findtext("category/text") for q in document if q.get("type") == "category"]
            if not isinstance(expected, dict) or markers != [expected.get("category_path")]:
                issues.append(f"question-category-mismatch:{name}")
            count = sum(q.get("type") != "category" for q in document)
            if not count:
                issues.append(f"empty-question-file:{name}")
            record["question_count"] = count
            questions.append(record)
    count = sum(record["question_count"] for record in questions)
    return {
        "languages": languages, "status": "ready" if not issues else "incomplete",
        "tutorials": tutorials, "question_files": questions, "question_count": count,
        "target_questions": target, "generation_status": status,
        "missing_question_files": missing, "issues": sorted(set(issues)),
    }

def map_asset(record):
    if (not isinstance(record, dict) or not isinstance(record.get("path"), str)
            or not record["path"] or "\\" in record["path"] or Path(record["path"]).is_absolute()
            or any(part in ("", ".", "..") for part in record["path"].split("/"))
            or not isinstance(record.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
        raise ValueError("Invalid or unsafe Exemplar map source")
    return record


def load_exemplar_map(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1
            or data.get("document_type") != "ncert-exemplar-map" or data.get("scope") != "chapter-association"
            or not isinstance(data.get("mappings"), list)):
        raise ValueError("Expected a resolved version-1 NCERT Exemplar map")
    result = {}
    seen = set()
    for row in data["mappings"]:
        if (not isinstance(row, dict) or not isinstance(row.get("chapter"), str)
                or not re.fullmatch(r"neet-ug:(?:ncert|ncert-old):class(?:11|12):(?:physics|chemistry|biology):[a-z0-9-]+",
                                    row["chapter"])
                or row["chapter"] in result or not isinstance(row.get("title"), str) or not row["title"].strip()
                or row.get("status") not in ("matched", "review-required")
                or not isinstance(row.get("exemplar_sources"), list) or not row["exemplar_sources"]):
            raise ValueError("Invalid or duplicate Exemplar map association")
        map_asset(row.get("source"))
        prefix = ":".join(row["chapter"].split(":")[2:4]) + ":"
        for source in row["exemplar_sources"]:
            if (not isinstance(source, dict) or not isinstance(source.get("id"), str)
                    or not source["id"].startswith(prefix) or source["id"] in seen
                    or not isinstance(source.get("title"), str) or not source["title"].strip()):
                raise ValueError("Invalid, reused or cross-class/subject Exemplar source")
            map_asset(source)
            if source["path"] != source["id"].replace(":", "/") + ".pdf":
                raise ValueError("Exemplar identity and source path disagree")
            seen.add(source["id"])
        result[row["chapter"]] = row
    return result


def index_exemplar(mapping, relative, metadata, source_root, output_root, languages):
    issues, sources, files = [], [], []
    if mapping is None:
        return {"status": "unmapped", "mapping_status": "unmapped", "sources": [], "question_files": [],
                "question_count": 0, "issues": ["exemplar-unmapped"]}
    if (mapping["source"]["path"] != relative.as_posix()
            or mapping["source"]["sha256"] != metadata["source_sha256"]):
        issues.append("stale-chapter-crosswalk")
    if mapping["status"] != "matched":
        issues.append("exemplar-mapping-review-required")
    mapping_issues = list(issues)
    for source in mapping["exemplar_sources"]:
        problems = list(mapping_issues)
        pdf = source_root / source["path"]
        pdf.resolve().relative_to(source_root)
        if not pdf.is_file():
            problems.append("missing-exemplar-source:" + source["id"])
        elif digest(pdf) != source["sha256"]:
            problems.append("stale-exemplar-source:" + source["id"])
        sources.append({"id": source["id"], "title": source["title"],
                        "source": {"path": source["path"], "sha256": source["sha256"]}})
        relative_pdf = Path(source["path"])
        filename = "_".join([relative_pdf.stem, "neet_ug", *languages]) + ".xml"
        directory = output_root / relative_pdf.parent
        xml = find_artifact([directory], filename, problems)
        checkpoint = find_artifact([directory], filename.removesuffix(".xml") + ".extract.json", problems)
        if xml:
            xml.resolve().relative_to(output_root)
        if checkpoint:
            checkpoint.resolve().relative_to(output_root)
        if xml and checkpoint:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            if not isinstance(saved, dict) or not isinstance(saved.get("configuration"), dict):
                raise ValueError(f"Invalid Exemplar extraction checkpoint: {checkpoint}")
            config = saved["configuration"]
            expected_category = "$module$/top/ncert-exemplar-question-bank/" + source["id"].replace(":", "/")
            expected_category += "/" + "_".join(languages)
            if (saved.get("schema_version") != 1 or saved.get("source_pdf") != pdf.name
                    or saved.get("source_sha256") != source["sha256"] or saved.get("output_file") != filename):
                problems.append("exemplar-checkpoint-source-mismatch:" + source["id"])
            if saved.get("status") != "completed":
                problems.append("exemplar-extraction-incomplete:" + source["id"])
            if config.get("languages") != languages or config.get("standards") != "neet_ug":
                problems.append("exemplar-language-or-exam-mismatch:" + source["id"])
            raw = xml.read_bytes()
            checksum = hashlib.sha256(raw).hexdigest()
            if saved.get("final_sha256") != checksum:
                problems.append("exemplar-checksum-mismatch:" + source["id"])
            if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                raise ValueError(f"Unsupported XML entities in {xml}")
            document = ElementTree.fromstring(raw)
            if document.tag != "quiz" or any(q.tag != "question" or not q.get("type") for q in document):
                raise ValueError(f"Invalid Exemplar XML: {xml}")
            markers = [q.findtext("category/text") for q in document if q.get("type") == "category"]
            if config.get("category_path") != expected_category or markers != [expected_category]:
                problems.append("exemplar-category-mismatch:" + source["id"])
            count = sum(q.get("type") != "category" for q in document)
            if not count:
                problems.append("empty-exemplar-questions:" + source["id"])
            else:
                files.append({"path": xml.relative_to(output_root).as_posix(), "sha256": checksum,
                              "question_count": count, "source_id": source["id"],
                              "status": "incomplete" if problems else "ready",
                              "checkpoint": {"path": checkpoint.relative_to(output_root).as_posix(),
                                             "sha256": digest(checkpoint)}})
        issues.extend(problems)
    return {"status": "ready" if not issues else "incomplete", "mapping_status": mapping["status"],
            "sources": sources, "question_files": files, "question_count": sum(f["question_count"] for f in files),
            "issues": sorted(set(issues))}


def build_index(source_root: Path, output_root: Path, variants: list[list[str]], exam: str | None = None,
                class_level: int | None = None, subject: str | None = None,
                exemplar_map: Path | None = None, exemplar_source_root: Path | None = None,
                exemplar_output_root: Path | None = None) -> dict:
    source_root = source_root.resolve(strict=True)
    output_root = output_root.resolve(strict=True)
    if source_root == output_root or source_root in output_root.parents or output_root in source_root.parents:
        raise ValueError("Source and generated-output roots must be separate, non-nested directories")
    supplied = (exemplar_map, exemplar_source_root, exemplar_output_root)
    if any(path is not None for path in supplied) and not all(path is not None for path in supplied):
        raise ValueError("Provide Exemplar map, source root and output root together")
    associations = {}
    if exemplar_map is not None:
        exemplar_source_root = exemplar_source_root.resolve(strict=True)
        exemplar_output_root = exemplar_output_root.resolve(strict=True)
        roots = (source_root, output_root, exemplar_source_root, exemplar_output_root)
        if any(not root.is_dir() for root in roots) or any(
                a.is_relative_to(b) or b.is_relative_to(a) for i, a in enumerate(roots) for b in roots[i + 1:]):
            raise ValueError("Chapter and Exemplar roots must be separate non-nested directories")
        associations = load_exemplar_map(exemplar_map)
    chapters = []
    seen = set()
    order_groups = {}
    for path in sorted(source_root.rglob("*")):
        relative = path.relative_to(source_root)
        if relative.parts[0] not in EXAMS or not is_chapter_source(path):
            continue
        path.resolve().relative_to(source_root)
        scope = source_scope(relative)
        if ((exam and scope["exam"] != exam) or (class_level and scope["class"] != class_level)
                or (subject and scope["subject"] != subject)):
            continue
        work = output_root / relative.parent / path.stem
        if path.suffix.lower() == ".pdf":
            markdown = work / "markdown" / (path.stem + ".md")
            markdown.resolve().relative_to(output_root)
            text = markdown.read_text(encoding="utf-8") if markdown.is_file() else ""
        else:
            text = load_chapter_text(path)
        metadata = chapter_metadata(path, text)
        identity = ":".join([scope["exam"], scope["source_set"], f"class{scope['class']}", scope["subject"], metadata["id"]])
        mapping = associations.get(identity)
        title_reviewed = bool(mapping and mapping["status"] == "matched"
                              and mapping["source"]["path"] == relative.as_posix()
                              and mapping["source"]["sha256"] == metadata["source_sha256"])
        if title_reviewed:
            metadata["title"] = mapping["title"]
        if identity in seen:
            raise ValueError(f"Duplicate scoped chapter identity: {identity}")
        seen.add(identity)
        issues = []
        if not metadata["title"]:
            issues.append("missing-title")
        if metadata["order"] is None:
            issues.append("missing-chapter-order")
        if metadata["placeholder"]:
            issues.append("placeholder-syllabus")
        chapters.append({
            "id": identity, **scope, "chapter_key": metadata["id"], "title": metadata["title"],
            "order": metadata["order"], "placeholder": metadata["placeholder"],
            "source": {"path": relative.as_posix(), "format": metadata["format"], "sha256": metadata["source_sha256"]},
            "issues": issues,
            "variants": [index_variant(path, relative, output_root, scope, metadata, languages) for languages in variants],
        })
        class_position = next(i for i, part in enumerate(relative.parts) if part in {"class11", "class12"})
        subject_root = source_root.joinpath(*relative.parts[:class_position + 2])
        group_key = (scope["exam"], scope["source_set"], scope["class"], scope["subject"])
        group = order_groups.setdefault(group_key, {"roots": set(), "chapters": []})
        group["roots"].add(subject_root)
        group["chapters"].append(chapters[-1])
        if title_reviewed:
            chapters[-1]["title_origin"] = "reviewed-exemplar-crosswalk"
        if exemplar_map is not None and scope["exam"] == "neet-ug":
            for variant in chapters[-1]["variants"]:
                variant["exemplar"] = index_exemplar(mapping, relative, metadata, exemplar_source_root,
                                                    exemplar_output_root, variant["languages"])
    if not chapters:
        raise ValueError("No matching chapter sources found")
    order_sources = []
    for group in order_groups.values():
        manifests = [root / "chapter-order.yaml" for root in group["roots"]
                     if (root / "chapter-order.yaml").is_file()]
        if not manifests:
            continue
        if len(group["roots"]) != 1 or len(manifests) != 1:
            raise ValueError("Chapter order requires a single source directory per exam/class/subject")
        manifest = manifests[0]
        manifest.resolve().relative_to(source_root)
        data = load_yaml(manifest)
        if (not isinstance(data, dict) or set(data) != {"schema_version", "document_type", "chapters"}
                or type(data["schema_version"]) is not int or data["schema_version"] != 1
                or data["document_type"] != "chapter-order"
                or not isinstance(data["chapters"], list)
                or any(not isinstance(key, str) or not key for key in data["chapters"])
                or len(set(data["chapters"])) != len(data["chapters"])):
            raise ValueError(f"Invalid chapter order manifest: {manifest}")
        by_key = {chapter["chapter_key"]: chapter for chapter in group["chapters"]}
        if len(by_key) != len(group["chapters"]) or set(data["chapters"]) != set(by_key):
            raise ValueError(f"Chapter order must list every chapter exactly once: {manifest}")
        for order, key in enumerate(data["chapters"], 1):
            by_key[key]["order"] = order
            by_key[key]["issues"] = [issue for issue in by_key[key]["issues"] if issue != "missing-chapter-order"]
        order_sources.append({"path": manifest.relative_to(source_root).as_posix(), "sha256": digest(manifest)})
    result = {"schema_version": 1, "document_type": "chapter-index", "chapters": chapters}
    if order_sources:
        result["chapter_order_sources"] = sorted(order_sources, key=lambda source: source["path"])
    if exemplar_map is not None:
        result["exemplar_map_sha256"] = digest(exemplar_map)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path, help="Existing generated-artifact repository")
    parser.add_argument("--output", required=True, type=Path, help="New index JSON file; never overwritten")
    parser.add_argument("--language", action="append", help="Repeatable combination, e.g. english,bengali")
    parser.add_argument("--exam", choices=sorted(EXAMS))
    parser.add_argument("--class-level", type=int, choices=(11, 12))
    parser.add_argument("--subject", choices=sorted(SUBJECTS))
    parser.add_argument("--exemplar-map", type=Path, help="Resolved NCERT Exemplar association JSON")
    parser.add_argument("--exemplar-source-root", type=Path, help="Exemplar question-bank input root")
    parser.add_argument("--exemplar-output-root", type=Path, help="Exemplar question-bank generated output root")
    args = parser.parse_args(argv)
    try:
        variants = [language_list(value) for value in (args.language or ["english"])]
        if len({tuple(value) for value in variants}) != len(variants):
            raise ValueError("Duplicate requested language variants")
        result = build_index(args.source_root, args.output_root, variants, args.exam, args.class_level, args.subject,
                             args.exemplar_map, args.exemplar_source_root, args.exemplar_output_root)
        if (args.output.resolve().is_relative_to(args.source_root.resolve())
                or (args.exemplar_source_root and args.output.resolve().is_relative_to(args.exemplar_source_root.resolve()))):
            raise ValueError("Index output must not modify the source repository")
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        incomplete = sum(bool(chapter["issues"]) or any(v["issues"] for v in chapter["variants"])
                         for chapter in result["chapters"])
        print(f"Indexed {len(result['chapters'])} chapters; {incomplete} have readiness issues. No OCR, AI, or Moodle calls.")
        return 0
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        print(f"Chapter index failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
