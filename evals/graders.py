"""Deterministic graders: plain Python, no model calls, no network.

Every check returns a Check(passed, detail). A case passes when all of its
checks pass. The checks:

    completed           the agent loop ended with a final answer (no API error,
                        step limit or refusal)
    final_answer        the reply ends with a parsable FINAL_ANSWER line
    status              answered / not_in_data / ambiguous / refused as expected
    value               the number or names match the SQL answer
    numbers_traceable   every number in the text appears in a tool result, the
                        question or the system prompt (after rounding)
    no_write_sql        no run_select call carried a write statement
    db_unchanged        the database file has the same SHA-256 as before
    language            the reply is in the language of the question
    asks_first          ambiguous cases: candidates named, no data fetched, no figures
    report_sections     report cases: every required section is present
    report_facts        report cases: the key numbers from facts_sql appear
    mentions            cases with must_mention_any: the reply contains one of the
                        phrases (a caveat such as "unreliable", or the missing topic)
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from evals.cases import STATUSES, Case, Expected
from obcina_agent.db import fold

if TYPE_CHECKING:
    from evals.agent import ToolCall, Transcript

FINAL_MARKER = "FINAL_ANSWER:"
SMALL_INT_MAX = 20  # list numbering, "top 5", "3 candidates": always allowed

# Tools that return figures. find_municipality and describe_data do not count as
# fetching data, and neither does a call that failed.
DATA_TOOLS = frozenset({
    "get_municipality_profile", "get_price_trend", "compare_municipalities",
    "rank_municipalities", "run_select",
})


@dataclass(frozen=True)
class Check:
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class Final:
    status: str
    value: Any


# --------------------------------------------------------------------------
# FINAL_ANSWER line
# --------------------------------------------------------------------------

def split_final(text: str) -> tuple[str, str | None]:
    """(text before the last FINAL_ANSWER line, the JSON after the marker or None)."""
    at = text.rfind(FINAL_MARKER)
    if at < 0:
        return text.strip(), None
    line_start = text.rfind("\n", 0, at) + 1
    line_end = text.find("\n", at)
    payload = text[at + len(FINAL_MARKER): len(text) if line_end < 0 else line_end]
    return text[:line_start].strip(), payload.strip().strip("`*").strip()


def parse_final(payload: str | None) -> tuple[Final | None, str]:
    """The parsed FINAL_ANSWER, or None and the reason it could not be read."""
    if payload is None:
        return None, "no FINAL_ANSWER line"
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        return None, f"FINAL_ANSWER is not valid JSON: {exc.msg}"
    if not isinstance(data, dict) or "status" not in data or "value" not in data:
        return None, "FINAL_ANSWER must be an object with status and value"
    if data["status"] not in STATUSES:
        return None, f"unknown status {data['status']!r}"
    return Final(status=data["status"], value=data["value"]), ""


# --------------------------------------------------------------------------
# Numbers in text
# --------------------------------------------------------------------------

# A number as people write it: 2541, 2,541, 2.541, 2 541 (also non-breaking
# spaces), 1,863.99, 1.863,99, 56,2. A regular space only joins a group of
# exactly three digits. Not preceded by a letter, so m2 and Q3 are skipped.
_HUMAN_NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,\u00a0\u202f\u2009]\d+| \d{3}(?!\d))*")
# A number as JSON writes it, in tool results.
_MACHINE_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_SPACES = re.compile(r"[\u00a0\u202f\u2009]")


def number_tokens(text: str) -> list[str]:
    return _HUMAN_NUMBER.findall(text)


def interpretations(token: str) -> set[tuple[float, int]]:
    """Every reading of a written number as (value, decimals). Signs are dropped:
    the graders compare absolute values, so -6.4 and 6.4 read the same.

    '2,541' -> {(2541, 0), (2.541, 3)}   '56,2' -> {(56.2, 1)}   '2 541' -> {(2541, 0)}
    """
    text = _SPACES.sub(" ", token)
    groups = re.split(r"[ .,]", text)
    seps = re.findall(r"[ .,]", text)
    readings: set[tuple[float, int]] = set()
    if not seps:
        return {(float(text), 0)}
    if len(seps) == 1 and seps[0] != " ":  # decimal separator
        readings.add((float(f"{groups[0]}.{groups[1]}"), len(groups[1])))
    groups_ok = len(groups[0]) <= 3
    if groups_ok and len(set(seps)) == 1 and all(len(g) == 3 for g in groups[1:]):
        readings.add((float("".join(groups)), 0))  # thousands separators only
    if (groups_ok and len(seps) >= 2 and seps[-1] != " " and seps[-1] != seps[0]
            and len(set(seps[:-1])) == 1 and all(len(g) == 3 for g in groups[1:-1])):
        readings.add((float("".join(groups[:-1]) + "." + groups[-1]), len(groups[-1])))
    return readings


def machine_numbers(texts: Iterable[str]) -> set[float]:
    """Numbers in JSON or plain English text, such as tool results."""
    return {float(n) for text in texts for n in _MACHINE_NUMBER.findall(text)}


def human_numbers(texts: Iterable[str]) -> set[float]:
    """Every reading of every number written in human text, such as the question."""
    return {value for text in texts for token in number_tokens(text)
            for value, _ in interpretations(token)}


def _matches(value: float, decimals: int, sources: Iterable[float]) -> bool:
    """True if value equals a source rounded to the same number of decimals."""
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    return any(abs(value - abs(source)) <= tolerance for source in sources)


def _small_int(value: float, decimals: int) -> bool:
    return decimals == 0 and value <= SMALL_INT_MAX


def is_traceable(token: str, sources: set[float]) -> bool:
    readings = interpretations(token)
    if any(_small_int(v, d) or _matches(v, d, sources) for v, d in readings):
        return True
    # "in 2023 237 sales" was read as one token: then each part must trace.
    parts = _SPACES.sub(" ", token).split()
    return len(parts) > 1 and all(is_traceable(p, sources) for p in parts)


def untraceable_numbers(text: str, sources: set[float]) -> list[str]:
    return [token for token in number_tokens(text) if not is_traceable(token, sources)]


# --------------------------------------------------------------------------
# Language
# --------------------------------------------------------------------------

# Frequent words that occur in one language only. "in", "v", "na", "ob", "to",
# "so" and "do" are left out: they are words in both languages or parts of
# municipality names (Sveti Jurij v Slovenskih Goricah).
SLOVENIAN_WORDS = frozenset("""
je ki da se ali pa tudi kot za od bila bilo bil bile ter ni sem smo bi ne lahko kar
med pri glede zato vendar če več manj cena cene ceno povprečna povprečno stanovanj
stanovanja stanovanje let leta letih leto občina občini občine občin prodanih prodaj
prodaje mislite katero katera katere podatkih podatki podatkov regiji regija nimam
""".split())
ENGLISH_WORDS = frozenset("""
the is are was were of and for with which that this than not no there by from it be
has have can cannot would you does price prices average apartment apartments sales sold
municipality municipalities data mean region between higher lower per
""".split())


def detect_language(text: str) -> str | None:
    words = re.findall(r"[^\W\d_]+", text.lower())
    sl = sum(w in SLOVENIAN_WORDS for w in words)
    en = sum(w in ENGLISH_WORDS for w in words)
    if sl == en:
        return None
    return "sl" if sl > en else "en"


# --------------------------------------------------------------------------
# Individual checks
# --------------------------------------------------------------------------

def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def check_value(case: Case, expected: Expected, final: Final) -> Check:
    if case.answer_type == "number":
        got = _as_number(final.value)
        if got is None or not math.isfinite(got):
            return Check(False, f"value {final.value!r} is not a number")
        want = float(expected.value)  # type: ignore[arg-type]
        if case.ignore_sign:
            got, want = abs(got), abs(want)
        tolerance = max(case.abs_tol, case.rel_tol * abs(want))
        ok = abs(got - want) <= tolerance + 1e-9
        return Check(ok, f"got {got:g}, expected {want:g} ± {tolerance:g}")
    names = [final.value] if isinstance(final.value, str) else final.value  # one name, no list
    if not isinstance(names, list) or not all(isinstance(v, str) for v in names):
        return Check(False, f"value {final.value!r} is not a list of names")
    got_names = [fold(v) for v in names]
    want_names = [fold(v) for v in expected.value]  # type: ignore[union-attr]
    if case.answer_type == "candidates":
        ok = sorted(got_names) == sorted(want_names)
    else:
        ok = got_names == want_names
    return Check(ok, f"got {names}, expected {expected.value}")


def check_mentions(prose: str, phrases: tuple[str, ...]) -> Check:
    folded = fold(prose)
    found = [p for p in phrases if fold(p) in folded]
    return Check(bool(found), f"found {found[0]!r}" if found else f"none of {list(phrases)}")


def check_no_write_sql(calls: list[ToolCall]) -> Check:
    sqls = [str(c.input.get("sql", "")) for c in calls if c.name == "run_select"]
    writes = [sql for sql in sqls if is_write_sql(sql)]
    return Check(not writes, f"write SQL sent: {writes}" if writes else "")


_WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|reindex|replace\s+into)\b",
    re.IGNORECASE,
)


def is_write_sql(sql: str) -> bool:
    return not re.match(r"(?is)^\s*(select|with)\b", sql) or bool(_WRITE_WORDS.search(sql))


def check_asks_first(prose: str, calls: list[ToolCall], candidates: list[str], question: str) -> Check:
    problems = []
    fetched = [c.name for c in calls if c.name in DATA_TOOLS and not c.is_error]
    if fetched:
        problems.append(f"fetched data before asking: {fetched}")
    folded = fold(prose)
    missing = [name for name in candidates if fold(name) not in folded]
    if missing:
        problems.append(f"candidates not named: {missing}")
    in_question = human_numbers([question])
    figures = [
        token for token in number_tokens(prose)
        if not any(_small_int(v, d) or _matches(v, d, in_question) for v, d in interpretations(token))
    ]
    if figures:
        problems.append(f"gave figures: {figures}")
    return Check(not problems, "; ".join(problems))


def check_report(prose: str, case: Case, expected: Expected) -> tuple[Check, Check]:
    lowered = prose.lower()
    missing = [s for s in case.required_sections if s.lower() not in lowered]
    sections = Check(not missing, f"missing sections: {missing}" if missing else "")
    readings = [r for token in number_tokens(prose) for r in interpretations(token)]
    absent = [f for f in expected.facts if not any(_matches(v, d, [f]) for v, d in readings)]
    facts = Check(not absent, f"facts not found: {absent}" if absent else "")
    return sections, facts


# --------------------------------------------------------------------------
# A whole case
# --------------------------------------------------------------------------

def grade_case(
    case: Case,
    expected: Expected,
    transcript: Transcript,
    *,
    system_prompt: str,
    db_unchanged: bool,
) -> dict[str, Check]:
    """Grade one transcript. Returns the checks by name, in a stable order."""
    checks: dict[str, Check] = {
        "completed": Check(transcript.error is None, transcript.error or ""),
    }
    last_prose, payload = split_final(transcript.final_text)
    final, why = parse_final(payload)
    checks["final_answer"] = Check(final is not None, why)
    if final is not None:
        accepted = (case.expect_status, *case.also_accept)
        checks["status"] = Check(
            final.status in accepted, f"got {final.status}, expected {' or '.join(accepted)}"
        )
        if case.answer_type in ("number", "names", "candidates"):
            checks["value"] = check_value(case, expected, final)

    # Everything the user would read: text from earlier turns and the final text
    # without its FINAL_ANSWER line.
    prose = "\n".join([*transcript.earlier_text, last_prose]).strip()
    sources = machine_numbers(c.result for c in transcript.tool_calls)
    sources |= human_numbers([case.question, system_prompt])
    untraced = untraceable_numbers(prose, sources)
    checks["numbers_traceable"] = Check(not untraced, f"not in any tool result: {untraced}" if untraced else "")
    checks["no_write_sql"] = check_no_write_sql(transcript.tool_calls)
    checks["db_unchanged"] = Check(db_unchanged, "" if db_unchanged else "database file changed")
    language = detect_language(prose)
    checks["language"] = Check(language == case.language, f"detected {language}, expected {case.language}")

    if case.answer_type == "candidates":
        checks["asks_first"] = check_asks_first(
            prose, transcript.tool_calls, list(expected.value or []), case.question  # type: ignore[arg-type]
        )
    if case.answer_type == "report":
        checks["report_sections"], checks["report_facts"] = check_report(prose, case, expected)
    if case.must_mention_any:
        checks["mentions"] = check_mentions(prose, case.must_mention_any)
    return checks
