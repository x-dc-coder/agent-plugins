"""FormatterService：CLI/MCP 共用用例编排入口。"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from formatter.bootstrap import bootstrap_from_docx, bootstrap_from_md
from formatter.config import FormatterPaths
from formatter.document import inspect_document, lint_document
from formatter.compile.reference import compile_engine_operations, require_confirmed_spec
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, atomic_write_json, read_json, sha256_bytes, sha256_file
from formatter.reviews import ReviewStore
from formatter.schema.common import ResponseEnvelope
from formatter.specs import SpecStore
from formatter.transactions.manager import TransactionManager
from formatter.versions import VersionLedger


class FormatterService:
    def __init__(self, project_root: str | Path | None = None):
        self.paths = FormatterPaths.discover(project_root)

    @property
    def specs(self) -> SpecStore:
        return SpecStore(self.paths)

    @property
    def ledger(self) -> VersionLedger:
        return VersionLedger(self.paths)

    @property
    def reviews(self) -> ReviewStore:
        return ReviewStore(self.paths, self.ledger)

    def initialize(self) -> dict[str, str]:
        self.paths.initialize()
        return {"project_dir": str(self.paths.project), "global_dir": str(self.paths.global_dir)}

    @staticmethod
    def _probe_directory(path: Path) -> dict[str, Any]:
        """只读预检目录：不创建缺失目录，仅在已存在目录内做可回收写入探测。"""
        entry: dict[str, Any] = {"path": str(path), "exists": path.is_dir(), "writable": False}
        if entry["exists"]:
            try:
                descriptor, probe_name = tempfile.mkstemp(prefix=".doctor-write-", dir=path)
                os.close(descriptor)
                os.unlink(probe_name)
                entry["writable"] = True
            except OSError as exc:
                entry["error"] = str(exc)
            return entry
        ancestor = path.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if ancestor.is_dir() and os.access(ancestor, os.W_OK):
            entry["writable"] = True
        return entry

    def doctor(self) -> dict[str, Any]:
        dependencies = {}
        for module in ("lxml", "pydantic", "yaml", "PIL", "pymupdf"):
            dependencies[module] = importlib.util.find_spec(module) is not None
        from formatter.compile.pandoc import find_pandoc
        try:
            pandoc_info = find_pandoc()
            pandoc: dict[str, Any] = {"available": True, **pandoc_info.to_dict()}
        except FormatterError as exc:
            pandoc = {"available": False, "error": exc.to_dict()}
        from formatter.escape.sandbox import probe_sandbox
        from formatter.visual import environment_info
        sandbox = probe_sandbox()
        env = environment_info()
        word = self._word_info()
        directories = [self._probe_directory(self.paths.project), self._probe_directory(self.paths.global_dir)]
        return {
            "python": sys.version.split()[0], "platform": platform.platform(),
            "dependencies": dependencies, "directories": directories, "pandoc": pandoc,
            "project_dir": str(self.paths.project), "global_dir": str(self.paths.global_dir),
            "versions": {**env, "pymupdf_version": env["pymupdf"], "pandoc_version": env["pandoc"], **word},
            "word": word, "sandbox": sandbox.__dict__,
            "schema_version": "wp.fmt-response/1", "features": {
                "schema_validation": True, "transactions": True,
                "specs": True, "versions": True, "word_runtime": word["available"],
                "pandoc": pandoc["available"], "extract": True, "visual": True,
                "escape_sandbox": sandbox.sandbox_available,
            },
        }

    @staticmethod
    def _word_info() -> dict[str, Any]:
        if sys.platform != "win32":
            return {"available": False, "version": "", "build": "", "error": "需要 Windows"}
        app = None
        try:
            import win32com.client
            app = win32com.client.DispatchEx("Word.Application")
            app.Visible = False
            app.DisplayAlerts = 0
            return {"available": True, "version": str(app.Version), "build": str(app.Build), "error": ""}
        except Exception as exc:
            return {"available": False, "version": "", "build": "", "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if app is not None:
                try:
                    app.Quit(SaveChanges=0)
                except Exception:
                    pass

    # ---- W3.1 模板提取与确认 ----

    def template_extract(self, template_path: str | Path, use_com: bool = True) -> dict[str, Any]:
        from formatter.extract.package import extract_template
        bundle = extract_template(self.paths, template_path, use_com=use_com)
        return bundle.model_dump(mode="json")

    def template_confirm(self, spec_id: str, decisions: dict[str, Any], confirmed_by: str) -> dict[str, Any]:
        from formatter.extract.package import confirm_template
        if not confirmed_by.strip():
            raise FormatterError("INVALID_INPUT", "confirmed_by 必须非空")
        bundle = confirm_template(self.paths, spec_id, decisions, confirmed_by.strip())
        return bundle.model_dump(mode="json")

    # ---- W3.2 视觉验收 ----

    def visual_verify(self, version_id: str | None = None, docx_path: str | Path | None = None,
                      spec_id: str | None = None, path: str = "B", benchmark: str | None = None) -> dict[str, Any]:
        from formatter.visual.report import find_p0_sample, run_p0_benchmark, run_visual_verify, save_benchmark
        if path not in {"A", "B"}:
            raise FormatterError("INVALID_INPUT", "path 必须为 A 或 B")
        if benchmark is not None and benchmark != "p0":
            raise FormatterError("INVALID_INPUT", "benchmark 仅支持 p0")
        benchmark_paths = self.paths
        spec_sha = None
        if spec_id:
            spec_sha = self._confirmed_spec(spec_id).spec_sha256
        elif benchmark == "p0":
            spec_sha = sha256_bytes(b"wp.fmt-p0-benchmark/1")
            isolated = Path(tempfile.mkdtemp(prefix="wp-formatter-p0-"))
            benchmark_paths = FormatterPaths(isolated / "project", isolated / "global")
        elif version_id:
            node = self.ledger.get_version(version_id)
            if node is not None and node.spec_sha256:
                for record in self.list_specs("all"):
                    candidate = self.specs.get(record["spec_id"])
                    if candidate.format_spec.spec_sha256 == node.spec_sha256:
                        spec_sha = node.spec_sha256
                        break
        if spec_sha is None:
            raise FormatterError("INVALID_INPUT", "visual-verify 需要 spec_id")
        if benchmark:
            if docx_path is None:
                if version_id is not None:
                    docx_path = self._document_path(version_id)
                else:
                    docx_path = find_p0_sample()
                    if docx_path is None:
                        raise FormatterError("INVALID_INPUT", "P0 基准需要 --docx 或可用的 P0 样本")
            result = run_p0_benchmark(benchmark_paths, docx_path, spec_sha, verbose=False)
            result["benchmark_path"] = str(save_benchmark(benchmark_paths, result))
            return result
        target = self._document_path(version_id, docx_path)
        report = run_visual_verify(self.paths, target, spec_sha, path=path)
        report_path = self.paths.project / "visual" / f"{report.capture_id}.json"
        atomic_write_json(report_path, report.model_dump(mode="json"))
        return {**report.model_dump(mode="json"), "report_path": str(report_path)}

    # ---- W3.3 L3 申请与状态 ----

    def _escape_config(self) -> dict[str, Any]:
        for scope in ("project", "global"):
            value = self.paths.read_config(scope).get("escape", {})
            if isinstance(value, dict) and "enabled" in value:
                return value
        return {"enabled": False}

    def escape_request(self, request_id: str, declarative_attempt: str, script_source: str,
                       plan_hash: str, before_sha256: str) -> dict[str, Any]:
        from formatter.escape.ast_guard import compute_script_sha256, validate_escape_script
        from formatter.escape.request import EscapeRequest
        config = self._escape_config()
        if config.get("enabled") is not True:
            raise FormatterError("ESCAPE_DISABLED", "L3 出厂关闭，需运维在 config.toml 显式设置 escape.enabled=true")
        guard = validate_escape_script(script_source)
        if guard.violations:
            raise FormatterError("ESCAPE_AST_VIOLATION", "L3 脚本静态白名单校验失败", details={"violations": guard.violations})
        if not request_id or not all(char.isascii() and (char.isalnum() or char in "-_") for char in request_id):
            raise FormatterError("INVALID_INPUT", "request_id 仅允许 ASCII 字母、数字、下划线与连字符")
        request = EscapeRequest(request_id=request_id, declarative_attempt=declarative_attempt,
                                script_source=script_source, script_sha256=compute_script_sha256(script_source),
                                plan_hash=plan_hash, before_sha256=before_sha256)
        target = self.paths.project / "escape" / "requests" / f"{request_id}.json"
        if target.exists():
            raise FormatterError("INVALID_INPUT", "request_id 已存在", details={"request_id": request_id})
        atomic_write_json(target, request.model_dump(mode="json"))
        return request.model_dump(mode="json")

    def escape_status(self, request_id: str) -> dict[str, Any]:
        if not request_id or not all(char.isascii() and (char.isalnum() or char in "-_") for char in request_id):
            raise FormatterError("INVALID_INPUT", "request_id 仅允许 ASCII 字母、数字、下划线与连字符")
        target = self.paths.project / "escape" / "requests" / f"{request_id}.json"
        if not target.is_file():
            raise FormatterError("INVALID_INPUT", "L3 申请不存在", details={"request_id": request_id})
        from formatter.escape.request import EscapeRequest
        request = EscapeRequest.model_validate(read_json(target))
        return request.model_dump(mode="json")

    def release_preflight(self, action: str = "upgrade") -> dict[str, Any]:
        """升级/回滚前的只读对象库门禁；不迁移、不删除、不改 head。"""
        if action not in {"upgrade", "rollback"}:
            raise FormatterError("INVALID_INPUT", "action 必须为 upgrade 或 rollback")
        ledger = self.ledger
        ledger.verify_integrity()
        nodes = ledger.list_versions()
        objects = []
        for node in nodes:
            path = ledger.objects.object_path(node.base_sha256)
            actual = sha256_file(path) if path.is_file() else None
            if actual != node.base_sha256:
                raise FormatterError("SEALED_BYTES", "版本只读对象预检失败", details={"version_id": node.version_id})
            objects.append({"version_id": node.version_id, "sha256": actual})
        head = ledger.refs.get_head()
        return {"action": action, "ok": True, "versions": len(nodes), "objects": objects,
                "head": head.version_id if head else None, "mutations": 0}

    def transaction(self) -> TransactionManager:
        """写用例入口；W2/W3 事务型用例在此扩展。"""
        return TransactionManager(self.paths)

    def recover_transactions(self) -> dict[str, int]:
        return self.transaction().recover_transactions()

    # ---- 规范包（SpecStore） ----

    def list_specs(self, scope: str = "all") -> list[dict]:
        return self.specs.list(scope)

    def get_spec(self, spec_id: str) -> dict:
        bundle = self.specs.get(spec_id)
        return bundle.model_dump(mode="json")

    def validate_spec(self, spec_id: str) -> dict:
        bundle = self.specs.get(spec_id)
        package = None
        scope_found = None
        for scope in ("project", "global"):
            root = self.paths.project if scope == "project" else self.paths.global_dir
            candidate = root / "specs" / spec_id
            if candidate.exists() or candidate.is_symlink():
                package, scope_found = candidate, scope
                break
        if package is None:
            raise FormatterError("INVALID_INPUT", f"未找到规范: {spec_id}", details={"spec_id": spec_id})
        return {
            "spec_id": spec_id,
            "scope": scope_found,
            "valid": True,
            "spec_sha256": bundle.format_spec.spec_sha256,
            "package_sha256": sha256_file(package / "manifest.json"),
        }

    def publish_spec(self, spec_bundle: Any, scope: str = "project") -> dict:
        try:
            target = self.specs.publish(spec_bundle, scope=scope)
        except (ValidationError, ValueError, TypeError) as exc:
            raise FormatterError("INVALID_INPUT", f"规范包无效: {exc}") from exc
        payload = read_json(target / "format_spec.json")
        return {
            "spec_id": payload.get("spec_id"),
            "scope": scope,
            "path": str(target),
            "spec_sha256": payload.get("spec_sha256"),
        }

    def import_spec(self, src_dir: str | Path, scope: str = "project") -> dict:
        try:
            target = self.specs.import_bundle(src_dir, scope=scope)
        except (ValidationError, ValueError, TypeError) as exc:
            raise FormatterError("INVALID_INPUT", f"规范包无效: {exc}") from exc
        payload = read_json(target / "format_spec.json")
        return {
            "spec_id": payload.get("spec_id"),
            "scope": scope,
            "path": str(target),
            "spec_sha256": payload.get("spec_sha256"),
        }

    def export_spec(self, spec_id: str, dest_dir: str | Path) -> dict:
        destination = self.specs.export_bundle(spec_id, dest_dir)
        return {"spec_id": spec_id, "path": str(destination)}

    # ---- 版本账本（VersionLedger / ReviewStore） ----

    def list_versions(self) -> dict[str, Any]:
        ledger = self.ledger
        nodes = ledger.list_versions()
        head = ledger.refs.get_head()
        return {
            "head": head.version_id if head is not None else None,
            "versions": [node.model_dump(mode="json") for node in nodes],
        }

    def show_version(self, version_id: str) -> dict[str, Any]:
        ledger = self.ledger
        ledger.verify_integrity()
        node = ledger.get_version(version_id)
        stored = ledger.objects.object_path(node.base_sha256)
        if not stored.is_file() or sha256_file(stored) != node.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "版本对应封存对象缺失或哈希不符",
                details={"version_id": node.version_id, "sha256": node.base_sha256},
            )
        view = ledger.version_dir(node.version_id) / "base.docx"
        if not view.is_file() or sha256_file(view) != node.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "版本只读视图缺失或哈希不符",
                details={"version_id": node.version_id, "sha256": node.base_sha256},
            )
        return node.model_dump(mode="json")

    def _run_version_transaction(self, kind: str, payload: bytes, inputs: dict[str, Any]) -> str:
        manager = self.transaction()
        receipt = manager.run(kind=kind, inputs=inputs, payload=payload)
        if receipt is None:
            raise FormatterError("AUDIT_WRITE_FAILED", "版本事务提交失败", details={"kind": kind})
        return receipt.txn_id

    def create_initial_version(
        self,
        staging_docx: str | Path,
        reason: str = "bootstrap",
        spec_sha256: str | None = None,
        resolved_review_items: list[str] | None = None,
    ) -> dict[str, Any]:
        ledger = self.ledger
        staging_path = Path(staging_docx)
        if not staging_path.is_file():
            raise FormatterError(
                "INVALID_INPUT", f"staging 文件不存在: {staging_path}", details={"path": str(staging_path)}
            )
        ledger.verify_integrity()
        if ledger._chain.verify_integrity() != 0 or ledger.refs.get_head() is not None or ledger._version_dirs():
            raise FormatterError("INVALID_INPUT", "初始版本已存在，应使用 fork_version")
        payload = staging_path.read_bytes()
        txn_id = self._run_version_transaction(
            "version_init", payload, {"staging_sha256": sha256_bytes(payload)}
        )
        node = ledger.create_initial_version(
            staging_docx, reason=reason, spec_sha256=spec_sha256,
            resolved_review_items=resolved_review_items, txn_id=txn_id,
        )
        return node.model_dump(mode="json")

    def fork_version(
        self,
        parent_version_id: str,
        staging_docx: str | Path | None = None,
        reason: str = "fix",
        resolved_review_items: list[str] | None = None,
        spec_sha256: str | None = None,
    ) -> dict[str, Any]:
        ledger = self.ledger
        ledger.verify_integrity()
        parent = ledger.get_version(parent_version_id)
        if staging_docx is None:
            if reason != "resolution_only":
                raise FormatterError(
                    "INVALID_INPUT",
                    "fork 需要 staging_docx，除 resolution_only 外",
                    details={"parent_version_id": parent.version_id, "reason": reason},
                )
            stored = ledger.objects.object_path(parent.base_sha256)
            if not stored.is_file() or sha256_file(stored) != parent.base_sha256:
                raise FormatterError(
                    "SEALED_BYTES",
                    "版本对应封存对象缺失或哈希不符",
                    details={"version_id": parent.version_id, "sha256": parent.base_sha256},
                )
            payload = stored.read_bytes()
        else:
            staging_path = Path(staging_docx)
            if not staging_path.is_file():
                raise FormatterError("INVALID_INPUT", f"staging 文件不存在: {staging_path}")
            payload = staging_path.read_bytes()
            if reason == "resolution_only" and sha256_bytes(payload) != parent.base_sha256:
                raise FormatterError(
                    "INVALID_INPUT",
                    "resolution_only 版本不得改变文档字节",
                    details={
                        "parent_sha256": parent.base_sha256,
                        "staging_sha256": sha256_bytes(payload),
                    },
                )
        txn_id = self._run_version_transaction(
            "version_fork",
            payload,
            {
                "parent_version_id": parent.version_id,
                "staging_sha256": sha256_bytes(payload),
            },
        )
        node = ledger.fork_version(
            parent_version_id, staging_docx=staging_docx, reason=reason,
            resolved_review_items=resolved_review_items, spec_sha256=spec_sha256,
            txn_id=txn_id,
        )
        return node.model_dump(mode="json")

    def restore_version(self, target_version_id: str) -> dict[str, Any]:
        ledger = self.ledger
        ledger.verify_integrity()
        target = ledger.get_version(target_version_id)
        stored = ledger.objects.object_path(target.base_sha256)
        if not stored.is_file() or sha256_file(stored) != target.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "版本对应封存对象缺失或哈希不符",
                details={"version_id": target.version_id, "sha256": target.base_sha256},
            )
        payload = stored.read_bytes()
        txn_id = self._run_version_transaction(
            "version_restore",
            payload,
            {"target_version_id": target.version_id, "staging_sha256": sha256_bytes(payload)},
        )
        node = ledger.restore_version(target_version_id, txn_id=txn_id)
        return node.model_dump(mode="json")

    def mount_review(
        self,
        base_version_id: str,
        review_docx_path: str | Path,
        ledger_fp: str,
        intake_status: str = "clean",
        review_id: str | None = None,
    ) -> dict[str, Any]:
        record = self.reviews.mount_review(
            base_version_id, review_docx_path, ledger_fp,
            intake_status=intake_status, review_id=review_id,
        )
        return record.model_dump(mode="json")

    def list_reviews(self, base_version_id: str | None = None) -> list[dict[str, Any]]:
        return [record.model_dump(mode="json") for record in self.reviews.list_mounts(base_version_id)]

    # ---- 文档用例：只读检查、审批计划与 Copy-on-Write 修复 ----

    def _spec_bundle(self, spec_id: str | None):
        return self.specs.get(spec_id) if spec_id else None

    def _document_path(self, version_id: str | None = None, docx_path: str | Path | None = None) -> Path:
        if docx_path is not None:
            path = Path(docx_path).expanduser().resolve()
            if not path.is_file():
                raise FormatterError("INVALID_INPUT", "DOCX 不存在", details={"path": str(path)})
            return path
        if version_id is None:
            head = self.ledger.refs.get_head()
            if head is None:
                raise FormatterError("INVALID_INPUT", "没有可用版本，请先 bootstrap")
            version_id = head.version_id
        node = self.ledger.get_version(version_id)
        path = self.ledger.version_dir(node.version_id) / "base.docx"
        if not path.is_file() or sha256_file(path) != node.base_sha256:
            raise FormatterError("SEALED_BYTES", "版本封存字节缺失或哈希不符", details={"version_id": node.version_id})
        return path

    def _confirmed_spec(self, spec_id: str | None, bundle=None):
        from formatter.schema.spec import FormatSpecV2, SpecBundle
        if bundle is None:
            bundle = self._spec_bundle(spec_id)
        if isinstance(bundle, SpecBundle):
            spec = bundle.format_spec
        elif isinstance(bundle, FormatSpecV2):
            spec = bundle
        elif isinstance(bundle, dict) and isinstance(bundle.get("format_spec"), dict):
            spec = FormatSpecV2.model_validate(bundle["format_spec"])
        else:
            raise FormatterError("INVALID_INPUT", "fix 需要 spec_id")
        require_confirmed_spec(spec)
        return spec

    def bootstrap(self, source_path: str | Path, spec_id: str | None = None,
                  run_word_session: bool = True) -> dict[str, Any]:
        source = Path(source_path).expanduser().resolve()
        suffix = source.suffix.lower()
        if suffix not in {".md", ".docx"}:
            raise FormatterError("INVALID_INPUT", "bootstrap 仅支持 .md 与 .docx", details={"path": str(source)})
        bundle = self._spec_bundle(spec_id)
        if suffix == ".md" and bundle is None:
            raise FormatterError("INVALID_INPUT", "Markdown bootstrap 需要 spec_id")
        result = (bootstrap_from_md if suffix == ".md" else bootstrap_from_docx)(
            self.paths, source, bundle, run_word_session=run_word_session,
        )
        return result.to_dict()

    def inspect(self, version_id: str | None = None, docx_path: str | Path | None = None) -> dict[str, Any]:
        result = inspect_document(self._document_path(version_id, docx_path))
        if version_id is not None:
            result["version_id"] = version_id
        return result

    def lint(self, version_id: str | None = None, spec_id: str | None = None) -> dict[str, Any]:
        path = self._document_path(version_id)
        bundle = self._spec_bundle(spec_id)
        if bundle is None:
            node = self.ledger.get_version(version_id) if version_id else self.ledger.refs.get_head()
            if node is None or not node.spec_sha256:
                raise FormatterError("INVALID_INPUT", "lint 需要 spec_id 或带规范的版本")
            for record in self.list_specs("all"):
                candidate = self.specs.get(record["spec_id"])
                if candidate.format_spec.spec_sha256 == node.spec_sha256:
                    return lint_document(path, candidate.format_spec)
            raise FormatterError("INVALID_INPUT", "版本关联的规范包不存在")
        spec = self._confirmed_spec(spec_id, bundle)
        return lint_document(path, spec)

    def _current_plan(self, path: Path, spec) -> dict[str, Any]:
        from formatter.compile.ops import compile_fix_plan
        lint = lint_document(path, spec)
        before = lint["docx_sha256"]
        all_ops, owners = compile_engine_operations(spec, before_sha256=before, mode="docx")
        bad_rules = {item.get("rule_id") for item in lint["findings"]}
        repair_op_ids = {f"rule-{index:04d}" for index, rule in enumerate(spec.rules)
                         if rule.rule_id in bad_rules}
        operations = [op for op in all_ops.operations if op.op_id in repair_op_ids]
        # 纯 paraId 修复同样需要生成可审批计划。
        if not operations and any(item["code"].startswith("PARA_ID") for item in lint["findings"]):
            from formatter.compile.ops import FixOperation
            operations = [FixOperation(op_id="seed-para-ids", phase="S0a", kind="preflight", target="document",
                                       owner="s0_s7_engine", params={"ensure_para_ids": True})]
        plan = compile_fix_plan(operations, before_sha256=before, spec_sha256=spec.spec_sha256, owner_map=owners)
        return {**lint, "plan": plan.model_dump(mode="json"), "plan_hash": plan.plan_hash,
                "before_sha256": before, "operation_count": len(operations),
                "phases": list(dict.fromkeys(op.phase for op in plan.operations))}

    def fix_preview(self, version_id: str | None = None, spec_id: str | None = None) -> dict[str, Any]:
        path = self._document_path(version_id)
        spec = self._confirmed_spec(spec_id)
        return self._current_plan(path, spec)

    def _committed_fix(self, plan_hash: str, inputs: dict[str, Any] | None = None):
        root = self.paths.project / "transactions"
        if not root.is_dir():
            return None
        for receipt_path in sorted(root.glob("*/receipt.json")):
            try:
                receipt = read_json(receipt_path)
            except (OSError, ValueError):
                continue
            outputs = receipt.get("outputs", {})
            if outputs.get("plan_hash") != plan_hash or not outputs.get("version_id"):
                continue
            if inputs is not None:
                receipt_inputs = receipt.get("inputs") or {}
                if (
                    receipt_inputs.get("version_id") != inputs.get("version_id")
                    or receipt_inputs.get("before_sha256") != inputs.get("before_sha256")
                    or receipt_inputs.get("spec_sha256") != inputs.get("spec_sha256")
                ):
                    continue
            version = self.show_version(outputs["version_id"])
            return {"version": version, "metrics": outputs.get("metrics", {}), "idempotent": True}
        return None

    def fix_apply(self, plan_hash: str, approve_hash: str, version_id: str | None = None,
                  spec_id: str | None = None, run_word_session: bool = True) -> dict[str, Any]:
        if not isinstance(approve_hash, str) or approve_hash != plan_hash:
            raise FormatterError("APPROVAL_HASH_MISMATCH", "approve_hash 必须与 plan_hash 逐字一致",
                                 details={"plan_hash": plan_hash, "approve_hash": approve_hash})
        path = self._document_path(version_id)
        spec = self._confirmed_spec(spec_id)
        parent = version_id or self.ledger.refs.get_head().version_id
        committed = self._committed_fix(plan_hash, {
            "version_id": parent,
            "before_sha256": sha256_file(path),
            "spec_sha256": spec.spec_sha256,
        })
        if committed is not None:
            return committed
        preview = self._current_plan(path, spec)
        if preview["plan_hash"] != plan_hash or preview["before_sha256"] != preview["docx_sha256"]:
            raise FormatterError("STALE_SNAPSHOT", "计划对应的快照已变化，请重新生成 fix-preview",
                                 details={"expected_plan_hash": plan_hash, "current_plan_hash": preview["plan_hash"],
                                          "before_sha256": preview["before_sha256"], "current_sha256": preview["docx_sha256"]})
        from formatter.bootstrap import _finish_transaction, _transaction
        from formatter.compile.ops import FixPlanV2
        from formatter.engines.standalone_com import SingleSessionExecutor
        from formatter.engines.standalone_xml import ensure_para_ids, run_s7_postfill
        plan = FixPlanV2.model_validate(preview["plan"])
        before = path.read_bytes()
        txn_inputs = {"parent_version_id": parent, "version_id": parent, "plan_hash": plan_hash,
                      "before_sha256": preview["before_sha256"], "spec_sha256": spec.spec_sha256}
        with _transaction(self.paths, kind="fix_apply", inputs=txn_inputs, payload=before) as (manager, staging, txn_id):
            atomic_write_bytes(staging / "input.docx", before)
            if run_word_session:
                executor = SingleSessionExecutor(lease_path=self.paths.global_dir / "runtime/locks/fix-lease.jsonl")
                metrics = executor.execute(staging / "input.docx", plan, output_path=staging / "base.docx",
                                           staging_dir=staging / "engine").model_dump(mode="json")
            else:
                from formatter.engines.standalone_xml import run_s0a_preflight
                seeded = ensure_para_ids(staging / "input.docx")
                atomic_write_bytes(staging / "base.docx", (staging / "input.docx").read_bytes())
                run_s7_postfill(staging / "base.docx", [])
                metrics = {"open_count": 0, "close_count": 0, "para_id_seeded": seeded,
                           "paragraph_count": run_s0a_preflight(staging / "base.docx").paragraph_count,
                           "applied_phases": ["S0a", "S7"]}
            if sha256_file(path) != preview["before_sha256"]:
                raise FormatterError("STALE_SNAPSHOT", "源版本在修复期间被修改")
            result = lint_document(staging / "base.docx", spec)
            if not result["valid"]:
                raise FormatterError("INVALID_INPUT", "修复结果仍未通过规范复验", details={"findings": result["findings"]})
            digest = sha256_file(staging / "base.docx")
            _finish_transaction(manager, staging, plan, txn_id, {"entry": "docx", "base_sha256": digest})
            node = self.ledger.fork_version(parent, staging_docx=staging / "base.docx", reason="fix",
                                            spec_sha256=spec.spec_sha256, txn_id=txn_id)
            atomic_write_json(manager.transaction_dir / "receipt.json", {
                **read_json(manager.transaction_dir / "receipt.json"),
                "inputs": txn_inputs,
                "outputs": {"entry": "docx", "base_sha256": node.base_sha256, "plan_hash": plan_hash,
                            "version_id": node.version_id, "metrics": metrics},
            })
        return {"version": node.model_dump(mode="json"), "metrics": metrics, "idempotent": False}

    def verify(self, version_id: str | None = None, spec_id: str | None = None) -> dict[str, Any]:
        path = self._document_path(version_id)
        node = self.ledger.get_version(version_id) if version_id else self.ledger.refs.get_head()
        if node is not None and sha256_file(path) != node.base_sha256:
            raise FormatterError("SEALED_BYTES", "版本封存字节不符")
        bundle = self._spec_bundle(spec_id)
        if bundle is None:
            result = {"valid": True, "findings": [], "para_ids_valid": True, "ooxml_valid": True,
                      "confirmation_status": "unknown", "docx_sha256": sha256_file(path)}
        else:
            result = lint_document(path, self._confirmed_spec(spec_id, bundle))
            result["para_ids_valid"] = not any(item["code"].startswith("PARA_ID") for item in result["findings"])
            result["ooxml_valid"] = True
        return {"pass": result["valid"], **result}

    def review_attach(self, version_id: str, review_docx_path: str | Path,
                      review_id: str | None = None) -> dict[str, Any]:
        from formatter.reviews.intake import attach_review
        record = attach_review(self.ledger, self.reviews, version_id, review_docx_path)
        if review_id is not None and review_id != record.review_id:
            raise FormatterError("INVALID_INPUT", "review_id 与挂载记录不一致")
        return record.model_dump(mode="json")

    def review_extract(self, version_id: str, review_id: str | None = None,
                       review_docx_path: str | Path | None = None) -> dict[str, Any]:
        from formatter.reviews.intake import extract_review_items
        base = self._document_path(version_id)
        if review_docx_path is not None:
            source = Path(review_docx_path).expanduser().resolve()
            items = extract_review_items(base, source, review_id=review_id)
        else:
            mounts = self.reviews.list_mounts(version_id)
            mounts = [item for item in mounts if review_id is None or item.review_id == review_id]
            if not mounts:
                raise FormatterError("INVALID_INPUT", "未找到已挂载审阅副本")
            items = [item for mount in mounts for item in extract_review_items(
                base, self.paths.project / mount.path, review_id=mount.review_id)]
        return {"version_id": version_id, "items": [item.model_dump(mode="json") for item in items]}

    def review_resolve(self, version_id: str, decisions: list[dict[str, Any]] | str | Path,
                       decided_by: str = "x-dc") -> dict[str, Any]:
        from formatter.reviews.resolve import ResolutionDecision, resolve_reviews
        if isinstance(decisions, (str, Path)):
            decisions = json.loads(Path(decisions).read_text(encoding="utf-8"))
        if not isinstance(decisions, list):
            raise FormatterError("INVALID_INPUT", "decisions 必须为裁决列表或 JSON 文件")
        normalized = []
        for item in decisions:
            payload = dict(item)
            payload.setdefault("decided_by", decided_by)
            normalized.append(ResolutionDecision.model_validate(payload))
        return resolve_reviews(self.ledger, self.reviews, version_id, normalized).model_dump(mode="json")

    @staticmethod
    def envelope(request_id: str, data: dict | list | None = None, *, status: str = "ok", error: dict | None = None) -> dict:
        return ResponseEnvelope(request_id=request_id, status=status, data=data, error=error).model_dump(mode="json")
