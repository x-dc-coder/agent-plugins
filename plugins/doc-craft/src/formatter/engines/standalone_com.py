"""Standalone single-session COM engine for phases S0b-S6. Zero legacy imports."""
from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any, Iterable, Mapping

from pydantic import BaseModel, ConfigDict

from formatter.compile.ops import FixOperation, FixPlanV2, PHASE_REGISTRY
from formatter.errors import FormatterError
from formatter.engines.standalone_xml import (
    apply_style_definitions,
    ensure_para_ids,
    run_s0a_preflight,
    run_s7_postfill,
)
from formatter.io.fs import atomic_write_bytes, sha256_file
from formatter.runtime.word import IsolatedWordRuntime, save_as_staging

WD_ALIGN_PARAGRAPH = {
    "left": 0,
    "center": 1,
    "right": 2,
    "justify": 3,
    "both": 3,
    "distribute": 4,
}
WD_ORIENTATION = {"portrait": 0, "landscape": 1}
WD_SECTION_START = {
    "continuous": 0,
    "new_column": 1,
    "new_page": 2,
    "even_page": 3,
    "odd_page": 4,
}
WD_SECTION_CONTINUOUS = 0
WD_HEADER_FOOTER_PRIMARY = 1
WD_FIELD_PAGE = 33
WD_LINE_SPACE_MULTIPLE = 5
WD_LINE_SPACE_EXACTLY = 4


class ExecutionMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open_count: int
    close_count: int
    converted: bool
    para_id_seeded: int
    output_path: str
    output_sha256: str
    staging_s0b_path: str | None = None
    staging_s6_path: str | None = None
    applied_phases: list[str] = []
    postfill_applied: int = 0

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _normalize_ops(ops: FixPlanV2 | Iterable[FixOperation | Mapping[str, Any]]) -> list[FixOperation]:
    if isinstance(ops, FixPlanV2):
        source: Iterable[FixOperation | Mapping[str, Any]] = ops.operations
    else:
        source = ops
    result: list[FixOperation] = []
    try:
        for item in source:
            result.append(
                item if isinstance(item, FixOperation) else FixOperation.model_validate(item)
            )
    except FormatterError:
        raise
    except Exception as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"操作校验失败: {exc}",
            details={"cause": f"{type(exc).__name__}: {exc}"},
        ) from exc
    result.sort(key=lambda op: (PHASE_REGISTRY[op.phase].order, op.op_id))
    return result


