"""Contract tests for the completion-claim adversarial self-gate (Stop hook).

Why: strong "everything resolved" declarations are historically refuted by
independent adversarial review — the discipline rule alone is not applied
consistently, so the harness enforces it: strong completion claims require
the adversarial-review skill to have run, or an explicit [adv-gated] /
[gate-skip: reason] tag.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "completion-claim-gate.py"

spec = importlib.util.spec_from_file_location("completion_claim_gate", HOOK)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def write_transcript(tmp_path, entries):
    p = tmp_path / "transcript.jsonl"
    p.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries),
                 encoding="utf-8")
    return str(p)


def assistant_text(text):
    return {"type": "assistant",
            "message": {"content": [{"type": "text", "text": text}]}}


def skill_use(skill):
    return {"type": "assistant",
            "message": {"content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": skill}}]}}


def test_hook_script_exists():
    assert HOOK.exists(), f"hook missing: {HOOK}"


def test_claim_without_gate_blocks(tmp_path):
    tp = write_transcript(tmp_path, [assistant_text("F1~F6 전체 해소, 90 GREEN")])
    d = gate.decide({"transcript_path": tp})
    assert d == {"decision": "block", "reason": gate.BLOCK_REASON}


def test_claim_variants_block(tmp_path):
    for claim in ("이슈 전부 해소했음", "사이클 종결", "리뷰 완결",
                  "all findings resolved", "the bug is fully fixed"):
        tp = write_transcript(tmp_path, [assistant_text(claim)])
        assert gate.decide({"transcript_path": tp}), f"expected block: {claim!r}"


def test_no_claim_allows(tmp_path):
    tp = write_transcript(tmp_path, [assistant_text("F3 수정 진행 중, 테스트 추가함")])
    assert gate.decide({"transcript_path": tp}) is None


def test_adv_gated_tag_allows(tmp_path):
    tp = write_transcript(
        tmp_path, [assistant_text("전체 해소 [adv-gated] — 반증 가설 3종 시도, 전부 GREEN")])
    assert gate.decide({"transcript_path": tp}) is None


def test_gate_skip_tag_allows(tmp_path):
    tp = write_transcript(
        tmp_path, [assistant_text("문서 오타 수정 완결 [gate-skip: 코드 아님]")])
    assert gate.decide({"transcript_path": tp}) is None


def test_skill_invocation_in_session_allows(tmp_path):
    tp = write_transcript(tmp_path, [
        skill_use("adversarial-review"),
        assistant_text("적대 게이트 통과 — 전체 해소"),
    ])
    assert gate.decide({"transcript_path": tp}) is None


def test_other_skill_does_not_satisfy_gate(tmp_path):
    tp = write_transcript(tmp_path, [
        skill_use("code-review"),
        assistant_text("전체 해소"),
    ])
    assert gate.decide({"transcript_path": tp})


def test_only_last_assistant_message_judged(tmp_path):
    """An earlier (already-refuted) claim must not block a later honest turn."""
    tp = write_transcript(tmp_path, [
        assistant_text("전체 해소"),
        assistant_text("정정: F3 잔여 있음, 수정 중"),
    ])
    assert gate.decide({"transcript_path": tp}) is None


def test_stop_hook_active_never_loops(tmp_path):
    tp = write_transcript(tmp_path, [assistant_text("전체 해소")])
    assert gate.decide({"transcript_path": tp, "stop_hook_active": True}) is None


def test_missing_transcript_fails_open():
    assert gate.decide({"transcript_path": "C:/nope/missing.jsonl"}) is None
    assert gate.decide({}) is None


def test_subprocess_malformed_stdin_fails_open():
    r = subprocess.run([sys.executable, str(HOOK)], input=b"not json",
                       capture_output=True)
    assert r.returncode == 0
    assert r.stdout.strip() == b""


def test_subprocess_block_emits_decision_json(tmp_path):
    tp = write_transcript(tmp_path, [assistant_text("전체 해소")])
    r = subprocess.run([sys.executable, str(HOOK)],
                       input=json.dumps({"transcript_path": tp}).encode("utf-8"),
                       capture_output=True)
    assert r.returncode == 0
    out = json.loads(r.stdout.decode("utf-8"))
    assert out["decision"] == "block"
