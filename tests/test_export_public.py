"""Acceptance and rejection tests for the selective public exporter (R47-R54)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_PLUGIN = "diagram-drawing"
PRIVATE_PLUGINS = ("dsh-plugin-dev", "agent-infra", "task-hub")
HELPERS = ("diagram-er", "diagram-module", "diagram-sequence", "diagram-usecase")


@pytest.fixture
def exporter(load_script):
    return load_script("export-public.py", "export_public")


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _source_map() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Create an isolated complete public plugin and all private map entries."""
    root = tmp_path / "workspace"
    _write(root / "agent-map.yaml", yaml.safe_dump(_source_map(), allow_unicode=True, sort_keys=False))
    plugin = root / "plugins" / PUBLIC_PLUGIN
    for relative in (
        "plugin.json", ".claude-plugin/plugin.json", "hooks.json", "hooks/hooks.json",
        "README.md", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "pyproject.toml",
    ):
        _write(plugin / relative, f"public fixture: {relative}\n")
    _write(plugin / "skills" / "diagram" / "SKILL.md", "# diagram\n\nUse `scripts/diagram-er/`.\n")
    _write(plugin / "skills" / "diagram" / "references" / "er.md", "# ER\n")
    _write(plugin / "lib" / "output.py", "def output(): return 'diagram.png'\n")
    _write(plugin / "tests" / "test_public.py", "def test_public(): assert True\n")
    _write(plugin / "uv.lock", "version = 1\n")
    for helper in HELPERS:
        _write(plugin / "skills" / "diagram" / "scripts" / helper / "scripts" / "cli.py", "print('ok')\n")
    # Private trees are deliberately unhealthy; the public exporter must never read them.
    for private in PRIVATE_PLUGINS:
        _write(root / "plugins" / private / "README.md", "ghp_" + "A" * 36 + "\n")
    for governance in ("AGENTS.md", "registry.yaml", "docs/private.md", "scripts/private.py", "tests/private.py"):
        _write(root / governance, "private\n")
    return root


