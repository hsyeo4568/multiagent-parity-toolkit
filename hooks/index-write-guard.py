"""PreToolUse guard: a generated index file is builder-owned (single-writer).

When multiple agent sessions run in parallel, rival builders can ping-pong a
derived artifact (observed in field experience with agents/INDEX.json). This
hook enforces the write-ownership pattern for derived artifacts: unauthorized
writes exit 2 so the offending agent gets a corrective message instead of
silently overwriting.

Guarantee level (hardened by iterative adversarial review): this is an
ADVISORY guard, not OS-level enforcement. It blocks:
  - Write/Edit/MultiEdit targeting the guarded file (top-level file_path AND
    per-edit edits[*].file_path),
  - Bash commands that both reference the guarded file and contain a write
    indicator (redirection, open(, write, tee, copy/move...), and
  - the known rival builder (agents/build_index.py).
A determined arbitrary Bash writer can still slip past — this is a
BEST-EFFORT advisory guard; true single-writer would need an OS ACL or
exclusive-lock protocol. There is NO canonical-builder auto-allow for Bash
(adversarial finding: separator checks missed $()/backtick substitution —
shell grammar cannot be blacklisted, so no allow branch keys on the builder
string at all). The builder passes naturally: its invocation mentions
neither the guarded path nor a write indicator. Known false-positive class,
accepted as advisory strictness: a read-only command that mentions the
guarded path AND contains a write-indicator word (e.g. `grep write
agents/INDEX.json`) gets blocked with a corrective message.

Configuration (env vars, defaults preserved when unset):
  INDEX_GUARD_SUFFIX            guarded path suffix (default agents/index.json)
  INDEX_GUARD_CANONICAL_BUILDER canonical builder path shown in the message
  INDEX_GUARD_RIVAL_BUILDER     known rival builder to block outright

Fails open on malformed input — a broken hook must never block normal work.
"""

import json
import os
import posixpath
import re
import sys

CANONICAL_BUILDER = os.environ.get(
    "INDEX_GUARD_CANONICAL_BUILDER", "tools/parity/build_agents_index.py"
)
RIVAL_BUILDER = os.environ.get(
    "INDEX_GUARD_RIVAL_BUILDER", "agents/build_index.py"
).replace("\\", "/").lower()
GUARDED_SUFFIX = os.environ.get(
    "INDEX_GUARD_SUFFIX", "agents/index.json"
).replace("\\", "/").lower()

# Heuristic markers that a Bash command writes (vs merely reads) a file.
WRITE_INDICATORS = (
    ">", "open(", "write", "tee ", "set-content", "out-file",
    "cp ", "copy ", "mv ", "move ", "shutil",
)

BLOCK_MSG = (
    "agents/INDEX.json is builder-owned (single-writer). "
    "Do not write it directly — regenerate via "
    f"{CANONICAL_BUILDER} (contract tests: tests/test_agents_index.py)."
)


def _normalize(path: str) -> str:
    """Canonical form of ONE file path: slashes, case, dot segments.

    posixpath.normpath collapses ./ and seg/../ lexically (no fs access) —
    `agents/./INDEX.json` and `agents/../agents/INDEX.json` are the same
    file to the OS and must compare equal to the guarded suffix
    (adversarial finding: dot-segment aliases bypassed suffix match)."""
    return posixpath.normpath(path.replace("\\", "/")).lower()


_DOTDOT_SEG = re.compile(r"[^/\s\"']+/\.\./")


def _collapse_dots(text: str) -> str:
    """Dot-segment collapse for arbitrary COMMAND text (not a single path —
    normpath must not run on a whole shell string). Over-collapse can only
    widen detection, which is acceptable advisory strictness."""
    prev = None
    while prev != text:
        prev = text
        text = text.replace("/./", "/")
        text = _DOTDOT_SEG.sub("", text)
    return text


def _edit_paths(tool_input: dict) -> list:
    """All candidate file paths of a Write/Edit/MultiEdit call.

    MultiEdit may carry the target as top-level file_path OR per-edit
    edits[*].file_path — checking only the top level let per-edit targets
    through (adversarial finding)."""
    paths = [str(tool_input.get("file_path", ""))]
    for edit in tool_input.get("edits") or []:
        if isinstance(edit, dict):
            paths.append(str(edit.get("file_path", "")))
    return paths


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 0

    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}

    if tool in ("Write", "Edit", "MultiEdit"):
        for raw in _edit_paths(tool_input):
            if _normalize(raw).endswith(GUARDED_SUFFIX):
                print(BLOCK_MSG, file=sys.stderr)
                return 2

    if tool == "Bash":
        raw = str(tool_input.get("command", "")).replace("\\", "/").lower()
        command = _collapse_dots(raw)
        # NO canonical-builder auto-allow (adversarial finding): any allow
        # branch keyed on the builder string is a bypass surface — a separator
        # check missed $(...)/backtick substitution, and shell grammar cannot
        # be safely blacklisted. The builder needs no allowance: its own
        # invocation mentions neither the guarded path nor a write indicator,
        # so it falls through both checks below and exits 0 naturally.
        if RIVAL_BUILDER in command:
            print(
                f"Rival INDEX builder detected ({RIVAL_BUILDER}). " + BLOCK_MSG,
                file=sys.stderr,
            )
            return 2
        if GUARDED_SUFFIX in command and any(
            marker in command for marker in WRITE_INDICATORS
        ):
            print("Bash write into guarded file detected. " + BLOCK_MSG,
                  file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
