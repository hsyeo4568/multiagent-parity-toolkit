"""Contract tests for the agents/INDEX.json single-writer guard hook.

Why: parallel agent sessions can ping-pong a generated index with rival
builders. Derived artifacts need write-ownership enforcement — the PreToolUse
hook exits 2 to block unauthorized writes, feeding the reason back to the
offending agent.

Guard policy:
- Write/Edit targeting agents/INDEX.json           → block (exit 2)
- Bash command invoking a non-canonical builder
  (agents/build_index.py)                          → block (exit 2)
- Bash invoking canonical tools/parity/build_agents_index.py → allow
- anything else                                     → allow (exit 0)
"""

import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "index-write-guard.py"


def run_hook(payload: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
    )


def test_hook_script_exists():
    assert HOOK.exists(), f"hook missing: {HOOK}"


def test_blocks_write_to_index_json():
    r = run_hook({
        "tool_name": "Write",
        "tool_input": {"file_path": "C:\\Users\\someuser\\project\\agents\\INDEX.json"},
    })
    assert r.returncode == 2
    assert b"build_agents_index.py" in r.stderr


def test_blocks_edit_to_index_json_forward_slashes():
    r = run_hook({
        "tool_name": "Edit",
        "tool_input": {"file_path": "C:/Users/someuser/project/agents/INDEX.json"},
    })
    assert r.returncode == 2


def test_allows_write_to_other_files():
    r = run_hook({
        "tool_name": "Write",
        "tool_input": {"file_path": "C:/Users/someuser/project/agents/architect.md"},
    })
    assert r.returncode == 0


def test_blocks_bash_running_rival_builder():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "python agents/build_index.py"},
    })
    assert r.returncode == 2


def test_allows_bash_running_canonical_builder():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "python tools/parity/build_agents_index.py"},
    })
    assert r.returncode == 0


def test_malformed_stdin_fails_open():
    r = subprocess.run(
        [sys.executable, str(HOOK)], input=b"not json", capture_output=True
    )
    assert r.returncode == 0


# ---------- MultiEdit / Bash bypass coverage (adversarial review) ----------

def test_blocks_multiedit_top_level_file_path():
    r = run_hook({
        "tool_name": "MultiEdit",
        "tool_input": {
            "file_path": "C:/Users/someuser/project/agents/INDEX.json",
            "edits": [{"old_string": "x", "new_string": "y"}],
        },
    })
    assert r.returncode == 2


def test_blocks_multiedit_per_edit_file_path():
    """Adversarial RED: path only inside edits[*].file_path must still block."""
    r = run_hook({
        "tool_name": "MultiEdit",
        "tool_input": {"edits": [{
            "file_path": "C:/Users/someuser/project/agents/INDEX.json",
            "old_string": "x", "new_string": "y",
        }]},
    })
    assert r.returncode == 2


def test_allows_multiedit_on_unrelated_files():
    r = run_hook({
        "tool_name": "MultiEdit",
        "tool_input": {
            "file_path": "C:/Users/someuser/project/agents/architect.md",
            "edits": [{"file_path": "C:/other/notes.md",
                       "old_string": "x", "new_string": "y"}],
        },
    })
    assert r.returncode == 0


def test_blocks_bash_python_inline_writer():
    """Adversarial RED: python -c open(...,'w').write targeting INDEX.json."""
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command":
            'python -c "open(\\"agents/INDEX.json\\",\\"w\\").write(\\"x\\")"'},
    })
    assert r.returncode == 2


def test_blocks_bash_redirect_into_index():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "echo '{}' > agents/INDEX.json"},
    })
    assert r.returncode == 2


def test_blocks_bash_backslash_case_variant():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "echo x > Agents\\Index.JSON"},
    })
    assert r.returncode == 2


def test_allows_bash_readonly_access_to_index():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "cat agents/INDEX.json"},
    })
    assert r.returncode == 0


def test_allows_bash_canonical_builder_still():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command":
            "python tools/parity/build_agents_index.py && cat agents/INDEX.json"},
    })
    assert r.returncode == 0


# ---------- canonical-builder chain bypass (adversarial round 2) ----------

def test_blocks_chained_builder_then_direct_writer():
    """Adversarial RED: canonical builder mention must not whitelist a chained
    direct writer in the same command."""
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": (
            'python tools/parity/build_agents_index.py; '
            'python -c "open(\\"agents/INDEX.json\\",\\"w\\").write(\\"x\\")"'
        )},
    })
    assert r.returncode == 2


def test_blocks_builder_and_redirect_chain():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command":
            "python tools/parity/build_agents_index.py && echo x > agents/INDEX.json"},
    })
    assert r.returncode == 2


def test_allows_solo_canonical_builder_with_args():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "python tools/parity/build_agents_index.py --verbose"},
    })
    assert r.returncode == 0


# ---------- command-substitution bypass (adversarial round 3) ----------

def test_blocks_dollar_substitution_writer():
    """Adversarial RED: $(...) hides a direct writer next to the builder string."""
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": (
            'python tools/parity/build_agents_index.py '
            '$(python -c "open(\\"agents/INDEX.json\\",\\"w\\").write(\\"x\\")")'
        )},
    })
    assert r.returncode == 2


def test_blocks_backtick_substitution_writer():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": (
            'python tools/parity/build_agents_index.py '
            '`echo x > agents/INDEX.json`'
        )},
    })
    assert r.returncode == 2


# ---------- equivalent-path normalization (adversarial round 4) ----------

def test_blocks_bash_dot_segment_alias():
    """Adversarial RED: agents/./INDEX.json resolves to the guarded file."""
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command":
            'python -c "open(\\"agents/./INDEX.json\\",\\"w\\").write(\\"x\\")"'},
    })
    assert r.returncode == 2


def test_blocks_bash_dotdot_roundtrip_alias():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command":
            "echo x > agents/../agents/INDEX.json"},
    })
    assert r.returncode == 2


def test_blocks_write_tool_dot_segment_path():
    r = run_hook({
        "tool_name": "Write",
        "tool_input": {"file_path":
            "C:/Users/someuser/project/agents/./INDEX.json"},
    })
    assert r.returncode == 2


def test_blocks_multiedit_dotdot_path():
    r = run_hook({
        "tool_name": "MultiEdit",
        "tool_input": {"edits": [{
            "file_path": "C:/Users/someuser/project/agents/../agents/INDEX.json",
            "old_string": "x", "new_string": "y",
        }]},
    })
    assert r.returncode == 2


def test_allows_unrelated_dot_index_outside_agents():
    r = run_hook({
        "tool_name": "Bash",
        "tool_input": {"command": "echo x > ./INDEX.json"},
    })
    assert r.returncode == 0
