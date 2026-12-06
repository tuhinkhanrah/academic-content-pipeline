"""Tutorial guidance and structural checks for syllabus-based HTML drafts."""

import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path


_EXAMS = {
    "wbjee": "wbjee",
    "jee_main": "jee_main",
    "jee_advanced": "jee_advanced",
    "neet": "neet_ug",
    "neet_ug": "neet_ug",
}
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


def exam_level_guidance(prompt_root: Path, standard: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", standard.lower()).strip("_")
    exam = _EXAMS.get(key)
    if not exam:
        return ""
    return (Path(prompt_root) / "tutorial_exams" / f"{exam}.md").read_text(encoding="utf-8").strip()


def tutorial_guidance(prompt_root: Path, standard: str) -> str:
    root = Path(prompt_root)
    common = (root / "tutorial_quality.md").read_text(encoding="utf-8").strip()
    level = exam_level_guidance(root, standard)
    if level:
        profile = (
            "For question formats and difficulty, follow the selected exam profile below; "
            "do not use generic question formats that conflict with it.\n\n"
            + level
        )
    else:
        profile = (
            f"# Tutorial standard: {standard}\n"
            "Use the supplied standard only. No exam-specific tutorial profile was supplied; "
            "do not claim a specific exam format without supporting instructions. "
            "For a general or unspecified standard, use a balanced school-level competitive-exam style."
        )
    return f"{common}\n\n{profile}"


def syllabus_items(data: dict) -> list[str]:
    return [
        item
        for topic in data["topics"]
        for item in (topic.get("subtopics") or [topic["title"]])
    ]


def syllabus_html_contract(items: list[str], languages: list[str]) -> str:
    if not items:
        raise ValueError("Cannot generate a syllabus tutorial without any topics.")
    numbered = "\n".join(f"{index}. {item}" for index, item in enumerate(items, 1))
    requested = ", ".join(dict.fromkeys(language.strip().lower() for language in languages))
    return f"""# Syllabus coverage and HTML audit markers
The following numbered items are the mandatory source scope. Each item may contain several concepts: teach and assess all of them.
{numbered}

For each requested language ({requested}), mark every substantive teaching block, worked example and practice question with one HTML element (section, article or div) using:
- `data-tutorial-kind="concept"`, `"example"` or `"question"`;
- `data-tutorial-id="..."` with a unique, stable ID within its kind and language;
- `data-tutorial-language="..."` using the exact lowercase language name from the list above;
- for concepts and questions, `data-syllabus-items="1,2"` listing the applicable item numbers.

Use the same kind, ID and item numbers for corresponding blocks in every language. Do not nest marked blocks. Each question must contain nonempty elements marked `data-tutorial-part="answer"` and `data-tutorial-part="solution"` inside its question block. Each item must be mapped to at least one substantive concept block and one practice question in every language. For compound items, cover each concept separately in the coverage checklist, even when several concepts share an item number.
"""


class _TutorialParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.blocks = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        block = None
        part = attributes.get("data-tutorial-part")
        kind = attributes.get("data-tutorial-kind")
        if kind is not None:
            if any(frame[1] for frame in self.stack):
                self.errors.append("Nested tutorial blocks are not supported")
            block = {"kind": kind, "id": attributes.get("data-tutorial-id"),
                     "language": attributes.get("data-tutorial-language"),
                     "items": attributes.get("data-syllabus-items"), "text": [],
                     "answer": [], "solution": []}
            self.blocks.append(block)
        if part is not None:
            parent = next((frame[1] for frame in reversed(self.stack) if frame[1]), None)
            if part not in {"answer", "solution"} or not parent or parent["kind"] != "question":
                self.errors.append("Answer and solution markers must be inside a question")
        if tag not in _VOID:
            self.stack.append((tag, block, part))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        block = next((frame[1] for frame in reversed(self.stack) if frame[1]), None)
        if block:
            block["text"].append(data)
            part = next((frame[2] for frame in reversed(self.stack) if frame[2]), None)
            if part in {"answer", "solution"}:
                block[part].append(data)


class _MathTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ignored = []
        self.text = []
        self.locations = []
        self.length = 0

    def handle_starttag(self, tag, attrs):
        if self.ignored or tag in {"script", "style", "pre", "code", "textarea"}:
            if tag not in _VOID:
                self.ignored.append(tag)

    def handle_endtag(self, tag):
        if self.ignored and tag == self.ignored[-1]:
            self.ignored.pop()

    def handle_data(self, data):
        if not self.ignored:
            self.locations.append((self.length, self.getpos()[0], data))
            self.length += len(data)
            self.text.append(data)


def validate_tutorial_math_html(html: str) -> None:
    """Reject translated script inside visible MathJax expressions."""
    parser = _MathTextParser()
    parser.feed(html)
    text = "".join(parser.text)
    violations = []

    def has_translated_text(expression: str) -> bool:
        def is_language_script(char: str) -> bool:
            if char.isascii():
                return False
            codepoint = ord(char)
            if unicodedata.category(char).startswith("L"):
                if 0x0080 <= codepoint <= 0x024F:
                    return False
                if 0x0370 <= codepoint <= 0x03FF:
                    return False
                if 0x1D400 <= codepoint <= 0x1D7FF:
                    return False
                return True
            return False

        for wrapper in re.finditer(r"\\(?:text|mathrm|mathbf|textbf)\{([^{}]*)\}", expression):
            if any(is_language_script(char) for char in wrapper.group(1)):
                return True
        for char in expression:
            if is_language_script(char):
                return True
        return False

    for match in re.finditer(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", text, re.DOTALL):
        if has_translated_text(match.group()):
            start = match.start()
            for offset, line, fragment in reversed(parser.locations):
                if offset <= start:
                    line += fragment[:start - offset].count("\n")
                    break
            snippet = " ".join(match.group().split())
            if len(snippet) > 160:
                snippet = snippet[:157] + "..."
            violations.append(f"line {line}: {snippet}")
    if violations:
        detail = "; ".join(violations[:20])
        if len(violations) > 20:
            detail += f"; and {len(violations) - 20} more"
        raise ValueError(
            f"Tutorial HTML contains translated text inside {len(violations)} MathJax "
            f"expression(s): {detail}"
        )


def validate_syllabus_html(html: str, items: list[str], languages: list[str]) -> None:
    if not re.match(r"\s*<!doctype\s+html\s*>", html, re.IGNORECASE) or not re.search(
        r"</html\s*>\s*$", html, re.IGNORECASE
    ) or not all(re.search(pattern, html, re.IGNORECASE) for pattern in (
        r"<html(?:\s|>)", r"<head(?:\s|>)", r"</head\s*>", r"<body(?:\s|>)", r"</body\s*>",
    )):
        raise ValueError("Tutorial must be a complete HTML5 document.")
    parser = _TutorialParser()
    parser.feed(html)
    expected_languages = list(dict.fromkeys(language.strip().lower() for language in languages))
    expected_items = set(range(1, len(items) + 1))
    errors = list(parser.errors)
    blocks = {}
    for block in parser.blocks:
        kind, identifier, language = block["kind"], block["id"], block["language"]
        if kind not in {"concept", "example", "question"} or not identifier or language not in expected_languages:
            errors.append("Invalid tutorial block kind, ID or language")
            continue
        key = (language, kind, identifier)
        if key in blocks:
            errors.append(f"Duplicate tutorial block: {key}")
            continue
        if not "".join(block["text"]).strip():
            errors.append(f"Empty tutorial block: {key}")
        mapped = set()
        if kind in {"concept", "question"}:
            value = block["items"] or ""
            if not re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", value):
                errors.append(f"Missing or invalid syllabus items: {key}")
            else:
                mapped = {int(item.strip()) for item in value.split(",")}
                if not mapped <= expected_items:
                    errors.append(f"Unknown syllabus item: {key}")
        if kind == "question":
            for part in ("answer", "solution"):
                if not "".join(block[part]).strip():
                    errors.append(f"Missing {part}: {key}")
        blocks[key] = mapped
    reference = None
    for language in expected_languages:
        current = {(kind, identifier): mapped for (lang, kind, identifier), mapped in blocks.items() if lang == language}
        for kind, minimum in (("example", 6), ("question", 15)):
            if sum(block_kind == kind for block_kind, _ in current) < minimum:
                errors.append(f"{language}: fewer than {minimum} {kind} blocks")
        for kind in ("concept", "question"):
            covered = set().union(*(mapped for (block_kind, _), mapped in current.items() if block_kind == kind))
            if covered != expected_items:
                errors.append(f"{language}: {kind} coverage missing items {sorted(expected_items - covered)}")
        if reference is None:
            reference = current
        elif current != reference:
            errors.append(f"{language}: block IDs or item mappings differ between languages")
    if errors:
        raise ValueError("Tutorial structural audit failed: " + "; ".join(errors))
