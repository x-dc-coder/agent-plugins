"""项目/全局双层目录与只读规范解析。"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, read_json

_SPEC_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_PROJECT_GITIGNORE = """versions/objects/
versions/*/base.docx
transactions/
probes/
visual/
logs/
experiences/
config.toml
"""


def _default_global_dir() -> Path:
    return Path(os.environ.get("WP_FORMATTER_GLOBAL_DIR") or Path.home() / ".wp-formatter").expanduser()


@dataclass(frozen=True)
class FormatterPaths:
    project: Path
    global_dir: Path = field(default_factory=_default_global_dir)

    def __post_init__(self) -> None:
        object.__setattr__(self, "project", Path(self.project).expanduser().resolve())
        object.__setattr__(self, "global_dir", Path(self.global_dir).expanduser().resolve())

    @classmethod
    def discover(cls, project_root: str | Path | None = None) -> "FormatterPaths":
        if project_root is None:
            project_root = os.environ.get("WP_FORMATTER_PROJECT_DIR") or Path.cwd() / ".wp-formatter"
            project_dir = Path(project_root)
        else:
            project_dir = Path(project_root) / ".wp-formatter"
        global_dir = _default_global_dir()
        return cls(project_dir, global_dir)

    def initialize(self) -> None:
        project_dirs = (
            "specs", "versions/objects", "versions/refs/branches", "transactions",
            "probes", "visual", "audit", "experiences",
        )
        global_dirs = (
            "runtime/locks", "specs", "cache/templates", "cache/doc-conversions",
            "cache/pandoc", "experiences", "logs",
        )
        for relative in project_dirs:
            (self.project / relative).mkdir(parents=True, exist_ok=True)
        for relative in global_dirs:
            (self.global_dir / relative).mkdir(parents=True, exist_ok=True)
        for root in (self.project, self.global_dir):
            if not (root / "config.toml").exists():
                atomic_write_bytes(root / "config.toml", b"# wp-formatter configuration\n")
        if not (self.project / ".gitignore").exists():
            atomic_write_bytes(self.project / ".gitignore", _PROJECT_GITIGNORE.encode("utf-8"))

    def read_config(self, scope: str = "project") -> dict:
        root = self.project if scope == "project" else self.global_dir
        path = root / "config.toml"
        if not path.exists():
            return {}
        try:
            with path.open("rb") as stream:
                return tomllib.load(stream)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise FormatterError("SPEC_CHAIN_BROKEN", f"配置损坏: {path}", details={"path": str(path)}) from exc

    def resolve_spec(self, spec_id: str) -> Path:
        if not _SPEC_ID.fullmatch(spec_id):
            raise FormatterError("INVALID_INPUT", "spec_id 必须为 ASCII 标识")
        for root in (self.project, self.global_dir):
            package = root / "specs" / spec_id
            manifest = package / "manifest.json"
            spec = package / "format_spec.json"
            if not package.exists():
                continue
            # W1.2 校验包骨架；完整 A0-A4 链由 W1.3 接管。
            if not manifest.is_file() or not spec.is_file():
                raise FormatterError("SPEC_CHAIN_BROKEN", "项目规范包不完整", details={"path": str(package)})
            try:
                read_json(manifest)
                payload = read_json(spec)
            except (OSError, ValueError) as exc:
                raise FormatterError("SPEC_CHAIN_BROKEN", "项目规范包损坏", details={"path": str(package)}) from exc
            if not isinstance(payload, dict) or payload.get("schema_version") not in {"wp.fmt-spec/1", "wp.fmt-spec/2"}:
                raise FormatterError("SPEC_CHAIN_BROKEN", "规范 schema 无效", details={"path": str(spec)})
            return package
        raise FormatterError("INVALID_INPUT", f"未找到规范: {spec_id}", details={"spec_id": spec_id})

    def list_specs(self) -> list[dict]:
        packages = []
        for root in (self.project, self.global_dir):
            specs_root = root / "specs"
            if not specs_root.exists():
                continue
            for package in sorted(specs_root.iterdir()):
                if package.is_dir():
                    try:
                        self.resolve_spec(package.name)
                    except FormatterError:
                        if root == self.project:
                            raise
                        continue
                    packages.append({"spec_id": package.name, "path": str(package), "scope": "project" if root == self.project else "global"})
        return packages
