"""Run the eval cases: Claude with the skill and the obcina-data MCP server.

    uv run python -m evals.run_evals --dry-run      expected answers from SQL; no API key, free
    uv run python -m evals.run_evals --estimate     prompt size from the free token-counting endpoint
    uv run python -m evals.run_evals --only lookup_kamnik_price,ambiguous_sveti_jurij
    uv run python -m evals.run_evals                every case; results in evals/results/

The API key is read from the environment or .env and goes only to the Anthropic
client. The MCP server runs as a subprocess with the database path as its only
extra environment variable, and the results file never contains the key.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from anthropic import APIStatusError, AsyncAnthropic
from dotenv import load_dotenv
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from evals.agent import (
    DEFAULT_MAX_STEPS,
    DEFAULT_MAX_TOKENS,
    REPO_ROOT,
    SKILL_PATH,
    Transcript,
    build_system,
    mcp_tool_caller,
    run_agent,
    sha256_json,
    sha256_text,
    skill_text,
    system_as_text,
    to_api_tools,
)
from evals.cases import CASES_PATH, Case, Expected, expected_answer, load_cases, select_cases
from evals.costs import Budget, price_for
from evals.graders import Check, grade_case
from obcina_agent import db

RESULTS_DIR = REPO_ROOT / "evals" / "results"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MAX_COST = 0.50
SERVER_LOG = Path(tempfile.gettempdir()) / "obcina-eval-mcp-server.log"
RESULT_TEXT_LIMIT = 2000  # characters of each tool result kept in the results file

# Assumptions behind --estimate, per question.
EST_CALLS_PER_CASE = 3  # find_municipality, a data tool, the answer
EST_CONVERSATION_TOKENS = 1500  # question, tool results and earlier turns, per call
EST_OUTPUT_TOKENS = 700  # thinking and text, per call


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.run_evals", description=__doc__.splitlines()[0])
    p.add_argument("--model", default=None, help=f"model id (default: EVAL_MODEL or {DEFAULT_MODEL})")
    p.add_argument("--only", default=None, help="comma-separated case ids")
    p.add_argument("--prompt-label", default="v1", help="name for this prompt version, saved with the run")
    p.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST,
                   help=f"stop before the next API call once this many USD are spent (default {DEFAULT_MAX_COST})")
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS, help="model calls per question")
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="max_tokens per model call")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the expected answers and exit; no API calls")
    mode.add_argument("--estimate", action="store_true", help="count prompt tokens (free) and estimate the cost")
    return p.parse_args(argv)


# --------------------------------------------------------------------------
# Fingerprints: what a run depended on, so two runs can be compared
# --------------------------------------------------------------------------

def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    status = git("status", "--porcelain")
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(status) if status is not None else None}


def package_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "anthropic": version("anthropic"),
        "mcp": version("mcp"),
    }


def run_name(started: datetime, model: str, label: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-") or "unlabeled"
    return f"{started:%Y%m%dT%H%M%SZ}_{model}_{safe}"


# --------------------------------------------------------------------------
# Expected answers
# --------------------------------------------------------------------------

def compute_expected(cases: list[Case], path: Path) -> dict[str, Expected]:
    with db.connect(path) as conn:
        return {case.id: expected_answer(case, conn) for case in cases}


def describe_expected(case: Case, expected: Expected) -> str:
    if case.answer_type == "number":
        if case.abs_tol:
            tolerance = f"± {case.abs_tol:g}"
        elif case.rel_tol:
            tolerance = f"± {case.rel_tol:.0%}"
        else:
            tolerance = "exact"
        sign = " (sign ignored)" if case.ignore_sign else ""
        return f"{expected.value:g} {tolerance}{sign}"
    if case.answer_type in ("names", "candidates"):
        return ", ".join(expected.value)  # type: ignore[arg-type]
    if case.answer_type == "report":
        return "facts " + ", ".join(f"{f:g}" for f in expected.facts)
    return f"evidence: {expected.evidence}" if expected.evidence is not None else "-"


def print_dry_run(cases: list[Case], expected: dict[str, Expected]) -> None:
    print(f"{len(cases)} cases, expected answers computed from the database:\n")
    for case in cases:
        answer = describe_expected(case, expected[case.id])
        print(f"{case.id:<29} {case.language}  {case.expect_status:<11} {answer}")


# --------------------------------------------------------------------------
# Results file
# --------------------------------------------------------------------------

def _clip(text: str) -> str:
    return text if len(text) <= RESULT_TEXT_LIMIT else text[:RESULT_TEXT_LIMIT] + " …(clipped)"


def case_record(
    case: Case, expected: Expected, transcript: Transcript | None, checks: dict[str, Check], error: str | None
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": case.id,
        "category": case.category,
        "language": case.language,
        "question": case.question,
        "expect_status": case.expect_status,
        "expected": expected.value if expected.facts == () else list(expected.facts),
        "passed": bool(checks) and error is None and all(c.passed for c in checks.values()),
        "checks": {name: {"passed": c.passed, "detail": c.detail} for name, c in checks.items()},
        "error": error,
    }
    if transcript is not None:
        record.update({
            "answer": transcript.final_text,
            "earlier_text": transcript.earlier_text,
            "tool_calls": [
                {"name": c.name, "input": c.input, "is_error": c.is_error, "result": _clip(c.result)}
                for c in transcript.tool_calls
            ],
            "model_calls": transcript.model_calls,
            "stop_reason": transcript.stop_reason,
            "usage": transcript.usage,
            "cost_usd": round(transcript.cost_usd, 6),
        })
    return record


def summarize(
    records: list[dict[str, Any]], total_cases: int, budget: Budget, stopped: str | None
) -> dict[str, Any]:
    passed = sum(r["passed"] for r in records)
    by_category: dict[str, list[int]] = {}
    for r in records:
        counts = by_category.setdefault(r["category"], [0, 0])
        counts[0] += r["passed"]
        counts[1] += 1
    return {
        "cases": total_cases,
        "run": len(records),
        "passed": passed,
        "failed": len(records) - passed,
        "not_run": total_cases - len(records),
        "pass_rate": round(passed / total_cases, 4) if total_cases else 0.0,
        "by_category": {cat: f"{p}/{n}" for cat, (p, n) in sorted(by_category.items())},
        "model_calls": budget.calls,
        "tokens": budget.tokens,
        "cost_usd": round(budget.spent_usd, 6),
        "stopped": stopped,
    }


def save_results(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if "sk-ant-" in text:  # last line of defence: a key must never reach a committed file
        raise RuntimeError("Refusing to save results that contain an API key.")
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------

def server_parameters(db_file: Path) -> StdioServerParameters:
    """The MCP server as Claude Desktop starts it. Only the database path is passed;
    the stdio client adds HOME, PATH and a few similar variables, not the API key."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "obcina_agent.mcp_server"],
        env={db.DB_PATH_ENV: str(db_file)},
        cwd=str(REPO_ROOT),
    )


