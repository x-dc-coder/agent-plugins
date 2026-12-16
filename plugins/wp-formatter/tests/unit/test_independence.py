from __future__ import annotations

import json
import subprocess
import sys

import pytest
from pydantic import ValidationError

from formatter.errors import ERROR_EXIT_CODES, FormatterError
from formatter.schema import ResponseEnvelope, TransactionIntent, TransactionReceipt


def test_doctor_json_contract_and_no_legacy_imports(tmp_path):
    code = (
        "import json, sys; from formatter.cli import main; "
        f"rc=main(['doctor','--json','--project-root',{str(tmp_path)!r}]); "
        "bad=[n for n in ('thesis_exporter','format_extractor','doc_intake','shared','ai') if n in sys.modules]; "
        "print(json.dumps({'bad':bad,'rc':rc}), file=sys.stderr)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    ResponseEnvelope.model_validate(payload)
    assert set(payload) == {"schema_version", "request_id", "status", "data", "error"}
    assert payload["status"] == "ok" and payload["error"] is None
    assert json.loads(result.stderr)["bad"] == []


def test_schema_forbids_extra_and_normalizes_utc_hash():
    intent = TransactionIntent(
        txn_id="txn_20261214_000000_abcd1234", kind="seal", inputs={"sha256": "A" * 64},
        plan_hash="b" * 64, created_at="2026-12-14T08:00:00+08:00",
    )
    assert intent.created_at.endswith("+00:00")
    assert intent.inputs["sha256"] == "a" * 64
    with pytest.raises(ValidationError):
        TransactionIntent(txn_id="txn_20261214_000000_abcd1234", kind="seal", inputs={}, plan_hash="b" * 64, unexpected=True)
    receipt = TransactionReceipt(txn_id=intent.txn_id, state="committed", outputs={}, committed_at="2026-12-14T00:00:00Z")
    assert receipt.schema_version == "wp.fmt-txn/1"


def test_error_code_mapping():
    error = FormatterError("SEALED_TARGET", "禁止写入封存目标")
    assert ERROR_EXIT_CODES[error.code] == 3
    with pytest.raises(FormatterError):
        raise error
