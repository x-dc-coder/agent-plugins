"""MD/DOCX cold-start entry points sharing S0a-S7 and immutable v001 sealing."""
from __future__ import annotations

import os
import re
import hashlib
import stat
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from lxml import etree

from formatter.compile.ops import FixPlanV2, compile_fix_plan
from formatter.compile.pandoc import run_pandoc_md_to_docx, validate_markdown
from formatter.compile.reference import (
    ReferenceCache, compile_engine_operations, compile_owners, require_confirmed_spec,
)
from formatter.config import FormatterPaths
from formatter.engines.standalone_com import SingleSessionExecutor
from formatter.engines.standalone_xml import ensure_para_ids, run_s0a_preflight, run_s7_postfill
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, atomic_write_json, sha256_file
from formatter.io.zip_guard import validate_zip_file
from formatter.schema.spec import FormatSpecV2, SpecBundle
from formatter.schema.txn import TransactionIntent
from formatter.transactions.manager import TransactionManager
from formatter.versions.ledger import VersionLedger

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W = f"{{{W_NS}}}"
W14 = f"{{{W14_NS}}}"
_PARA_ID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")


@dataclass(frozen=True)
class BootstrapResult:
    version_id: str
    base_path: str
    base_sha256: str
    txn_id: str
    entry: str
    metrics: dict[str, Any]
    reference: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id, "base_path": self.base_path,
            "base_sha256": self.base_sha256, "txn_id": self.txn_id,
            "entry": self.entry, "metrics": self.metrics, "reference": self.reference,
        }

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


def _spec_from_bundle(spec_bundle: SpecBundle | FormatSpecV2 | None, *, required: bool) -> FormatSpecV2 | None:
    if isinstance(spec_bundle, FormatSpecV2):
        spec = spec_bundle
    elif isinstance(spec_bundle, SpecBundle):
        spec = spec_bundle.format_spec
    elif spec_bundle is None and not required:
        return None
    else:
        raise FormatterError("INVALID_INPUT", "MD 冷启动需要已确认的 SpecBundle 或 FormatSpecV2")
    return spec