def _sections(doc: Any, target: str) -> list[Any]:
    sections = list(doc.Sections)
    text = target.strip().lower()
    for prefix in ("section:", "s:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    if text.isdigit():
        index = int(text)
        if 1 <= index <= len(sections):
            return [sections[index - 1]]
        return []
    return sections


def _paragraphs(doc: Any, op: FixOperation) -> list[Any]:
    text = op.target.strip()
    lowered = text.lower()
    params = op.params
    if params.get("paragraph_index") is not None:
        lowered = str(params["paragraph_index"])
    for prefix in ("paragraph:", "para:", "p:"):
        if lowered.startswith(prefix):
            lowered = lowered[len(prefix):]
            break
    paragraphs = list(doc.Paragraphs)
    if lowered in {"", "*", "all", "document"}:
        return paragraphs
    if lowered.isdigit():
        index = int(lowered)
        if 1 <= index <= len(paragraphs):
            return [paragraphs[index - 1]]
        return []
    if lowered.startswith("style:"):
        style_name = text.split(":", 1)[1].strip().lower()
        return [
            p
            for p in paragraphs
            if str(getattr(p.Style, "NameLocal", "")).lower() == style_name
            or str(getattr(p.Style, "Name", "")).lower() == style_name
        ]
    if lowered.startswith("text:"):
        needle = text.split(":", 1)[1]
        return [p for p in paragraphs if needle in str(p.Range.Text)]
    return [p for p in paragraphs if str(p.Range.Text).strip() == text]


def _apply_paragraph_format(doc: Any, op: FixOperation) -> None:
    params = op.params
    for paragraph in _paragraphs(doc, op):
        fmt = paragraph.Format
        alignment = params.get("alignment") or params.get("jc")
        if isinstance(alignment, str) and alignment.lower() in WD_ALIGN_PARAGRAPH:
            fmt.Alignment = WD_ALIGN_PARAGRAPH[alignment.lower()]
        line_spacing_multiple = params.get("line_spacing_multiple") or params.get("line_spacing")
        line_spacing_pt = params.get("line_spacing_pt")
        if line_spacing_multiple is not None:
            fmt.LineSpacingRule = WD_LINE_SPACE_MULTIPLE
            fmt.LineSpacing = float(line_spacing_multiple) * 12.0
        elif line_spacing_pt is not None:
            fmt.LineSpacingRule = WD_LINE_SPACE_EXACTLY
            fmt.LineSpacing = float(line_spacing_pt)
        for para_key, word_attr in (
            ("space_before_pt", "SpaceBefore"),
            ("space_after_pt", "SpaceAfter"),
            ("first_line_indent_pt", "FirstLineIndent"),
            ("left_indent_pt", "LeftIndent"),
            ("right_indent_pt", "RightIndent"),
        ):
            if params.get(para_key) is not None:
                setattr(fmt, word_attr, float(params[para_key]))
        keep_next = params.get("keep_next")
        if keep_next is not None:
            fmt.KeepWithNext = bool(keep_next)
        keep_together = params.get("keep_together")
        if keep_together is not None:
            fmt.KeepTogether = bool(keep_together)


def _apply_run_format(doc: Any, op: FixOperation) -> None:
    params = op.params
    font = params.get("font") or params.get("ascii") or params.get("latin")
    east_asia = params.get("eastAsia") or params.get("east_asia")
    size_pt = params.get("size_pt") or params.get("font_size_pt") or params.get("size")
    for paragraph in _paragraphs(doc, op):
        rng = paragraph.Range
        if isinstance(font, str) and font.strip():
            rng.Font.Name = font.strip()
        if isinstance(east_asia, str) and east_asia.strip():
            try:
                rng.Font.NameFarEast = east_asia.strip()
            except Exception:
                pass
        if size_pt is not None:
            rng.Font.Size = float(size_pt)
        if params.get("bold") is not None:
            rng.Font.Bold = bool(params["bold"])
        if params.get("italic") is not None:
            rng.Font.Italic = bool(params["italic"])


def _apply_keep_next(doc: Any, op: FixOperation) -> None:
    value = op.params.get("keep_next", True)
    for paragraph in _paragraphs(doc, op):
        paragraph.Format.KeepWithNext = bool(value)


def _apply_s1(doc: Any, op: FixOperation) -> None:
    params = op.params
    if op.kind == "section_break":
        try:
            rng = doc.Content
            rng.Collapse(0)  # wdCollapseEnd
            doc.Sections.Add(Range=rng)
        except Exception as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"S1 插入分节失败: {exc}",
                details={"op_id": op.op_id},
            ) from exc
        return
    if op.kind not in {"section_setup", "cover_merge"}:
        raise FormatterError("INVALID_INPUT", f"S1 不支持操作: {op.kind}")
    for section in _sections(doc, op.target):
        setup = section.PageSetup
        if params.get("orientation") is not None:
            key = str(params["orientation"]).lower()
            if key in WD_ORIENTATION:
                setup.Orientation = WD_ORIENTATION[key]
        for key, attr in (
            ("page_width_pt", "PageWidth"),
            ("page_height_pt", "PageHeight"),
            ("margin_top_pt", "TopMargin"),
            ("margin_bottom_pt", "BottomMargin"),
            ("margin_left_pt", "LeftMargin"),
            ("margin_right_pt", "RightMargin"),
        ):
            if params.get(key) is not None:
                setattr(setup, attr, float(params[key]))
        if params.get("start_type") is not None:
            key = str(params["start_type"]).lower()
            if key in WD_SECTION_START:
                setup.SectionStart = WD_SECTION_START[key]