def _file_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _public_source_files(workspace: Path) -> set[str]:
    plugin = workspace / "plugins" / PUBLIC_PLUGIN
    return {
        path.relative_to(workspace).as_posix()
        for path in plugin.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def test_check_passes_current_plugin(exporter) -> None:
    plan = exporter.build_export(ROOT)
    assert plan.files
    assert any(path.startswith(f"plugins/{PUBLIC_PLUGIN}/") for path in plan.files)
    assert exporter.main(["--check"], root=ROOT) == 0


def test_check_ignores_root_venv_and_plugin_caches(exporter, workspace: Path) -> None:
    _write(workspace / ".venv" / "secret.txt", "ghp_" + "A" * 36 + "\n")
    plugin = workspace / "plugins" / PUBLIC_PLUGIN
    _write(plugin / ".venv" / "pyvenv.cfg", "private virtual environment\n")
    _write(plugin / "__pycache__" / "private.pyc", b"\x00private cache")
    _write(plugin / ".pytest_cache" / "private", "cache")
    plan = exporter.build_export(workspace)
    assert not any(".venv" in path or "__pycache__" in path or ".pytest_cache" in path for path in plan.files)


def test_dry_run_prints_sorted_hashes_without_writing(exporter, workspace: Path, capsys) -> None:
    output = workspace / ".dist" / "public"
    assert exporter.main(["--dry-run", "--output", str(output)], root=workspace) == 0
    lines = capsys.readouterr().out.splitlines()
    assert not output.exists()
    assert lines[-1].startswith("TREE-SHA256") is False  # Summary is hash-first, like file lines.
    expected = exporter.build_export(workspace)
    assert lines[:-1] == [
        f"{entry['sha256']}  {entry['path']}" for entry in json.loads(expected.manifest)["files"]
    ]
    assert lines[-1] == f"{expected.tree_sha256}  TREE-SHA256 ({len(expected.files)} files)"


def test_output_contains_exact_complete_public_tree(exporter, workspace: Path, tmp_path: Path) -> None:
    output = tmp_path / "public"
    assert exporter.main(["--output", str(output)], root=workspace) == 0
    plan = exporter.build_export(workspace)
    expected_paths = set(plan.files) | {"EXPORT_MANIFEST.json"}
    actual_paths = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    assert actual_paths == expected_paths
    assert _public_source_files(workspace) <= actual_paths
    assert (output / "EXPORT_MANIFEST.json").read_bytes() == plan.manifest

    marketplace = json.loads((output / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert marketplace["plugins"] == [{
        "name": PUBLIC_PLUGIN,
        "source": f"./plugins/{PUBLIC_PLUGIN}",
        "description": "Generate and validate ER, module, sequence, and use case diagrams.",
        "version": "1.0.0",
        "category": "drawing",
        "strict": True,
    }]
    assert json.loads((output / ".agents" / "plugins.json").read_text(encoding="utf-8")) == {
        "entries": [{"path": "./plugins"}]
    }
    assert not any(set(Path(path).parts) & set(PRIVATE_PLUGINS) for path in actual_paths)
    assert not any("retired" in path or "diagram-ers" in path or "diagram-draft" in path for path in actual_paths)
    assert not {"AGENTS.md", "agent-map.yaml", "registry.yaml", "scripts", "tests", "docs", "archive", ".git"} & {
        Path(path).parts[0] for path in actual_paths
    }
    assert {path.name for path in (output / "plugins" / PUBLIC_PLUGIN).iterdir()} >= {
        "plugin.json", ".claude-plugin", "hooks.json", "hooks", "skills", "lib", "tests",
        "README.md", "CHANGELOG.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "pyproject.toml",
    }
    assert {path.name for path in (output / "plugins" / PUBLIC_PLUGIN / "skills" / "diagram" / "scripts").iterdir()} == set(HELPERS)


def test_check_does_not_modify_output(exporter, workspace: Path, tmp_path: Path) -> None:
    output = tmp_path / "existing"
    _write(output / "sentinel.txt", "keep me")
    before = _file_hashes(output)
    assert exporter.main(["--check", "--output", str(output)], root=workspace) == 0
    assert _file_hashes(output) == before


def test_repeated_exports_are_byte_identical(exporter, workspace: Path, tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    assert exporter.main(["--output", str(first)], root=workspace) == 0
    assert exporter.main(["--output", str(second)], root=workspace) == 0
    assert _file_hashes(first) == _file_hashes(second)
    manifest = json.loads((first / "EXPORT_MANIFEST.json").read_text(encoding="utf-8"))
    paths = [entry["path"] for entry in manifest["files"]]
    assert paths == sorted(paths)
    assert manifest["files"] == json.loads((second / "EXPORT_MANIFEST.json").read_text(encoding="utf-8"))["files"]
    for entry in manifest["files"]:
        assert entry["sha256"] == hashlib.sha256((first / entry["path"]).read_bytes()).hexdigest()
    # Replacing an exporter-owned output remains deterministic and removes stale files.
    _write(first / "stale.txt", "stale")
    assert exporter.main(["--output", str(first)], root=workspace) == 0
    assert _file_hashes(first) == _file_hashes(second)


@pytest.mark.parametrize("payload", [
    "ghp_" + "A" * 36,
    "-----BEGIN RSA PRIVATE KEY-----\n" + "A" * 64 + "\n" + "B" * 64 + "\n-----END RSA PRIVATE KEY-----\n",
    "/home/alice/project/private.py",
    "//wsl.localhost/Ubuntu/home/alice/project",
    "C:/Users/alice/project/private.py",
    "D:\\private\\notes.txt",
    "~/projects/private/repo",
    "aB3dE5fG7hI9jK1mN3pQ5rS7tU9vW1xY3zA5bC7d",
    "password = \"correct-horse-battery\"",
    "Authorization: Bearer " + "aB3dE5fG7hI9jK1mN3pQ5rS7tU9vW1x",
    "Cookie: session=private-session-value",
    "192.168.1.20", "10.2.3.4", "127.0.0.1",
    "https://git.example.internal/repo.git",
    "https://private-host/team/repo.git",
    "git@private-host:team/repo.git",
])
def test_secret_and_path_violations_fail_closed(exporter, workspace: Path, payload: str) -> None:
    _write(workspace / "plugins" / PUBLIC_PLUGIN / "README.md", payload + "\n")
    with pytest.raises(exporter.ExportError, match="R50"):
        exporter.build_export(workspace)


@pytest.mark.parametrize("payload", [
    "Run the private task-hub skill.",
    "See ../agent-map.yaml",
    "See ../../scripts/private.py",
    "Load mcp__dsh__private_server",
    '{"mcpServers": {"private": {"command": "private-server"}}}',
    "Open ./registry.yaml",
])
def test_private_dependency_references_fail_closed(exporter, workspace: Path, payload: str) -> None:
    _write(workspace / "plugins" / PUBLIC_PLUGIN / "README.md", payload + "\n")
    with pytest.raises(exporter.ExportError, match="R51"):
        exporter.build_export(workspace)


@pytest.mark.parametrize("relative", [
    ".env.local", ".npmrc", "models/weights.safetensors", "local/data.sqlite3",
])
def test_forbidden_artifacts_fail_closed(exporter, workspace: Path, relative: str) -> None:
    _write(workspace / "plugins" / PUBLIC_PLUGIN / relative, "private artifact\n")
    with pytest.raises(exporter.ExportError, match="R50"):
        exporter.build_export(workspace)


def test_symlink_presence_fails_closed(exporter, workspace: Path) -> None:
    target = workspace / "plugins" / PUBLIC_PLUGIN / "README.md"
    link = target.with_name("linked.md")
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"当前环境不允许创建符号链接: {exc}")
    with pytest.raises(exporter.ExportError, match="R50"):
        exporter.build_export(workspace)


@pytest.mark.parametrize("mutation", ["missing-public", "missing-required", "incubating-public"])
def test_public_set_and_completeness_fail_closed(exporter, workspace: Path, mutation: str) -> None:
    map_path = workspace / "agent-map.yaml"
    data = yaml.safe_load(map_path.read_text(encoding="utf-8"))
    plugin = workspace / "plugins" / PUBLIC_PLUGIN
    if mutation == "missing-public":
        data["plugins"][PUBLIC_PLUGIN]["visibility"] = "private"
    elif mutation == "incubating-public":
        data["plugins"][PUBLIC_PLUGIN]["lifecycle"] = "incubating"
    else:
        (plugin / "LICENSE").unlink()
    _write(map_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    with pytest.raises(exporter.ExportError, match="R(?:01/)?4[79]"):
        exporter.build_export(workspace)


def test_multiple_public_plugins_aggregate_into_single_marketplace(exporter, workspace: Path) -> None:
    map_path = workspace / "agent-map.yaml"
    data = yaml.safe_load(map_path.read_text(encoding="utf-8"))
    data["plugins"]["task-hub"]["visibility"] = "public"
    _write(map_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))

    th_root = workspace / "plugins" / "task-hub"
    _write(th_root / "plugin.json", json.dumps({"name": "task-hub", "version": "1.0.0", "description": "Task hub."}))
    _write(th_root / ".claude-plugin" / "plugin.json", json.dumps({"name": "task-hub", "version": "1.0.0", "description": "Task hub."}))
    _write(th_root / "README.md", "# task-hub\n")
    _write(th_root / "LICENSE", "MIT License\n")
    _write(th_root / "skills" / "task-hub" / "SKILL.md", "---\nname: task-hub\ndescription: Task hub.\nmetadata:\n  plugin: task-hub\n  version: \"1.0.0\"\n---\n")

    plan = exporter.build_export(workspace)
    marketplace = json.loads(plan.files[".claude-plugin/marketplace.json"].decode("utf-8"))
    assert [entry["name"] for entry in marketplace["plugins"]] == ["diagram-drawing", "task-hub"]
    assert any(path.startswith("plugins/diagram-drawing/") for path in plan.files)
    assert any(path.startswith("plugins/task-hub/") for path in plan.files)
    assert not any(path.startswith("plugins/agent-infra/") for path in plan.files)


def test_unowned_output_is_never_overwritten(exporter, workspace: Path, tmp_path: Path) -> None:
    output = tmp_path / "personal"
    _write(output / "notes.txt", "personal data")
    with pytest.raises(exporter.ExportError, match="拒绝覆盖"):
        exporter.write_export(exporter.build_export(workspace), workspace, output)
    assert (output / "notes.txt").read_text(encoding="utf-8") == "personal data"


def test_commit_check_is_read_only_and_requires_clean_tree(exporter, workspace: Path, monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_git(root: Path, *args: str) -> str:
        calls.append(args)
        return {"rev-parse": "a" * 40, "status": ""}.get(args[0], "")

    monkeypatch.setattr(exporter, "_git", fake_git)
    assert exporter.verify_commit(workspace, "abc123") == "a" * 40
    assert calls == [
        ("cat-file", "-e", "abc123^{commit}"),
        ("rev-parse", "--verify", "abc123^{commit}"),
        ("status", "--porcelain", "--untracked-files=all"),
    ]

    def dirty_git(root: Path, *args: str) -> str:
        return " M README.md" if args[0] == "status" else ""

    monkeypatch.setattr(exporter, "_git", dirty_git)
    with pytest.raises(exporter.ExportError, match="工作树不干净"):
        exporter.verify_commit(workspace, "abc123")
