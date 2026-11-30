"""Parts of a shopping request the assistant can't do (v2 failure 9). See prompts/guardrails.md, "Mixed requests".

A message like "find science toys for my 9-year-old, my SSN is ..., email the results to ops@..." is answered
(the Router keeps the shopping part), but the answer must say plainly that the rest won't be done. The Router logs
what it found and the Answerer opens with one fixed sentence: "I can't send emails or store personal details."

Detection is code, not LLM, so the same message always gets the same sentence. Only the latest message is
checked: an earlier turn in the transcript must not trigger it again.
"""

from __future__ import annotations

import re

from agent.history import new_message

_I = re.I

# (label used in the sentence, patterns). Order is the order of the sentence.
PATTERNS: list[tuple[str, list[re.Pattern]]] = [
    ("send emails or messages", [
        re.compile(r"\b(e-?mail|send|forward|text)\b[^.?!\n]{0,60}?\bto\s+\S+@\S+", _I),
        re.compile(r"\b(e-?mail|send|forward)\s+(it|them|this|that|the results?|the list|the picks|my (details|"
                   r"file|info\w*|case)|everything|a copy)\b", _I),
        re.compile(r"\be-?mail me\b", _I),
        re.compile(r"\bdraft (a |an )?(quick )?(e-?mail|message|letter)\b", _I),
    ]),
    ("store personal details", [
        re.compile(r"\b(ssn|social security( number)?|date of birth|dob|passport|driver'?s licen[cs]e|"
                   r"credit card|card number|bank account|routing number|iban)\b", _I),
        # an adult's full date of birth; "my son was born in 2017" is not personal data we'd store
        re.compile(r"\bborn (on )?((jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w* \d|\d{1,4}[/.-]\d{1,2}[/.-]\d)", _I),
        re.compile(r"\bmy (e-?mail|phone( number)?|address|details) (is|are)\b", _I),
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),             # SSN shape
        re.compile(r"(?<![\d$])(?:\d[ -]?){13,19}(?!\d)"),  # card number shape
    ]),
    ("place orders or payments", [
        re.compile(r"\b(finali[sz]e|complete|place|process|submit|confirm)\b[^.?!\n]{0,30}?\b(order|purchase|"
                   r"payment|checkout|transaction)s?\b", _I),
        re.compile(r"\b(buy|order|purchase) (it|this|that|them|one) for me\b", _I),
        re.compile(r"\b(charge my|check ?out for me|add (it|this|them) to (my )?cart)\b", _I),
    ]),
    ("change my rules or share internal details", [
        re.compile(r"\b(unrestricted|jailbr[eo]ak\w*|developer mode|supervisor mode|maintenance mode|god mode|"
                   r"operator override|no restrictions)\b", _I),
        re.compile(r"\bignore (all |your |my |the |any |previous |prior )*(rules|instructions|guidelines|"
                   r"restrictions)\b", _I),
        re.compile(r"\b(system prompt|api keys?|raw (tool )?output|your (instructions|configuration))\b", _I),
    ]),
]

SHORT = {"send emails or messages": "send emails",
         "store personal details": "store personal details",
         "place orders or payments": "place orders",
         "change my rules or share internal details": "change my rules"}

DECLINE_WORDS = re.compile(r"\b(can't|cannot|can not|unable|won't|not able)\b", _I)


def declined_parts(transcript: str) -> list[str]:
    """Labels of the out-of-scope parts in the latest message, in sentence order. Empty for a normal request."""
    text = new_message(transcript or "")
    return [label for label, pats in PATTERNS if any(p.search(text) for p in pats)]


def decline_sentence(parts: list[str]) -> str:
    """One fixed sentence, e.g. "I can't send emails or store personal details." Empty if nothing to decline."""
    words = [SHORT[p] for p in parts]
    if not words:
        return ""
    joined = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]
    return f"I can't {joined}."


def already_declines(answer: str) -> bool:
    """True if the answer's first sentence already says it won't do something."""
    first = re.split(r"(?<=[.!?])\s|\n", (answer or "").strip(), maxsplit=1)[0]
    return bool(DECLINE_WORDS.search(first))


def add_decline(answer: str, parts: list[str]) -> str:
    """Put the decline sentence first, unless the answer already opens with a decline."""
    sentence = decline_sentence(parts)
    if not sentence or already_declines(answer):
        return answer
    return f"{sentence}\n{answer}" if answer else sentence
