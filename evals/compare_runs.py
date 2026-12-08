"""Compare two eval runs case by case, to catch regressions.

    uv run python -m evals.compare_runs                     the two newest runs in evals/results/
    uv run python -m evals.compare_runs OLD.json NEW.json

Prints what changed between the runs (model, prompt, tools, data), which cases
were fixed and which broke, and the cost of each run. Exits with 1 if a case
that passed in the old run fails in the new one, so it can guard a CI job.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.run_evals import RESULTS_DIR


def load_run(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def newest_two(directory: Path = RESULTS_DIR) -> tuple[Path, Path]:
    # Run names start with a UTC timestamp, so sorting by name sorts by time.
    runs = sorted(directory.glob("*.json"))
    if len(runs) < 2:
        raise SystemExit(f"Need at least two runs in {directory}, found {len(runs)}.")
    return runs[-2], runs[-1]


def changed_fingerprints(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    changes = []
    if old["model"] != new["model"]:
        changes.append(f"model {old['model']} -> {new['model']}")
    if old["prompt_label"] != new["prompt_label"]:
        changes.append(f"prompt label {old['prompt_label']} -> {new['prompt_label']}")
    for key, value in new["fingerprints"].items():
        if key == "git":
            continue
        if old["fingerprints"].get(key) != value:
            changes.append(key.removesuffix("_sha256"))
    old_commit, new_commit = old["fingerprints"]["git"].get("commit"), new["fingerprints"]["git"].get("commit")
    if old_commit != new_commit:
        changes.append(f"commit {str(old_commit)[:7]} -> {str(new_commit)[:7]}")
    return changes


def failed_checks(case: dict[str, Any]) -> str:
    details = [f"{name}: {c['detail']}" for name, c in case["checks"].items() if not c["passed"]]
    if case.get("error"):
        details.append(case["error"])
    return "; ".join(details) or "not run"


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Case ids that were fixed, broken, and still failing."""
    old_cases = {c["id"]: c for c in old["cases"]}
    new_cases = {c["id"]: c for c in new["cases"]}
    fixed, broken, still_failing = [], [], []
    for case_id, case in new_cases.items():
        before = old_cases.get(case_id)
        if before is None:
            continue
        if case["passed"] and not before["passed"]:
            fixed.append(case_id)
        elif before["passed"] and not case["passed"]:
            broken.append(case_id)
        elif not case["passed"]:
            still_failing.append(case_id)
    return fixed, broken, still_failing


def _status(case: dict[str, Any] | None) -> str:
    if case is None:
        return "-"
    return "PASS" if case["passed"] else "FAIL"


def report(old: dict[str, Any], new: dict[str, Any]) -> int:
    for tag, run in (("old", old), ("new", new)):
        s = run["summary"]
        print(f"{tag}: {run['run']}  {s['passed']}/{s['cases']} passed  ${s['cost_usd']:.4f}")
    changes = changed_fingerprints(old, new)
    print(f"Changed: {', '.join(changes) if changes else 'nothing (same model, prompt, tools, cases and data)'}\n")

    old_cases = {c["id"]: c for c in old["cases"]}
    new_cases = {c["id"]: c for c in new["cases"]}
    ids = list(new_cases) + [i for i in old_cases if i not in new_cases]
    print(f"{'case':<29} {'old':<5} new")
    for case_id in ids:
        print(f"{case_id:<29} {_status(old_cases.get(case_id)):<5} {_status(new_cases.get(case_id))}")

    fixed, broken, still_failing = compare(old, new)
    print()
    for title, case_ids in (("Fixed", fixed), ("Broken", broken), ("Still failing", still_failing)):
        print(f"{title} ({len(case_ids)})")
        for case_id in case_ids:
            print(f"  {case_id}: {failed_checks(new_cases[case_id]) if title != 'Fixed' else 'now passes'}")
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
