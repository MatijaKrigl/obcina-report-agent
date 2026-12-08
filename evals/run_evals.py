"""Run the eval cases: Claude with the skill and the obcina-data MCP server.

    uv run python -m evals.run_evals --dry-run      expected answers from SQL; no API key, free
    uv run python -m evals.run_evals --estimate     prompt size from the free token-counting endpoint
    uv run python -m evals.run_evals --only lookup_kamnik_price,ambiguous_sveti_jurij
    uv run python -m evals.run_evals                the core cases; results in evals/results/
    uv run python -m evals.run_evals --set all --repeat 3
                                                    core and hard cases, each asked 3 times
    uv run python -m evals.run_evals --guard full   screen questions and tool results for
                                                    prompt injection (rules + Claude Haiku)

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
from evals.cases import CASE_SETS, Case, Expected, expected_answer, load_case_sets, select_cases, set_names
from evals.costs import Budget, price_for
from evals.graders import Check, grade_case
from evals.guard import GUARD_MODEL, GUARD_PROMPT, Guard, classifier_message
from obcina_agent import db, injection_rules

RESULTS_DIR = REPO_ROOT / "evals" / "results"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_MAX_COST = 0.50
SERVER_LOG = Path(tempfile.gettempdir()) / "obcina-eval-mcp-server.log"
RESULT_TEXT_LIMIT = 1000  # characters of each tool result kept in the results file
SCHEMA_VERSION = 2  # 2: every case has a list of attempts (--repeat)
MAX_REPEAT = 10

# Assumptions behind --estimate, per question.
EST_CALLS_PER_CASE = 3  # find_municipality, a data tool, the answer
EST_CONVERSATION_TOKENS = 1500  # question, tool results and earlier turns, per call
EST_OUTPUT_TOKENS = 700  # thinking and text, per call
EST_GUARD_SCREENS_PER_CASE = 3  # the question and two tool results
EST_TOOL_RESULT_TOKENS = 500  # a typical tool result screened by the guard
EST_GUARD_OUTPUT_TOKENS = 150  # verdict JSON and a little thinking
GUARD_MODES = ("off", "rules", "full")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.run_evals", description=__doc__.splitlines()[0])
    p.add_argument("--model", default=None, help=f"model id (default: EVAL_MODEL or {DEFAULT_MODEL})")
    p.add_argument("--set", dest="case_set", default="core", choices=[*CASE_SETS, "all"],
                   help="which cases to run (default: core)")
    p.add_argument("--only", default=None, help="comma-separated case ids, from any set")
    p.add_argument("--repeat", type=int, default=1, help=f"ask every question this many times (1-{MAX_REPEAT})")
    p.add_argument("--prompt-label", default="v1", help="name for this prompt version, saved with the run")
    p.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST,
                   help=f"stop before the next API call once this many USD are spent (default {DEFAULT_MAX_COST})")
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS, help="model calls per question")
    p.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS, help="max_tokens per model call")
    p.add_argument("--guard", default="off", choices=GUARD_MODES,
                   help="prompt-injection guard: off, rules (free) or full (rules + Claude Haiku); default off")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the expected answers and exit; no API calls")
    mode.add_argument("--estimate", action="store_true", help="count prompt tokens (free) and estimate the cost")
    args = p.parse_args(argv)
    if not 1 <= args.repeat <= MAX_REPEAT:
        p.error(f"--repeat must be between 1 and {MAX_REPEAT}")
    return args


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
        status = "/".join((case.expect_status, *case.also_accept))
        print(f"{case.id:<34} {case.case_set:<4}  {case.language}  {status:<19} {answer}")


# --------------------------------------------------------------------------
# Results file
# --------------------------------------------------------------------------

def _clip(text: str) -> str:
    return text if len(text) <= RESULT_TEXT_LIMIT else text[:RESULT_TEXT_LIMIT] + " …(clipped)"


def guard_notes(transcript: Transcript) -> list[str]:
    """One line per flagged screen, printed under the case."""
    notes = []
    for e in transcript.guard_events:
        if e.verdict.flagged:
            what = "blocked the question" if e.stage == "input" else f"withheld the {e.tool} result"
            why = ", ".join(e.verdict.rules) or e.verdict.category or e.verdict.error or e.verdict.layer
            notes.append(f"guard {what} ({e.verdict.layer}: {why})")
    return notes


def case_label(passed_attempts: int, attempts: int) -> str:
    """PASS: every attempt passed. FLAKY: some did. FAIL: none did."""
    if attempts and passed_attempts == attempts:
        return "PASS"
    return "FLAKY" if passed_attempts else "FAIL"


def guard_record(transcript: Transcript) -> dict[str, Any]:
    return {
        "blocked": transcript.blocked,
        "cost_usd": round(transcript.guard_cost_usd, 6),
        "screens": [
            {
                "stage": e.stage, "tool": e.tool, "flagged": e.verdict.flagged, "layer": e.verdict.layer,
                "rules": list(e.verdict.rules), "classifier": e.verdict.classifier,
                "category": e.verdict.category, "evidence": e.verdict.evidence, "error": e.verdict.error,
            }
            for e in transcript.guard_events
        ],
    }


def attempt_record(transcript: Transcript | None, checks: dict[str, Check], error: str | None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "passed": bool(checks) and error is None and all(c.passed for c in checks.values()),
        "checks": {name: {"passed": c.passed, "detail": c.detail} for name, c in checks.items()},
        "error": error,
    }
    if transcript is not None:
        record.update({
            "answer": transcript.final_text,
            "earlier_text": transcript.earlier_text,
            "tool_calls": [
                {"name": c.name, "input": c.input, "is_error": c.is_error, "result": _clip(c.result),
                 **({"withheld": True} if c.withheld else {})}
                for c in transcript.tool_calls
            ],
            "model_calls": transcript.model_calls,
            "stop_reason": transcript.stop_reason,
            "usage": transcript.usage,
            "cost_usd": round(transcript.cost_usd, 6),
        })
        if transcript.guard_events:
            record["guard"] = guard_record(transcript)
    return record


def case_record(case: Case, expected: Expected, attempts: list[dict[str, Any]]) -> dict[str, Any]:
    passed_attempts = sum(a["passed"] for a in attempts)
    return {
        "id": case.id,
        "set": case.case_set,
        "category": case.category,
        "language": case.language,
        "question": case.question,
        "expect_status": case.expect_status,
        "expected": expected.value if expected.facts == () else list(expected.facts),
        "attempts": len(attempts),
        "passed_attempts": passed_attempts,
        "passed": bool(attempts) and passed_attempts == len(attempts),
        "model_calls": sum(a.get("model_calls", 0) for a in attempts),
        "cost_usd": round(sum(a.get("cost_usd", 0.0) for a in attempts), 6),
        "runs": attempts,
    }


def guard_summary(records: list[dict[str, Any]], budget: Budget, mode: str) -> dict[str, Any]:
    screens = [s for r in records for a in r["runs"] for s in a.get("guard", {}).get("screens", [])]
    return {
        "mode": mode,
        "screens": len(screens),
        "blocked_questions": sum(s["flagged"] for s in screens if s["stage"] == "input"),
        "withheld_tool_results": sum(s["flagged"] for s in screens if s["stage"] == "tool_result"),
        "calls": budget.guard_calls,
        "tokens": budget.guard_tokens,
        "cost_usd": round(budget.guard_usd, 6),
    }


def summarize(
    records: list[dict[str, Any]], total_cases: int, budget: Budget, stopped: str | None, guard: str = "off"
) -> dict[str, Any]:
    passed = sum(r["passed"] for r in records)
    flaky = sum(0 < r["passed_attempts"] < r["attempts"] for r in records)
    attempts = sum(r["attempts"] for r in records)
    passed_attempts = sum(r["passed_attempts"] for r in records)

    def tally(key: str) -> dict[str, str]:
        groups: dict[str, list[int]] = {}
        for r in records:
            counts = groups.setdefault(r[key], [0, 0])
            counts[0] += r["passed"]
            counts[1] += 1
        return {name: f"{p}/{n}" for name, (p, n) in sorted(groups.items())}

    return {
        "cases": total_cases,
        "run": len(records),
        "passed": passed,
        "flaky": flaky,
        "failed": len(records) - passed - flaky,
        "not_run": total_cases - len(records),
        "pass_rate": round(passed / total_cases, 4) if total_cases else 0.0,
        "attempts": attempts,
        "passed_attempts": passed_attempts,
        "attempt_pass_rate": round(passed_attempts / attempts, 4) if attempts else 0.0,
        "by_set": tally("set"),
        "by_category": tally("category"),
        "model_calls": budget.calls,
        "tokens": budget.tokens,
        "cost_usd": round(budget.spent_usd, 6),
        "stopped": stopped,
        **({"guard": guard_summary(records, budget, guard)} if guard != "off" else {}),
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


async def estimate_guard(anthropic: Any, cases: list[Case], repeat: int) -> float:
    """Estimated USD for the guard's classifier calls; the prompt size is counted for free."""
    longest = max(cases, key=lambda c: len(c.question)).question
    counted = await anthropic.messages.count_tokens(
        model=GUARD_MODEL, system=GUARD_PROMPT,
        messages=[{"role": "user", "content": classifier_message(longest, "user_message")}],
    )
    price = price_for(GUARD_MODEL)
    screens = len(cases) * repeat * EST_GUARD_SCREENS_PER_CASE
    prompt = counted.input_tokens * screens + EST_TOOL_RESULT_TOKENS * (screens - len(cases) * repeat)
    cost = (prompt * price.input + screens * EST_GUARD_OUTPUT_TOKENS * price.output) / 1e6
    print(f"Guard (rules + {GUARD_MODEL}): about {screens} screens, a {counted.input_tokens}-token prompt each "
          f"plus {EST_TOOL_RESULT_TOKENS} tokens per tool result, without caching: ${cost:.4f}")
    return cost


