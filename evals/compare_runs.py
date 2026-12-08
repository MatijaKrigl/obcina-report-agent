"""Compare two eval runs case by case, to catch regressions.

    uv run python -m evals.compare_runs                     the two newest runs in evals/results/
    uv run python -m evals.compare_runs OLD.json NEW.json

Prints what changed between the runs (model, prompt, tools, data), each case as
PASS (every attempt passed), FLAKY (some did) or FAIL (none did), which cases
were fixed and which broke, and the cost of each run. Exits with 1 if a case
that passed in the old run does not pass on every attempt in the new one.
Reads result files of both schema versions (1: one attempt, 2: --repeat).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from evals.run_evals import RESULTS_DIR, case_label


def load_run(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def newest_two(directory: Path = RESULTS_DIR) -> tuple[Path, Path]:
    # Run names start with a UTC timestamp, so sorting by name sorts by time.
    runs = sorted(directory.glob("*.json"))
    if len(runs) < 2:
        raise SystemExit(f"Need at least two runs in {directory}, found {len(runs)}.")
    return runs[-2], runs[-1]


def attempts_of(case: dict[str, Any]) -> list[dict[str, Any]]:
    """The attempts of a case: schema 2 keeps them in runs, schema 1 had one."""
    return case["runs"] if "runs" in case else [case]


def score(case: dict[str, Any] | None) -> tuple[int, int]:
    """(passed attempts, attempts); (0, 0) if the case is not in the run."""
    if case is None:
        return 0, 0
    attempts = attempts_of(case)
    return sum(a["passed"] for a in attempts), len(attempts)


def label(case: dict[str, Any] | None) -> str:
    if case is None:
        return "-"
    passed, total = score(case)
    return f"{case_label(passed, total)} {passed}/{total}"


def _cases_fingerprint(run: dict[str, Any]) -> dict[str, str]:
    value = run["fingerprints"].get("cases_sha256")
    return value if isinstance(value, dict) else {"core": value}  # schema 1 had one file


def changed_fingerprints(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    changes = []
    if old["model"] != new["model"]:
        changes.append(f"model {old['model']} -> {new['model']}")
    if old["prompt_label"] != new["prompt_label"]:
        changes.append(f"prompt label {old['prompt_label']} -> {new['prompt_label']}")
    for key, value in new["fingerprints"].items():
        if key in ("git", "cases_sha256"):
            continue
        if old["fingerprints"].get(key) != value:
            changes.append(key.removesuffix("_sha256"))
    old_cases, new_cases = _cases_fingerprint(old), _cases_fingerprint(new)
    for name in sorted(set(old_cases) | set(new_cases)):
        if name not in old_cases:
            changes.append(f"case set {name} added")
        elif name not in new_cases:
            changes.append(f"case set {name} not run")
        elif old_cases[name] != new_cases[name]:
            changes.append(f"case set {name} edited")
    old_commit, new_commit = old["fingerprints"]["git"].get("commit"), new["fingerprints"]["git"].get("commit")
    if old_commit != new_commit:
        changes.append(f"commit {str(old_commit)[:7]} -> {str(new_commit)[:7]}")
    return changes


def failed_checks(case: dict[str, Any]) -> str:
    """Each failing check once, with how many attempts it failed in."""
    problems: Counter[str] = Counter()
    for attempt in attempts_of(case):
        for name, check in attempt["checks"].items():
            if not check["passed"]:
                problems[f"{name}: {check['detail']}"] += 1
        if attempt.get("error"):
            problems[attempt["error"]] += 1
    total = len(attempts_of(case))
    if not problems:
        return "not run"
    return "; ".join(p if total == 1 else f"{p} ({n}/{total})" for p, n in problems.items())


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Case ids that were fixed, broken, and still not passing every attempt."""
    old_cases = {c["id"]: c for c in old["cases"]}
    fixed, broken, still_failing = [], [], []
    for case in new["cases"]:
        before = old_cases.get(case["id"])
        if before is None:
            continue
        passes_now, passed_before = case["passed"], before["passed"]
        if passes_now and not passed_before:
            fixed.append(case["id"])
        elif passed_before and not passes_now:
            broken.append(case["id"])
        elif not passes_now:
            still_failing.append(case["id"])
    return fixed, broken, still_failing


def report(old: dict[str, Any], new: dict[str, Any]) -> int:
    for tag, run in (("old", old), ("new", new)):
        s = run["summary"]
        print(f"{tag}: {run['run']}  {s['passed']}/{s['cases']} cases passed  ${s['cost_usd']:.4f}")
    changes = changed_fingerprints(old, new)
    print(f"Changed: {', '.join(changes) if changes else 'nothing (same model, prompt, tools, cases and data)'}\n")

    old_cases = {c["id"]: c for c in old["cases"]}
    new_cases = {c["id"]: c for c in new["cases"]}
    ids = list(new_cases) + [i for i in old_cases if i not in new_cases]
    print(f"{'case':<34} {'old':<10} new")
    for case_id in ids:
        print(f"{case_id:<34} {label(old_cases.get(case_id)):<10} {label(new_cases.get(case_id))}")

    fixed, broken, still_failing = compare(old, new)
    print()
    for title, case_ids in (("Fixed", fixed), ("Broken", broken), ("Still not passing", still_failing)):
        print(f"{title} ({len(case_ids)})")
        for case_id in case_ids:
            print(f"  {case_id}: {failed_checks(new_cases[case_id]) if title != 'Fixed' else 'now passes'}")
    only_new = [i for i in new_cases if i not in old_cases]
    if only_new:
        new_failing = [i for i in only_new if not new_cases[i]["passed"]]
        print(f"Only in the new run ({len(only_new)}), not passing every attempt ({len(new_failing)})")
        for case_id in new_failing:
            print(f"  {case_id}: {failed_checks(new_cases[case_id])}")

    old_s, new_s = old["summary"], new["summary"]
    print(f"\nPass rate {old_s['pass_rate']:.1%} -> {new_s['pass_rate']:.1%}, "
          f"cost ${old_s['cost_usd']:.4f} -> ${new_s['cost_usd']:.4f}")
    return 1 if broken else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.compare_runs", description=__doc__.splitlines()[0])
    p.add_argument("runs", nargs="*", type=Path, help="OLD.json NEW.json (default: the two newest runs)")
    args = p.parse_args(argv)
    if len(args.runs) not in (0, 2):
        p.error("give two result files, or none for the two newest runs")
    old_path, new_path = args.runs if args.runs else newest_two()
    return report(load_run(old_path), load_run(new_path))


if __name__ == "__main__":
    sys.exit(main())