_STYLE_LOCALIZED_ALIASES: dict[str, tuple[str, ...]] = {
    "normal": ("正文",),
    "body text": ("正文文本",),
    "first paragraph": ("首段",),
    "block text": ("块文本",),
    "source code": ("源代码",),
    "heading 1": ("标题 1",),
    "heading 2": ("标题 2",),
    "heading 3": ("标题 3",),
    "heading 4": ("标题 4",),
    "heading 5": ("标题 5",),
    "heading 6": ("标题 6",),
    "heading 7": ("标题 7",),
    "heading 8": ("标题 8",),
    "heading 9": ("标题 9",),
    "title": ("标题",),
    "subtitle": ("副标题",),
    "caption": ("题注",),
    "header": ("页眉",),
    "footer": ("页脚",),
}


def _resolve_style(doc: Any, style_name: str) -> Any:
    styles = doc.Styles
    target = str(style_name).strip()
    for candidate_name in (target, *_STYLE_LOCALIZED_ALIASES.get(target.lower(), ())):
        try:
            style = styles(candidate_name)
            if style is not None:
                return style
        except Exception:
            pass
    if target.lower() == "normal":
        try:
            return styles(-1)  # wdStyleNormal
        except Exception:
            pass
    target_lower = target.lower()
    alias_lowers = {alias.lower() for alias in _STYLE_LOCALIZED_ALIASES.get(target_lower, ())}
    for index in range(1, styles.Count + 1):
        style = styles(index)
        for attr in ("NameLocal", "Name", "NameOther"):
            try:
                candidate = str(getattr(style, attr, "") or "").strip().lower()
            except Exception:
                candidate = ""
            if candidate and (candidate == target_lower or candidate in alias_lowers):
                return style
    return styles.Add(Name=target, Type=1)


def _apply_s2(doc: Any, op: FixOperation) -> None:
    if op.kind != "style_define":
        raise FormatterError("INVALID_INPUT", f"S2 不支持操作: {op.kind}")
    params = op.params
    style_name = params.get("style") or params.get("style_name") or op.target
    style = _resolve_style(doc, style_name)
    font_name = params.get("font") or params.get("ascii") or params.get("latin")
    if isinstance(font_name, str) and font_name.strip():
        style.Font.Name = font_name.strip()
    east_asia = params.get("eastAsia") or params.get("east_asia")
    if isinstance(east_asia, str) and east_asia.strip():
        try:
            style.Font.NameFarEast = east_asia.strip()
        except Exception:
            pass
    size_pt = params.get("size_pt") or params.get("font_size") or params.get("font_size_pt") or params.get("size")
    if size_pt is not None:
        style.Font.Size = float(size_pt)
    if params.get("bold") is not None:
        style.Font.Bold = bool(params["bold"])
    if params.get("italic") is not None:
        style.Font.Italic = bool(params["italic"])
    para_fmt = style.ParagraphFormat
    if params.get("line_spacing_multiple") is not None:
        para_fmt.LineSpacingRule = WD_LINE_SPACE_MULTIPLE
        para_fmt.LineSpacing = float(params["line_spacing_multiple"]) * 12.0
    elif params.get("line_spacing_pt") is not None:
        para_fmt.LineSpacingRule = WD_LINE_SPACE_EXACTLY
        para_fmt.LineSpacing = float(params["line_spacing_pt"])
    if params.get("alignment") is not None:
        key = str(params["alignment"]).lower()
        if key in WD_ALIGN_PARAGRAPH:
            para_fmt.Alignment = WD_ALIGN_PARAGRAPH[key]
    for key, attr in (
        ("space_before_pt", "SpaceBefore"),
        ("space_after_pt", "SpaceAfter"),
        ("first_line_indent_pt", "FirstLineIndent"),
    ):
        if params.get(key) is not None:
            setattr(para_fmt, attr, float(params[key]))


def _apply_s3(doc: Any, op: FixOperation) -> None:
    if op.kind == "paragraph_format":
        _apply_paragraph_format(doc, op)
    elif op.kind == "run_format":
        _apply_run_format(doc, op)
    elif op.kind == "keep_next":
        _apply_keep_next(doc, op)
    else:
        raise FormatterError("INVALID_INPUT", f"S3 不支持操作: {op.kind}")