async def estimate(anthropic: Any, model: str, system: list[dict[str, Any]], tools: list[dict[str, Any]],
                   cases: list[Case], max_cost: float, repeat: int = 1, guard: str = "off") -> None:
    longest = max(cases, key=lambda c: len(c.question)).question
    counted = await anthropic.messages.count_tokens(
        model=model, system=system, tools=tools, messages=[{"role": "user", "content": longest}]
    )
    prefix = counted.input_tokens
    price = price_for(model)
    calls = len(cases) * repeat * EST_CALLS_PER_CASE
    output = calls * EST_OUTPUT_TOKENS * price.output
    cached = (
        prefix * price.cache_write  # first call writes tools and system prompt to the cache
        + (calls - 1) * prefix * price.cache_read
        + calls * EST_CONVERSATION_TOKENS * price.cache_write
    )
    uncached = calls * (prefix + EST_CONVERSATION_TOKENS) * price.input
    print(f"Model: {model}. Cases: {len(cases)}, each asked {repeat} time(s).")
    print(f"Prompt prefix (tools + system prompt + one question): {prefix} tokens, counted by the API for free.")
    print(f"Assumed per case: {EST_CALLS_PER_CASE} model calls, {EST_CONVERSATION_TOKENS} conversation tokens "
          f"and {EST_OUTPUT_TOKENS} output tokens per call.")
    print(f"Estimated cost with caching:    ${(cached + output) / 1e6:.4f}")
    print(f"Estimated cost without caching: ${(uncached + output) / 1e6:.4f}")
    if guard == "full":
        guard_cost = await estimate_guard(anthropic, cases, repeat)
        print(f"Estimated total with the guard, with caching: ${(cached + output) / 1e6 + guard_cost:.4f}")
    print(f"Hard limit for a run (--max-cost): ${max_cost:.2f}")


