"""Cross-client parity lint: find hardcoded Claude Code MCP tool IDs in skills.

Why: tool names diverge per client (Claude Code `mcp__server__tool` vs other
clients' `server_tool`), so a skill that hardcodes one client's ID silently
breaks in the others. Skills should reference capabilities in prose ("the
server's query tool") and let each client resolve its native name.

Region policy (adversarial review finding):
  - YAML frontmatter (leading --- block) is policy-allowed — `allowed-tools`
    legitimately carries Claude Code literals (Agent Skills graceful
    degradation). Hits there are reported as `frontmatter_allowed`, never
    linted.
  - Only body hits are lint targets.

Baseline model (format 3): existing body debt is frozen with LOCATION
IDENTITY — per-file entries of {token, context} where context is a hash of
the normalized line text. A hit is baselined only when both token AND line
content match a frozen entry, so:
  - extra occurrences of a baselined token are new,
  - deleting a legacy line and re-introducing the token in a different
    sentence is new (occurrence budgets missed this),
  - an untouched legacy line moved to another line number stays baselined
    (content hash, not line number — no reordering noise).
Rejected legacy formats: v1 {file: [token]} (sealed unlimited repeats) and
v2 count budgets (sealed moved violations). Regenerate with --write-baseline
after an intentional cleanup.

Usage:
    python parity_lint.py --root <skills-hub> [--baseline FILE] [--write-baseline]
Exit 1 when new violations exist.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

MCP_TOOL_ID = re.compile(r"\bmcp__[\w-]+(?:__[\w-]+)*")
BASELINE_FORMAT = 3


def _context_hash(line: str) -> str:
    """Stable identity of a violation's location: normalized line content.

    Whitespace-insensitive so reformatting alone doesn't churn the baseline;
    any wording change makes the hit new (strict toward linting)."""
    normalized = " ".join(line.split())
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]


def _frontmatter_end(lines: list[str]) -> int:
    """1-based line number of the closing '---', or 0 when no frontmatter."""
    if not lines or lines[0].strip() != "---":
        return 0
    for lineno, line in enumerate(lines[1:], 2):
        if line.strip() == "---":
            return lineno
    return 0  # unterminated: treat everything as body (fail toward linting)


def scan_file(path: Path) -> list[dict]:
    hits = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return hits
    lines = text.splitlines()
    fm_end = _frontmatter_end(lines)
    for lineno, line in enumerate(lines, 1):
        region = "frontmatter" if fm_end and lineno <= fm_end else "body"
        for m in MCP_TOOL_ID.finditer(line):
            hits.append({"token": m.group(0), "line": lineno,
                         "region": region, "context": _context_hash(line)})
    return hits


def _baseline_files(baseline: dict | None) -> dict:
    """Validate/unwrap a format-3 baseline. Rejects legacy shapes: v1 sealed
    unlimited same-token repeats, v2 count budgets sealed moved violations
    (adversarial review findings)."""
    if not baseline:
        return {}
    if baseline.get("format") != BASELINE_FORMAT or "files" not in baseline:
        raise ValueError(
            "legacy/unknown baseline format — regenerate with "
            "--baseline FILE --write-baseline "
            "(format 3: {file: [{token, context}]})"
        )
    return baseline["files"]


def scan_tree(root: Path, baseline: dict | None) -> dict:
    entries_by_file = _baseline_files(baseline)
    new: list[dict] = []
    baselined: list[dict] = []
    frontmatter_allowed: list[dict] = []
    files_scanned = 0
    for path in sorted(root.rglob("*.md")):
        files_scanned += 1
        rel = path.relative_to(root).as_posix()
        # multiset of frozen (token, context) pairs; each covers ONE hit
        remaining: dict[tuple, int] = {}
        for e in entries_by_file.get(rel, []):
            key = (e["token"], e["context"])
            remaining[key] = remaining.get(key, 0) + 1
        for hit in scan_file(path):
            entry = {"file": rel, **hit}
            key = (hit["token"], hit["context"])
            if hit["region"] == "frontmatter":
                frontmatter_allowed.append(entry)
            elif remaining.get(key, 0) > 0:
                remaining[key] -= 1
                baselined.append(entry)
            else:
                new.append(entry)
    return {
        "new": new,
        "baselined": baselined,
        "frontmatter_allowed": frontmatter_allowed,
        "files_scanned": files_scanned,
    }


def freeze_baseline(report: dict) -> dict:
    """Format-3 baseline from a scan report: body hits only, with location
    identity (token + line-content hash)."""
    files: dict[str, list[dict]] = {}
    for hit in report["new"] + report["baselined"]:
        files.setdefault(hit["file"], []).append(
            {"token": hit["token"], "context": hit["context"]})
    for entries in files.values():
        entries.sort(key=lambda e: (e["token"], e["context"]))
    return {"format": BASELINE_FORMAT, "files": files}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--baseline", type=Path, default=None)
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--out", type=Path, default=None, help="write full report JSON")
    args = ap.parse_args()

    baseline = None
    if args.baseline and args.baseline.exists() and not args.write_baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))

    try:
        report = scan_tree(args.root, baseline)
    except ValueError as err:
        print(f"baseline error: {err}", file=sys.stderr)
        return 2

    if args.write_baseline:
        if not args.baseline:
            print("--write-baseline requires --baseline", file=sys.stderr)
            return 2
        frozen = freeze_baseline(report)
        args.baseline.write_text(
            json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"baseline frozen: {args.baseline} ({len(frozen['files'])} files)")
        return 0

    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"files={report['files_scanned']} new={len(report['new'])} "
        f"baselined={len(report['baselined'])} "
        f"frontmatter_allowed={len(report['frontmatter_allowed'])}"
    )
    for hit in report["new"][:50]:
        print(f"  NEW {hit['file']}:{hit['line']} {hit['token']}")
    return 1 if report["new"] else 0


if __name__ == "__main__":
    sys.exit(main())
