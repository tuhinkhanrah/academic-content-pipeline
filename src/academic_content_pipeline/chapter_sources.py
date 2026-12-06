"""Shared chapter input handling, independent of AI and OCR clients."""

import hashlib
import json
import re
from pathlib import Path

import yaml


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ValueError("YAML keys must be distinct strings")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_yaml(path: Path):
    try:
        return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f"Invalid YAML in {path}: {exc}") from exc


def load_syllabus(path: Path) -> dict:
    data = load_yaml(path)
    required = {"schema_version", "document_type", "id", "title", "placeholder", "topics"}
    if not isinstance(data, dict) or set(data) - (required | {"order", "exclusions"}) or not required <= set(data):
        raise ValueError(f"Syllabus must contain {sorted(required)} and optional order and exclusions: {path}")
    if (type(data["schema_version"]) is not int or data["schema_version"] != 1
            or data["document_type"] != "chapter-syllabus"
            or not isinstance(data["id"], str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", data["id"])
            or not isinstance(data["title"], str) or not data["title"].strip()
            or ("order" in data and (type(data["order"]) is not int or data["order"] < 1))
            or type(data["placeholder"]) is not bool
            or not isinstance(data["topics"], list)
            or (not data["topics"] and not data["placeholder"])):
        raise ValueError(f"Invalid chapter syllabus metadata: {path}")
    for topic in data["topics"]:
        if (not isinstance(topic, dict) or set(topic) - {"title", "subtopics"}
                or not isinstance(topic.get("title"), str) or not topic["title"].strip()
                or not isinstance(topic.get("subtopics", []), list)
                or any(not isinstance(item, str) or not item.strip() for item in topic.get("subtopics", []))):
            raise ValueError(f"Invalid syllabus topic: {path}")
    if (not isinstance(data.get("exclusions", []), list)
            or any(not isinstance(item, str) or not item.strip() for item in data.get("exclusions", []))):
        raise ValueError(f"Invalid syllabus exclusions: {path}")
    return data


def is_chapter_source(path: Path) -> bool:
    if not path.is_file() or path.name.startswith(("sliced_", "temp_")):
        return False
    if path.suffix.lower() in {".pdf", ".md"}:
        return True
    if path.suffix.lower() in {".yaml", ".yml"}:
        data = load_yaml(path)
        if isinstance(data, dict) and data.get("document_type") == "chapter-syllabus":
            load_syllabus(path)
            return True
    return False


def syllabus_markdown(data: dict) -> str:
    lines = [f"# {data['title']}", ""]
    if data["placeholder"]:
        lines += ["PLACEHOLDER SYLLABUS - not an approved exam syllabus.", ""]
    for topic in data["topics"]:
        lines += [f"## {topic['title']}"]
        lines += [f"- {item}" for item in topic.get("subtopics", [])]
        lines.append("")
    if data.get("exclusions"):
        lines += ["## Exclusions", *[f"- {item}" for item in data["exclusions"]], ""]
    return "\n".join(lines)


def load_chapter_text(path: Path) -> str:
    if path.suffix.lower() in {".yaml", ".yml"}:
        return syllabus_markdown(load_syllabus(path))
    if path.suffix.lower() != ".md":
        raise ValueError(f"PDF text must come from the existing OCR flow: {path}")
    return path.read_text(encoding="utf-8")


def question_output_stem(stem: str, output_format: str) -> str:
    return f"{stem}_questions" if output_format.lower() == "pdf" else stem


def chapter_metadata(path: Path, text: str) -> dict:
    syllabus = load_syllabus(path) if path.suffix.lower() in {".yaml", ".yml"} else None
    headings = re.findall(r"^#[ \t]+(.+?)[ \t]*#*[ \t]*$", text, re.MULTILINE)
    chapter_label = (
        r"(?:chapter|unit)\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:[ -](?:one|two))?)"
    )
    headings = [heading for heading in headings if not re.fullmatch(chapter_label, heading, re.IGNORECASE)]
    number = re.search(r"(\d{3})$", path.stem)
    return {
        "id": syllabus["id"] if syllabus else path.stem,
        "title": syllabus["title"] if syllabus else (headings[0] if headings else None),
        "order": syllabus.get("order") if syllabus else (int(number.group(1)) if number else None),
        "placeholder": syllabus["placeholder"] if syllabus else False,
        "format": "yaml" if syllabus else path.suffix.lower().lstrip("."),
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None,
    }


def record_chapter_outputs(source: Path, text: str, outputs: list[Path]) -> None:
    metadata = {"schema_version": 1, **chapter_metadata(source, text)}
    for output in outputs:
        sidecar = output.with_name(output.name + ".source.json")
        temporary = sidecar.with_name(sidecar.name + ".tmp")
        temporary.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(sidecar)
