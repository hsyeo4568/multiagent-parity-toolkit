"""Contract tests for the cross-client parity lint.

Why: skills with hardcoded Claude Code MCP tool IDs (mcp__server__tool) break
in clients whose hosts expose different tool names. The lint finds hardcoded
IDs; a baseline file freezes existing debt so only NEW violations fail.
"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LINT = REPO / "tools" / "parity" / "parity_lint.py"

sys.path.insert(0, str(LINT.parent))


def test_lint_script_exists():
    assert LINT.exists(), f"lint missing: {LINT}"


def test_detects_hardcoded_mcp_tool_id(tmp_path):
    from parity_lint import scan_file

    f = tmp_path / "SKILL.md"
    f.write_text(
        "call mcp__plugin_example-mem_mcp-search__search for memory\n",
        encoding="utf-8",
    )
    hits = scan_file(f)
    assert len(hits) == 1
    assert hits[0]["token"] == "mcp__plugin_example-mem_mcp-search__search"
    assert hits[0]["line"] == 1


def test_clean_file_has_no_hits(tmp_path):
    from parity_lint import scan_file

    f = tmp_path / "SKILL.md"
    f.write_text(
        'use the "memory search capability" (client resolves native tool)\n',
        encoding="utf-8",
    )
    assert scan_file(f) == []


def test_code_fences_are_still_scanned(tmp_path):
    """Tool IDs inside code fences break other clients the same way — must flag."""
    from parity_lint import scan_file

    f = tmp_path / "SKILL.md"
    f.write_text("```\nmcp__docsearch__query(...)\n```\n", encoding="utf-8")
    assert len(scan_file(f)) == 1


def test_baseline_suppresses_known_debt(tmp_path):
    from parity_lint import scan_tree

    skill = tmp_path / "old" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("mcp__docsearch__query\n", encoding="utf-8")

    # no baseline: violation reported
    report = scan_tree(tmp_path, baseline=None)
    assert report["new"], "expected violation without baseline"

    # v3 baseline (freeze of current state): suppressed
    from parity_lint import freeze_baseline
    baseline = freeze_baseline(report)
    report2 = scan_tree(tmp_path, baseline=baseline)
    assert report2["new"] == []
    assert report2["baselined"]


def test_scan_tree_report_shape(tmp_path):
    from parity_lint import scan_tree

    (tmp_path / "SKILL.md").write_text("clean\n", encoding="utf-8")
    report = scan_tree(tmp_path, baseline=None)
    assert set(report) >= {"new", "baselined", "files_scanned"}
    assert report["files_scanned"] >= 1


# ---------- frontmatter/body separation (adversarial review) ----------

FRONTMATTER_SKILL = (
    "---\n"
    "name: demo\n"
    "allowed-tools: [\"mcp__srv__tool\"]\n"
    "---\n"
    "Body must call mcp__srv__tool here\n"
)


def test_frontmatter_allowed_tools_not_linted(tmp_path):
    """Design decision 1: CC literals in allowed-tools frontmatter stay valid
    (Agent Skills graceful degradation). Only body prose is lint target."""
    from parity_lint import scan_tree

    f = tmp_path / "SKILL.md"
    f.write_text("---\nallowed-tools: [\"mcp__srv__tool\"]\n---\nclean body\n",
                 encoding="utf-8")
    report = scan_tree(tmp_path, baseline=None)
    assert report["new"] == []
    assert report["frontmatter_allowed"], "frontmatter hit tracked separately"


def test_adversarial_red_repro_body_hit_not_sealed_by_frontmatter_baseline(tmp_path):
    """Adversarial RED: baseline covering the frontmatter-era hit must not
    seal a NEW body violation of the same token in the same file."""
    from parity_lint import scan_tree

    f = tmp_path / "skill" / "SKILL.md"
    f.parent.mkdir()
    f.write_text(FRONTMATTER_SKILL, encoding="utf-8")

    # baseline has no body entries for this file (frontmatter hits aren't frozen)
    baseline = {"format": 3, "files": {}}
    report = scan_tree(tmp_path, baseline=baseline)
    assert len(report["new"]) == 1
    assert report["new"][0]["line"] == 5  # the body line, not the frontmatter line


def test_extra_occurrence_beyond_baseline_is_new(tmp_path):
    """Second body occurrence not present at freeze time must surface as new."""
    from parity_lint import scan_tree, freeze_baseline

    f = tmp_path / "SKILL.md"
    f.write_text("mcp__docsearch__query first\n", encoding="utf-8")
    baseline = freeze_baseline(scan_tree(tmp_path, baseline=None))

    f.write_text("mcp__docsearch__query first\nmore\nmcp__docsearch__query second\n",
                 encoding="utf-8")
    report = scan_tree(tmp_path, baseline=baseline)
    assert len(report["baselined"]) == 1
    assert len(report["new"]) == 1
    assert report["new"][0]["line"] == 3  # the added occurrence flagged


def test_adversarial_round2_red_moved_violation_is_new(tmp_path):
    """Adversarial RED: deleting the legacy occurrence and introducing the
    same token in a different sentence must be NEW — an occurrence budget
    without location identity passed this."""
    from parity_lint import scan_tree, freeze_baseline

    f = tmp_path / "SKILL.md"
    f.write_text("legacy sentence mcp__srv__tool here\n", encoding="utf-8")
    baseline = freeze_baseline(scan_tree(tmp_path, baseline=None))

    f.write_text("new location mcp__srv__tool\n", encoding="utf-8")
    report = scan_tree(tmp_path, baseline=baseline)
    assert len(report["new"]) == 1
    assert report["baselined"] == []


def test_unchanged_line_moved_to_new_lineno_stays_baselined(tmp_path):
    """Context identity is the line text, not the line number — reordering an
    untouched legacy line must not create noise."""
    from parity_lint import scan_tree, freeze_baseline

    f = tmp_path / "SKILL.md"
    f.write_text("legacy sentence mcp__srv__tool here\n", encoding="utf-8")
    baseline = freeze_baseline(scan_tree(tmp_path, baseline=None))

    f.write_text("intro line\n\nlegacy sentence mcp__srv__tool here\n",
                 encoding="utf-8")
    report = scan_tree(tmp_path, baseline=baseline)
    assert report["new"] == []
    assert len(report["baselined"]) == 1
    assert report["baselined"][0]["line"] == 3


def test_write_baseline_records_body_hits_only(tmp_path):
    from parity_lint import scan_tree, freeze_baseline

    f = tmp_path / "SKILL.md"
    f.write_text(FRONTMATTER_SKILL, encoding="utf-8")
    report = scan_tree(tmp_path, baseline=None)
    frozen = freeze_baseline(report)
    assert frozen["format"] == 3
    entries = frozen["files"]["SKILL.md"]
    assert len(entries) == 1  # body hit only, frontmatter hit not frozen
    assert entries[0]["token"] == "mcp__srv__tool"
    assert entries[0]["context"]  # stable line-content hash


def test_legacy_v1_and_v2_baselines_rejected(tmp_path):
    """v1 {file:[tokens]} sealed unlimited repeats; v2 count-budget sealed
    moved violations — both must be rejected with a regeneration hint."""
    import pytest
    from parity_lint import scan_tree

    (tmp_path / "SKILL.md").write_text("mcp__docsearch__query\n", encoding="utf-8")
    v1 = {"SKILL.md": ["mcp__docsearch__query"]}
    with pytest.raises(ValueError, match="write-baseline"):
        scan_tree(tmp_path, baseline=v1)
    v2 = {"format": 2, "files": {"SKILL.md": {"mcp__docsearch__query": 1}}}
    with pytest.raises(ValueError, match="write-baseline"):
        scan_tree(tmp_path, baseline=v2)