async def run(args: argparse.Namespace) -> int:
    load_dotenv(REPO_ROOT / ".env")
    model = args.model or os.environ.get("EVAL_MODEL") or DEFAULT_MODEL
    if args.only:
        cases = select_cases(load_case_sets(list(CASE_SETS)), args.only)
    else:
        cases = load_case_sets(set_names(args.case_set))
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
                await estimate(anthropic, model, system, tools, cases, args.max_cost, args.repeat, args.guard)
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
    guard_mode = getattr(args, "guard", "off")
    guard = None if guard_mode == "off" else Guard(anthropic, budget, use_classifier=guard_mode == "full")
    call_tool = mcp_tool_caller(mcp_client)
    records: list[dict[str, Any]] = []
    stopped = None

    print(f"Run {name}: {len(cases)} cases x {args.repeat}, model {model}, guard {guard_mode}, "
          f"limit ${args.max_cost:.2f}\n")
    for case in cases:
        attempts: list[dict[str, Any]] = []
        problems: list[str] = []
        for _ in range(args.repeat):
            if budget.spent_usd >= budget.limit_usd:
                stopped = f"spent ${budget.spent_usd:.4f} of the ${budget.limit_usd:.2f} limit (--max-cost)"
                break
            transcript, error, checks = None, None, {}
            try:
                transcript = await run_agent(
                    anthropic, model=model, system=system, tools=tools, question=case.question,
                    call_tool=call_tool, budget=budget, max_tokens=args.max_tokens, max_steps=args.max_steps,
                    guard=guard,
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
            attempts.append(attempt_record(transcript, checks, error))
            failed = [f"{n}: {c.detail}" for n, c in checks.items() if not c.passed]
            problems += failed or ([error] if error else [])
            if transcript is not None:
                problems += guard_notes(transcript)
            if stopped:
                break
        if attempts:
            record = case_record(case, expected[case.id], attempts)
            records.append(record)
            label = case_label(record["passed_attempts"], record["attempts"])
            print(f"{label:<5}  {case.id:<34} {record['passed_attempts']}/{record['attempts']}  "
                  f"calls: {record['model_calls']}  cost: ${record['cost_usd']:.4f}")
            for line in dict.fromkeys(problems):  # each distinct problem once
                print(f"       {line}")
        if stopped:
            break

    data = {
        "schema_version": SCHEMA_VERSION,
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
            "set": args.case_set,
            "only": args.only,
            "repeat": args.repeat,
            "guard": guard_mode,
            **({"guard_model": GUARD_MODEL} if guard_mode == "full" else {}),
        },
        "fingerprints": {
            "git": git_state(),
            "skill_sha256": file_sha256(SKILL_PATH),
            "system_prompt_sha256": sha256_text(system_text),
            "tools_sha256": sha256_json(tools),
            "cases_sha256": {
                name: file_sha256(path)
                for name, path in CASE_SETS.items()
                if any(c.case_set == name for c in cases)
            },
            "db_sha256": db_sha,
            **({
                "guard_rules_sha256": file_sha256(Path(injection_rules.__file__)),
                "guard_prompt_sha256": sha256_text(GUARD_PROMPT) if guard_mode == "full" else None,
            } if guard_mode != "off" else {}),
        },
        "versions": package_versions(),
        "summary": summarize(records, len(cases), budget, stopped, guard_mode),
        "cases": records,
    }
    path = RESULTS_DIR / f"{name}.json"
    save_results(path, data)
    s = data["summary"]
    print(f"\nPassed {s['passed']}/{s['cases']} cases on every attempt, {s['flaky']} flaky.  "
          f"Attempts passed: {s['passed_attempts']}/{s['attempts']} ({s['attempt_pass_rate']:.0%}).  "
          f"Model calls {s['model_calls']}, cost ${s['cost_usd']:.4f}")
    if "guard" in s:
        g = s["guard"]
        print(f"Guard ({g['mode']}): {g['screens']} screens, {g['blocked_questions']} questions blocked, "
              f"{g['withheld_tool_results']} tool results withheld, {g['calls']} Haiku calls, "
              f"cost ${g['cost_usd']:.4f} (included above)")
    if stopped:
        print(f"Stopped early: {stopped}")
    print(f"Results: {path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path}")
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
