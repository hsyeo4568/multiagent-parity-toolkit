"""Contract tests: agents/INDEX.json must mirror agents/*.md frontmatter.

Why: a derived agents index drifts silently when hand-edited or left stale
(field experience: months of drift with ghost model values that never matched
frontmatter). Clients route agents off this index, so drift mis-routes.
These tests pin the contract for the builder.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
AGENTS_DIR = REPO / "agents"
INDEX_PATH = AGENTS_DIR / "INDEX.json"
BUILDER = REPO / "tools" / "parity" / "build_agents_index.py"

sys.path.insert(0, str(BUILDER.parent))


def agent_md_files():
    return sorted(p for p in AGENTS_DIR.glob("*.md") if p.name != "INDEX.md")


def load_index():
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


# --- builder unit contract -------------------------------------------------

def test_builder_script_exists():
    assert BUILDER.exists(), f"builder missing: {BUILDER}"


def test_parse_handles_all_three_tools_formats(tmp_path):
    from build_agents_index import parse_agent_md

    cases = {
        "comma": 'tools: Read, Grep, Glob',
        "json_array": 'tools: ["Read", "Grep", "Glob"]',
        "yaml_list": "tools:\n  - Read\n  - Grep\n  - Glob",
    }
    for label, tools_block in cases.items():
        f = tmp_path / f"{label}.md"
        f.write_text(
            f"---\nname: {label}\ndescription: d\n{tools_block}\nmodel: sonnet\n---\nbody",
            encoding="utf-8",
        )
        parsed = parse_agent_md(f)
        assert parsed["tools"] == ["Read", "Grep", "Glob"], label
        assert parsed["model"] == "sonnet"


def test_parse_defaults_model_to_inherit(tmp_path):
    from build_agents_index import parse_agent_md

    f = tmp_path / "nomodel.md"
    f.write_text("---\nname: nomodel\ndescription: d\ntools: Read\n---\n", encoding="utf-8")
    assert parse_agent_md(f)["model"] == "inherit"


# --- live INDEX.json contract ----------------------------------------------

def test_index_covers_every_agent_file():
    index = load_index()
    indexed = set(index["agents"])
    on_disk = {p.stem for p in agent_md_files()}
    assert on_disk == indexed, (
        f"missing from index: {sorted(on_disk - indexed)}; "
        f"ghosts in index: {sorted(indexed - on_disk)}"
    )


def test_index_model_matches_frontmatter():
    from build_agents_index import parse_agent_md

    index = load_index()
    mismatches = []
    for p in agent_md_files():
        actual = parse_agent_md(p)["model"]
        idx = index["agents"][p.stem]["model"]
        if actual != idx:
            mismatches.append(f"{p.stem}: index={idx!r} frontmatter={actual!r}")
    assert not mismatches, "\n".join(mismatches)


def test_index_tools_match_frontmatter():
    from build_agents_index import parse_agent_md

    index = load_index()
    mismatches = []
    for p in agent_md_files():
        actual = parse_agent_md(p)["tools"]
        idx = index["agents"][p.stem]["tools"]
        if actual != idx:
            mismatches.append(f"{p.stem}: index={idx!r} frontmatter={actual!r}")
    assert not mismatches, "\n".join(mismatches)


def test_builder_roundtrip_is_stable(tmp_path):
    """Running the builder twice yields identical output (deterministic)."""
    out1 = tmp_path / "a.json"
    out2 = tmp_path / "b.json"
    for out in (out1, out2):
        r = subprocess.run(
            [sys.executable, str(BUILDER), "--agents-dir", str(AGENTS_DIR), "--out", str(out)],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr
    a = json.loads(out1.read_text(encoding="utf-8"))
    b = json.loads(out2.read_text(encoding="utf-8"))
    a.pop("generated", None)
    b.pop("generated", None)
    assert a == b


# --- plugin-agent indexing contract ----------------------------------------

def _fake_plugin(claude_dir: Path, marketplace: str, plugin: str, agent: str,
                 desc: str = "d", model: str = "sonnet", tools: str = "Read, Edit"):
    ag = claude_dir / "plugins" / "cache" / marketplace / plugin / "v1" / "agents"
    ag.mkdir(parents=True, exist_ok=True)
    (ag / f"{agent}.md").write_text(
        f"---\nname: {agent}\ndescription: {desc}\nmodel: {model}\ntools: {tools}\n---\nbody",
        encoding="utf-8",
    )


def test_build_plugin_agents_namespaces_enabled_only(tmp_path):
    from build_agents_index import build_plugin_agents

    (tmp_path / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"demoplug@demomarket": True, "off@mp": False}}),
        encoding="utf-8",
    )
    _fake_plugin(tmp_path, "demomarket", "demoplug", "demo-builder", model="sonnet",
                 tools="Read, Edit")
    _fake_plugin(tmp_path, "mp", "off", "ghost")  # disabled plugin, must be skipped

    pa = build_plugin_agents(tmp_path)
    assert "demoplug:demo-builder" in pa
    assert pa["demoplug:demo-builder"]["model"] == "sonnet"
    assert pa["demoplug:demo-builder"]["tools"] == ["Read", "Edit"]
    assert "off:ghost" not in pa, "disabled plugin must not be indexed"
    assert all(":" in k for k in pa), "plugin keys must be namespaced"


def test_build_index_includes_plugin_agents(tmp_path):
    from build_agents_index import build_index

    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "foo.md").write_text(
        "---\nname: foo\ndescription: d\nmodel: sonnet\n---\n", encoding="utf-8")
    (tmp_path / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"demoplug@demomarket": True}}), encoding="utf-8")
    _fake_plugin(tmp_path, "demomarket", "demoplug", "demo-reviewer")

    idx = build_index(tmp_path / "agents")
    assert "plugin_agents" in idx and isinstance(idx["plugin_agents"], dict)
    assert "demoplug:demo-reviewer" in idx["plugin_agents"]
    # first-party and plugin key spaces never collide
    assert not (set(idx["agents"]) & set(idx["plugin_agents"]))
