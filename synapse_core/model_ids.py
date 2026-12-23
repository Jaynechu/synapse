"""Model id helpers: normalising saved values, versions and display names."""

from __future__ import annotations

import re

_CONTEXT_SUFFIX_RE = re.compile(r"\[1m\]$", re.IGNORECASE)
_DATE_RE = re.compile(r"\d{8}")
_ID_RE = re.compile(
    r"claude-(?P<family>[a-z]+)-(?P<version>\d{1,3}(?:-\d{1,3})*)(?:-\d{8})?"
)


def normalize_model(model: object) -> str | None:
    """A saved model value without its legacy context-window suffix. Blank or
    non-string → None."""
    if not isinstance(model, str):
        return None
    return _CONTEXT_SUFFIX_RE.sub("", model.strip()) or None


def family_version(model_id: str) -> tuple[str, tuple[int, ...]] | None:
    """("opus", (5, 6)) for "claude-opus-5-6"; None for other shapes. A
    trailing release date is not part of the version."""
    m = _ID_RE.fullmatch(model_id)
    if m is None:
        return None
    return m["family"], tuple(int(n) for n in m["version"].split("-"))


def display_name(model_id: str | None) -> str:
    """Rule-based pretty name for a model id or cc alias.

    Examples:
      "claude-opus-5"             -> "Opus 5"
      "claude-haiku-4-5-20251001" -> "Haiku 4.5"
      "opus"                      -> "Opus"
      unparseable id pass-through; None -> "?"
    """
    if not model_id:
        return "?"
    parts = model_id.removeprefix("claude-").split("-")
    if len(parts) > 1 and _DATE_RE.fullmatch(parts[-1]):
        parts = parts[:-1]
    if not parts[0].isalpha() or not all(p.isdigit() for p in parts[1:]):
        return model_id
    version = ".".join(parts[1:])
    return f"{parts[0].capitalize()} {version}" if version else parts[0].capitalize()
