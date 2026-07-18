"""Regenerate agents/INDEX.json from agents/*.md frontmatter.

Why this exists: without an owned builder, a derived agents index drifts —
field experience includes an index that went months stale with ghost model
values that never matched frontmatter. Clients that route agents off this
index need it to mirror frontmatter exactly.

Frontmatter reality check: three tools formats coexist in the wild —
comma string, JSON array, YAML list. All are normalized to a plain list.
No YAML library: descriptions contain unquoted colons that break safe_load.

Usage:
    python build_agents_index.py [--agents-dir DIR] [--out FILE]
Defaults regenerate <repo>/agents/INDEX.json in place.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

INDEX_VERSION = "1.2.0"
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "when",
    "use", "used", "uses", "using", "must", "all", "are", "any", "not",
    "you", "your", "via", "per", "then", "them", "will", "can", "should",
}


def _split_frontmatter(text: str) -> list[str]:
    m = re.match(r"\A---\r?\n(.*?)\r?\n---", text, re.DOTALL)
    if not m:
        raise ValueError("no frontmatter block")
    return m.group(1).splitlines()


def _normalize_tools(value: str, following: list[str]) -> list[str]:
    value = value.strip()
    if not value:
        # YAML list form: consume "  - Tool" continuation lines
        items = []
        for line in following:
            lm = re.match(r"\s+-\s+(.+)", line)
            if not lm:
                break
            items.append(lm.group(1).strip().strip("\"'"))
        return items
    if value.startswith("["):
        try:
            parsed = json.loads(value)
            return [str(t).strip() for t in parsed]
        except json.JSONDecodeError:
            value = value.strip("[]")
    return [t.strip().strip("\"'") for t in value.split(",") if t.strip()]


def parse_agent_md(path: Path) -> dict:
    lines = _split_frontmatter(path.read_text(encoding="utf-8"))
    fields: dict = {"tools": [], "model": "inherit"}
    for i, line in enumerate(lines):
        m = re.match(r"(name|description|model|tools):(.*)$", line)
        if not m:
            continue
        key, value = m.group(1), m.group(2).strip()
        if key == "tools":
            fields["tools"] = _normalize_tools(value, lines[i + 1:])
        elif value:
            fields[key] = value.strip("\"'")
    if "name" not in fields:
        fields["name"] = path.stem
    fields.setdefault("description", "")
    return fields


def _summary(description: str) -> str:
    first = re.split(r"(?<=[.!?])\s+", description, maxsplit=1)[0]
    return first.strip()


def _triggers(description: str) -> list[str]:
    hits = re.findall(
        r"Use(?: PROACTIVELY)?(?: when| for| immediately after| after)\s+(.+?)(?:\.|$)",
        description,
    )
    return [h.strip() for h in hits] or [_summary(description).rstrip(".")]


def _keywords(description: str) -> list[str]:
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-z][A-Za-z-]{3,}", description)
        if w.lower() not in STOPWORDS
    ]
    counts = Counter(words)
    ranked = sorted(counts, key=lambda w: (-counts[w], w))
    return ranked[:10]


def _phase(description: str) -> str:
    if re.search(r"immediately after|after writing", description, re.IGNORECASE):
        return "post-edit"
    if "PROACTIVELY" in description:
        return "proactive"
    return "explicit"


def _enabled_plugins(claude_dir: Path) -> list[tuple[str, str]]:
    """(plugin, marketplace) for each enabled plugin in settings.json.

    enabledPlugins keys are `<plugin>@<marketplace>` → bool. The plugin cache
    lays them out as plugins/cache/<marketplace>/<plugin>/<version>/.
    """
    settings = claude_dir / "settings.json"
    if not settings.exists():
        return []
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    out = []
    for key, on in data.get("enabledPlugins", {}).items():
        if on and "@" in key:
            plugin, marketplace = key.split("@", 1)
            out.append((plugin, marketplace))
    return out


def build_plugin_agents(claude_dir: Path, prev: dict | None = None) -> dict:
    """Namespaced (`plugin:agent`) index of agents shipped by ENABLED plugins.

    Kept in a separate map from first-party agents so a bare-name lookup can
    never resolve to a plugin agent (no silent shadowing). Disabled plugins are
    skipped even if their cache still holds agent files.
    """
    prev = prev or {}
    cache = claude_dir / "plugins" / "cache"
    result: dict = {}
    for plugin, marketplace in _enabled_plugins(claude_dir):
        for md in sorted(cache.glob(f"{marketplace}/{plugin}/*/agents/*.md")):
            if md.stem == "INDEX":
                continue
            fm = parse_agent_md(md)
            desc = fm["description"]
            key = f"{plugin}:{md.stem}"
            result[key] = {
                "summary": _summary(desc),
                "description": desc,
                "triggers": _triggers(desc),
                "keywords": _keywords(desc),
                "phase": _phase(desc),
                "tools": fm["tools"],
                "model": fm["model"],
                "plugin": plugin,
                "usage_last_200": prev.get(key, {}).get("usage_last_200", 0),
            }
    return result


def build_index(agents_dir: Path, prev_index: dict | None = None) -> dict:
    prev_agents = (prev_index or {}).get("agents", {})
    agents: dict = {}
    for path in sorted(agents_dir.glob("*.md")):
        if path.name == "INDEX.md":
            continue
        fm = parse_agent_md(path)
        desc = fm["description"]
        agents[path.stem] = {
            "summary": _summary(desc),
            "description": desc,
            "triggers": _triggers(desc),
            "keywords": _keywords(desc),
            "phase": _phase(desc),
            "tools": fm["tools"],
            "model": fm["model"],
            "usage_last_200": prev_agents.get(path.stem, {}).get("usage_last_200", 0),
        }
    plugin_agents = build_plugin_agents(
        agents_dir.parent, (prev_index or {}).get("plugin_agents"))
    return {
        "version": INDEX_VERSION,
        "generated": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "source": "agents/*.md",
        "builder": "tools/parity/build_agents_index.py",
        "total": len(agents),
        "agents": agents,
        "plugin_source": "plugins/cache/<marketplace>/<plugin>/*/agents/*.md (enabled only)",
        "plugin_total": len(plugin_agents),
        "plugin_agents": plugin_agents,
    }


def main() -> int:
    default_dir = Path(__file__).resolve().parents[2] / "agents"
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents-dir", type=Path, default=default_dir)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    out = args.out or (args.agents_dir / "INDEX.json")
    prev = None
    if out.exists():
        try:
            prev = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev = None

    index = build_index(args.agents_dir, prev_index=prev)
    out.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {out} ({index['total']} agents)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
