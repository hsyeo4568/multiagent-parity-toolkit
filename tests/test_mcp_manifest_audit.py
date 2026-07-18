"""Tests for MCP manifest -> client config audit/generator.

Module under test lives at tools/mcp_audit/audit_client_configs.py
(single source of truth manifest, Manifest & Audit pattern).
All tests use fixture data + tmp_path only — no dependency on real config files.
"""

import importlib.util
import json
import sys
import tomllib
from pathlib import Path

import pytest

MODULE_PATH = (Path(__file__).resolve().parents[1]
               / "tools" / "mcp_audit" / "audit_client_configs.py")


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("audit_client_configs", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["audit_client_configs"] = module
    spec.loader.exec_module(module)
    return module


# ---------- fixture data ----------

def make_manifest():
    return {
        "version": 2,
        "servers": {
            "docsearch": {
                "command": "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd",
                "args": ["mcp"],
                "env": {},
                "clients": ["claude-code", "opencode"],
            },
            "knowledge": {
                "command": "uv",
                "args": ["run", "--project", "C:/x/knowledge-server", "knowledge-mcp"],
                "env": {"VAULT_PATH": "C:/x/vault", "KNOWLEDGE_DB": "C:/x/vault/k.db"},
                "clients": ["claude-code", "opencode"],
            },
            "webfetch": {
                "command": "node",
                "args": ["C:/x/mcp-webfetch.mjs"],
                "env": {"WEBFETCH_API_KEY": "dummy"},
                "clients": ["claude-code", "opencode", "codex"],
            },
        },
        "plugin_delivered_servers": {
            "example-mem": {"delivery": "plugin .mcp.json", "clients": ["claude-code", "opencode"]},
        },
    }


def normalized(command, args=None, env=None):
    return {"command": command, "args": list(args or []), "env": dict(env or {})}


# ---------- transform contracts ----------

class TestToClaudeCode:
    def test_splits_command_and_args_stdio(self, mod):
        server = make_manifest()["servers"]["knowledge"]
        frag = mod.to_claude_code(server)
        assert frag["type"] == "stdio"
        assert frag["command"] == "uv"
        assert frag["args"] == ["run", "--project", "C:/x/knowledge-server", "knowledge-mcp"]
        assert frag["env"] == {"VAULT_PATH": "C:/x/vault", "KNOWLEDGE_DB": "C:/x/vault/k.db"}

    def test_empty_env_still_dict(self, mod):
        frag = mod.to_claude_code(make_manifest()["servers"]["docsearch"])
        assert frag["env"] == {}


class TestToOpencode:
    def test_single_command_array(self, mod):
        server = make_manifest()["servers"]["knowledge"]
        frag = mod.to_opencode(server)
        assert frag["type"] == "local"
        assert frag["command"] == ["uv", "run", "--project", "C:/x/knowledge-server", "knowledge-mcp"]
        assert frag["enabled"] is True
        # env var syntax difference: opencode uses "environment", never "env"
        assert "env" not in frag
        assert frag["environment"] == {"VAULT_PATH": "C:/x/vault", "KNOWLEDGE_DB": "C:/x/vault/k.db"}

    def test_omits_environment_when_env_empty(self, mod):
        frag = mod.to_opencode(make_manifest()["servers"]["docsearch"])
        assert "environment" not in frag
        assert frag["command"] == ["C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", "mcp"]


class TestToCodexToml:
    def test_fragment_roundtrips_through_tomllib(self, mod):
        server = make_manifest()["servers"]["webfetch"]
        text = mod.to_codex_toml("webfetch", server)
        parsed = tomllib.loads(text)
        entry = parsed["mcp_servers"]["webfetch"]
        assert entry["command"] == "node"
        assert entry["args"] == ["C:/x/mcp-webfetch.mjs"]
        # env var syntax difference: codex uses a nested [mcp_servers.X.env] table
        assert entry["env"] == {"WEBFETCH_API_KEY": "dummy"}

    def test_no_env_table_when_env_empty(self, mod):
        text = mod.to_codex_toml("docsearch", make_manifest()["servers"]["docsearch"])
        parsed = tomllib.loads(text)
        assert "env" not in parsed["mcp_servers"]["docsearch"]
        # backslash Windows path survives round-trip
        assert parsed["mcp_servers"]["docsearch"]["command"] == (
            "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd"
        )


# ---------- audit contract ----------

class TestAudit:
    def full_client_configs(self, mod):
        m = make_manifest()
        cc = {name: normalized(s["command"], s["args"], s["env"])
              for name, s in m["servers"].items()}
        return {
            "claude-code": dict(cc),
            "opencode": dict(cc),
            "codex": {"webfetch": normalized("node", ["C:/x/mcp-webfetch.mjs"],
                                             {"WEBFETCH_API_KEY": "dummy"})},
        }

    def test_all_registered_no_drift(self, mod):
        report = mod.audit(make_manifest(), self.full_client_configs(mod))
        for client in ("claude-code", "opencode", "codex"):
            r = report[client]
            assert r["missing"] == []
            assert r["extra"] == []
            assert r["command_mismatch"] == []
        assert sorted(report["claude-code"]["registered"]) == ["docsearch", "knowledge", "webfetch"]
        assert report["codex"]["registered"] == ["webfetch"]

    def test_missing_server_reported(self, mod):
        configs = self.full_client_configs(mod)
        del configs["opencode"]["docsearch"]
        report = mod.audit(make_manifest(), configs)
        assert report["opencode"]["missing"] == ["docsearch"]
        assert "docsearch" not in report["opencode"]["registered"]

    def test_extra_server_reported(self, mod):
        configs = self.full_client_configs(mod)
        configs["claude-code"]["rogue"] = normalized("rogue.exe")
        report = mod.audit(make_manifest(), configs)
        assert report["claude-code"]["extra"] == ["rogue"]

    def test_plugin_delivered_not_counted_extra(self, mod):
        configs = self.full_client_configs(mod)
        configs["opencode"]["example-mem"] = normalized("node", ["mcp-server.cjs"])
        report = mod.audit(make_manifest(), configs)
        assert report["opencode"]["extra"] == []

    def test_command_mismatch_reported_with_expected_actual(self, mod):
        configs = self.full_client_configs(mod)
        configs["opencode"]["webfetch"] = normalized(
            "node", ["C:/other/webfetch-mcp/dist/index.js"])
        report = mod.audit(make_manifest(), configs)
        mm = report["opencode"]["command_mismatch"]
        assert len(mm) == 1
        assert mm[0]["server"] == "webfetch"
        assert mm[0]["expected"] == ["node", "C:/x/mcp-webfetch.mjs"]
        assert mm[0]["actual"] == ["node", "C:/other/webfetch-mcp/dist/index.js"]

    def test_path_compare_slash_and_case_insensitive(self, mod):
        configs = self.full_client_configs(mod)
        configs["claude-code"]["docsearch"] = normalized(
            "c:/users/someuser/appdata/roaming/npm/DOCSEARCH.CMD", ["mcp"])
        report = mod.audit(make_manifest(), configs)
        assert report["claude-code"]["command_mismatch"] == []

    def test_windows_space_path_warns(self, mod):
        manifest = make_manifest()
        manifest["servers"]["spacy"] = {
            "command": "C:\\Program Files\\nodejs\\node.exe",
            "args": ["server.js"],
            "env": {},
            "clients": ["claude-code"],
        }
        configs = self.full_client_configs(mod)
        configs["claude-code"]["spacy"] = normalized(
            "C:\\Program Files\\nodejs\\node.exe", ["server.js"])
        report = mod.audit(manifest, configs)
        warnings = report["claude-code"]["warnings"]
        assert any("spacy" in w and "space" in w.lower() for w in warnings)


# ---------- file loading contracts (tmp_path, no real files) ----------

class TestLoaders:
    def test_load_claude_code_merges_projects(self, mod, tmp_path):
        data = {
            "mcpServers": {"docsearch": {"type": "stdio", "command": "docsearch.cmd", "args": ["mcp"]}},
            "projects": {
                "C:/proj/a": {"mcpServers": {
                    "knowledge": {"command": "uv", "args": ["run"], "env": {"K": "v"}}}},
                "C:/proj/b": {"mcpServers": {}},
            },
        }
        p = tmp_path / "claude.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        servers = mod.load_claude_code(p)
        assert servers["docsearch"] == normalized("docsearch.cmd", ["mcp"])
        assert servers["knowledge"] == normalized("uv", ["run"], {"K": "v"})

    def test_load_opencode_splits_command_array(self, mod, tmp_path):
        data = {"mcp": {
            "knowledge": {"type": "local",
                          "command": ["uv", "run", "knowledge-mcp"],
                          "environment": {"K": "v"}, "enabled": True, "timeout": 30000},
            "remote-one": {"type": "remote", "url": "https://x"},
        }}
        p = tmp_path / "opencode.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        servers = mod.load_opencode(p)
        assert servers["knowledge"] == normalized("uv", ["run", "knowledge-mcp"], {"K": "v"})
        assert "remote-one" not in servers  # only local stdio servers are auditable

    def test_load_codex_toml(self, mod, tmp_path):
        text = (
            "[mcp_servers.webfetch]\n"
            "command = 'node'\n"
            "args = ['C:\\x\\webfetch.mjs']\n"
            "[mcp_servers.webfetch.env]\n"
            "WEBFETCH_API_KEY = 'dummy'\n"
        )
        p = tmp_path / "config.toml"
        p.write_text(text, encoding="utf-8")
        servers = mod.load_codex(p)
        assert servers["webfetch"] == normalized(
            "node", ["C:\\x\\webfetch.mjs"], {"WEBFETCH_API_KEY": "dummy"})

    def test_load_codex_missing_section_gives_empty(self, mod, tmp_path):
        p = tmp_path / "config.toml"
        p.write_text("model = 'x'\n", encoding="utf-8")
        assert mod.load_codex(p) == {}


# ---------- emit contract ----------

class TestEmit:
    def test_emit_claude_code_only_servers_for_that_client(self, mod):
        manifest = make_manifest()
        manifest["servers"]["codex-only"] = {
            "command": "x.exe", "args": [], "env": {}, "clients": ["codex"]}
        out = mod.emit(manifest, "claude-code")
        frag = json.loads(out)
        assert set(frag["mcpServers"]) == {"docsearch", "knowledge", "webfetch"}
        assert frag["mcpServers"]["knowledge"]["type"] == "stdio"

    def test_emit_opencode_wraps_in_mcp_key(self, mod):
        out = mod.emit(make_manifest(), "opencode")
        frag = json.loads(out)
        assert set(frag["mcp"]) == {"docsearch", "knowledge", "webfetch"}
        assert frag["mcp"]["docsearch"]["command"] == [
            "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", "mcp"]

    def test_emit_codex_is_valid_toml(self, mod):
        out = mod.emit(make_manifest(), "codex")
        parsed = tomllib.loads(out)
        assert set(parsed["mcp_servers"]) == {"webfetch"}


# ---------- per-client override contract (option A) ----------

def make_override_manifest():
    return {
        "version": 2,
        "servers": {
            "docsearch": {
                "command": "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd",
                "args": ["mcp"],
                "env": {},
                "clients": ["claude-code", "opencode", "codex"],
                "overrides": {
                    "claude-code": {
                        "command": "C:\\Users\\someuser\\.claude\\docsearch-mcp-home.cmd",
                        "args": ["mcp"],
                        "env": {"HOME": "C:\\Users\\someuser"},
                    }
                },
            },
        },
    }


class TestResolveForClient:
    def test_returns_override_for_overridden_client(self, mod):
        server = make_override_manifest()["servers"]["docsearch"]
        r = mod.resolve_for_client(server, "claude-code")
        assert r["command"] == "C:\\Users\\someuser\\.claude\\docsearch-mcp-home.cmd"
        assert r["args"] == ["mcp"]
        assert r["env"] == {"HOME": "C:\\Users\\someuser"}

    def test_returns_base_for_non_overridden_client(self, mod):
        server = make_override_manifest()["servers"]["docsearch"]
        r = mod.resolve_for_client(server, "opencode")
        assert r["command"] == "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd"
        assert r["args"] == ["mcp"]
        assert r["env"] == {}

    def test_partial_override_falls_back_per_key(self, mod):
        server = {"command": "base.exe", "args": ["a"], "env": {"K": "v"},
                  "clients": ["opencode"], "overrides": {"opencode": {"args": ["b"]}}}
        r = mod.resolve_for_client(server, "opencode")
        assert r["command"] == "base.exe"   # not overridden -> base
        assert r["args"] == ["b"]            # overridden
        assert r["env"] == {"K": "v"}        # not overridden -> base


class TestAuditWithOverrides:
    def test_override_client_matches_no_mismatch(self, mod):
        manifest = make_override_manifest()
        configs = {
            "claude-code": {"docsearch": normalized(
                "C:\\Users\\someuser\\.claude\\docsearch-mcp-home.cmd", ["mcp"])},
            "opencode": {"docsearch": normalized(
                "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", ["mcp"])},
            "codex": {"docsearch": normalized(
                "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", ["mcp"])},
        }
        report = mod.audit(manifest, configs)
        for client in ("claude-code", "opencode", "codex"):
            assert report[client]["command_mismatch"] == []
            assert report[client]["missing"] == []
            assert report[client]["registered"] == ["docsearch"]

    def test_override_mismatch_reports_resolved_expected(self, mod):
        manifest = make_override_manifest()
        # claude-code actual wrongly uses the BASE command instead of its override
        configs = {"claude-code": {"docsearch": normalized(
            "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", ["mcp"])}}
        report = mod.audit(manifest, configs)
        mm = report["claude-code"]["command_mismatch"]
        assert len(mm) == 1
        assert mm[0]["expected"] == ["C:\\Users\\someuser\\.claude\\docsearch-mcp-home.cmd", "mcp"]


class TestLoadClaudeCodeMulti:
    def test_unions_and_project_local_overrides(self, mod, tmp_path):
        home = tmp_path / "home.json"
        proj = tmp_path / "proj.json"
        home.write_text(json.dumps({"mcpServers": {}, "projects": {}}), encoding="utf-8")
        proj.write_text(json.dumps({"mcpServers": {
            "docsearch": {"command": "proj-docsearch.cmd", "args": ["mcp"]}}}), encoding="utf-8")
        servers = mod.load_claude_code_multi([home, proj])
        assert servers["docsearch"] == normalized("proj-docsearch.cmd", ["mcp"])

    def test_project_local_wins_on_conflict(self, mod, tmp_path):
        home = tmp_path / "home.json"
        proj = tmp_path / "proj.json"
        home.write_text(json.dumps({"mcpServers": {
            "docsearch": {"command": "home-docsearch.cmd", "args": ["mcp"]}}}), encoding="utf-8")
        proj.write_text(json.dumps({"mcpServers": {
            "docsearch": {"command": "proj-docsearch.cmd", "args": ["mcp"]}}}), encoding="utf-8")
        servers = mod.load_claude_code_multi([home, proj])
        assert servers["docsearch"]["command"] == "proj-docsearch.cmd"

    def test_skips_missing_files(self, mod, tmp_path):
        proj = tmp_path / "proj.json"
        proj.write_text(json.dumps({"mcpServers": {
            "docsearch": {"command": "proj-docsearch.cmd", "args": ["mcp"]}}}), encoding="utf-8")
        missing = tmp_path / "nope.json"
        servers = mod.load_claude_code_multi([missing, proj])
        assert servers["docsearch"]["command"] == "proj-docsearch.cmd"


class TestEmitWithOverrides:
    def test_emit_uses_override_for_client(self, mod):
        manifest = make_override_manifest()
        frag = json.loads(mod.emit(manifest, "claude-code"))
        assert frag["mcpServers"]["docsearch"]["command"] == (
            "C:\\Users\\someuser\\.claude\\docsearch-mcp-home.cmd")

    def test_emit_uses_base_for_non_overridden_client(self, mod):
        manifest = make_override_manifest()
        frag = json.loads(mod.emit(manifest, "opencode"))
        assert frag["mcp"]["docsearch"]["command"] == [
            "C:\\Users\\someuser\\AppData\\Roaming\\npm\\docsearch.cmd", "mcp"]


# ---------- env drift contract (adversarial review) ----------

def make_env_manifest():
    """docsearch needs HOME (non-secret path), knowledge needs DB paths, chat
    needs secret tokens whose manifest values are human-readable placeholders."""
    return {
        "version": 2,
        "servers": {
            "docsearch": {
                "command": "docsearch.cmd", "args": ["mcp"],
                "env": {"HOME": "C:\\Users\\someuser"},
                "clients": ["claude-code"],
            },
            "knowledge": {
                "command": "uv", "args": ["run", "knowledge-mcp"],
                "env": {"VAULT_PATH": "C:/x/vault", "KNOWLEDGE_DB": "C:/x/vault/k.db"},
                "clients": ["claude-code"],
            },
            "chat": {
                "command": "npx.cmd", "args": ["-y", "example-chat-mcp"],
                "env": {
                    "CHAT_BOT_TOKEN": "from .claude.json (CHAT_BOT_TOKEN)",
                    "CHAT_TEAM_ID": "from .claude.json (CHAT_TEAM_ID)",
                },
                "secret_env_keys": ["CHAT_BOT_TOKEN", "CHAT_TEAM_ID"],
                "clients": ["claude-code"],
            },
        },
    }


def env_matched_configs():
    return {"claude-code": {
        "docsearch": normalized("docsearch.cmd", ["mcp"], {"HOME": "C:\\Users\\someuser"}),
        "knowledge": normalized("uv", ["run", "knowledge-mcp"],
                                {"VAULT_PATH": "C:/x/vault", "KNOWLEDGE_DB": "C:/x/vault/k.db"}),
        "chat": normalized("npx.cmd", ["-y", "example-chat-mcp"],
                           {"CHAT_BOT_TOKEN": "secret-test-dummy-fixture",
                            "CHAT_TEAM_ID": "T00000TEST"}),
    }}


class TestEnvDrift:
    def test_matching_env_no_mismatch(self, mod):
        report = mod.audit(make_env_manifest(), env_matched_configs())
        assert report["claude-code"]["env_mismatch"] == []

    def test_missing_required_env_key_reported(self, mod):
        configs = env_matched_configs()
        configs["claude-code"]["docsearch"]["env"] = {}  # HOME dropped
        report = mod.audit(make_env_manifest(), configs)
        mm = report["claude-code"]["env_mismatch"]
        assert any(e["server"] == "docsearch" and "HOME" in e.get("missing_keys", [])
                   for e in mm)

    def test_changed_env_value_reported_with_expected_actual(self, mod):
        configs = env_matched_configs()
        configs["claude-code"]["knowledge"]["env"]["KNOWLEDGE_DB"] = "C:/wrong/k.db"
        report = mod.audit(make_env_manifest(), configs)
        mm = report["claude-code"]["env_mismatch"]
        entry = next(e for e in mm if e["server"] == "knowledge")
        vm = entry["value_mismatch"]
        assert vm == [{"key": "KNOWLEDGE_DB",
                       "expected": "C:/x/vault/k.db", "actual": "C:/wrong/k.db"}]

    def test_env_path_compare_slash_and_case_insensitive(self, mod):
        configs = env_matched_configs()
        configs["claude-code"]["docsearch"]["env"] = {"HOME": "c:/users/someuser"}
        report = mod.audit(make_env_manifest(), configs)
        assert report["claude-code"]["env_mismatch"] == []

    def test_secret_key_present_any_value_is_green_and_unreported(self, mod):
        report = mod.audit(make_env_manifest(), env_matched_configs())
        dumped = json.dumps(report)
        assert "secret-test-dummy-fixture" not in dumped  # never leak actual secret values
        assert report["claude-code"]["env_mismatch"] == []

    def test_secret_key_missing_reported_without_values(self, mod):
        configs = env_matched_configs()
        del configs["claude-code"]["chat"]["env"]["CHAT_BOT_TOKEN"]
        report = mod.audit(make_env_manifest(), configs)
        mm = report["claude-code"]["env_mismatch"]
        entry = next(e for e in mm if e["server"] == "chat")
        assert entry["missing_secret_keys"] == ["CHAT_BOT_TOKEN"]
        dumped = json.dumps(report)
        assert "from .claude.json" not in dumped  # no placeholder leak either
        assert "secret-test" not in dumped

    def test_extra_actual_env_keys_ignored(self, mod):
        configs = env_matched_configs()
        configs["claude-code"]["docsearch"]["env"]["EXTRA_DEBUG"] = "1"
        report = mod.audit(make_env_manifest(), configs)
        assert report["claude-code"]["env_mismatch"] == []

    def test_adversarial_red_repro_env_drift_not_green(self, mod):
        """Adversarial RED: manifest requires HOME, actual has empty env."""
        manifest = {"servers": {"docsearch": {
            "command": "docsearch.cmd", "args": ["mcp"], "env": {"HOME": "C:/required"},
            "clients": ["claude-code"]}}}
        actual = {"claude-code": {"docsearch": mod.normalize_server("docsearch.cmd", ["mcp"], {})}}
        report = mod.audit(manifest, actual)
        assert report["claude-code"]["env_mismatch"], "env drift must not pass as drift 0"


# ---------- secret-safe emit contract (adversarial review) ----------

class TestEmitSecretSafe:
    def test_emitted_fragment_never_contains_secret_placeholders(self, mod):
        out = mod.emit(make_env_manifest(), "claude-code")
        assert "from .claude.json" not in out
        frag = json.loads(out)
        env = frag["mcpServers"]["chat"]["env"]
        assert "CHAT_BOT_TOKEN" not in env
        assert "CHAT_TEAM_ID" not in env

    def test_non_secret_env_still_emitted(self, mod):
        frag = json.loads(mod.emit(make_env_manifest(), "claude-code"))
        assert frag["mcpServers"]["docsearch"]["env"] == {"HOME": "C:\\Users\\someuser"}

    def test_emit_notes_list_preserved_secret_keys(self, mod):
        text, notes = mod.emit_with_notes(make_env_manifest(), "claude-code")
        assert "from .claude.json" not in text
        joined = "\n".join(notes)
        assert "chat" in joined
        assert "CHAT_BOT_TOKEN" in joined and "CHAT_TEAM_ID" in joined

    def test_emit_codex_toml_strips_secret_env(self, mod):
        manifest = make_env_manifest()
        manifest["servers"]["chat"]["clients"] = ["codex"]
        out = mod.emit(manifest, "codex")
        parsed = tomllib.loads(out)
        assert "env" not in parsed["mcp_servers"]["chat"]
        assert "from .claude.json" not in out
