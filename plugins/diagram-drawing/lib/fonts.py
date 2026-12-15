"""Cross-platform font probing shared by the Pillow-based diagram renderers.

Resolution order:
1. ``DIAGRAM_FONT_PATH`` environment variable.
2. Runtime platform font directories derived from OS environment variables and
   standard system font locations.
3. Pillow's built-in bitmap font (no CJK glyph support).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PIL import ImageFont

#: Preferred font file names, CJK serif first (academic paper default).
FONT_FILE_NAMES = (
    "simsun.ttc",
    "simsun.ttf",
    "simhei.ttf",
    "msyh.ttc",
    "NotoSerifCJK-Regular.ttc",
    "NotoSansCJK-Regular.ttc",
    "NotoSerifSC-Regular.otf",
    "NotoSansSC-Regular.otf",
    "SourceHanSerifSC-Regular.otf",
    "DejaVuSans.ttf",
    "LiberationSans-Regular.ttf",
    "Arial.ttf",
)

#: Recursive patterns for CJK fonts installed in platform font directories.
CJK_GLOB_PATTERNS = (
    "*CJK*.ttc",
    "*CJK*.otf",
    "*SC-Regular.otf",
    "simsun*.tt*",
)


def _font_directories() -> list[Path]:
    """Return existing platform font directories, resolved at runtime."""
    directories: list[Path] = []

    if sys.platform.startswith("win"):
        for env_name in ("WINDIR", "SystemRoot"):
            base = os.environ.get(env_name)
            if base:
                directories.append(Path(base) / "Fonts")
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            directories.append(Path(local_app_data) / "Microsoft" / "Windows" / "Fonts")
    elif sys.platform == "darwin":
        directories.extend(
            [
                Path("/System/Library/Fonts"),
                Path("/System/Library/Fonts/Supplemental"),
                Path("/Library/Fonts"),
                Path.home() / "Library" / "Fonts",
            ]
        )
    else:
        directories.extend(
            [
                Path("/usr/share/fonts/opentype/noto"),
                Path("/usr/share/fonts/truetype/noto"),
                Path("/usr/share/fonts/truetype/dejavu"),
                Path("/usr/share/fonts/truetype/liberation"),
                Path("/usr/share/fonts"),
                Path.home() / ".local" / "share" / "fonts",
            ]
        )

    return [directory for directory in directories if directory.is_dir()]


def candidate_font_paths() -> list[Path]:
    """Return ordered candidate font paths without duplicates."""
    candidates: list[Path] = []

    custom = os.environ.get("DIAGRAM_FONT_PATH")
    if custom:
        candidates.append(Path(custom).expanduser())

    for directory in _font_directories():
        for name in FONT_FILE_NAMES:
            path = directory / name
            if path.is_file():
                candidates.append(path)
        for pattern in CJK_GLOB_PATTERNS:
            for path in sorted(directory.rglob(pattern)):
                if path.is_file():
                    candidates.append(path)

    seen: set[str] = set()
    unique: list[Path] = []
    for path in candidates:
        try:
            key = str(path.resolve())
            if os.name == "nt":
                key = key.lower()
        except OSError:
            key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_font_path() -> Path | None:
    """Return the first existing candidate font path, if any."""
    for path in candidate_font_paths():
        if path.is_file():
            return path
    return None


def load_font(size: int) -> ImageFont.ImageFont:
    """Load the best available TrueType font, falling back to Pillow default."""
    for path in candidate_font_paths():
        if not path.is_file():
            continue
        try:
            return ImageFont.truetype(str(path), size=size)
        except OSError:
            continue
    return ImageFont.load_default()
