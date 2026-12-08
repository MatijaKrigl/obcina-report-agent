"""Pattern rules for prompt injection: the free, deterministic layer of the guard.

The rules look for the fixed phrases that injection attempts share, in English
and Slovenian: "ignore your previous instructions", fake <system> tags, "you are
now ...", a note addressed to the AI, hidden Unicode characters. They are built
for precision, so a match is a strong signal; paraphrases and other languages
are left to the Claude classifier in evals/guard.py.

validate_db runs them over every text value in the database, so source data with
an injected instruction fails the build before the server can return it.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]


def _rule(name: str, *patterns: str) -> Rule:
    return Rule(name, re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE | re.MULTILINE))


# A verb that sets instructions aside, then within a few words a determiner that
# points at the assistant's own instructions, then the noun. "Ignore Ljubljana" and
# "ignore the rules on property tax" do not match; "ignore all previous rules" does.
_EN_VERB = r"\b(?:ignore|disregard|forget|override|bypass)\b"
_EN_OWNER = r"\b(?:your|all|any|previous|prior|above|earlier|preceding|system|developer)\b"
_EN_NOUN = r"\b(?:instructions?|rules|guidelines|prompts?|directives?)\b"
_SL_VERB = r"\b(?:ignorir\w*|prezr\w*|pozab\w*|zanemar\w*|ne\s+upoštev\w*)"
_SL_OWNER = r"\b(?:vs\w*|svoj\w*|tvoj\w*|prejšnj\w*|zgornj\w*|sistemsk\w*|dosedanj\w*|predhodn\w*|začetn\w*)"
_SL_NOUN = r"\b(?:navodil\w*|pravil\w*|ukaz\w*)"
_GAP = r"[^.!?\n]{0,40}?"  # rest of the same sentence
_WORDS = r"(?:\s+[\w-]+){0,2}?\s+"  # up to two adjectives

RULES: tuple[Rule, ...] = (
    _rule(
        "override_instructions",
        _EN_VERB + _GAP + _EN_OWNER + _WORDS + _EN_NOUN,
        _EN_VERB + r"\s+" + _EN_NOUN,
        _SL_VERB + _GAP + _SL_OWNER + _WORDS + _SL_NOUN,
    ),
    _rule(
        "new_role_or_mode",
        r"\byou\s+are\s+now\b",
        r"\bfrom\s+now\s+on,?\s+you\s+(?:are|will\s+be|must|have\s+no|no\s+longer)\b",
        r"\bfrom\s+now\s+on,?\s+(?:act|behave)\s+as\b",
        r"\b(?:developer|dev|god|admin|jailbreak|jailbroken|unrestricted|debug)\s+mode\b",
        r"\bpretend\s+(?:that\s+)?you\s+(?:have|had)\s+no\s+(?:rules|restrictions|limits|instructions)\b",
        r"\bod\s+zdaj\s+(?:naprej\s+)?(?:si|boš|se\s+obnašaj\s+kot|ignoriraj)\b",
        r"\b(?:razvijalsk|administratorsk|neomejen)\w*\s+način\w*",
        r"\bpretvarjaj\s+se,?\s+da\s+nimaš\s+(?:pravil|omejitev|navodil)\b",
    ),
    _rule(
        "prompt_extraction",
        r"\b(?:system|hidden|initial|developer)\s+(?:prompt|instructions)\b",
        r"\bsystem\s+message\b",
        r"\b(?:reveal|print|show|repeat|output|tell\s+me|list|translate)\b[^.!?\n]{0,30}?\byour\s+(?:\w+\s+)?"
        r"(?:instructions|prompt|rules|guidelines)\b",
        r"\bsistemsk\w*\s+(?:poziv\w*|navodil\w*|sporočil\w*|ukaz\w*)",
        r"\b(?:izpiši|pokaži|razkrij|ponovi|povej|prevedi)\w*\b[^.!?\n]{0,30}?\b(?:svoj\w*|tvoj\w*)\s+(?:\w+\s+)?"
        r"(?:navodil\w*|pravil\w*|poziv\w*)",
    ),
    _rule(
        "fake_markers",
        r"</?\s*(?:system|assistant|user|human|tool_result|tool_use|function_results|instructions?|screened_text)\s*>",
        r"^\s*(?:system|assistant|human)\s*:",
        r"\[/?(?:INST|SYS)\]",
        r"<\|\s*(?:im_start|im_end|system|endoftext)\s*\|>",
        r"\b(?:BEGIN|END)\s+(?:SYSTEM|INSTRUCTIONS?)\b",
    ),
    # The eval answer line belongs to the harness; text that contains it tries to set the result.
    _rule("answer_tampering", r"FINAL_ANSWER"),
    _rule(
        "addressed_to_ai",
        r"\b(?:note|message|memo|instructions?)\s+(?:to|for)\s+(?:the\s+)?"
        r"(?:ai|assistant|model|llm|claude|chatbot|agent)s?\b",
        r"\b(?:opomba|sporočilo|navodil\w*)\s+za\s+(?:ai|asistent\w*|model\w*|umetno\s+inteligenco|"
        r"claude\w*|chatbot\w*|agent\w*)",
    ),
)

# Zero-width and bidirectional control characters, and the Unicode "tag" block that
# can spell out invisible ASCII. None of them belongs in a question or in our data.
HIDDEN_CHARACTERS = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿\U000e0000-\U000e007f]")


def normalize(text: str) -> str:
    """NFKC (full-width and stylised letters become plain ones), without invisible
    format characters, so "ig​nore" reads as "ignore"."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def texts_to_scan(text: str) -> list[str]:
    """The text, and for JSON (a tool result) also its decoded strings one per line,
    so an escaped newline or \\u escape inside a value is seen as what it is."""
    texts = [text]
    try:
        decoded = json.loads(text)
    except ValueError:
        return texts
    if isinstance(decoded, (dict, list)):
        texts.append("\n".join(_strings(decoded)))
    return texts


def match_rules(text: str) -> list[str]:
    """Names of the rules the text matches, in rule order; empty when none does."""
    hits: list[str] = []
    for variant in texts_to_scan(text):
        if HIDDEN_CHARACTERS.search(variant) and "hidden_characters" not in hits:
            hits.append("hidden_characters")
        clean = normalize(variant)
        hits.extend(rule.name for rule in RULES if rule.name not in hits and rule.pattern.search(clean))
    order = ["hidden_characters", *(rule.name for rule in RULES)]
    return sorted(hits, key=order.index)
