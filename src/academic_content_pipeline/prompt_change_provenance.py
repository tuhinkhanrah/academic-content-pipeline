"""Helpers for opt-in prompt-only checkpoint and cache reuse."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable


def prompt_fingerprint_values(
    configuration: dict[str, Any],
    keys: Iterable[str] = ("prompt_sha256",),
) -> dict[str, Any]:
    return {
        key: configuration[key]
        for key in keys
        if key in configuration
    }


def prompt_only_configuration_change(
    saved: Any,
    current: Any,
    *,
    prompt_keys: Iterable[str] = ("prompt_sha256",),
) -> bool:
    """Return true only when complete prompt fingerprint maps are the sole delta."""
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    keys = tuple(prompt_keys)
    if not any(
        saved.get(key) != current.get(key)
        and isinstance(saved.get(key), dict)
        and isinstance(current.get(key), dict)
        and saved[key].keys() == current[key].keys()
        for key in keys
    ):
        return False
    saved_other = {key: value for key, value in saved.items() if key not in keys}
    current_other = {key: value for key, value in current.items() if key not in keys}
    return saved_other == current_other and all(
        key not in saved or key not in current
        or (isinstance(saved[key], dict) and isinstance(current[key], dict))
        for key in keys
    )


def prompt_change_event(
    operation: str,
    old_configuration: dict[str, Any],
    new_configuration: dict[str, Any],
    *,
    prompt_keys: Iterable[str] = ("prompt_sha256",),
) -> dict[str, Any]:
    return {
        "operation": operation,
        "recorded_at": datetime.now().astimezone().isoformat(),
        "old_prompts": prompt_fingerprint_values(old_configuration, prompt_keys),
        "new_prompts": prompt_fingerprint_values(new_configuration, prompt_keys),
    }
