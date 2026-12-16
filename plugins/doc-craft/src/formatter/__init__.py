"""wp-formatter 公共版本；旧 FormatSpec 门面按需加载。"""
from __future__ import annotations

__version__ = "0.2.0"
FORMAT_SPEC_SCHEMA_VERSION = "wp.fmt-spec/1"
__all__ = ["FORMAT_SPEC_SCHEMA_VERSION", "__version__"]


def __getattr__(name: str):
    if name == "FORMAT_SPEC_SCHEMA_VERSION":
        from formatter.spec import SCHEMA_VERSION
        return SCHEMA_VERSION
    raise AttributeError(name)
