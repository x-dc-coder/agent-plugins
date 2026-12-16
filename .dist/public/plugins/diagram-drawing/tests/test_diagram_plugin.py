"""Tests for the diagram-drawing plugin: R20 output paths, fonts, and four diagram CLIs."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from lib import output as diagram_output  # noqa: E402
from lib import fonts as diagram_fonts  # noqa: E402

SCRIPTS_ROOT = PLUGIN_ROOT / "skills" / "diagram" / "scripts"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _run_cli(helper_name: str, args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    helper_dir = SCRIPTS_ROOT / helper_name
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(helper_dir) + os.pathsep + existing_pythonpath if existing_pythonpath else str(helper_dir)
    )
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "scripts.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_default_output_path_follows_r20_order(tmp_path: Path) -> None:
    plan = diagram_output.plan_output(
        "diagram-er",
        "er-diagram.png",
        cwd=tmp_path,
        timestamp="20261215-120000",
    )
    expected = (
        tmp_path.resolve()
        / "skills-output"
        / "drawing"
        / "20261215-120000"
        / "diagram-er"
        / "er-diagram.png"
    )
    assert plan.primary == expected
    assert plan.commit() == expected


def test_default_output_path_shares_process_timestamp(tmp_path: Path) -> None:
    diagram_output.reset_timestamp()
    try:
        er_plan = diagram_output.plan_output("diagram-er", "er-diagram.png", cwd=tmp_path)
        module_plan = diagram_output.plan_output("diagram-module", "module-diagram.png", cwd=tmp_path)
        timestamp = diagram_output.run_timestamp()
        assert er_plan.primary == (
            tmp_path.resolve()
            / "skills-output"
            / "drawing"
            / timestamp
            / "diagram-er"
            / "er-diagram.png"
        )
        assert module_plan.primary == (
            tmp_path.resolve()
            / "skills-output"
            / "drawing"
            / timestamp
            / "diagram-module"
            / "module-diagram.png"
        )
        assert er_plan.primary.parts[-2] == "diagram-er"
        assert module_plan.primary.parts[-3] == timestamp
    finally:
        diagram_output.reset_timestamp()


def test_explicit_output_file_takes_priority(tmp_path: Path) -> None:
    explicit = tmp_path / "custom" / "my-er.png"
    plan = diagram_output.plan_output(
        "diagram-er",
        "er-diagram.png",
        explicit=str(explicit),
        cwd=tmp_path,
        timestamp="20261215-120000",
    )
    assert plan.primary == explicit
    assert "skills-output" not in plan.primary.parts


def test_explicit_output_directory_appends_default_name(tmp_path: Path) -> None:
    target_dir = tmp_path / "out"
    plan = diagram_output.plan_output(
        "diagram-usecase",
        "usecase-diagram.png",
        explicit=str(target_dir),
        cwd=tmp_path,
    )
    assert plan.primary == target_dir / "usecase-diagram.png"


def test_explicit_relative_output_resolves_against_cwd(tmp_path: Path) -> None:
    plan = diagram_output.plan_output(
        "diagram-module",
        "module-diagram.png",
        explicit="nested/output",
        cwd=tmp_path,
    )
    assert plan.primary == tmp_path / "nested" / "output" / "module-diagram.png"


@pytest.mark.parametrize("diagram_type", ["", "../escape", "nested/type"])
def test_invalid_diagram_types_are_rejected(diagram_type: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        diagram_output.plan_output(diagram_type, "diagram.png", cwd=tmp_path, timestamp="20261215-120000")


def test_font_lookup_honors_diagram_font_path_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_font = tmp_path / "custom.ttf"
    custom_font.write_bytes(b"placeholder")
    monkeypatch.setenv("DIAGRAM_FONT_PATH", str(custom_font))

    candidates = diagram_fonts.candidate_font_paths()
    assert candidates[0] == custom_font
    assert diagram_fonts.find_font_path() == custom_font


def test_er_cli_generates_png_in_r20_tree(tmp_path: Path) -> None:
    sql_file = tmp_path / "users.sql"
    sql_file.write_text(
        "CREATE TABLE users (id INT PRIMARY KEY, name VARCHAR(50));\n",
        encoding="utf-8",
    )

    result = _run_cli(
        "diagram-er",
        ["--sql-file", str(sql_file), "--scale", "1", "--downsample"],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr

    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-er/er-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes()[: len(PNG_SIGNATURE)] == PNG_SIGNATURE


def test_module_cli_generates_png_in_r20_tree(tmp_path: Path) -> None:
    data_file = tmp_path / "module.json"
    data_file.write_text(
        json.dumps(
            {
                "tree": {
                    "name": "System",
                    "children": [{"name": "Users"}, {"name": "Orders"}],
                }
            }
        ),
        encoding="utf-8",
    )

    result = _run_cli(
        "diagram-module",
        ["--json-file", str(data_file), "--scale", "4", "--downsample"],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr

    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-module/module-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes()[: len(PNG_SIGNATURE)] == PNG_SIGNATURE


def test_usecase_cli_generates_png_in_r20_tree(tmp_path: Path) -> None:
    data_file = tmp_path / "usecase.json"
    data_file.write_text(
        json.dumps(
            {
                "actor": "User",
                "usecases": ["Login", "Place Order", "Logout"],
            }
        ),
        encoding="utf-8",
    )

    result = _run_cli(
        "diagram-usecase",
        ["--json-file", str(data_file), "--scale", "1", "--downsample"],
        tmp_path,
    )
    assert result.returncode == 0, result.stderr

    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-usecase/usecase-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes()[: len(PNG_SIGNATURE)] == PNG_SIGNATURE


def _load_sequence_cli_module():
    cli_path = SCRIPTS_ROOT / "diagram-sequence" / "scripts" / "cli.py"
    spec = importlib.util.spec_from_file_location("diagram_sequence_cli_under_test", cli_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sequence_mermaid_conversion_and_cli_in_r20_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = _load_sequence_cli_module()
    sequence_data = {
        "title": "Login Sequence",
        "participants": [
            {"name": "User", "type": "actor"},
            {"name": "Server", "type": "participant"},
            {"name": "DB", "type": "database"},
        ],
        "messages": [
            {"from": "User", "to": "Server", "text": "POST /login"},
            {"from": "Server", "to": "DB", "text": "SELECT user"},
            {"from": "DB", "to": "Server", "text": "user row", "dashed": True},
        ],
    }
    mermaid = cli._json_to_mermaid(sequence_data)
    assert "sequenceDiagram" in mermaid
    assert "actor User" in mermaid
    assert "DB" in mermaid
    assert "title: Login Sequence" in mermaid

    json_file = tmp_path / "sequence.json"
    json_file.write_text(json.dumps(sequence_data), encoding="utf-8")

    def fake_render_mmd(mmd_text, output_path, bg="white", scale=2, fmt="png"):
        output = Path(output_path)
        output.write_bytes(PNG_SIGNATURE + b"fake-sequence")

    monkeypatch.setattr(cli, "_render_mmd", fake_render_mmd)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["cli", "--json-file", str(json_file)])

    cli.main()

    outputs = list((tmp_path / "skills-output" / "drawing").glob("*/diagram-sequence/sequence-diagram.png"))
    assert len(outputs) == 1
    assert outputs[0].read_bytes().startswith(PNG_SIGNATURE)
    assert outputs[0].with_suffix(".mmd").is_file()