def _check_not_locked(path: Path) -> None:
    """Open with no sharing on Windows; any existing Word/open writer lock is rejected."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.CreateFileW(str(path), 0x80000000, 0x00000001, None, 3, 0x80, None)
        if handle in {-1, None}:
            error = ctypes.get_last_error()
            raise FormatterError("INVALID_INPUT", "源 DOCX 已被占用或文件锁不可用", details={"path": str(path), "winerror": error})
        kernel32.CloseHandle(handle)
        return
    try:
        import fcntl
        with path.open("rb") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise FormatterError("INVALID_INPUT", "源 DOCX 已被占用", details={"path": str(path)}) from exc


def inspect_docx_intake(docx_path: str | Path) -> dict[str, Any]:
    """ZIP/OOXML safety plus revision/comment and lock statistics, without writing."""
    source = Path(docx_path).expanduser().resolve()
    if not source.is_file():
        raise FormatterError("INVALID_INPUT", "源 DOCX 不存在", details={"path": str(source)})
    try:
        names = validate_zip_file(source)
        stats = run_s0a_preflight(source)
    except FormatterError:
        raise
    except Exception as exc:
        raise FormatterError("INVALID_INPUT", "DOCX OOXML 骨架校验失败", details={"path": str(source), "cause": str(exc)}) from exc
    _check_not_locked(source)
    revisions: dict[str, int] = {}
    comments = 0
    with zipfile.ZipFile(source) as archive:
        for name in names:
            if not (name.startswith("word/") and name.endswith(".xml")):
                continue
            try:
                root = etree.fromstring(archive.read(name), parser=etree.XMLParser(
                    resolve_entities=False, no_network=True, load_dtd=False,
                ))
            except etree.XMLSyntaxError as exc:
                raise FormatterError("INVALID_INPUT", "DOCX XML 部件损坏", details={"part": name, "cause": str(exc)}) from exc
            for tag in ("ins", "del", "moveFrom", "moveTo"):
                count = sum(1 for _ in root.iter(W + tag))
                if count:
                    revisions[tag] = revisions.get(tag, 0) + count
            if name == "word/comments.xml":
                comments = sum(1 for node in root if node.tag == W + "comment")
    return {
        "source": str(source), "source_sha256": sha256_file(source), "paragraph_count": stats.paragraph_count,
        "story_count": stats.story_count, "stories": stats.stories,
        "revisions": revisions, "revision_count": sum(revisions.values()), "comment_count": comments,
        "compatibility_mode_xml": True,
    }


@contextmanager
def _transaction(paths: FormatterPaths, *, kind: str, inputs: dict[str, Any], payload: bytes) -> Iterator[tuple[TransactionManager, Path, str]]:
    manager = TransactionManager(paths)
    if len(payload) > 256 * 1024 * 1024:
        raise FormatterError("INVALID_INPUT", "bootstrap 输入超过 256 MiB")
    txn_id = manager._new_id()
    root = paths.project / "transactions" / txn_id
    root.mkdir(parents=True, exist_ok=False)
    manager.transaction_dir, manager.txn_id, manager.state = root, txn_id, "intent"
    intent = TransactionIntent(txn_id=txn_id, kind=kind, inputs=inputs, plan_hash=hashlib.sha256(payload).hexdigest())
    atomic_write_json(root / "intent.json", intent.model_dump(mode="json"))
    manager._append_audit("intent", plan_hash=intent.plan_hash)
    manager.state = "staging"
    staging = root / "staging"
    staging.mkdir()
    try:
        yield manager, staging, txn_id
    except BaseException as exc:
        manager.state = "aborted"
        atomic_write_bytes(root / "aborted", b"aborted\n")
        manager._append_audit("aborted", reason=f"{type(exc).__name__}: {exc}")
        raise


def _finish_transaction(manager: TransactionManager, staging: Path, plan: FixPlanV2, txn_id: str, outputs: dict[str, Any]) -> None:
    manager.state = "validated"
    manager._write_validate_marker()
    manager._complete(outputs, plan.plan_hash, "bootstrap_md" if outputs.get("entry") == "md" else "bootstrap_docx")


def _assert_para_ids(path: Path) -> dict[str, int]:
    ids: set[str] = set()
    total = 0
    with zipfile.ZipFile(path) as archive:
        stories = [name for name in archive.namelist() if re.match(
            r"^word/(document|header[^/]*|footer[^/]*|footnotes|endnotes)\.xml$", name)]
        for name in stories:
            root = etree.fromstring(archive.read(name))
            if root.nsmap.get("w14") != W14_NS:
                raise FormatterError("INVALID_INPUT", "封存文档缺少 w14 命名空间", details={"part": name})
            for paragraph in root.iter(W + "p"):
                para_id = paragraph.get(W14 + "paraId")
                if not para_id or not _PARA_ID_RE.fullmatch(para_id) or para_id.upper() in {"00000000", "FFFFFFFF"}:
                    raise FormatterError("INVALID_INPUT", "封存文档存在非法 paraId", details={"part": name})
                if para_id.upper() in ids:
                    raise FormatterError("INVALID_INPUT", "封存文档 paraId 重复", details={"part": name, "para_id": para_id})
                ids.add(para_id.upper())
                total += 1
    if total == 0:
        raise FormatterError("INVALID_INPUT", "封存文档没有段落")
    return {"paragraphs_with_para_id": total}


def _seal(paths: FormatterPaths, staging: Path, spec: FormatSpecV2 | None, txn_id: str,
          entry: str, metrics: dict[str, Any], reference: dict[str, Any] | None) -> BootstrapResult:
    final = staging / "base.docx"
    id_stats = _assert_para_ids(final)
    run_s7_postfill(final, [])
    ledger = VersionLedger(paths)
    node = ledger.create_initial_version(
        final, reason="bootstrap", spec_sha256=spec.spec_sha256 if spec else None, txn_id=txn_id,
    )
    base = ledger.version_dir(node.version_id) / "base.docx"
    digest = sha256_file(base)
    if digest != node.base_sha256:
        raise FormatterError("SEALED_BYTES", "v001/base.docx 封存哈希不一致")
    if base.stat().st_mode & stat.S_IWRITE:
        raise FormatterError("SEALED_BYTES", "v001/base.docx 未置为只读")
    metrics.update(id_stats)
    return BootstrapResult(node.version_id, str(base), digest, txn_id, entry, metrics, reference)


def bootstrap_from_md(
    paths: FormatterPaths,
    md_path: str | Path,
    spec_bundle: SpecBundle | FormatSpecV2 | None,
    *,
    run_word_session: bool = True,
    reference_cache: ReferenceCache | None = None,
) -> BootstrapResult:
    spec = _spec_from_bundle(spec_bundle, required=True)
    assert spec is not None
    require_confirmed_spec(spec)
    compile_owners(spec)
    source = Path(md_path).expanduser().resolve()
    inspection = validate_markdown(source)
    before_sha = inspection["markdown_sha256"]
    with _transaction(paths, kind="bootstrap_md", inputs={"md_sha256": before_sha, "spec_sha256": spec.spec_sha256}, payload=source.read_bytes()) as (manager, staging, txn_id):
        reference = (reference_cache or ReferenceCache(paths.global_dir / "cache/templates")).get_or_build(spec)
        compiled = run_pandoc_md_to_docx(source, reference.path, staging / "v001.docx")
        plan, _ = compile_engine_operations(spec, before_sha256=compiled["output_sha256"], mode="md")
        metrics: dict[str, Any] = {"pandoc": compiled}
        if run_word_session:
            executor = SingleSessionExecutor(lease_path=paths.global_dir / "runtime/locks/bootstrap-lease.jsonl")
            execution = executor.execute(staging / "v001.docx", plan, output_path=staging / "base.docx", staging_dir=staging / "engine")
            metrics["engine"] = execution.model_dump(mode="json")
        else:
            preflight = run_s0a_preflight(staging / "v001.docx")
            seeded = ensure_para_ids(staging / "v001.docx")
            atomic_write_bytes(staging / "base.docx", (staging / "v001.docx").read_bytes())
            metrics["engine"] = {"open_count": 0, "close_count": 0, "converted": False,
                                 "para_id_seeded": seeded, "paragraph_count": preflight.paragraph_count,
                                 "applied_phases": ["S0a", "S7"]}
        if sha256_file(source) != before_sha:
            raise FormatterError("INVALID_INPUT", "Markdown 源文件在 bootstrap 期间被修改")
        digest = sha256_file(staging / "base.docx")
        _finish_transaction(manager, staging, plan, txn_id, {"entry": "md", "base_sha256": digest})
        return _seal(paths, staging, spec, txn_id, "md", metrics, reference.to_dict())


def bootstrap_from_docx(
    paths: FormatterPaths,
    docx_path: str | Path,
    spec_bundle: SpecBundle | FormatSpecV2 | None = None,
    *,
    run_word_session: bool = True,
) -> BootstrapResult:
    spec = _spec_from_bundle(spec_bundle, required=False)
    if spec is not None:
        require_confirmed_spec(spec)
        compile_owners(spec)
    source = Path(docx_path).expanduser().resolve()
    inspection = inspect_docx_intake(source)
    before_sha = inspection["source_sha256"]
    payload = source.read_bytes()
    if sha256_file(source) != before_sha:
        raise FormatterError("INVALID_INPUT", "源 DOCX 在读取期间被修改")
    with _transaction(paths, kind="bootstrap_docx", inputs={"docx_sha256": before_sha, "spec_sha256": spec.spec_sha256 if spec else None}, payload=payload) as (manager, staging, txn_id):
        atomic_write_bytes(staging / "v001.docx", payload)
        if spec is not None:
            plan, _ = compile_engine_operations(spec, before_sha256=before_sha, mode="docx")
        else:
            plan = compile_fix_plan([], before_sha256=before_sha, spec_sha256="0" * 64)
        metrics: dict[str, Any] = {"intake": inspection}
        if run_word_session:
            executor = SingleSessionExecutor(lease_path=paths.global_dir / "runtime/locks/bootstrap-lease.jsonl")
            execution = executor.execute(staging / "v001.docx", plan, output_path=staging / "base.docx", staging_dir=staging / "engine")
            metrics["engine"] = execution.model_dump(mode="json")
        else:
            preflight = run_s0a_preflight(staging / "v001.docx")
            seeded = ensure_para_ids(staging / "v001.docx")
            atomic_write_bytes(staging / "base.docx", (staging / "v001.docx").read_bytes())
            metrics["engine"] = {"open_count": 0, "close_count": 0, "converted": False,
                                 "para_id_seeded": seeded, "paragraph_count": preflight.paragraph_count,
                                 "applied_phases": ["S0a", "S7"]}
        if sha256_file(source) != before_sha:
            raise FormatterError("INVALID_INPUT", "源 DOCX 在只读会话期间被修改")
        digest = sha256_file(staging / "base.docx")
        _finish_transaction(manager, staging, plan, txn_id, {"entry": "docx", "base_sha256": digest})
        return _seal(paths, staging, spec, txn_id, "docx", metrics, reference=None)


__all__ = ["BootstrapResult", "bootstrap_from_docx", "bootstrap_from_md", "inspect_docx_intake"]
