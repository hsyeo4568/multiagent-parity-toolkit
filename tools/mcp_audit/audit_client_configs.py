"""MCP config drift auditor + per-client fragment generator.

Single source of truth: an MCP manifest JSON (schema example:
examples/manifest.example.json in this repo).
Clients audited:
  - claude-code : ~/.claude.json                    (mcpServers, top-level + per-project)
  - opencode    : ~/.config/opencode/opencode.json  (mcp section, command array)
  - codex       : ~/.codex/config.toml              ([mcp_servers.*] tables)

Default locations derive from Path.home() and can be overridden with
environment variables:
  MCP_MANIFEST      manifest path (default ~/.config/mcp-manifest.json)
  CLAUDE_JSON_EXTRA extra .claude.json path appended after ~/.claude.json
                    (e.g. a project-local file; later paths win on conflict)
  OPENCODE_JSON     opencode.json path
  CODEX_CONFIG      codex config.toml path

Default mode is a read-only audit printing a JSON drift report to stdout.
--emit <client> prints the client-specific config fragment generated from the
manifest. This tool never writes to any client config file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path


def _env_path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else default


MANIFEST_DEFAULT = _env_path(
    "MCP_MANIFEST", Path.home() / ".config" / "mcp-manifest.json")
# ~/.claude.json plus an optional extra location (project-local files often
# hold the live registration; listed last so it wins on conflict).
CLAUDE_JSON_DEFAULTS = [Path.home() / ".claude.json"]
if os.environ.get("CLAUDE_JSON_EXTRA"):
    CLAUDE_JSON_DEFAULTS.append(Path(os.environ["CLAUDE_JSON_EXTRA"]))
OPENCODE_JSON_DEFAULT = _env_path(
    "OPENCODE_JSON", Path.home() / ".config" / "opencode" / "opencode.json")
CODEX_TOML_DEFAULT = _env_path(
    "CODEX_CONFIG", Path.home() / ".codex" / "config.toml")

CLIENTS = ("claude-code", "opencode", "codex")
OPENCODE_DEFAULT_TIMEOUT_MS = 30000


# ---------- normalization ----------

def normalize_server(command: str, args: list | None = None, env: dict | None = None) -> dict:
    return {"command": command, "args": list(args or []), "env": dict(env or {})}


def resolve_for_client(server: dict, client: str) -> dict:
    """Resolve a manifest server to its effective config for one client.

    Clients legitimately diverge in command (signed venvs, HOME overrides,
    local headless installs), so a server may carry a per-client `overrides`
    block. Each of command/args/env falls back to the base value when the
    override omits that key.
    """
    override = server.get("overrides", {}).get(client, {})
    return normalize_server(
        override.get("command", server["command"]),
        override.get("args", server.get("args", [])),
        override.get("env", server.get("env", {})),
    )


def _canon_token(token: str) -> str:
    """Canonical form for comparing command tokens: forward slashes, lowercase.

    Windows paths are case-insensitive and both separators appear in real
    configs; comparing raw strings would produce false mismatches.
    """
    return token.replace("\\", "/").lower()


def _argv(server: dict) -> list:
    return [server["command"], *server["args"]]


def _argv_equal(a: dict, b: dict) -> bool:
    left, right = _argv(a), _argv(b)
    if len(left) != len(right):
        return False
    return all(_canon_token(x) == _canon_token(y) for x, y in zip(left, right))


def _env_value_equal(expected: str, actual: str) -> bool:
    """Exact match, or path-canonical match (Windows slash/case tolerance)."""
    return expected == actual or _canon_token(str(expected)) == _canon_token(str(actual))


def _env_mismatch(name: str, expected_env: dict, actual_env: dict,
                  secret_keys: list) -> dict | None:
    """Compare required env for one server.

    Non-secret keys: expected vs actual values (path-canonical).
    Secret keys: presence only — values are NEVER read into the report, and
    the manifest placeholder is never echoed either (adversarial review
    finding: reports must not leak secret values or placeholders).
    Extra actual-only keys are ignored (clients may add their own).
    """
    secret = set(secret_keys)
    missing_keys, value_mismatch, missing_secret = [], [], []
    for key, expected_value in expected_env.items():
        if key in secret:
            if key not in actual_env:
                missing_secret.append(key)
            continue
        if key not in actual_env:
            missing_keys.append(key)
        elif not _env_value_equal(expected_value, actual_env[key]):
            value_mismatch.append({
                "key": key, "expected": expected_value, "actual": actual_env[key]})
    if not (missing_keys or value_mismatch or missing_secret):
        return None
    entry: dict = {"server": name}
    if missing_keys:
        entry["missing_keys"] = sorted(missing_keys)
    if value_mismatch:
        entry["value_mismatch"] = value_mismatch
    if missing_secret:
        entry["missing_secret_keys"] = sorted(missing_secret)
    return entry


# ---------- per-client transforms (env var syntax differs per client) ----------

def to_claude_code(server: dict) -> dict:
    """Claude Code .claude.json fragment: command str + args list + env dict."""
    return {
        "type": "stdio",
        "command": server["command"],
        "args": list(server.get("args", [])),
        "env": dict(server.get("env", {})),
    }


def to_opencode(server: dict) -> dict:
    """OpenCode fragment: single command array, 'environment' key (not 'env')."""
    fragment = {
        "type": "local",
        "command": [server["command"], *server.get("args", [])],
        "enabled": True,
        "timeout": OPENCODE_DEFAULT_TIMEOUT_MS,
    }
    env = server.get("env", {})
    if env:
        fragment["environment"] = dict(env)
    return fragment


def _toml_str(value: str) -> str:
    if "'" not in value and "\n" not in value:
        return f"'{value}'"  # literal string keeps Windows backslashes readable
    return json.dumps(value)  # JSON escaping is valid TOML basic-string escaping


def to_codex_toml(name: str, server: dict) -> str:
    """Codex config.toml fragment: [mcp_servers.NAME] + nested [.env] table."""
    lines = [f"[mcp_servers.{name}]"]
    lines.append(f"command = {_toml_str(server['command'])}")
    args = ", ".join(_toml_str(a) for a in server.get("args", []))
    lines.append(f"args = [{args}]")
    env = server.get("env", {})
    if env:
        lines.append(f"[mcp_servers.{name}.env]")
        for key, value in env.items():
            lines.append(f"{key} = {_toml_str(str(value))}")
    return "\n".join(lines) + "\n"


TRANSFORMS = {
    "claude-code": to_claude_code,
    "opencode": to_opencode,
}


# ---------- client config loaders (read-only) ----------

def load_claude_code(path: Path) -> dict:
    """Union of top-level mcpServers and every projects[*].mcpServers."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    servers: dict = {}
    sections = [data.get("mcpServers", {})]
    sections += [p.get("mcpServers", {}) for p in data.get("projects", {}).values()]
    for section in sections:
        for name, entry in section.items():
            if "command" not in entry:
                continue  # sse/http servers are not command-comparable
            servers[name] = normalize_server(
                entry["command"], entry.get("args"), entry.get("env"))
    return servers


