"""Stop hook: completion claims require the adversarial self-gate.

Why (field experience): strong "everything resolved" declarations were
repeatedly refuted by independent adversarial review — each round fixed the
reported instance, declared done, and the next round broke it again. The
discipline rule alone was not applied consistently, so the harness enforces
it.

Policy: when the final assistant message makes a strong completion claim
(전체 해소/완결/종결/fully resolved...), the turn is blocked unless one of:
  - the adversarial-review skill actually ran in this session (transcript
    shows a Skill tool_use with skill=adversarial-review), or
  - the message carries [adv-gated] (self-gate done, evidence in message), or
  - the message carries [gate-skip: <reason>] (conscious opt-out, visible).

Detection is bilingual (Korean + English claim patterns) by design.

Fails open on any parsing problem — a broken hook must never block work.
"""

import json
import re
import sys

CLAIM_RE = re.compile(
    r"전체\s*해소|전부\s*해소|완결|종결|전체\s*완료"
    r"|fully\s+(?:resolved|fixed)"
    r"|all\s+(?:issues?|findings?)\s+resolved",
    re.IGNORECASE,
)
TAG_RE = re.compile(r"\[adv-gated\]|\[gate-skip:", re.IGNORECASE)
GATE_SKILL = "adversarial-review"

BLOCK_REASON = (
    "Completion claim detected — adversarial self-gate has not run. "
    "Strong completion claims are historically refuted by independent "
    "adversarial review — gate before declaring. Do one of: "
    "(1) run an adversarial-review pass (contract extraction -> refutation "
    "hypotheses -> equivalence-class enumeration -> RED reproduction), "
    "(2) if the gate already passed, add the [adv-gated] tag with evidence, "
    "(3) if the gate does not apply, add a [gate-skip: reason] tag."
)


def _iter_entries(transcript_path: str):
    with open(transcript_path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def _content_blocks(entry: dict) -> list:
    content = (entry.get("message") or {}).get("content")
    return content if isinstance(content, list) else []


def scan_transcript(transcript_path: str) -> tuple:
    """Return (last_assistant_text, gate_skill_ran)."""
    last_text = ""
    gate_ran = False
    for entry in _iter_entries(transcript_path):
        if entry.get("type") != "assistant":
            continue
        texts = []
        for block in _content_blocks(entry):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif (block.get("type") == "tool_use"
                  and block.get("name") == "Skill"
                  and GATE_SKILL in str((block.get("input") or {}).get("skill", ""))):
                gate_ran = True
        if texts:
            last_text = "\n".join(texts)
    return last_text, gate_ran


def decide(payload: dict) -> dict | None:
    """None = allow; dict = block decision for stdout."""
    if payload.get("stop_hook_active"):
        return None  # already continuing from a Stop block — never loop
    transcript_path = payload.get("transcript_path")
    if not transcript_path:
        return None
    try:
        last_text, gate_ran = scan_transcript(transcript_path)
    except OSError:
        return None
    if not CLAIM_RE.search(last_text):
        return None
    if TAG_RE.search(last_text) or gate_ran:
        return None
    return {"decision": "block", "reason": BLOCK_REASON}


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return 0
    try:
        decision = decide(payload)
    except Exception:  # fail open: gate must never break normal stops
        return 0
    if decision:
        if sys.stdout and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(decision, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
