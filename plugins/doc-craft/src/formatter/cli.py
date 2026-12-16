"""Formatter CLI：独立 doctor/schema/spec/version 命令与旧子命令延迟兼容。"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

from formatter.errors import FormatterError
from formatter.service import FormatterService

_NEW_COMMANDS = {
    "doctor", "init", "schema-list", "schema-validate", "recover",
    "spec-list", "spec-get", "spec-export",
    "version-list", "version-show", "version-fork", "version-restore",
    "bootstrap", "inspect", "lint", "fix-preview", "fix-apply", "verify",
    "review-attach", "review-extract", "review-resolve",
    "template-extract", "template-confirm", "visual-verify", "escape-request", "escape-status",
}


def _configure_independent_command(command: argparse.ArgumentParser, name: str) -> None:
    command.add_argument("--json", action="store_true", default=True)
    command.add_argument("--project-root", type=Path)
    if name == "bootstrap":
        command.add_argument("source_path", type=Path)
        command.add_argument("--spec-id")
        command.add_argument("--no-word", action="store_true")
    elif name in {"inspect", "lint", "fix-preview", "verify", "review-extract", "review-resolve"}:
        command.add_argument("--version-id")
        command.add_argument("--spec-id")
        if name == "inspect":
            command.add_argument("--docx", dest="docx_path", type=Path)
        if name == "review-extract":
            command.add_argument("--review-id")
            command.add_argument("--review-docx", dest="review_docx_path", type=Path)
        if name == "review-resolve":
            command.add_argument("--decisions", required=True, help="裁决 JSON 文件")
            command.add_argument("--decided-by", default="x-dc")
    elif name == "fix-apply":
        command.add_argument("plan_hash")
        command.add_argument("approve_hash")
        command.add_argument("--version-id")
        command.add_argument("--spec-id")
        command.add_argument("--no-word", action="store_true")
    elif name == "review-attach":
        command.add_argument("version_id")
        command.add_argument("review_docx_path", type=Path)
        command.add_argument("--review-id")
    elif name == "template-extract":
        command.add_argument("template_path", type=Path)
        command.add_argument("--no-com", action="store_true")
    elif name == "template-confirm":
        command.add_argument("spec_id")
        command.add_argument("--decisions", required=True, help="决策 JSON 文件或 JSON 对象")
        command.add_argument("--confirmed-by", required=True)
    elif name == "visual-verify":
        command.add_argument("--version-id")
        command.add_argument("--docx", dest="docx_path", type=Path)
        command.add_argument("--spec-id")
        command.add_argument("--path", choices=("A", "B"), default="B")
        command.add_argument("--benchmark", choices=("p0",))
    elif name == "escape-request":
        command.add_argument("request_id")
        command.add_argument("--declarative-attempt", required=True)
        command.add_argument("--script", type=Path, required=True)
        command.add_argument("--plan-hash", required=True)
        command.add_argument("--before-sha256", required=True)
    elif name == "escape-status":
        command.add_argument("request_id")
    elif name == "schema-validate":
        command.add_argument("spec_id")
    elif name == "spec-list":
        command.add_argument("--scope", choices=("all", "project", "global"), default="all")
    elif name == "spec-get":
        command.add_argument("spec_id")
    elif name == "spec-export":
        command.add_argument("spec_id")
        command.add_argument("--dest", "--dest-dir", "--output", "--out",
                             dest="dest", type=Path, required=True)
    elif name in {"version-show", "version-restore"}:
        command.add_argument("version_id")
    elif name == "version-fork":
        command.add_argument("parent_version_id")
        command.add_argument("--staging", "--staging-docx", "--docx",
                             dest="staging_docx", type=Path)
        command.add_argument("--reason", default="fix")
        command.add_argument("--resolved-review-item", action="append", default=[])
        command.add_argument("--spec-sha256", dest="spec_sha256")


def build_parser() -> argparse.ArgumentParser:
    # 旧命令参数表保持原样，且只在需要旧命令时加载旧模块。
    from formatter._legacy_cli import build_parser as legacy_build_parser
    parser = legacy_build_parser()
    for name in sorted(_NEW_COMMANDS):
        _configure_independent_command(parser.add_parser(name), name)
    return parser


def _independent_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="wp-formatter 独立 JSON CLI")
    parser.add_argument("--json", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in sorted(_NEW_COMMANDS):
        _configure_independent_command(commands.add_parser(name), name)
    return parser


def _run_independent(args: argparse.Namespace) -> int:
    service = FormatterService(args.project_root)
    try:
        if args.command == "doctor":
            data = service.doctor()
        elif args.command == "init":
            data = service.initialize()
        elif args.command in {"schema-list", "spec-list"}:
            scope = getattr(args, "scope", "all")
            data = {"specs": service.list_specs(scope)}
        elif args.command == "schema-validate":
            data = service.validate_spec(args.spec_id)
        elif args.command == "spec-get":
            data = service.get_spec(args.spec_id)
        elif args.command == "spec-export":
            data = service.export_spec(args.spec_id, args.dest)
        elif args.command == "version-list":
            data = service.list_versions()
        elif args.command == "version-show":
            data = service.show_version(args.version_id)
        elif args.command == "version-fork":
            data = service.fork_version(
                args.parent_version_id,
                staging_docx=args.staging_docx,
                reason=args.reason,
                resolved_review_items=args.resolved_review_item,
                spec_sha256=args.spec_sha256,
            )
        elif args.command == "version-restore":
            data = service.restore_version(args.version_id)
        elif args.command == "bootstrap":
            data = service.bootstrap(args.source_path, args.spec_id, run_word_session=not args.no_word)
        elif args.command == "inspect":
            data = service.inspect(args.version_id, args.docx_path)
        elif args.command == "lint":
            data = service.lint(args.version_id, args.spec_id)
        elif args.command == "fix-preview":
            data = service.fix_preview(args.version_id, args.spec_id)
        elif args.command == "fix-apply":
            data = service.fix_apply(args.plan_hash, args.approve_hash, args.version_id,
                                    args.spec_id, run_word_session=not args.no_word)
        elif args.command == "verify":
            data = service.verify(args.version_id, args.spec_id)
        elif args.command == "review-attach":
            data = service.review_attach(args.version_id, args.review_docx_path, args.review_id)
        elif args.command == "review-extract":
            data = service.review_extract(args.version_id, args.review_id, args.review_docx_path)
        elif args.command == "review-resolve":
            data = service.review_resolve(args.version_id, args.decisions, args.decided_by)
        elif args.command == "template-extract":
            data = service.template_extract(args.template_path, use_com=not args.no_com)
        elif args.command == "template-confirm":
            decisions = json.loads(args.decisions)
            if not isinstance(decisions, dict):
                raise FormatterError("INVALID_INPUT", "decisions 必须为 JSON 对象")
            data = service.template_confirm(args.spec_id, decisions, args.confirmed_by)
        elif args.command == "visual-verify":
            data = service.visual_verify(args.version_id, args.docx_path, args.spec_id, args.path, args.benchmark)
        elif args.command == "escape-request":
            data = service.escape_request(args.request_id, args.declarative_attempt,
                                          args.script.read_text(encoding="utf-8"), args.plan_hash, args.before_sha256)
        elif args.command == "escape-status":
            data = service.escape_status(args.request_id)
        else:
            data = service.recover_transactions()
        payload = service.envelope(f"req_{uuid.uuid4().hex}", data)
        code = 0
    except FormatterError as exc:
        payload = service.envelope(f"req_{uuid.uuid4().hex}", status="error", error=exc.to_dict())
        code = exc.exit_code
    except Exception as exc:
        error = FormatterError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")
        payload = service.envelope(f"req_{uuid.uuid4().hex}", status="error", error=error.to_dict())
        code = error.exit_code
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = next((item for item in argv if not item.startswith("-")), "")
    if command in _NEW_COMMANDS:
        return _run_independent(_independent_parser().parse_args(argv))
    # 兼容旧 CLI 的一次性参数与输出契约。
    from formatter._legacy_cli import main as legacy_main
    return legacy_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