def load_claude_code_multi(paths: list) -> dict:
    """Union claude-code servers across several .claude.json locations.

    The live registration may live in a project-local .claude.json rather
    than the home file (whose mcpServers can be empty). Scanning only one
    location produces false 'missing' drift. Later paths win on conflict, so
    callers list the authoritative (project-local) file last. Nonexistent
    paths are skipped.
    """
    merged: dict = {}
    for path in paths:
        if not Path(path).exists():
            continue
        merged.update(load_claude_code(path))
    return merged


def load_opencode(path: Path) -> dict:
    """OpenCode mcp section. Only type=local (stdio) servers are auditable."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    servers: dict = {}
    for name, entry in data.get("mcp", {}).items():
        if entry.get("type") != "local":
            continue
        argv = entry.get("command", [])
        if not argv:
            continue
        servers[name] = normalize_server(argv[0], argv[1:], entry.get("environment"))
    return servers


def load_codex(path: Path) -> dict:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    servers: dict = {}
    for name, entry in data.get("mcp_servers", {}).items():
        if "command" not in entry:
            continue
        servers[name] = normalize_server(
            entry["command"], entry.get("args"), entry.get("env"))
    return servers


# ---------- audit ----------

def _space_warnings(name: str, server: dict) -> list:
    if " " in server["command"]:
        return [
            f"server '{name}': command path contains a space "
            f"({server['command']!r}) — quote or use 8.3 path on Windows"
        ]
    return []


def audit(manifest: dict, client_configs: dict) -> dict:
    """Compare manifest (source of truth) against normalized client configs.

    client_configs: {client_name: {server_name: normalized_server}}
    Returns per-client {registered, missing, extra, command_mismatch, warnings}.
    """
    manifest_servers = manifest.get("servers", {})
    plugin_delivered = set(manifest.get("plugin_delivered_servers", {}))
    report: dict = {}

    for client, actual_servers in client_configs.items():
        expected = {
            name: resolve_for_client(server, client)
            for name, server in manifest_servers.items()
            if client in server.get("clients", [])
        }
        registered, missing, mismatches, env_mismatches, warnings = [], [], [], [], []

        for name, spec in expected.items():
            warnings += _space_warnings(name, spec)
            if name not in actual_servers:
                missing.append(name)
                continue
            registered.append(name)
            actual = actual_servers[name]
            if not _argv_equal(spec, actual):
                mismatches.append({
                    "server": name,
                    "expected": _argv(spec),
                    "actual": _argv(actual),
                })
            env_entry = _env_mismatch(
                name, spec.get("env", {}), actual.get("env", {}),
                manifest_servers[name].get("secret_env_keys", []))
            if env_entry:
                env_mismatches.append(env_entry)

        extra = sorted(
            name for name in actual_servers
            if name not in expected and name not in plugin_delivered
        )
        report[client] = {
            "registered": sorted(registered),
            "missing": sorted(missing),
            "extra": extra,
            "command_mismatch": mismatches,
            "env_mismatch": env_mismatches,
            "warnings": warnings,
        }
    return report


def audit_files(manifest_path: Path, claude_jsons: list,
                opencode_json: Path, codex_toml: Path) -> dict:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    client_configs = {
        "claude-code": load_claude_code_multi(claude_jsons),
        "opencode": load_opencode(opencode_json),
        "codex": load_codex(codex_toml),
    }
    return audit(manifest, client_configs)


# ---------- emit ----------

def _strip_secret_env(resolved: dict, secret_keys: list) -> dict:
    """Drop secret env keys from a resolved server before emission.

    Manifest stores human-readable placeholders for secrets (e.g. 'from
    your secret store (EXAMPLE_API_KEY)'). Emitting those as config values
    would break the MCP handshake if merged over a real token (adversarial
    review finding), so fragments omit secret keys entirely and the caller
    warns to preserve the existing values.
    """
    if not secret_keys:
        return resolved
    env = {k: v for k, v in resolved.get("env", {}).items() if k not in set(secret_keys)}
    return {**resolved, "env": env}


def emit_with_notes(manifest: dict, client: str) -> tuple:
    """Generate the client-specific config fragment for all manifest servers
    that list this client, plus preservation notes for stripped secret keys.
    Output only — never writes client files."""
    if client not in CLIENTS:
        raise ValueError(f"unknown client {client!r}; expected one of {CLIENTS}")
    selected, notes = {}, []
    for name, server in manifest.get("servers", {}).items():
        if client not in server.get("clients", []):
            continue
        secret_keys = server.get("secret_env_keys", [])
        selected[name] = _strip_secret_env(resolve_for_client(server, client), secret_keys)
        stripped = [k for k in secret_keys if k in resolve_for_client(server, client)["env"]]
        if stripped:
            notes.append(
                f"preserve existing secret env for '{name}': {', '.join(sorted(stripped))} "
                "(omitted from fragment — do not overwrite with placeholders)")
    if client == "codex":
        return "\n".join(to_codex_toml(name, s) for name, s in selected.items()), notes
    transform = TRANSFORMS[client]
    wrapper_key = "mcpServers" if client == "claude-code" else "mcp"
    text = json.dumps({wrapper_key: {n: transform(s) for n, s in selected.items()}},
                      ensure_ascii=False, indent=2)
    return text, notes


def emit(manifest: dict, client: str) -> str:
    text, _notes = emit_with_notes(manifest, client)
    return text


# ---------- CLI ----------

def main(argv: list | None = None) -> int:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT)
    parser.add_argument("--claude-json", type=Path, action="append", default=None,
                        help="claude-code .claude.json location(s); repeatable. "
                             "Defaults to ~/.claude.json plus $CLAUDE_JSON_EXTRA "
                             "(later paths win on conflict).")
    parser.add_argument("--opencode-json", type=Path, default=OPENCODE_JSON_DEFAULT)
    parser.add_argument("--codex-toml", type=Path, default=CODEX_TOML_DEFAULT)
    parser.add_argument("--emit", choices=CLIENTS, default=None,
                        help="print the generated fragment for one client instead of auditing")
    opts = parser.parse_args(argv)

    if opts.emit:
        manifest = json.loads(opts.manifest.read_text(encoding="utf-8"))
        text, notes = emit_with_notes(manifest, opts.emit)
        print(text)
        for note in notes:
            print(note, file=sys.stderr)
        return 0

    claude_jsons = opts.claude_json or CLAUDE_JSON_DEFAULTS
    report = audit_files(opts.manifest, claude_jsons, opts.opencode_json, opts.codex_toml)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    has_drift = any(
        r["missing"] or r["extra"] or r["command_mismatch"] or r["env_mismatch"]
        for r in report.values()
    )
    return 1 if has_drift else 0


if __name__ == "__main__":
    sys.exit(main())
