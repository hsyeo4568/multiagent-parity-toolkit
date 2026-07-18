# Adversarial review: the methodology behind this toolkit

Every component in this repo was refined through repeated rounds of independent adversarial review — a second model instructed to *refute* the implementation, not to appraise it. The first submission was rejected outright; approval came only on round five. This document records the transferable lessons, because the failure modes are general, not specific to this codebase.

## Quality review is not adversarial review

A quality review asks "is this well built?" — style, structure, tests green. An adversarial review asks "how does this break in operation?" and is obligated to produce findings. Repeating the first kind any number of times never substitutes for the second: the author model's assumptions are invisible to itself, and characterization tests can seal current bugs *as spec*. Independent review (ideally a different model, at minimum a fresh context given only the contract and the code) breaks author-reviewer correlation.

Framing matters: ask the reviewer to "find reasons this cannot be approved", not to "review this".

## Fix the class, not the instance

The single most expensive lesson. A reviewer reported one guard bypass per round, four rounds in a row:

1. separator chaining (`;`, `&&`, `||`, `|`, newline)
2. command substitution (`$( )`, backticks)
3. dot-segment path aliases (`/./`, `seg/../`)
4. trailing-dot filename aliasing (Windows treats `INDEX.json.` as `INDEX.json`)

Each round we fixed the reported payload, went green, declared done — and the next round produced a sibling from the same family. The correct move on the *first* report: enumerate the equivalence class the bypass belongs to (chaining, substitution, canonicalization, encoding, case, trailing characters), then fix and test at class level. For any code that compares strings or paths, **canonicalization is the standard attack axis** — put it on the review checklist permanently.

## Allow branches are attack surface

The guard originally allow-listed the canonical builder's command string so it could pass. Every refinement of that allow rule (exact match → solo-invocation only → …) was bypassed by embedding the allowed string inside a hostile command. The durable fix was to delete the branch: redesign so the legitimate actor passes the *general* check naturally (the builder's invocation contains no guarded-path-plus-write-indicator, so it needs no exemption). If your design needs an allow rule keyed on a string, the rule itself is the next finding.

Shell syntax cannot be safely blacklist-parsed. Don't narrow an allowlist; build a structure that needs none.

## Reproduce the prescription, not just the finding

Reproducing the bug and then shipping an *untested fix* is a half-measure that reviewers catch. Both directions need execution: the finding (RED test from the reviewer's actual payload) and the prescription (prove the fix path runs — a recommended flag that the code never forwards is dead advice). Similarly, a root cause confirmed by a single observation is a story, not a diagnosis: vary the suspected variable and watch the effect move before concluding.

## Baselines: location identity, not counts

Exception baselines for linters evolved through three formats here:

- **v1 — token lists per file**: seals *unlimited* repeats of a baselined token.
- **v2 — count budgets per token**: seals *moved* violations (delete one, introduce a new one elsewhere in the file — net count unchanged).
- **v3 — token + context hash** (whitespace-normalized line, short hash): a violation is identified by *where it lives*. Moves and new introductions surface; pure reordering stays quiet.

If you maintain any grandfathered-violations file, check which of these failure modes yours has.

## Gate your completion claims

Declaring "fully resolved" before independent re-verification was the recurring process failure — the discipline existed as a written rule and was still skipped under momentum. The fix that stuck was mechanization: a Stop hook ([`hooks/completion-claim-gate.py`](../hooks/completion-claim-gate.py)) that detects strong completion claims and blocks unless an adversarial pass ran or the author explicitly tags `[adv-gated]` (with evidence) or `[gate-skip: reason]` (conscious, visible opt-out).

Two honest caveats:

- A self-gate run by the same model shares some of the same blind spots. Its purpose is to cut external review rounds (four → one or two), not to replace cross-model review, which remains structurally stronger.
- Multi-round resolution documents rot: append-only logs leave superseded designs reading as current contract. Keep an authoritative "current final state" section at the top and mark overtaken sections explicitly.

## Practical loop

For each incoming review round:

1. Read every finding; reproduce each with a RED test built from the reviewer's exact payload.
2. For each finding, enumerate its equivalence class before writing the fix; add class-level tests.
3. Implement; run the full suite plus live checks (real hook invocation, real audit run).
4. Execute the reviewer's stated completion criteria yourself and record measured results.
5. Only then update the resolution document — current-state section first — and declare, tagged.
