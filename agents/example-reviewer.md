---
name: example-reviewer
description: Reviews code changes for correctness, security, and maintainability. Use PROACTIVELY immediately after writing or modifying code.
model: sonnet
tools: Read, Grep, Glob
---

Fictional example agent. This file (with `example-planner.md`) exists so the
agents-index contract tests in `tests/test_agents_index.py` can exercise the
live builder round-trip against a real `agents/` directory. Replace these with
your own agent definitions, then regenerate the index:

    python tools/parity/build_agents_index.py
