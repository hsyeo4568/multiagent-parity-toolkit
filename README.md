# multiagent-parity-toolkit

Hardened hooks and audit tools for running **multiple AI coding clients** (Claude Code, OpenCode, Codex, …) against one shared substrate — shared skills, shared agent definitions, shared MCP servers — without silent drift.

Everything here was extracted from a production multi-client setup and survived five rounds of independent adversarial review (see [docs/ADVERSARIAL-REVIEW.md](docs/ADVERSARIAL-REVIEW.md) for the methodology and what it caught).

## Components

| Component | Kind | Problem it solves |
|---|---|---|
| [`hooks/index-write-guard.py`](hooks/index-write-guard.py) | Claude Code PreToolUse hook | Generated artifacts (e.g. `agents/INDEX.json`) get hand-edited or overwritten by parallel sessions. The guard blocks Write/Edit/MultiEdit/Bash writes to guarded paths, so only the canonical builder regenerates them. |
| [`hooks/completion-claim-gate.py`](hooks/completion-claim-gate.py) | Claude Code Stop hook | Models declare "fully resolved / 전체 해소" and are then refuted by the next reviewer. The gate blocks strong completion claims unless an adversarial-review pass ran, or the message carries an explicit `[adv-gated]` / `[gate-skip: reason]` tag. Detects Korean and English claim patterns. |
| [`tools/parity/build_agents_index.py`](tools/parity/build_agents_index.py) | CLI | Builds `agents/INDEX.json` deterministically from agent `.md` frontmatter — the single writer the guard protects. |
| [`tools/parity/parity_lint.py`](tools/parity/parity_lint.py) | CLI | Finds client-specific literal tool IDs (e.g. `mcp__server__tool`) in skill/agent prose that break other clients. YAML frontmatter is policy-allowed; body prose is linted against a baseline. |
| [`tools/mcp_audit/audit_client_configs.py`](tools/mcp_audit/audit_client_configs.py) | CLI | Audits each client's live MCP registration against a single manifest: missing servers, command drift, env drift. Secrets are declared in the manifest (`secret_env_keys`) and checked **presence-only** — values and placeholders never appear in reports or emitted fragments. |

## Install

Requires Python 3.10+ (developed on 3.12). No third-party runtime dependencies; tests need `pytest`.

```bash
git clone https://github.com/<you>/multiagent-parity-toolkit
python -m pytest tests/ -q   # 102 tests
```

### Register the hooks (Claude Code)

Merge [`examples/claude-settings.example.json`](examples/claude-settings.example.json) into your `settings.json`. Use absolute interpreter and script paths — bare `python` in hook commands can silently fail depending on PATH.

Environment overrides for the guard (defaults in parentheses):

- `INDEX_GUARD_SUFFIX` — guarded path suffix (`agents/index.json`)
- `INDEX_GUARD_CANONICAL_BUILDER` — the only writer allowed by policy (`tools/parity/build_agents_index.py`)

### Point the MCP auditor at your configs

```bash
python tools/mcp_audit/audit_client_configs.py audit            # uses defaults below
python tools/mcp_audit/audit_client_configs.py emit --client opencode
```

Defaults resolve from `Path.home()`; override with env vars: `MCP_MANIFEST`, `CLAUDE_JSON_EXTRA` (extra project-local `.claude.json`), `OPENCODE_JSON`, `CODEX_CONFIG`. Manifest schema: [`examples/manifest.example.json`](examples/manifest.example.json) — per-client command overrides and `secret_env_keys` included.

### Run the parity lint

```bash
python tools/parity/parity_lint.py --root <skills-dir> --baseline parity-baseline.json
python tools/parity/parity_lint.py --root <skills-dir> --write-baseline parity-baseline.json
```

Baseline format 3 records each accepted violation as `{token, context}` where `context` is a whitespace-normalized line hash — location identity without line-number noise. Older count-budget baselines are rejected with a re-freeze hint (count budgets let violations silently move; see the methodology doc).

## Design principles

These are the load-bearing decisions; changing them re-opens holes that adversarial review already closed.

- **Hooks fail open.** A broken gate must never block normal work. Every parse error returns exit 0.
- **The write guard is best-effort advisory.** A PreToolUse hook cannot truly stop an arbitrary shell writer — real single-writer enforcement needs OS ACLs or locks. The guard's contract is to stop *accidents*, and it says so in its docstring.
- **No allow branches.** Earlier versions allow-listed the canonical builder's command string; every such branch became a bypass (separator chaining, `$()`/backtick substitution). The current design needs no allow rule: the builder's own invocation contains no guarded path plus write indicator, so it passes naturally.
- **Canonicalize before comparing.** Paths are compared after `normpath` + case folding; command text has dot-segments (`/./`, `seg/../`) collapsed. String comparison without canonicalization is a standard bypass surface.
- **Secrets are presence-only.** The auditor reports that a secret env key is missing — never its value, never its placeholder.

A documented false-positive class exists for the guard: a Bash command that merely *mentions* a guarded path alongside a write-indicator word (e.g. a commit message) is blocked. This is accepted — reword the command.

## Testing

```bash
python -m pytest tests/ -q
```

The suite includes the adversarial fixtures that previously broke earlier designs: separator-chained writers, command substitution, dot-segment path aliases, Windows case/backslash variants, secret-leak assertions on every report path, and fail-open checks for malformed hook input.

## License

MIT — see [LICENSE](LICENSE).