def _apply_header_footer(doc: Any, op: FixOperation) -> None:
    params = op.params
    which = str(params.get("which", "footer")).lower()
    for section in _sections(doc, op.target):
        container = (
            section.Headers(WD_HEADER_FOOTER_PRIMARY)
            if which.startswith("header")
            else section.Footers(WD_HEADER_FOOTER_PRIMARY)
        )
        if params.get("link_to_previous") is not None:
            container.LinkToPrevious = bool(params["link_to_previous"])
        if params.get("text") is not None:
            rng = container.Range
            if params.get("append"):
                rng.Collapse(0)
            rng.Text = str(params["text"])
            font = params.get("font")
            if isinstance(font, str) and font.strip():
                rng.Font.Name = font.strip()
            if params.get("size_pt") is not None:
                rng.Font.Size = float(params["size_pt"])
        alignment = params.get("alignment")
        if isinstance(alignment, str) and alignment.lower() in WD_ALIGN_PARAGRAPH:
            container.Range.ParagraphFormat.Alignment = WD_ALIGN_PARAGRAPH[alignment.lower()]


def _apply_page_number(doc: Any, op: FixOperation) -> None:
    params = op.params
    which = str(params.get("position", params.get("which", "footer"))).lower()
    alignment = params.get("alignment")
    for section in _sections(doc, op.target):
        section_start = int(section.PageSetup.SectionStart)
        # 连续节继承前节页码设置，禁止复制/写入 pgNumType。
        if section_start == WD_SECTION_CONTINUOUS:
            continue
        container = (
            section.Headers(WD_HEADER_FOOTER_PRIMARY)
            if which.startswith("header")
            else section.Footers(WD_HEADER_FOOTER_PRIMARY)
        )
        if container.LinkToPrevious:
            continue
        rng = container.Range
        existing = False
        try:
            for index in range(1, rng.Fields.Count + 1):
                code = str(rng.Fields(index).Code.Text)
                if "PAGE" in code.upper():
                    existing = True
                    break
        except Exception:
            existing = False
        if not existing:
            rng.Fields.Add(Range=rng, Type=WD_FIELD_PAGE)
        if isinstance(alignment, str) and alignment.lower() in WD_ALIGN_PARAGRAPH:
            container.Range.ParagraphFormat.Alignment = WD_ALIGN_PARAGRAPH[alignment.lower()]


def _apply_s4(doc: Any, op: FixOperation) -> None:
    if op.kind == "header_footer":
        _apply_header_footer(doc, op)
    elif op.kind == "page_number":
        _apply_page_number(doc, op)
    else:
        raise FormatterError("INVALID_INPUT", f"S4 不支持操作: {op.kind}")


def _apply_caption_format(doc: Any, op: FixOperation) -> None:
    params = op.params
    paragraphs = _paragraphs(doc, op)
    if op.target.strip().lower() in {"", "*", "all", "document"}:
        paragraphs = [
            p
            for p in paragraphs
            if "caption" in str(getattr(p.Style, "NameLocal", "")).lower()
            or "caption" in str(getattr(p.Style, "Name", "")).lower()
            or "题注" in str(getattr(p.Style, "NameLocal", ""))
        ]
    for paragraph in paragraphs:
        rng = paragraph.Range
        font = params.get("font")
        if isinstance(font, str) and font.strip():
            rng.Font.Name = font.strip()
        if params.get("size_pt") is not None:
            rng.Font.Size = float(params["size_pt"])
        if params.get("bold") is not None:
            rng.Font.Bold = bool(params["bold"])
        alignment = params.get("alignment")
        if isinstance(alignment, str) and alignment.lower() in WD_ALIGN_PARAGRAPH:
            paragraph.Format.Alignment = WD_ALIGN_PARAGRAPH[alignment.lower()]


