"""R20 output path convention shared by all diagram helper scripts.

Default output path:
``<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>``

An explicit ``--output`` / ``--out`` path always takes priority. The helpers in
this module resolve every location from ``Path(__file__)`` and never import
private repository scripts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

#: Root directory name of the stable diagram output tree (Rule R20).
OUTPUT_ROOT_NAME = "skills-output"
#: Family directory name under the output root.
FAMILY_NAME = "drawing"
#: Timestamp format: no colons so the path is valid on Windows.
TIMESTAMP_FMT = "%Y%m%d-%H%M%S"

_RUN_TS: Optional[str] = None


def run_timestamp() -> str:
    """Return one process-wide timestamp so all files of a run share a folder."""
    global _RUN_TS
    if _RUN_TS is None:
        _RUN_TS = datetime.now().strftime(TIMESTAMP_FMT)
    return _RUN_TS


def reset_timestamp() -> None:
    """Reset the cached timestamp (used by tests)."""
    global _RUN_TS
    _RUN_TS = None


def plugin_root() -> Path:
    """Locate the ``diagram-drawing`` plugin root from this file."""
    return Path(__file__).resolve().parent.parent


def validate_diagram_type(diagram_type: str) -> str:
    """Reject empty or path-escaping diagram type directories."""
    if not diagram_type or diagram_type in {".", ".."}:
        raise ValueError(f"Invalid diagram type: {diagram_type!r}")
    if "/" in diagram_type or "\\" in diagram_type:
        raise ValueError(f"Diagram type must be a single directory name: {diagram_type!r}")
    return diagram_type


def default_output_path(
    diagram_type: str,
    default_name: str,
    cwd: Optional[Path] = None,
    timestamp: Optional[str] = None,
) -> Path:
    """Build the R20 default path for a diagram type."""
    validate_diagram_type(diagram_type)
    base = (Path(cwd) if cwd is not None else Path.cwd()).resolve()
    ts = timestamp or run_timestamp()
    return base / OUTPUT_ROOT_NAME / FAMILY_NAME / ts / diagram_type / default_name


@dataclass
class OutputPlan:
    """Resolved output location for one CLI run."""

    primary: Path

    def commit(self) -> Path:
        """Return the primary output path after the caller writes the file."""
        return self.primary


def plan_output(
    diagram_type: str,
    default_name: str,
    explicit: Optional[str] = None,
    cwd: Optional[Path] = None,
    timestamp: Optional[str] = None,
) -> OutputPlan:
    """Plan the output location for a diagram CLI.

    - ``explicit`` (``--output`` / ``--out``) wins. A path with a suffix is used
      as the file path; a suffix-less path is treated as a directory and receives
      ``default_name``.
    - Otherwise the R20 default tree is used:
      ``<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>``.
    """
    if explicit:
        candidate = Path(explicit).expanduser()
        if not candidate.is_absolute() and cwd is not None:
            candidate = Path(cwd).expanduser() / candidate
        primary = candidate if candidate.suffix else candidate / default_name
        primary.parent.mkdir(parents=True, exist_ok=True)
        return OutputPlan(primary)

    primary = default_output_path(diagram_type, default_name, cwd=cwd, timestamp=timestamp)
    primary.parent.mkdir(parents=True, exist_ok=True)
    return OutputPlan(primary)
