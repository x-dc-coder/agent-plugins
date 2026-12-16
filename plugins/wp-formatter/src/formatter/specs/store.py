"""不可变规范包的原子发布、按作用域读取与安全导入导出。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, atomic_write_json, canonical_json
from formatter.schema.spec import (
    SPEC_ID_RE,
    ExtractReport,
    FormatSpecV2,
    SpecBundle,
    SpecManifest,
    SourceTable,
    compute_report_sha256,
    compute_spec_sha256,
    compute_table_sha256,
    render_source_table_markdown,
    verify_spec_chain,
)

PACKAGE_FILES = (
    "source_template.meta.json",
    "extract_report.json",
    "source_table.json",
    "source_table.md",
    "format_spec.json",
    "manifest.json",
)
_PAYLOAD_FILES = frozenset(PACKAGE_FILES[:-1])


def _broken(message: str, **details: Any) -> FormatterError:
    return FormatterError("SPEC_CHAIN_BROKEN", message, details=details)


def _validate_spec_id(spec_id: str) -> str:
    if not isinstance(spec_id, str) or not SPEC_ID_RE.fullmatch(spec_id):
        raise FormatterError("INVALID_INPUT", "spec_id 必须为 sp_<ULID ASCII>")
    return spec_id


def _scope_root(paths: FormatterPaths, scope: str) -> Path:
    if scope == "project":
        return paths.project
    if scope == "global":
        return paths.global_dir
    raise FormatterError("INVALID_INPUT", "scope 必须为 project 或 global")


def _json_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def _bundle_payload(bundle: SpecBundle | Mapping[str, Any]) -> dict[str, bytes]:
    bundle = bundle if isinstance(bundle, SpecBundle) else SpecBundle.model_validate(bundle)
    if bundle.source_table is None:
        raise _broken("wp.fmt-spec/2 规范包必须包含来源表")
    meta = bundle.source_template_meta.model_copy(deep=True)
    report = bundle.extract_report.model_copy(deep=True)
    table = bundle.source_table.model_copy(deep=True)
    spec = bundle.format_spec.model_copy(deep=True)
    if report.report_sha256 is None:
        report.report_sha256 = compute_report_sha256(report)
    if table.table_sha256 is None:
        table.table_sha256 = compute_table_sha256(table)
    if spec.spec_sha256 is None:
        spec.spec_sha256 = compute_spec_sha256(spec)
    verify_spec_chain(meta, report, table, spec)
    files = {
        "source_template.meta.json": _json_bytes(meta.model_dump(mode="json")),
        "extract_report.json": _json_bytes(report.model_dump(mode="json")),
        "source_table.json": _json_bytes(table.model_dump(mode="json")),
        "source_table.md": render_source_table_markdown(table).encode("utf-8"),
        "format_spec.json": _json_bytes(spec.model_dump(mode="json")),
    }
    manifest = SpecManifest(spec_id=spec.spec_id, files={
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    })
    files["manifest.json"] = _json_bytes(manifest.model_dump(mode="json"))
    return files


def _load_json_bytes(content: bytes, name: str) -> Any:
    try:
        return json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _broken("规范包 JSON 损坏", path=name, reason=str(exc)) from exc


def _read_package(package: Path) -> tuple[SpecBundle, dict[str, bytes]]:
    if package.is_symlink() or not package.is_dir():
        raise _broken("规范包目录无效", path=str(package))
    try:
        names = sorted(item.name for item in package.iterdir())
    except OSError as exc:
        raise _broken("无法读取规范包目录", path=str(package), reason=str(exc)) from exc
    if set(names) != set(PACKAGE_FILES):
        raise _broken("规范包必须且只能包含四件套的六个物理文件", path=str(package), files=names)
    contents: dict[str, bytes] = {}
    for name in PACKAGE_FILES:
        path = package / name
        if path.is_symlink() or not path.is_file():
            raise _broken("规范包文件不得为符号链接", path=str(path))
        try:
            contents[name] = path.read_bytes()
        except OSError as exc:
            raise _broken("无法读取规范包文件", path=str(path), reason=str(exc)) from exc
    try:
        manifest = SpecManifest.model_validate(_load_json_bytes(contents["manifest.json"], "manifest.json"))
        bundle = SpecBundle.model_validate({
            "source_template_meta": _load_json_bytes(contents["source_template.meta.json"], "source_template.meta.json"),
            "extract_report": _load_json_bytes(contents["extract_report.json"], "extract_report.json"),
            "source_table": _load_json_bytes(contents["source_table.json"], "source_table.json"),
            "format_spec": _load_json_bytes(contents["format_spec.json"], "format_spec.json"),
        })
    except ValueError as exc:
        raise _broken("规范包 Schema 无效", path=str(package), reason=str(exc)) from exc
    if manifest.spec_id != bundle.format_spec.spec_id:
        raise _broken("manifest/spec_id 不一致", path=str(package))
    if set(manifest.files) != _PAYLOAD_FILES:
        raise _broken("manifest 必须覆盖全部规范内容文件", path=str(package))
    try:
        markdown = render_source_table_markdown(bundle.source_table).encode("utf-8")
    except ValueError as exc:
        raise _broken("来源表无效", path=str(package), reason=str(exc)) from exc
    if markdown != contents["source_table.md"]:
        raise _broken("source_table.md 与 JSON 来源表不一致", path=str(package))
    physical = {name: contents[name] for name in _PAYLOAD_FILES}
    verify_spec_chain(
        bundle.source_template_meta, bundle.extract_report, bundle.source_table,
        bundle.format_spec, manifest_files=manifest.files, physical_files=physical,
    )
    return bundle, contents


def _seal_directory(root: Path) -> None:
    for path in root.rglob("*"):
        path.chmod(stat.S_IREAD)


def _commit_directory(staging: Path, target: Path) -> None:
    _seal_directory(staging)
    # os.rename 在目标已存在时失败，避免检查与发布之间的覆盖竞态。
    try:
        os.rename(staging, target)
    except FileExistsError as exc:
        raise FormatterError("SEALED_TARGET", "spec_id 已存在，规范包不可覆盖", details={"spec_id": target.name}) from exc
    except OSError as exc:
        if target.exists():
            raise FormatterError("SEALED_TARGET", "spec_id 已存在，规范包不可覆盖", details={"spec_id": target.name}) from exc
        raise


class SpecStore:
    def __init__(self, paths: FormatterPaths):
        self.paths = paths

    def _location(self, spec_id: str, scope: str) -> Path:
        return _scope_root(self.paths, scope) / "specs" / _validate_spec_id(spec_id)

    def publish(self, spec_bundle: SpecBundle | Mapping[str, Any], scope: str = "project") -> Path:
        root = _scope_root(self.paths, scope)
        bundle = spec_bundle if isinstance(spec_bundle, SpecBundle) else SpecBundle.model_validate(spec_bundle)
        files = _bundle_payload(bundle)
        target = self._location(bundle.format_spec.spec_id, scope)
        specs_root = root / "specs"
        specs_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=".tmp", dir=specs_root))
        try:
            for name in PACKAGE_FILES:
                atomic_write_bytes(staging / name, files[name])
            _commit_directory(staging, target)
        finally:
            if staging.exists():
                # 只清理本函数创建的 staging；已发布的目录不会被删除。
                for path in staging.rglob("*"):
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                shutil.rmtree(staging)
        return target

    def _find(self, spec_id: str) -> tuple[str, Path]:
        _validate_spec_id(spec_id)
        for scope in ("project", "global"):
            package = self._location(spec_id, scope)
            if package.exists() or package.is_symlink():
                # 项目包一旦存在即加载；损坏时由 _read_package 抛错，绝不回退。
                return scope, package
        raise FormatterError("INVALID_INPUT", f"未找到规范: {spec_id}", details={"spec_id": spec_id})

    def get(self, spec_id: str) -> SpecBundle:
        _, package = self._find(spec_id)
        bundle, _ = _read_package(package)
        return bundle

    def list(self, scope: str = "all") -> list[dict[str, Any]]:
        if scope not in {"all", "project", "global"}:
            raise FormatterError("INVALID_INPUT", "scope 必须为 all/project/global")
        scopes = ("global", "project") if scope == "all" else (scope,)
        records: list[dict[str, Any]] = []
        global_ids: set[str] = set()
        for current in scopes:
            root = self.paths.project if current == "project" else self.paths.global_dir
            specs_root = root / "specs"
            if not specs_root.exists():
                continue
            for package in sorted(specs_root.iterdir()):
                if not package.is_dir() and not package.is_symlink():
                    continue
                try:
                    bundle, _ = _read_package(package)
                except FormatterError:
                    # 全量列表仍可展示有效的全局同名包；单独读取损坏项目包继续严格报错。
                    if scope == "all" and current == "project" and package.name in global_ids:
                        continue
                    raise
                if current == "global":
                    global_ids.add(bundle.format_spec.spec_id)
                records.append({
                    "spec_id": bundle.format_spec.spec_id,
                    "scope": current,
                    "path": str(package),
                    "spec_sha256": bundle.format_spec.spec_sha256,
                    "parent_spec_id": bundle.format_spec.parent_spec_id,
                    "legacy_unverified": bundle.format_spec.legacy_unverified,
                })
        if scope == "all":
            records.sort(key=lambda item: (0 if item["scope"] == "project" else 1, item["spec_id"]))
        return records

    def export_bundle(self, spec_id: str, dest_dir: str | Path) -> Path:
        _, package = self._find(spec_id)
        _, contents = _read_package(package)
        destination = Path(dest_dir).expanduser().resolve()
        if destination.exists():
            raise FormatterError("SEALED_TARGET", "导出目录已存在，拒绝覆盖", details={"path": str(destination)})
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent))
        try:
            for name in PACKAGE_FILES:
                atomic_write_bytes(staging / name, contents[name])
            _commit_directory(staging, destination)
        finally:
            if staging.exists():
                for path in staging.rglob("*"):
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                shutil.rmtree(staging)
        return destination

    def import_bundle(self, src_dir: str | Path, scope: str = "project") -> Path:
        source = Path(src_dir).expanduser().absolute()
        bundle, _ = _read_package(source)
        # publish 再次执行 A0--A3 与决策校验，并原子提交到目标作用域。
        return self.publish(bundle, scope=scope)
