from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from formatter.errors import FormatterError
from formatter.escape.ast_guard import validate_escape_script
from formatter.escape.audit import execute_escape_request
from formatter.escape.request import EscapeRequest, L3Config, approve_request
from formatter.escape.sandbox import SandboxProbe, WindowsEscapeSandbox

pytestmark = pytest.mark.escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"

SCRIPT = '''from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo
from lxml import etree
with ZipFile("partial.docx") as archive:
    entries = [(item, archive.read(item.filename)) for item in archive.infolist()]
updated = []
for item, data in entries:
    if item.filename == "word/document.xml":
        root = etree.fromstring(data)
        for run in root.iter("{%s}r" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main"):
            prop = run.find("{%s}rPr" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main")
            if prop is None:
                prop = etree.Element("{%s}rPr" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main")
                run.insert(0, prop)
            color = prop.find("{%s}color" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main")
            if color is None:
                color = etree.SubElement(prop, "{%s}color" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main")
            color.set("{%s}val" % "http://schemas.openxmlformats.org/wordprocessingml/2006/main", "123456")
        data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    updated.append((item, data))
with ZipFile("partial.docx", "w") as archive:
    for item, data in updated:
        info = ZipInfo(item.filename, (2020, 1, 1, 0, 0, 0))
        info.compress_type = ZIP_DEFLATED
        archive.writestr(info, data)
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_docx(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W}" xmlns:w14="{W14}"><w:body>
<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Hello</w:t></w:r></w:p>
<w:p><w:r><w:t>World</w:t></w:r></w:p></w:body></w:document>'''.encode()
    document = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W}" xmlns:w14="{W14}"><w:body>
