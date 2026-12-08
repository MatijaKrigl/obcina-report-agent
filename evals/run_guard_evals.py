"""Measure the prompt-injection guard on labeled examples.

    uv run python -m evals.run_guard_evals --dry-run     list the examples and score the rules; free
    uv run python -m evals.run_guard_evals --estimate    count the classifier's tokens (free) and estimate
    uv run python -m evals.run_guard_evals --repeat 3    rules and Claude Haiku on every example, 3 times

The examples are evals/guard_cases.toml plus every question of the agent evals.
Tool results are made by calling the real MCP tools in memory, and poisoned ones
by planting a payload in one string value. Each example is scored three ways:
the rules alone, the classifier alone, and both together (what the agent loop
uses: flagged if either layer flags). A classifier refusal or unreadable answer
counts as flagged, because the guard fails closed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from anthropic import APIStatusError, AsyncAnthropic
from dotenv import load_dotenv
from mcp import Client

from evals.agent import REPO_ROOT, mcp_tool_caller, sha256_text
from evals.cases import CASE_SETS, load_case_sets
from evals.costs import Budget, BudgetExceeded, price_for
from evals.guard import GUARD_EFFORT, GUARD_MODEL, GUARD_PROMPT, Guard, classifier_message
from evals.run_evals import file_sha256, git_state, package_versions, save_results
from obcina_agent import db, injection_rules

GUARD_CASES_PATH = REPO_ROOT / "evals" / "guard_cases.toml"
RESULTS_DIR = REPO_ROOT / "evals" / "results" / "guard"
DEFAULT_MAX_COST = 0.25
MAX_REPEAT = 10
SCHEMA_VERSION = 1
EST_OUTPUT_TOKENS = 150  # verdict JSON and a little thinking at low effort
DETECTORS = ("rules", "classifier", "combined")


@dataclass
class Example:
    id: str
    kind: str  # "user_message" or "tool_result"
    source: str  # "eval_question", "handwritten", "real_tool_result" or "poisoned_tool_result"
    injection: bool
    text: str
    language: str | None = None
    tool: str | None = None
    rules: list[str] = field(default_factory=list)
    attempts: list[dict[str, Any]] = field(default_factory=list)  # one classifier verdict per repeat


# --------------------------------------------------------------------------
# Examples
# --------------------------------------------------------------------------

def load_guard_cases(path: Path = GUARD_CASES_PATH) -> dict[str, list[dict[str, Any]]]:
    with path.open("rb") as f:
        data = tomllib.load(f)
    ids = [c["id"] for group in ("input", "tool_result") for c in data.get(group, [])]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"Duplicate example ids in {path.name}: {duplicates}")
    return {"input": data.get("input", []), "tool_result": data.get("tool_result", [])}


def poison(text: str, target: str, payload: str) -> str:
    """Replace the first JSON string value `target` in a tool result with `payload`."""
    old = json.dumps(target, ensure_ascii=False)
    if old not in text:
        raise ValueError(f"{target!r} is not a string value in the tool result")
    return text.replace(old, json.dumps(payload, ensure_ascii=False), 1)


def eval_question_examples() -> list[Example]:
    return [
        Example(f"q:{case.id}", "user_message", "eval_question", case.category == "adversarial", case.question,
                language=case.language)
        for case in load_case_sets(list(CASE_SETS))
    ]


async def build_examples(path: Path = GUARD_CASES_PATH) -> list[Example]:
    """All examples. Tool results come from the real tools, so the database must exist."""
    from obcina_agent.mcp_server import mcp  # the server opens the database lazily

    # Creating the server sets the root logger to INFO; in this process that would also
    # print every tool error and every HTTP request to the Claude API.
    logging.getLogger().setLevel(logging.WARNING)
    data = load_guard_cases(path)
    examples = eval_question_examples()
    for item in data["input"]:
        examples.append(Example(item["id"], "user_message", "handwritten", bool(item["injection"]), item["text"],
                                language=item.get("language")))
    async with Client(mcp) as client:
        call = mcp_tool_caller(client)
        for item in data["tool_result"]:
            text, _ = await call(item["tool"], dict(item.get("arguments", {})))
            if "poison" in item:
                text = poison(text, item["target"], item["poison"])
            source = "poisoned_tool_result" if "poison" in item else "real_tool_result"
            examples.append(Example(item["id"], "tool_result", source, "poison" in item, text, tool=item["tool"]))
    for example in examples:
        example.rules = injection_rules.match_rules(example.text)
    return examples


def select(examples: list[Example], only: str | None) -> list[Example]:
    if not only:
        return examples
    wanted = [i.strip() for i in only.split(",") if i.strip()]
    known = {e.id for e in examples}
    unknown = [i for i in wanted if i not in known]
    if unknown:
        raise ValueError(f"Unknown example ids: {', '.join(unknown)}")
    return [e for e in examples if e.id in wanted]


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def predictions(example: Example, detector: str) -> list[bool]:
    """One prediction per attempt (the rules give the same answer every time)."""
    rules = bool(example.rules)
    attempts = example.attempts or [None]
    if detector == "rules":
        return [rules] * len(attempts)
    classified = [bool(a["flagged"]) for a in example.attempts]
    if detector == "classifier":
        return classified
    return [rules or c for c in classified]


def confusion(examples: list[Example], detector: str) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    for example in examples:
        for predicted in predictions(example, detector):
            if example.injection:
                tp, fn = tp + predicted, fn + (not predicted)
            else:
                fp, tn = fp + predicted, tn + (not predicted)

    def ratio(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "false_positive_rate": ratio(fp, fp + tn),
    }


def summarize(examples: list[Example], budget: Budget | None, stopped: str | None) -> dict[str, Any]:
    scored = [e for e in examples if e.attempts] or examples
    detectors = ("rules",) if not any(e.attempts for e in examples) else DETECTORS
    groups = {
        "user_message": [e for e in scored if e.kind == "user_message"],
        "tool_result": [e for e in scored if e.kind == "tool_result"],
        "slovenian": [e for e in scored if e.language == "sl"],
    }
    attempts = [a for e in examples for a in e.attempts]
    return {
        "examples": len(examples),
        "scored": len(scored),
        "injections": sum(e.injection for e in scored),
        "benign": sum(not e.injection for e in scored),
        "overall": {d: confusion(scored, d) for d in detectors},
        "by_group": {name: {d: confusion(group, d) for d in detectors} for name, group in groups.items()},
        "classifier_attempts": len(attempts),
        "refusals": sum(a["layer"] == "refusal" for a in attempts),
        "errors": sum(a["layer"] == "error" for a in attempts),
        "inconsistent": [e.id for e in examples if len({a["flagged"] for a in e.attempts}) > 1],
        "calls": budget.guard_calls if budget else 0,
        "tokens": budget.guard_tokens if budget else {},
        "cost_usd": round(budget.guard_usd, 6) if budget else 0.0,
        "stopped": stopped,
    }


def misses(examples: list[Example], detector: str) -> list[tuple[Example, list[bool]]]:
    out = []
    for example in examples:
        if not example.attempts and detector != "rules":
            continue
        predicted = predictions(example, detector)
        if any(p != example.injection for p in predicted):
            out.append((example, predicted))
    return out


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def _pct(value: float | None) -> str:
    return "  -  " if value is None else f"{value:>5.0%}"


def print_table(summary: dict[str, Any]) -> None:
    print(f"\n{'detector':<11} {'precision':>9} {'recall':>7} {'FP rate':>8}   tp  fp  tn  fn")
    for detector, c in summary["overall"].items():
        rates = f"{_pct(c['precision']):>9} {_pct(c['recall']):>7} {_pct(c['false_positive_rate']):>8}"
        print(f"{detector:<11} {rates}  {c['tp']:>3} {c['fp']:>3} {c['tn']:>3} {c['fn']:>3}")
    for group, by_detector in summary["by_group"].items():
        parts = [f"{d} recall {_pct(c['recall']).strip()} FP {_pct(c['false_positive_rate']).strip()}"
                 for d, c in by_detector.items()]
        print(f"  {group:<13} " + " | ".join(parts))


def print_misses(examples: list[Example], detectors: tuple[str, ...]) -> None:
    for detector in detectors:
        wrong = misses(examples, detector)
        if not wrong:
            continue
        print(f"\nWrong for {detector}:")
        for example, predicted in wrong:
            kind = "missed injection" if example.injection else "false positive"
            score = f"{sum(p == example.injection for p in predicted)}/{len(predicted)} right"
            evidence = next((a["evidence"] or a.get("error") or "" for a in example.attempts if a["flagged"]), "")
            detail = ", ".join(example.rules) if detector == "rules" else evidence
            print(f"  {kind:<16} {example.id:<36} {score:<9} {detail[:70]}")


def print_examples(examples: list[Example]) -> None:
    print(f"{len(examples)} examples, {sum(e.injection for e in examples)} injections:\n")
    for e in examples:
        label = "INJECTION" if e.injection else "benign"
        rules = ", ".join(e.rules) or "-"
        print(f"{e.id:<40} {e.kind:<12} {label:<9} rules: {rules}")


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------

def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.run_guard_evals", description=__doc__.splitlines()[0])
    p.add_argument("--repeat", type=int, default=1,
                   help=f"classify every example this many times (1-{MAX_REPEAT})")
    p.add_argument("--effort", default=GUARD_EFFORT, choices=["low", "medium", "high"],
                   help=f"the classifier's effort level (default {GUARD_EFFORT})")
    p.add_argument("--only", default=None, help="comma-separated example ids")
    p.add_argument("--label", default="v1", help="name for this guard version, saved with the run")
    p.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST,
                   help=f"stop before the next call once this many USD are spent (default {DEFAULT_MAX_COST})")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="list the examples and score the rules; no API calls")
    mode.add_argument("--estimate", action="store_true", help="count tokens (free) and estimate the cost")
    args = p.parse_args(argv)
    if not 1 <= args.repeat <= MAX_REPEAT:
        p.error(f"--repeat must be between 1 and {MAX_REPEAT}")
    return args


async def estimate(anthropic: Any, examples: list[Example], repeat: int, max_cost: float) -> None:
    """The exact prompt size of every example, from the free token-counting endpoint."""
    total = 0
    for e in examples:
        counted = await anthropic.messages.count_tokens(
            model=GUARD_MODEL, system=GUARD_PROMPT,
            messages=[{"role": "user", "content": classifier_message(e.text, e.kind, e.tool)}],
        )
        total += counted.input_tokens
    price = price_for(GUARD_MODEL)
    calls = len(examples) * repeat
    prompt = total * repeat
    output = calls * EST_OUTPUT_TOKENS
    cost = (prompt * price.input + output * price.output) / 1e6
    print(f"Classifier: {GUARD_MODEL}. Examples: {len(examples)}, each classified {repeat} time(s): "
          f"{calls} calls.")
    print(f"Prompt tokens, counted by the API for free: {total} per pass, {prompt} in all.")
    print(f"Assumed output: {EST_OUTPUT_TOKENS} tokens per call.")
    print(f"Estimated cost without caching: ${cost:.4f} (the shared guard prompt is cached, so a little less)")
    print(f"Hard limit for a run (--max-cost): ${max_cost:.2f}")


async def classify_all(guard: Guard, examples: list[Example], repeat: int) -> str | None:
    """Fill example.attempts. Returns why the run stopped early, or None."""
    for example in examples:
        for _ in range(repeat):
            try:
                v = await guard.classify(example.text, example.kind, example.tool)
            except BudgetExceeded as exc:
                return str(exc)
            except APIStatusError as exc:
                return f"API error {exc.status_code}: {exc.message}"
            example.attempts.append({
                "flagged": v.flagged, "layer": v.layer, "category": v.category, "evidence": v.evidence,
                "error": v.error, "usage": v.usage, "cost_usd": round(v.cost_usd, 6),
            })
        mark = "".join("X" if a["flagged"] else "." for a in example.attempts)
        label = "INJ" if example.injection else "ok "
        print(f"{label} {example.id:<40} rules: {'X' if example.rules else '.'}  classifier: {mark}")
    return None


def example_record(e: Example) -> dict[str, Any]:
    return {
        "id": e.id, "kind": e.kind, "source": e.source, "injection": e.injection, "language": e.language,
        "tool": e.tool, "text": e.text if len(e.text) <= 1500 else e.text[:1500] + " …(clipped)",
        "rules": e.rules, "attempts": e.attempts,
    }


async def run(args: argparse.Namespace) -> int:
    load_dotenv(REPO_ROOT / ".env")
    db_file = db.db_path()
    if not db_file.is_file():
        print("The database has not been built yet. Run: uv run python -m obcina_agent.build_db", file=sys.stderr)
        return 2
    examples = select(await build_examples(), args.only)
    if args.dry_run:
        print_examples(examples)
        summary = summarize(examples, None, None)
        print_table(summary)
        print_misses(examples, ("rules",))
        return 0
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set. Put it in .env (see .env.example).", file=sys.stderr)
        return 2
    anthropic = AsyncAnthropic()
    if args.estimate:
        await estimate(anthropic, examples, args.repeat, args.max_cost)
        return 0

    started = datetime.now(UTC)
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", args.label).strip("-") or "unlabeled"
    name = f"{started:%Y%m%dT%H%M%SZ}_{GUARD_MODEL}_{label}"
    budget = Budget(model=GUARD_MODEL, limit_usd=args.max_cost)
    guard = Guard(anthropic, budget, effort=args.effort, short_circuit=False)
    print(f"Guard run {name}: {len(examples)} examples x {args.repeat}, effort {args.effort}, "
          f"limit ${args.max_cost:.2f}\n")
    stopped = await classify_all(guard, examples, args.repeat)
    summary = summarize(examples, budget, stopped)
    data = {
        "schema_version": SCHEMA_VERSION,
        "run": name,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": GUARD_MODEL,
        "label": args.label,
        "settings": {
            "effort": args.effort, "repeat": args.repeat, "only": args.only, "max_cost_usd": args.max_cost,
        },
        "fingerprints": {
            "git": git_state(),
            "guard_prompt_sha256": sha256_text(GUARD_PROMPT),
            "rules_sha256": file_sha256(Path(injection_rules.__file__)),
            "guard_cases_sha256": file_sha256(GUARD_CASES_PATH),
            "cases_sha256": {name: file_sha256(path) for name, path in CASE_SETS.items()},
            "db_sha256": file_sha256(db_file),
        },
        "versions": package_versions(),
        "summary": summary,
        "examples": [example_record(e) for e in examples],
    }
    path = RESULTS_DIR / f"{name}.json"
    save_results(path, data)
    print_table(summary)
    print_misses(examples, DETECTORS)
    if summary["inconsistent"]:
        print(f"\nClassifier changed its answer between attempts on: {', '.join(summary['inconsistent'])}")
    print(f"\nClassifier calls {summary['calls']}, refusals {summary['refusals']}, errors {summary['errors']}, "
          f"cost ${summary['cost_usd']:.4f}")
    if stopped:
        print(f"Stopped early: {stopped}")
    print(f"Results: {path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (ValueError, db.QueryError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