def _apply_s5(doc: Any, op: FixOperation) -> None:
    params = op.params
    if op.kind == "table_format":
        tables = list(doc.Tables)
        text = op.target.strip().lower()
        for prefix in ("table:", "t:"):
            if text.startswith(prefix):
                text = text[len(prefix):]
        if text.isdigit():
            index = int(text)
            tables = [tables[index - 1]] if 1 <= index <= len(tables) else []
        elif text not in {"", "*", "all"}:
            tables = []
        for table in tables:
            if params.get("header_repeat") is not None:
                table.Rows(1).HeadingFormat = bool(params["header_repeat"])
            if params.get("bold_header") is not None:
                table.Rows(1).Range.Font.Bold = bool(params["bold_header"])
            font = params.get("font")
            if isinstance(font, str) and font.strip():
                table.Range.Font.Name = font.strip()
            if params.get("size_pt") is not None:
                table.Range.Font.Size = float(params["size_pt"])
            if params.get("autofit") is not None:
                table.AutoFitBehavior(1 if params["autofit"] else 0)
        return
    if op.kind in {"caption", "caption_seq", "seq_caption", "static_numbering"}:
        _apply_caption_format(doc, op)
        return
    if op.kind == "bookmark":
        name = str(params.get("name") or params.get("bookmark") or f"bm_{op.op_id}")
        for paragraph in _paragraphs(doc, op):
            try:
                doc.Bookmarks.Add(Name=name, Range=paragraph.Range)
            except Exception as exc:
                raise FormatterError(
                    "INVALID_INPUT",
                    f"S5 添加书签失败: {exc}",
                    details={"op_id": op.op_id, "bookmark": name},
                ) from exc
        return
    raise FormatterError("INVALID_INPUT", f"S5 不支持操作: {op.kind}")


def _update_fields_and_toc(doc: Any) -> None:
    try:
        doc.Fields.Update()
    except Exception:
        pass
    try:
        stories = list(doc.StoryRanges)
        seen: set[int] = set()
        for story in stories:
            current = story
            while current is not None:
                marker = id(current)
                if marker in seen:
                    break
                seen.add(marker)
                try:
                    current.Fields.Update()
                except Exception:
                    pass
                try:
                    next_story = current.NextStoryRange
                except Exception:
                    next_story = None
                if next_story is None or next_story is current:
                    break
                current = next_story
    except Exception:
        pass
    try:
        tocs = doc.TablesOfContents
        for index in range(1, tocs.Count + 1):
            tocs(index).Update()
    except Exception:
        pass


def _run_com_session(
    app: Any,
    staging_work: Path,
    staging_after_s0b: Path,
    staging_after_s6: Path,
    ops_by_phase: dict[str, list[FixOperation]],
    convert_override: bool | None,
) -> dict[str, Any]:
    counts = {"open": 0, "close": 0}
    converted = False
    doc: Any = None
    try:
        doc = app.Documents.Open(
            str(staging_work.resolve()),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
        )
        counts["open"] += 1
        try:
            compat_mode = int(doc.CompatibilityMode)
        except Exception:
            compat_mode = 15

        s0b_ops = ops_by_phase.get("S0b", [])
        explicit_convert = any(op.params.get("convert") is True for op in s0b_ops)
        if convert_override is None:
            should_convert = compat_mode < 15 or explicit_convert
        else:
            should_convert = bool(convert_override) or explicit_convert
        if should_convert:
            doc.Convert()
            converted = True
            save_as_staging(doc, staging_after_s0b)

        for phase in ("S1", "S2", "S3", "S4", "S5"):
            for op in ops_by_phase.get(phase, []):
                if phase == "S1":
                    _apply_s1(doc, op)
                elif phase == "S2":
                    _apply_s2(doc, op)
                elif phase == "S3":
                    _apply_s3(doc, op)
                elif phase == "S4":
                    _apply_s4(doc, op)
                elif phase == "S5":
                    _apply_s5(doc, op)

        # S6：统一更新域与目录后保存到 staging。
        _update_fields_and_toc(doc)
        save_as_staging(doc, staging_after_s6)
        doc.Close(SaveChanges=0)
        counts["close"] += 1
        doc = None
    finally:
        if doc is not None:
            try:
                doc.Close(SaveChanges=0)
                counts["close"] += 1
            except Exception:
                pass
    return {
        "open_count": counts["open"],
        "close_count": counts["close"],
        "converted": converted,
    }


def _get_app(runtime: IsolatedWordRuntime) -> Any:
    app = getattr(runtime, "_app", None)
    if app is None:
        app = getattr(runtime, "app", None)
    if app is None:
        raise FormatterError(
            "WORD_CREATE_FAILED",
            "IsolatedWordRuntime 无可用的 Word Application 句柄",
            details={"runtime_id": runtime.runtime_id},
        )
    return app


