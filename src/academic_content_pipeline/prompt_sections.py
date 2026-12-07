"""Load reusable, independently editable prompt sections."""

import hashlib
import re
from pathlib import Path

from .prompt_paths import canonical_prompt_path

PROMPT_ROOT = Path(__file__).resolve().parents[2] / "prompts"


_PLACEHOLDER = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")


class PromptLoader:
    """Load Markdown templates without interpreting inserted source data."""

    @staticmethod
    def render(text: str, source: str, values: dict[str, object]) -> str:
        missing = set(_PLACEHOLDER.findall(text)) - values.keys()
        if missing:
            raise ValueError(f"Missing prompt values for {source}: {', '.join(sorted(missing))}")
        return _PLACEHOLDER.sub(lambda item: str(values[item.group(1)]), text)

    def template(self, path: Path | str, **values: object) -> str:
        text = canonical_prompt_path(path).read_text(encoding="utf-8")
        return self.render(text, str(path), values).strip()

    def section(self, path: Path | str, heading: str, **values: object) -> str:
        text = canonical_prompt_path(path).read_text(encoding="utf-8")
        match = re.search(
            rf"^### {re.escape(heading)}\s*$\n(.*?)(?=^### |\Z)",
            text,
            flags=re.MULTILINE | re.DOTALL,
        )
        if not match:
            raise ValueError(f"Prompt section '{heading}' not found in {path}")
        return self.render(match.group(1), f"{path} section '{heading}'", values).strip()

    def fragment(self, path: Path | str, name: str, **values: object) -> str:
        template = canonical_prompt_path(path).read_text(encoding="utf-8")
        start = f"<!-- prompt: {name} -->\n"
        end = "\n<!-- end prompt -->"
        if template.count(start) != 1:
            raise ValueError(f"Prompt fragment '{name}' not found or duplicated in {path}")
        remainder = template.split(start, 1)[1]
        end_index = remainder.find(end)
        next_start = remainder.find("\n<!-- prompt: ")
        if end_index < 0 or 0 <= next_start < end_index:
            raise ValueError(f"Unterminated prompt fragment '{name}' in {path}")
        return self.render(remainder[:end_index], f"{path} fragment '{name}'", values)


def load_prompt_template(path: Path | str, **values: object) -> str:
    return PromptLoader().template(path, **values)


def load_prompt_section(path: Path | str, heading: str, **values: object) -> str:
    return PromptLoader().section(path, heading, **values)


def prompt_section(path: str, section: str, **values: object) -> str:
    return load_prompt_section(PROMPT_ROOT / path, section, **values)


def prompt_fragment(path: str, name: str, **values: object) -> str:
    return PromptLoader().fragment(PROMPT_ROOT / path, name, **values)


def prompt_fingerprints(paths: dict[str, Path]) -> dict[str, str | None]:
    """Fingerprint prompt inputs without incorporating their filesystem locations."""
    return {
        name: hashlib.sha256(canonical_prompt_path(path).read_bytes()).hexdigest()
        if canonical_prompt_path(path).is_file() else None
        for name, path in sorted(paths.items())
    }