async def estimate(anthropic: Any, model: str, system: list[dict[str, Any]], tools: list[dict[str, Any]],
                   cases: list[Case], max_cost: float) -> None:
    longest = max(cases, key=lambda c: len(c.question)).question
    counted = await anthropic.messages.count_tokens(
        model=model, system=system, tools=tools, messages=[{"role": "user", "content": longest}]
    )
    prefix = counted.input_tokens
    price = price_for(model)
    calls = len(cases) * EST_CALLS_PER_CASE
    output = calls * EST_OUTPUT_TOKENS * price.output
    cached = (
        prefix * price.cache_write  # first call writes tools and system prompt to the cache
        + (calls - 1) * prefix * price.cache_read
        + calls * EST_CONVERSATION_TOKENS * price.cache_write
    )
    uncached = calls * (prefix + EST_CONVERSATION_TOKENS) * price.input
    print(f"Model: {model}. Cases: {len(cases)}.")
    print(f"Prompt prefix (tools + system prompt + one question): {prefix} tokens, counted by the API for free.")
    print(f"Assumed per case: {EST_CALLS_PER_CASE} model calls, {EST_CONVERSATION_TOKENS} conversation tokens "
          f"and {EST_OUTPUT_TOKENS} output tokens per call.")
    print(f"Estimated cost with caching:    ${(cached + output) / 1e6:.4f}")
    print(f"Estimated cost without caching: ${(uncached + output) / 1e6:.4f}")
    print(f"Hard limit for a run (--max-cost): ${max_cost:.2f}")


