"""Template extraction package.

Legacy channel names remain lazily available for compatibility. Importing the
standalone W3.1 modules must not initialize the legacy exporter dependency tree.
"""
from __future__ import annotations

from typing import Any

_INDEPENDENT_EXPORTS = {
    "ExtractionResult": ("formatter.extract.standalone_stories", "ExtractionResult"),
    "ComExtraction": ("formatter.extract.standalone_com", "ComExtraction"),
    "build_bundle": ("formatter.extract.package", "build_bundle"),
    "confirm_template": ("formatter.extract.package", "confirm_template"),
    "extract_template": ("formatter.extract.package", "extract_template"),
}

_LEGACY_EXPORTS = {
    "ExplicitStatement": ("formatter.extract.channel_b", "ExplicitStatement"),
    "PropertyObservation": ("formatter.extract.channel_a", "PropertyObservation"),
    "ReferenceAligner": ("formatter.extract.aligner", "ReferenceAligner"),
    "align_channels": ("formatter.extract.aligner", "align_channels"),
    "confirmation_summary": ("formatter.extract.aligner", "confirmation_summary"),
    "confirm_reference_spec": ("formatter.extract.aligner", "confirm_reference_spec"),
    "extract_channel_a": ("formatter.extract.channel_a", "extract_channel_a"),
    "extract_channel_b": ("formatter.extract.channel_b", "extract_channel_b"),
    "extract_reference_spec": ("formatter.extract.aligner", "extract_reference_spec"),
    "guard_bootstrap_preseed": ("formatter.extract.aligner", "guard_bootstrap_preseed"),
}


def __getattr__(name: str) -> Any:
    exports = {**_INDEPENDENT_EXPORTS, **_LEGACY_EXPORTS}
    if name not in exports:
        raise AttributeError(name)
    from importlib import import_module

    module_name, attribute = exports[name]
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value


__all__ = list(_INDEPENDENT_EXPORTS) + list(_LEGACY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
