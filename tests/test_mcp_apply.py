"""tests/test_mcp_apply.py — Lean v2 mcp-apply 契约：仅 codegraph、禁 SSE、context7 官方托管。"""

from __future__ import annotations

import json
from pathlib import Path
import pytest
import tomli
import yaml

ROOT = Path(__file__).resolve().parent.parent


class TestGrokTomlManagedBlock:
    def test_block_generation_replaces_external_preserved(self, mcp_apply):
        initial_grok_toml = """[cli]
auto_update = true

[ui]
compact_mode = false

# BEGIN dc-farm mcp
# Managed by agent-plugins mcp-apply. DO NOT EDIT THIS BLOCK MANUALLY.
[mcp_servers.old_mcp]
command = "old_cmd"
enabled = true
# END dc-farm mcp

[privacy]
privacy_banner_acked = "2026-09-21T10:50:51Z"
"""
        new_mcps = {
            "codegraph": {
                "transport": "stdio",
                "command": "codegraph",
                "args": ["serve", "--mcp"],
                "enabled": True,
            },
            # context7 必须被忽略，绝不生成自定义包装
            "context7": {
                "transport": "streamable-http",
                "url": "https://example.invalid/mcp",
                "enabled": True,
            },
        }

        updated_toml, changed = mcp_apply.update_grok_config(initial_grok_toml, new_mcps)
        assert changed is True
        assert "[cli]\nauto_update = true" in updated_toml
        assert "[ui]\ncompact_mode = false" in updated_toml
        assert '[privacy]\nprivacy_banner_acked = "2026-09-21T10:50:51Z"' in updated_toml
        assert "[mcp_servers.old_mcp]" not in updated_toml
        assert "[mcp_servers.codegraph]" in updated_toml
        assert "[mcp_servers.context7]" not in updated_toml
        assert mcp_apply.BEGIN_MARKER in updated_toml
        assert mcp_apply.END_MARKER in updated_toml

        parsed = tomli.loads(updated_toml)
        assert parsed["cli"]["auto_update"] is True
        assert "codegraph" in parsed["mcp_servers"]
        assert "context7" not in parsed["mcp_servers"]

    def test_only_context7_never_emits_wrapper(self, mcp_apply):
        initial = "[cli]\nauto_update = true\n"
        updated, changed = mcp_apply.update_grok_config(
            initial,
            {"context7": {"transport": "http", "url": "https://example.invalid/mcp"}},
        )
        assert changed is False
        assert "context7" not in updated
        assert mcp_apply.BEGIN_MARKER not in updated

    def test_one_sided_marker_missing_raises_value_error(self, mcp_apply):
        broken_begin = """[cli]
auto_update = true
# BEGIN dc-farm mcp
[mcp_servers.broken]
command = "test"
"""
        with pytest.raises(ValueError, match="检测到 BEGIN 或 END 单侧缺失"):
            mcp_apply.update_grok_config(broken_begin, {"test": {"command": "test"}})

        broken_end = """[cli]
auto_update = true
[mcp_servers.broken]
command = "test"
# END dc-farm mcp
"""
        with pytest.raises(ValueError, match="检测到 BEGIN 或 END 单侧缺失"):
            mcp_apply.update_grok_config(broken_end, {"test": {"command": "test"}})

    def test_sse_transport_rejected(self, mcp_apply):
        with pytest.raises(ValueError):
            mcp_apply.render_grok_toml_block(
                {"bad": {"transport": "sse", "url": "https://example.invalid/sse"}}
            )
        with pytest.raises(ValueError):
            mcp_apply.render_grok_toml_block(
                {"bad": {"type": "sse", "command": "x"}}
            )
        with pytest.raises(ValueError):
            mcp_apply.render_grok_toml_block(
                {"bad": {"serverUrl": "https://example.invalid"}}
            )


class TestClaudeJsonControlledMerge:
    def test_claude_controlled_merge_preserves_uncontrolled_and_skips_context7(self, mcp_apply):
        initial_claude_json = {
            "numStartups": 100,
            "theme": "dark",
            "mcpServers": {
                "uncontrolled_custom_server": {
                    "type": "stdio",
                    "command": "custom_mcp_cmd",
                    "args": ["--dev"],
                },
                "codegraph": {
                    "type": "stdio",
                    "command": "old_codegraph",
                    "args": [],
                },
            },
        }
        claude_mcps = {
            "codegraph": {
                "transport": "stdio",
                "command": "codegraph",
                "args": ["serve", "--mcp"],
                "enabled": True,
            },
            "context7": {
                "transport": "http",
                "url": "https://example.invalid/mcp",
                "enabled": True,
            },
        }
        new_data, changed = mcp_apply.update_claude_config(initial_claude_json, claude_mcps)
        assert changed is True
        assert new_data["numStartups"] == 100
        assert new_data["theme"] == "dark"
        assert "uncontrolled_custom_server" in new_data["mcpServers"]
        assert "context7" not in new_data["mcpServers"]
        assert new_data["mcpServers"]["codegraph"] == {
            "type": "stdio",
            "command": "codegraph",
            "args": ["serve", "--mcp"],
        }


