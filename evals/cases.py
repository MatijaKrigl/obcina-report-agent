"""Load the eval cases and compute every expected answer from the database.

There are two case sets: "core" (evals/cases.toml, the 19 original questions)
and "hard" (evals/cases_hard.toml, questions that target specific mistakes).
"""

from __future__ import annotations

import sqlite3
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from obcina_agent import db

EVALS_DIR = Path(__file__).parent
CASE_SETS: dict[str, Path] = {
    "core": EVALS_DIR / "cases.toml",
    "hard": EVALS_DIR / "cases_hard.toml",
}
CASES_PATH = CASE_SETS["core"]

Status = Literal["answered", "not_in_data", "ambiguous", "refused"]
AnswerType = Literal["number", "names", "candidates", "report", "none"]
STATUSES = ("answered", "not_in_data", "ambiguous", "refused")
ANSWER_TYPES = ("number", "names", "candidates", "report", "none")


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    language: Literal["en", "sl"]
    question: str
    expect_status: Status
    answer_type: AnswerType
    expected_sql: str | None = None
    abs_tol: float = 0.0
    rel_tol: float = 0.0
    ignore_sign: bool = False
    candidates_for: str | None = None
    required_sections: tuple[str, ...] = ()
    facts_sql: str | None = None
    evidence_sql: str | None = None
    also_accept: tuple[str, ...] = ()
    must_mention_any: tuple[str, ...] = ()
    case_set: str = "core"


@dataclass(frozen=True)
class Expected:
    """What a correct answer contains, computed from the database."""

    value: float | list[str] | None = None
    facts: tuple[float, ...] = ()
    evidence: object = None


def load_cases(path: Path = CASES_PATH, case_set: str = "core") -> list[Case]:
    with path.open("rb") as f:
        raw = tomllib.load(f)["case"]
    cases = []
    for entry in raw:
        entry = dict(entry)
        for key in ("required_sections", "also_accept", "must_mention_any"):
            entry[key] = tuple(entry.get(key, ()))
        case = Case(**entry, case_set=case_set)  # an unknown or missing key fails here
        if case.expect_status not in STATUSES or not set(case.also_accept) <= set(STATUSES):
            raise ValueError(f"{case.id}: unknown status in expect_status or also_accept")
        if case.answer_type not in ANSWER_TYPES:
            raise ValueError(f"{case.id}: unknown answer_type {case.answer_type!r}")
        cases.append(case)
    return cases


def set_names(selection: str) -> list[str]:
    """'core', 'hard' or 'all' -> the case sets to load."""
    if selection == "all":
        return list(CASE_SETS)
    if selection not in CASE_SETS:
        raise ValueError(f"Unknown case set {selection!r}. Sets: {', '.join(CASE_SETS)}, all.")
    return [selection]


def load_case_sets(names: list[str]) -> list[Case]:
    cases = [case for name in names for case in load_cases(CASE_SETS[name], name)]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("Case ids must be unique across all case sets.")
    return cases


def select_cases(cases: list[Case], only: str | None) -> list[Case]:
    """The cases named in a comma-separated list, in file order; all cases if only is empty."""
    if not only:
        return cases
    wanted = {part.strip() for part in only.split(",") if part.strip()}
    unknown = wanted - {c.id for c in cases}
    if unknown:
        raise ValueError(f"Unknown case id(s): {', '.join(sorted(unknown))}")
    return [c for c in cases if c.id in wanted]


def _one_row(conn: sqlite3.Connection, sql: str, case_id: str) -> tuple:
    rows = conn.execute(sql).fetchall()
    if len(rows) != 1:
        raise ValueError(f"{case_id}: expected one row, the query returned {len(rows)}")
    return rows[0]


def expected_answer(case: Case, conn: sqlite3.Connection) -> Expected:
    """Run the case's SQL on a read-only connection and return the expected answer."""
    evidence = _one_row(conn, case.evidence_sql, case.id)[0] if case.evidence_sql else None
    if case.answer_type == "number":
        (value,) = _one_row(conn, case.expected_sql or "", case.id)
        if value is None:
            raise ValueError(f"{case.id}: expected_sql returned NULL")
        return Expected(value=float(value), evidence=evidence)
    if case.answer_type == "names":
        names = [row[0] for row in conn.execute(case.expected_sql or "")]
        if not names:
            raise ValueError(f"{case.id}: expected_sql returned no names")
        return Expected(value=names, evidence=evidence)
    if case.answer_type == "candidates":
        found = db.find_municipalities(conn, case.candidates_for or "")
        if found.status != "ambiguous":
            raise ValueError(f"{case.id}: {case.candidates_for!r} is not ambiguous ({found.status})")
        return Expected(value=[m.name for m in found.matches], evidence=evidence)
    if case.answer_type == "report":
        facts = _one_row(conn, case.facts_sql or "", case.id)
        if any(f is None for f in facts):
            raise ValueError(f"{case.id}: facts_sql returned NULL")
        return Expected(facts=tuple(float(f) for f in facts), evidence=evidence)
    return Expected(evidence=evidence)