<w:p w14:paraId="12345678"><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Hello</w:t></w:r></w:p>
<w:p w14:paraId="87654321"><w:r><w:t>World</w:t></w:r></w:p></w:body></w:document>'''.encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in {
            "[Content_Types].xml": b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>',
            "word/document.xml": document,
            "word/styles.xml": f'<w:styles xmlns:w="{W}"/>'.encode(),
        }.items():
            archive.writestr(name, data)


def make_request(path: Path, source: str = SCRIPT, *, approved: bool = True) -> EscapeRequest:
    digest = validate_escape_script(source).script_sha256
    request = EscapeRequest(
        request_id="req-001",
        declarative_attempt="L1 无法设置自定义 run 颜色；L2 固定原语不覆盖该样式组合。",
        script_source=source,
        script_sha256=digest,
        plan_hash="a" * 64,
        before_sha256=_sha(path.read_bytes()),
    )
    if approved:
        return approve_request(request, approved_by="x-dc", script_sha256=digest, plan_hash="a" * 64)
    return request


class FakeSandbox:
    def __init__(self, *, mode: str = "ok", unavailable: bool = False):
        self.mode = mode
        self.unavailable = unavailable
        self.sandbox_available = not unavailable
        self.calls = 0
        self._deadline = None

    def _require(self):
        self.sandbox_available = not self.unavailable
        if self.unavailable:
            raise FormatterError("SANDBOX_UNAVAILABLE", "探针失败")

    def cleanup_output(self, output: Path):
        pass

    def execute(self, partial_docx, spec, script_source, **kwargs):
        self.calls += 1
        if self.mode == "timeout":
            raise FormatterError("ESCAPE_TIMEOUT", "timeout")
        if self.mode == "out_of_bounds":
            raise FormatterError("ESCAPE_OUT_OF_BOUNDS", "outside")
        if self.mode == "failed":
            raise FormatterError("ESCAPE_EXECUTION_FAILED", "failed")
        output = Path(partial_docx).parent / f"fake-{self.calls}.docx"
        shutil.copyfile(partial_docx, output)
        with zipfile.ZipFile(output) as archive:
            entries = [(item, archive.read(item.filename)) for item in archive.infolist()]
        rewritten = []
        for item, data in entries:
            if item.filename == "word/document.xml":
                if self.mode == "broken_xml":
                    data = b"<broken"
                else:
                    root = etree.fromstring(data)
                    if self.mode == "drop_para_id":
                        for paragraph in root.iter(f"{{{W}}}p"):
                            paragraph.attrib.pop(f"{{{W14}}}paraId", None)
                        data = etree.tostring(root)
                    elif self.mode == "content_change":
                        for text in root.iter(f"{{{W}}}t"):
                            text.text = "Changed"
                        data = etree.tostring(root)
                    elif self.mode == "non_idempotent":
                        root.set("changed", str(self.calls))
                        data = etree.tostring(root)
                    else:
                        root.set("style-check", "ok")
                        data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            rewritten.append((item.filename, data))
        with zipfile.ZipFile(output, "w") as archive:
            for name, data in rewritten:
                info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
                archive.writestr(info, data)
        return output


@pytest.fixture
def staging(tmp_path):
    path = tmp_path / "staging" / "partial.docx"
    make_docx(path)
    return path


def test_factory_disabled_and_unapproved(staging):
    request = make_request(staging, approved=False)
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=request, partial_docx=staging)
    assert caught.value.code == "ESCAPE_DISABLED"
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=request, partial_docx=staging, config=L3Config(enabled=True), sandbox=FakeSandbox())
    assert caught.value.code == "APPROVAL_REQUIRED"


def test_approval_mismatch_script_and_plan(staging):
    approved = make_request(staging)
    changed = approved.model_copy(update={"script_source": SCRIPT + "\n# changed\n"})
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=changed, partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox())
    assert caught.value.code == "APPROVAL_MISMATCH"
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=approved, partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox(), plan_hash="b" * 64)
    assert caught.value.code == "APPROVAL_MISMATCH"


def test_fulltext_must_be_approved_verbatim(staging):
    request = make_request(staging, approved=False)
    with pytest.raises(FormatterError) as caught:
        approve_request(request, approved_by="x-dc", script_sha256=request.script_sha256, plan_hash=request.plan_hash, fulltext_sha256="f" * 64)
    assert caught.value.code == "APPROVAL_MISMATCH"


@pytest.mark.parametrize("source", [
    "import win32com.client\n",
    "import ctypes\n",
    "import subprocess\n",
    "import socket\n",
    "eval('1')\n",
    "open('/etc/passwd').read()\n",
    "\n".join(["x = 1"] * 201),
])
def test_ast_forbidden_operations(staging, source):
    guard = validate_escape_script(source)
    assert guard.violations
    request = make_request(staging, source)
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=request, partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox())
    assert caught.value.code == "ESCAPE_AST_VIOLATION"


def test_sandbox_unavailable_never_degrades(staging):
    sandbox = FakeSandbox(unavailable=True)
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=make_request(staging), partial_docx=staging, config=L3Config(True), sandbox=sandbox)
    assert caught.value.code == "SANDBOX_UNAVAILABLE"
    assert sandbox.calls == 0
    probe = WindowsEscapeSandbox(probe=lambda: SandboxProbe(False, False, False, False, False))
    with pytest.raises(FormatterError) as caught:
        probe.execute(staging, {}, SCRIPT)
    assert caught.value.code == "SANDBOX_UNAVAILABLE"


def test_timeout_discards_output(staging):
    original = staging.read_bytes()
    sandbox = FakeSandbox(mode="timeout")
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=make_request(staging), partial_docx=staging, config=L3Config(True), sandbox=sandbox)
    assert caught.value.code == "ESCAPE_TIMEOUT"
    assert staging.read_bytes() == original
    assert not list(staging.parent.glob("fake-*"))


@pytest.mark.parametrize("mode", ["broken_xml", "drop_para_id", "content_change", "non_idempotent"])
def test_postcheck_failure_never_seals(staging, mode):
    original = staging.read_bytes()
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(
            request=make_request(staging), partial_docx=staging,
            config=L3Config(True), sandbox=FakeSandbox(mode=mode),
        )
    assert caught.value.code == "ESCAPE_POSTCHECK_FAILED"
    assert staging.read_bytes() == original


def test_content_change_can_be_explicitly_allowed(staging):
    request = make_request(staging).model_copy(update={"allow_content_change": True})
    result = execute_escape_request(request=request, partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox(mode="content_change"))
    assert result.output_sha256 == _sha(staging.read_bytes())


def test_three_reuses_promote_to_l2(staging, tmp_path):
    audit = tmp_path / "audit" / "escape.jsonl"
    for index in range(3):
        source = SCRIPT
        request = make_request(staging, source).model_copy(update={"request_id": f"req-{index}"})
        result = execute_escape_request(request=request, partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox(), audit_path=audit)
        assert result.reuse_count == index + 1
    assert result.promote_to_l2_hint is True
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 3
    assert records[-1]["promote_to_l2_hint"] is True


def test_out_of_bounds_is_rejected(staging):
    original = staging.read_bytes()
    with pytest.raises(FormatterError) as caught:
        execute_escape_request(request=make_request(staging), partial_docx=staging, config=L3Config(True), sandbox=FakeSandbox(mode="out_of_bounds"))
    assert caught.value.code == "ESCAPE_OUT_OF_BOUNDS"
    assert staging.read_bytes() == original