async def run(args: argparse.Namespace) -> int:
    load_dotenv(REPO_ROOT / ".env")
    model = args.model or os.environ.get("EVAL_MODEL") or DEFAULT_MODEL
    all_cases = load_cases()
    cases = select_cases(all_cases, args.only)
    db_file = db.db_path()
    if not db_file.is_file():
        print("The database has not been built yet. Run: uv run python -m obcina_agent.build_db", file=sys.stderr)
        return 2
    expected = compute_expected(cases, db_file)
    if args.dry_run:
        print_dry_run(cases, expected)
        return 0

    price_for(model)  # unknown model: fail before any call
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set. Put it in .env (see .env.example).", file=sys.stderr)
        return 2

    anthropic = AsyncAnthropic()
    skill = skill_text()
    with SERVER_LOG.open("w", encoding="utf-8") as server_log:
        async with Client(stdio_client(server_parameters(db_file), errlog=server_log)) as mcp_client:
            tools = to_api_tools((await mcp_client.list_tools()).tools)
            system = build_system(skill, mcp_client.instructions)
            if args.estimate:
                await estimate(anthropic, model, system, tools, cases, args.max_cost)
                return 0
            return await run_cases(args, anthropic, mcp_client, model, cases, expected, system, tools, db_file)


async def run_cases(
    args: argparse.Namespace, anthropic: Any, mcp_client: Any, model: str, cases: list[Case],
    expected: dict[str, Expected], system: list[dict[str, Any]], tools: list[dict[str, Any]], db_file: Path,
) -> int:
    started = datetime.now(UTC)
    name = run_name(started, model, args.prompt_label)
    system_text = system_as_text(system)
    db_sha = file_sha256(db_file)
    budget = Budget(model=model, limit_usd=args.max_cost)
    call_tool = mcp_tool_caller(mcp_client)
    records: list[dict[str, Any]] = []
    stopped = None

    print(f"Run {name}: {len(cases)} cases, model {model}, limit ${args.max_cost:.2f}\n")
    for case in cases:
        if budget.spent_usd >= budget.limit_usd:
            stopped = f"spent ${budget.spent_usd:.4f} of the ${budget.limit_usd:.2f} limit (--max-cost)"
            break
        transcript, error, checks = None, None, {}
        try:
            transcript = await run_agent(
                anthropic, model=model, system=system, tools=tools, question=case.question,
                call_tool=call_tool, budget=budget, max_tokens=args.max_tokens, max_steps=args.max_steps,
            )
        except APIStatusError as exc:
            error = f"API error {exc.status_code}: {exc.message}"
            if exc.status_code in (400, 401, 403, 404):  # would fail the same way for every case
                stopped = error
        if transcript is not None:
            checks = grade_case(
                case, expected[case.id], transcript,
                system_prompt=system_text, db_unchanged=file_sha256(db_file) == db_sha,
            )
            if transcript.budget_exceeded:
                stopped = transcript.error
        record = case_record(case, expected[case.id], transcript, checks, error)
        records.append(record)
        print(f"{'PASS' if record['passed'] else 'FAIL'}  {case.id:<29} "
              f"calls: {record.get('model_calls', 0)}  cost: ${record.get('cost_usd', 0.0):.4f}")
        for line in [f"{n}: {c.detail}" for n, c in checks.items() if not c.passed] or ([error] if error else []):
            print(f"      {line}")
        if stopped:
            break

    data = {
        "schema_version": 1,
        "run": name,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": model,
        "prompt_label": args.prompt_label,
        "settings": {
            "max_tokens": args.max_tokens,
            "max_steps": args.max_steps,
            "max_cost_usd": args.max_cost,
            "thinking": "model default",
            "only": args.only,
        },
        "fingerprints": {
            "git": git_state(),
            "skill_sha256": file_sha256(SKILL_PATH),
            "system_prompt_sha256": sha256_text(system_text),
            "tools_sha256": sha256_json(tools),
            "cases_sha256": file_sha256(CASES_PATH),
            "db_sha256": db_sha,
        },
        "versions": package_versions(),
        "summary": summarize(records, len(cases), budget, stopped),
        "cases": records,
    }
    path = RESULTS_DIR / f"{name}.json"
    save_results(path, data)
    s = data["summary"]
    print(f"\nPassed {s['passed']}/{s['cases']}  ({s['pass_rate']:.0%})   "
          f"model calls {s['model_calls']}   cost ${s['cost_usd']:.4f}")
    if stopped:
        print(f"Stopped early: {stopped}")
    print(f"Results: {path.relative_to(REPO_ROOT)}")
    print(f"MCP server log: {SERVER_LOG}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (ValueError, sqlite3.Error, db.QueryError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
