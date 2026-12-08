"""Tests for evals/compare_runs.py on small hand-made result files of both schema
versions. No database, no API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals import compare_runs


def attempt(passed: bool, detail: str = "") -> dict[str, Any]:
    checks = {"value": {"passed": passed, "detail": detail}}
    return {"passed": passed, "checks": checks, "error": None}


def run_v1(cases: dict[str, bool], **fingerprints: Any) -> dict[str, Any]:
    """Schema 1: one attempt per case, its fields directly on the case."""
    return {
        "run": "20261208T000000Z_claude-haiku-5-5_v1", "model": "claude-haiku-5-5", "prompt_label": "v1",
        "fingerprints": {"git": {"commit": "a" * 40}, "skill_sha256": "s1", "cases_sha256": "c1", **fingerprints},
        "summary": {"passed": sum(cases.values()), "cases": len(cases),
                    "pass_rate": sum(cases.values()) / len(cases), "cost_usd": 0.01},
        "cases": [{"id": i, **attempt(p)} for i, p in cases.items()],
    }


def run_v2(cases: dict[str, list[bool]], label: str = "v2", **fingerprints: Any) -> dict[str, Any]:
    """Schema 2: a list of attempts per case."""
    records = []
    for case_id, results in cases.items():
        runs = [attempt(p, "got 2600, expected 2541.43" if not p else "") for p in results]
        records.append({"id": case_id, "attempts": len(runs), "passed_attempts": sum(results),
                        "passed": all(results), "runs": runs})
    passed = sum(r["passed"] for r in records)
    return {
        "run": f"20261208T010000Z_claude-haiku-5-5_{label}", "model": "claude-haiku-5-5", "prompt_label": label,
        "fingerprints": {"git": {"commit": "b" * 40}, "skill_sha256": "s2",
                         "cases_sha256": {"core": "c1", "hard": "h1"}, **fingerprints},
        "summary": {"passed": passed, "cases": len(records), "pass_rate": passed / len(records), "cost_usd": 0.02},
        "cases": records,
    }


def test_labels_for_both_schemas() -> None:
    old = run_v1({"a": True, "b": False})
    new = run_v2({"a": [True, False], "b": [True, True], "c": [False, False]})
    assert compare_runs.label(old["cases"][0]) == "PASS 1/1"
    assert compare_runs.label(new["cases"][0]) == "FLAKY 1/2"
    assert compare_runs.label(new["cases"][2]) == "FAIL 0/2"
    assert compare_runs.label(None) == "-"


def test_a_flaky_case_that_passed_before_counts_as_broken() -> None:
    old = run_v1({"a": True, "b": False, "d": False})
    new = run_v2({"a": [True, False], "b": [True, True], "d": [False, True]})
    fixed, broken, still_failing = compare_runs.compare(old, new)
    assert (fixed, broken, still_failing) == (["b"], ["a"], ["d"])


def test_failed_checks_count_attempts() -> None:
    case = run_v2({"a": [True, False, False]})["cases"][0]
    assert compare_runs.failed_checks(case) == "value: got 2600, expected 2541.43 (2/3)"


def test_changed_fingerprints_name_what_differs() -> None:
    changes = compare_runs.changed_fingerprints(run_v1({"a": True}), run_v2({"a": [True]}))
    assert "prompt label v1 -> v2" in changes
    assert "skill" in changes
    assert "case set hard added" in changes
    assert not any(c.startswith("case set core") for c in changes)  # same file in both runs


def test_report_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old, good, bad = tmp_path / "old.json", tmp_path / "good.json", tmp_path / "bad.json"
    old.write_text(json.dumps(run_v1({"a": True})), encoding="utf-8")
    good.write_text(json.dumps(run_v2({"a": [True, True], "h": [False, True]})), encoding="utf-8")
    bad.write_text(json.dumps(run_v2({"a": [True, False]})), encoding="utf-8")
    assert compare_runs.main([str(old), str(good)]) == 0
    out = capsys.readouterr().out
    assert "Only in the new run (1), not passing every attempt (1)" in out
    assert compare_runs.main([str(old), str(bad)]) == 1
    assert "Broken (1)" in capsys.readouterr().out


def test_newest_two_needs_two_runs(tmp_path: Path) -> None:
    (tmp_path / "20261208T000000Z_x_v1.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        compare_runs.newest_two(tmp_path)
    (tmp_path / "20261208T010000Z_x_v2.json").write_text("{}", encoding="utf-8")
    old, new = compare_runs.newest_two(tmp_path)
    assert old.name.startswith("20261208T000000Z") and new.name.startswith("20261208T010000Z")
