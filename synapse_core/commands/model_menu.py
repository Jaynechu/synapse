"""The /model menu: the newest model of three families, in a fixed order."""

from __future__ import annotations

from collections.abc import Sequence

from synapse_core.model_catalog import CatalogModel
from synapse_core.model_ids import family_version

_FAMILIES = ("opus", "fable", "sonnet")


def menu_models(models: Sequence[CatalogModel]) -> dict[str, CatalogModel]:
    """Digit -> newest model of its family. A digit always means the same
    family; one cc does not list is left out."""
    newest: dict[str, tuple[tuple[int, ...], CatalogModel]] = {}
    for model in models:
        parsed = family_version(model.id)
        if parsed is None:
            continue
        family, version = parsed
        if family not in newest or version > newest[family][0]:
            newest[family] = (version, model)
    return {
        str(n): newest[family][1]
        for n, family in enumerate(_FAMILIES, 1)
        if family in newest
    }


def render(menu: dict[str, CatalogModel], current: str | None) -> str:
    """One numbered line per model, the one in use marked. `current` may be a
    cc alias such as "opus"."""
    return "\n".join(
        f"{digit}. {model.name}{' ✅' if current in (model.id, *model.values) else ''}"
        for digit, model in menu.items()
    )