class TestMcpPolicy:
    def test_real_repo_declarations_only_manage_codegraph(self, mcp_apply):
        manifest = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
        registry = yaml.safe_load((ROOT / "registry.yaml").read_text(encoding="utf-8"))
        managed = mcp_apply.validate_mcp_policy(manifest, registry)
        assert set(managed) == {"codegraph"}
        assert managed["codegraph"]["transport"] == "stdio"
        assert managed["codegraph"]["command"] == "codegraph"
        assert managed["codegraph"]["args"] == ["serve", "--mcp"]
        assert "context7" not in managed
        assert "exp-contract-ledger" not in managed

    def test_plugin_mcp_declaration_validated_but_never_managed(self, mcp_apply):
        manifest = {
            "mcps": {
                "codegraph": {
                    "scope": "global_temporary",
                    "transport": "stdio",
                    "command": "codegraph",
                    "args": ["serve", "--mcp"],
                    "plugin": None,
                },
                "context7": {"managed_by": "official_marketplace", "plugin": None},
                "exp-contract-ledger": {
                    "scope": "plugin",
                    "plugin": "exp-contract",
                    "transport": "stdio",
                    "managed": False,
                    "command": "uv",
                    "args": ["run", "--project", "plugins/exp-contract", "python", "-m", "exp_contract.mcp_server"],
                    "env": {"EXP_CONTRACT_ROOT": "${EXP_CONTRACT_ROOT}"},
                },
            }
        }
        registry = {
            "mcp": [
                {"name": "codegraph", "type": "mcp", "scope": "global_temporary"},
                {"name": "context7", "type": "mcp", "managed_by": "official_marketplace"},
                {
                    "name": "exp-contract-ledger",
                    "type": "mcp",
                    "scope": "plugin",
                    "plugin": "exp-contract",
                    "transport": "stdio",
                    "managed": False,
                },
            ]
        }
        managed = mcp_apply.validate_mcp_policy(manifest, registry)
        assert set(managed) == {"codegraph"}
        assert "exp-contract-ledger" not in managed

        plaintext_env = {"SWAN" + "LAB_API_KEY": "plain" + "-text-secret"}
        for mutation, match in (
            (lambda cfg: cfg.update(transport="sse"), "SSE|stdio"),
            (lambda cfg: cfg.update(transport="http"), "stdio"),
            (lambda cfg: cfg.update(managed=True), "managed: false"),
            (lambda cfg: cfg.update(scope="global_temporary"), "scope: plugin"),
            (lambda cfg: cfg.update(plugin="other-plugin"), "exp-contract"),
            (lambda cfg: cfg.update(headers={"Authorization": "Bearer ${TOKEN}"}), "禁止字段"),
            (lambda cfg: cfg.update(env=plaintext_env), "ENV_VAR"),
            (lambda cfg: cfg.update(serverUrl="https://example.invalid"), "serverUrl"),
        ):
            mutated = yaml.safe_load(yaml.safe_dump(manifest))
            mutation(mutated["mcps"]["exp-contract-ledger"])
            with pytest.raises(mcp_apply.McpPolicyError, match=match):
                mcp_apply.validate_mcp_policy(mutated, registry)

        missing_registry = yaml.safe_load(yaml.safe_dump(registry))
        missing_registry["mcp"] = [
            item for item in missing_registry["mcp"] if item["name"] != "exp-contract-ledger"
        ]
        with pytest.raises(mcp_apply.McpPolicyError, match="成对出现"):
            mcp_apply.validate_mcp_policy(manifest, missing_registry)

    def test_plugin_mcp_excluded_from_grok_and_claude_distribution(self, mcp_apply):
        codegraph = {
            "transport": "stdio",
            "command": "codegraph",
            "args": ["serve", "--mcp"],
            "enabled": True,
        }
        plugin_mcp = {
            "transport": "stdio",
            "command": "uv",
            "args": ["run", "--project", "plugins/exp-contract", "python", "-m", "exp_contract.mcp_server"],
            "enabled": True,
        }
        updated, changed = mcp_apply.update_grok_config(
            "[cli]\nauto_update = true\n",
            {"codegraph": codegraph, "exp-contract-ledger": plugin_mcp},
        )
        assert changed is True
        assert "[mcp_servers.codegraph]" in updated
        assert "exp-contract-ledger" not in updated

        new_data, changed = mcp_apply.update_claude_config(
            {"mcpServers": {}},
            {"codegraph": codegraph, "exp-contract-ledger": plugin_mcp},
        )
        assert changed is True
        assert set(new_data["mcpServers"]) == {"codegraph"}

        only_plugin, changed = mcp_apply.update_claude_config(
            {"mcpServers": {}},
            {"exp-contract-ledger": plugin_mcp},
        )
        assert changed is False
        assert only_plugin["mcpServers"] == {}

    def test_rejects_sse_serverurl_context7_wrapper_and_retired(self, mcp_apply):
        base = {
            "mcps": {
                "codegraph": {
                    "scope": "global_temporary",
                    "transport": "stdio",
                    "command": "codegraph",
                    "args": ["serve", "--mcp"],
                    "plugin": None,
                },
                "context7": {"managed_by": "official_marketplace", "plugin": None},
            }
        }
        assert set(mcp_apply.validate_mcp_policy(base)) == {"codegraph"}

        bad_transport = yaml.safe_load(yaml.safe_dump(base))
        bad_transport["mcps"]["codegraph"]["transport"] = "sse"
        with pytest.raises(mcp_apply.McpPolicyError):
            mcp_apply.validate_mcp_policy(bad_transport)

        bad_type = yaml.safe_load(yaml.safe_dump(base))
        bad_type["mcps"]["codegraph"]["type"] = "sse"
        with pytest.raises(mcp_apply.McpPolicyError):
            mcp_apply.validate_mcp_policy(bad_type)

        bad_serverurl = yaml.safe_load(yaml.safe_dump(base))
        bad_serverurl["mcps"]["context7"]["serverUrl"] = "https://example.invalid"
        with pytest.raises(mcp_apply.McpPolicyError):
            mcp_apply.validate_mcp_policy(bad_serverurl)

        bad_context7 = yaml.safe_load(yaml.safe_dump(base))
        bad_context7["mcps"]["context7"]["command"] = "npx"
        with pytest.raises(mcp_apply.McpPolicyError, match="context7"):
            mcp_apply.validate_mcp_policy(bad_context7)

        bad_retired = yaml.safe_load(yaml.safe_dump(base))
        bad_retired["mcps"]["keenable"] = {"transport": "stdio", "command": "keenable"}
        with pytest.raises(mcp_apply.McpPolicyError, match="R32"):
            mcp_apply.validate_mcp_policy(bad_retired)

    def test_check_mode_passes_cleanly_without_target_files(self, mcp_apply, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(mcp_apply, "GROK_CONFIG_PATH", tmp_path / "missing-grok.toml")
        monkeypatch.setattr(mcp_apply, "CLAUDE_CONFIG_PATH", tmp_path / "missing-claude.json")
        with pytest.raises(SystemExit) as exc:
            mcp_apply.main(["--check"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "MCP 声明校验通过" in out


class TestCredentialSafety:
    def test_plaintext_credential_intercept(self, mcp_apply):
        safe_cfg = {
            "headers": {"Authorization": "Bearer ${MY_API_KEY}"},
            "env": {"API_KEY": "${OPENAI_KEY}"},
        }
        mcp_apply.validate_credential_safety("safe_mcp", safe_cfg)

        bad_header_cfg = {"headers": {"Authorization": "Bearer " + "sk-" + "1234567890abcdef"}}
        with pytest.raises(SystemExit) as exc:
            mcp_apply.validate_credential_safety("bad_mcp", bad_header_cfg)
        assert exc.value.code == 2

        env_key = "SEC" + "RET_" + "TOK" + "EN"
        env_value = "my_plaintext_" + "secret_value"
        bad_env_cfg = {"env": {env_key: env_value}}
        with pytest.raises(SystemExit) as exc:
            mcp_apply.validate_credential_safety("bad_mcp", bad_env_cfg)
        assert exc.value.code == 2


class TestBackupAndRollback:
    def test_backup_generation_atomic_write_and_rollback(self, mcp_apply, tmp_path):
        test_file = tmp_path / "config.toml"
        initial_content = '[test]\nsetting = "initial_value"\n'
        test_file.write_text(initial_content, encoding="utf-8")

        bak_file = mcp_apply.backup_file(test_file)
        assert bak_file.exists()
        assert bak_file.read_text(encoding="utf-8") == initial_content
        assert ".bak-" in bak_file.name

        updated_content = '[test]\nsetting = "updated_value"\n'
        mcp_apply.atomic_write(test_file, updated_content)
        assert test_file.read_text(encoding="utf-8") == updated_content

        assert mcp_apply.rollback_file(test_file) is True
        assert test_file.read_text(encoding="utf-8") == initial_content
