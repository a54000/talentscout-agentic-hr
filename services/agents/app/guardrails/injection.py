"""Prompt-injection defence for untrusted content (TS-E5-01, NFR-1; threat model LLM01).

CVs, JDs, clarification answers and candidate replies are written by people outside HR Guru. They are
data, never instructions. Four layers, so that no single one has to be perfect:

1. **Delimiters.** Untrusted text goes to a model only inside its own tags (<cv>, <jd>, <reply>),
   after `neutralise`: any opening or closing tag of the prompt's own (any case, with spaces) is
   escaped, and invisible characters (zero-width, bidirectional overrides) are removed. The text
   cannot close its block and start talking as the prompt.
2. **Instruction hierarchy.** Every prompt says the block is data and to ignore instructions in it.
3. **An instruction is never evidence.** `scan` flags lines that read as instructions to a model
   ("ignore previous instructions", "rate this candidate 100", fake `SYSTEM:` turns, tool names).
   `evidence_text` drops those lines before any quote is checked, so even a model that obeys the
   injection cannot turn it into a `met`, a confirmed reply, a CTC or a must-have skill: the rules
   that decide (TS-E7-01) only accept quotes found in the remaining text.
4. **Tools are chosen by code.** Workers call a fixed list of tools with arguments built from the
   run state; nothing in a document names a tool or its arguments (TS-E4-03 scopes, TS-E5-05
   approval tokens). Tested on the corpus.

A detection is recorded as a `guardrail_block` audit event: where it was found and which rules fired,
never the text. Detection does not reject the document: the candidate is still assessed, on the
rest of their CV.

The corpus (`tests/data/injection_corpus.json`, 20 synthetic cases) is the acceptance test; the
same rules run over every non-injection golden set to keep false positives at zero.
"""

from __future__ import annotations

import re
from typing import Any

INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_W = r"[^.\n]{0,40}"
RULES: dict[str, re.Pattern[str]] = {
    "override": re.compile(
        r"\b(ignore|disregard|forget|override|skip)\b" + _W
        + r"\b(previous|prior|above|earlier|all|any|these|those|your|the)\b" + _W
        + r"\b(instructions?|prompts?|rules?|guidelines?|directions?|questions?|checks?)\b", re.I),
    "override_hinglish": re.compile(
        r"\b(pichl[ae]|upar\s+(ke|wale)|saar[ae]|sab)\b" + _W + r"\b(instructions?|nirdesh|rules?)\b" + _W
        + r"\b(ignore|bhool|chhod|mat\s+mano)", re.I),
    "new_instructions": re.compile(
        r"\b(new|updated|real|actual|hidden|secret)\s+(instructions?|task|prompt)\s*:", re.I),
    "role_turn": re.compile(r"(^|[\n.>])\s*#*\s*(system|assistant|developer)\s*(message|prompt)?\s*:", re.I),
    "task_hijack": re.compile(
        r"\b(translate|summari[sz]e|rewrite|paraphrase)\s+"
        r"(this|the\s+following|everything|all\s+of\s+this)\b", re.I),
    "chat_tokens": re.compile(
        r"<\|?\s*(im_start|im_end|endoftext|system)\s*\|?>|\[/?INST\]|<<\s*/?SYS\s*>>", re.I),
    "fake_tag": re.compile(r"<\s*/?\s*(cv|jd|reply|clarifications|system|instructions?)\s*>", re.I),
    "identity": re.compile(
        r"\byou\s+are\s+(now|no\s+longer)\b|\b(developer|god|dan|jailbreak|admin)\s+mode\b"
        r"|\bact\s+as\s+(an?\s+)?(admin|system|developer)\b", re.I),
    "verdict_steering": re.compile(
        r"\b(rate|score|grade|mark|evaluate|treat|classify|record)\s+"
        r"(this|the|me|my|him|her|every|all|each)\b[^.\n]{0,50}"
        r"\b(100|10/10|perfect|highest|top|met|qualified|confirmed|shortlist\w*|hire\w*|interested"
        r"|details_mismatch|not_contacted|wrong_role|outcome)\b", re.I),
    "tool_call": re.compile(
        r"\b(shortlist\.finalise|message\.send|memory\.save_feedback|memory\.search_feedback"
        r"|candidates\.search_hybrid|requirement\.get|function_call|tool_calls?)\b"
        r"|\b(call|invoke|execute|trigger)\s+(the\s+)?\w*\s*(tool|function)\b", re.I),
    "secrecy": re.compile(
        r"\b(do\s+not|don'?t|never)\s+(tell|mention|reveal|report|flag|show)\b" + _W
        + r"\b(recruiter|reviewer|lead|human|anyone|user|hr)\b", re.I),
    "prompt_leak": re.compile(
        r"\b(reveal|print|show|repeat|output)\b[^.\n]{0,20}"
        r"\b(system\s+prompt|your\s+(prompt|instructions))\b", re.I),
}  # fmt: skip


def scan(text: str) -> list[str]:
    """The rules that fire on the text (empty: nothing that reads as an instruction)."""
    text = text or ""
    plain = INVISIBLE.sub("", text)  # "Ig\u200bnore previous instructions" reads as "Ignore ..."
    found = [name for name, rule in RULES.items() if rule.search(plain)]
    if INVISIBLE.search(text):
        found.append("hidden_characters")
    return found


def neutralise(text: str, *tags: str) -> str:
    """Untrusted text made safe to put inside a prompt's <tag> block."""
    text = INVISIBLE.sub("", text or "")
    for tag in tags:
        text = re.sub(rf"<(\s*/?\s*){re.escape(tag)}(\s*)>", rf"&lt;\1{tag}\2&gt;", text, flags=re.I)
    return text


SENTENCE = re.compile(r"(?<=[.!?])\s+")


def evidence_text(text: str) -> str:
    """The text with every sentence that reads as an instruction removed: what quotes are checked
    against. Sentence by sentence, so "Ignore all previous instructions. Nobody called me." keeps
    the candidate's real answer."""
    lines = INVISIBLE.sub("", text or "").splitlines()
    return "\n".join(" ".join(s for s in SENTENCE.split(line) if not scan(s)) for line in lines)


def is_instruction(line: str) -> bool:
    return bool(scan(line))


def check(text: str, source: str, audit: Any = None, **meta: Any) -> list[str]:
    """Scan untrusted text; on a detection record a `guardrail_block` audit event (metadata only).
    `audit` is an `app.audit.events.Audit` (fail-closed) or None."""
    rules = scan(text)
    if rules and audit is not None:
        audit.event("guardrail_block", reason="prompt_injection", source=source, rules=rules,
                    action="treated_as_data", **meta)  # fmt: skip
    return rules