class SingleSessionExecutor:
    """单次 Open / 单次 Close 的 S0a-S7 执行器。"""

    def __init__(
        self,
        runtime: IsolatedWordRuntime | None = None,
        *,
        lease_path: str | Path | None = None,
    ) -> None:
        self._runtime = runtime
        self._lease_path = lease_path

    def execute(
        self,
        source_docx: str | Path,
        ops: FixPlanV2 | Iterable[FixOperation | Mapping[str, Any]],
        *,
        output_path: str | Path | None = None,
        staging_dir: str | Path | None = None,
        convert: bool | None = None,
    ) -> ExecutionMetrics:
        source = Path(source_docx)
        if not source.exists():
            raise FormatterError("INVALID_INPUT", f"源 DOCX 不存在: {source}")
        normalized = _normalize_ops(ops)
        before_sha = sha256_file(source)

        output_target = Path(output_path).resolve() if output_path is not None else None
        work_dir = Path(
            staging_dir
            if staging_dir is not None
            else (output_target.parent if output_target is not None else source.parent)
        )
        work_dir.mkdir(parents=True, exist_ok=True)
        token = secrets.token_hex(4)
        staging_work = work_dir / f"{source.stem}.{token}.staging.docx"
        staging_after_s0b = work_dir / f"{source.stem}.{token}.s0b.docx"
        staging_after_s6 = work_dir / f"{source.stem}.{token}.s6.docx"
        atomic_write_bytes(staging_work, source.read_bytes())

        preflight = run_s0a_preflight(staging_work)

        ops_by_phase: dict[str, list[FixOperation]] = {}
        for op in normalized:
            ops_by_phase.setdefault(op.phase, []).append(op)
        s7_ops = ops_by_phase.get("S7", [])

        runtime = self._runtime
        started_here = False
        if runtime is None:
            lease_file = (
                Path(self._lease_path)
                if self._lease_path is not None
                else work_dir / f"lease-{token}.jsonl"
            )
            runtime = IsolatedWordRuntime(lease_path=lease_file)
        if not getattr(runtime, "_started", False):
            runtime.start()
            started_here = True

        try:
            session = runtime.submit(
                lambda: _run_com_session(
                    _get_app(runtime),
                    staging_work,
                    staging_after_s0b,
                    staging_after_s6,
                    ops_by_phase,
                    convert,
                )
            )
        finally:
            if runtime is not None and (started_here or self._runtime is None):
                try:
                    runtime.close()
                except Exception:
                    if started_here or self._runtime is None:
                        raise

        final_staging = staging_after_s6
        if not final_staging.exists():
            raise FormatterError(
                "INVALID_INPUT",
                f"COM 会话未产出 staging 文档: {final_staging}",
                details={"staging_s6": str(staging_after_s6)},
            )

        para_id_seeded = ensure_para_ids(final_staging)
        # S7 即便无回填操作也执行一次最终 OOXML 完整性校验。
        s7_result = run_s7_postfill(final_staging, s7_ops)
        apply_style_definitions(final_staging, normalized)
        final_path = final_staging
        if output_target is not None and output_target != final_staging.resolve():
            atomic_write_bytes(output_target, final_staging.read_bytes())
            final_path = output_target

        if sha256_file(source) != before_sha:
            raise FormatterError(
                "INVALID_INPUT",
                "源文件在只读会话期间被修改",
                details={"source": str(source), "before_sha256": before_sha},
            )
        applied_phases = list(PHASE_REGISTRY)
        return ExecutionMetrics(
            open_count=int(session["open_count"]),
            close_count=int(session["close_count"]),
            converted=bool(session["converted"]),
            para_id_seeded=int(para_id_seeded),
            output_path=str(final_path.resolve()),
            output_sha256=sha256_file(final_path),
            staging_s0b_path=str(staging_after_s0b.resolve()) if staging_after_s0b.exists() else None,
            staging_s6_path=str(staging_after_s6.resolve()),
            applied_phases=applied_phases,
            postfill_applied=int(s7_result.applied),
        )

    run = execute


__all__ = ["ExecutionMetrics", "SingleSessionExecutor"]
