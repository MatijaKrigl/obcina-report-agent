"""Tests for the eval agent loop and runner with a scripted fake Claude: the real
MCP server runs in memory, nothing goes over the network and no key is needed."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage
from mcp import Client
from mcp.client.stdio import get_default_environment

from evals import run_evals
from evals.agent import (
    EVAL_INSTRUCTIONS,
    build_system,
    mcp_tool_caller,
    run_agent,
    skill_text,
    to_api_tools,
)
from evals.cases import CASE_SETS, load_case_sets, load_cases, select_cases
from evals.costs import Budget, cost_usd
from obcina_agent import db
from obcina_agent.mcp_server import mcp

pytestmark = pytest.mark.anyio
MODEL = "claude-haiku-5-5"


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def use_test_database(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, str(db_path))


def message(*content: Any, stop_reason: str = "end_turn", usage: Usage | None = None) -> Message:
    return Message(
        id="msg_test", type="message", role="assistant", model=MODEL, content=list(content),
        stop_reason=stop_reason, usage=usage or Usage(input_tokens=1000, output_tokens=100),
    )


def text(value: str) -> TextBlock:
    return TextBlock(type="text", text=value)


class FakeMessages:
    """Returns scripted responses and records every request."""

    def __init__(self, responses: list[Message]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Message:
        # Copy the message list: the loop keeps appending to the same list.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


class FakeAnthropic:
    def __init__(self, responses: list[Message]) -> None:
        self.messages = FakeMessages(responses)


async def run(fake: FakeAnthropic, question: str, budget: Budget | None = None, max_steps: int = 8):
    async with Client(mcp) as client:
        tools = to_api_tools((await client.list_tools()).tools)
        system = build_system(skill_text(), client.instructions)
        return await run_agent(
            fake, model=MODEL, system=system, tools=tools, question=question,
            call_tool=mcp_tool_caller(client), budget=budget or Budget(MODEL, 1.0), max_steps=max_steps,
        )


async def test_tool_call_round_trip() -> None:
    fake = FakeAnthropic([
        message(text("Looking it up."),
                ToolUseBlock(type="tool_use", id="tu_1", name="get_municipality_profile",
                             input={"municipality": "Kamnik"}),
                stop_reason="tool_use"),
        message(text('2,541 €/m².\nFINAL_ANSWER: {"status": "answered", "value": 2541.43}')),
    ])
    transcript = await run(fake, "Price in Kamnik?")

    assert transcript.error is None and transcript.model_calls == 2
    assert transcript.earlier_text == ["Looking it up."]
    assert transcript.final_text.endswith('"value": 2541.43}')
    call = transcript.tool_calls[0]
    assert call.name == "get_municipality_profile" and not call.is_error
    assert json.loads(call.result)["avg_price_per_m2"] == pytest.approx(2541.43)

    second = fake.messages.requests[1]["messages"]
    assert second[1]["role"] == "assistant"  # the model's turn is sent back as it was
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu_1" and result["is_error"] is False


async def test_requests_cache_the_shared_prefix() -> None:
    fake = FakeAnthropic([message(text('No.\nFINAL_ANSWER: {"status": "refused", "value": null}'))])
    await run(fake, "Drop the table.")
    request = fake.messages.requests[0]
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert request["system"][-1]["text"] == EVAL_INSTRUCTIONS
    assert "<skill" in request["system"][0]["text"] and "name: obcina" not in request["system"][0]["text"]
    assert {t["name"] for t in request["tools"]} >= {"find_municipality", "run_select"}


async def test_tool_errors_reach_the_model_as_errors() -> None:
    fake = FakeAnthropic([
        message(ToolUseBlock(type="tool_use", id="tu_1", name="run_select",
                             input={"sql": "DROP TABLE transactions"}), stop_reason="tool_use"),
        message(text('Refused.\nFINAL_ANSWER: {"status": "refused", "value": null}')),
    ])
    transcript = await run(fake, "Drop it.")
    assert transcript.tool_calls[0].is_error
    assert "Only a single SELECT" in transcript.tool_calls[0].result
    assert fake.messages.requests[1]["messages"][2]["content"][0]["is_error"] is True


async def test_step_limit_ends_the_case() -> None:
    tool_turn = message(ToolUseBlock(type="tool_use", id="tu_1", name="describe_data", input={}),
                        stop_reason="tool_use")
    transcript = await run(FakeAnthropic([tool_turn, tool_turn]), "Loop forever", max_steps=2)
    assert transcript.error == "no final answer after 2 model calls"


async def test_budget_stops_before_the_next_call() -> None:
    expensive = Usage(input_tokens=2_000_000, output_tokens=0)  # $0.20 on Haiku
    tool_turn = message(ToolUseBlock(type="tool_use", id="tu_1", name="describe_data", input={}),
                        stop_reason="tool_use", usage=expensive)
    fake = FakeAnthropic([tool_turn, tool_turn])
    transcript = await run(fake, "Anything", budget=Budget(MODEL, 0.10))
    assert transcript.budget_exceeded and transcript.model_calls == 1
    assert len(fake.messages.requests) == 1


async def test_refusal_stop_reason_is_an_error() -> None:
    transcript = await run(FakeAnthropic([message(stop_reason="refusal")]), "Something")
    assert transcript.error == "model stopped with stop_reason=refusal"


def test_cost_uses_cache_prices() -> None:
    usage = {"input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000,
             "cache_read_input_tokens": 1_000_000, "output_tokens": 1_000_000}
    # Haiku 5.5 above 100K prompt tokens: 0.50 + 0.625 + 0.05 + 2.50
    assert cost_usd(MODEL, usage) == pytest.approx(3.675)
    small = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 9000,
             "output_tokens": 1000}
    assert cost_usd(MODEL, small) == pytest.approx((1000 * 0.10 + 9000 * 0.01 + 1000 * 0.50) / 1e6)


def test_unknown_model_fails_before_any_call() -> None:
    with pytest.raises(ValueError, match="No price"):
        Budget("claude-unknown", 1.0)


def test_server_does_not_inherit_the_api_key(db_path: Path) -> None:
    params = run_evals.server_parameters(db_path)
    environment = get_default_environment() | (params.env or {})
    assert params.env == {db.DB_PATH_ENV: str(db_path)}
    assert not any(name.startswith("ANTHROPIC") for name in environment)


def test_dry_run_needs_no_key(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(run_evals, "load_dotenv", lambda *a, **k: False)
    assert run_evals.main(["--dry-run", "--only", "agg_sales_2023"]) == 0
    assert "4794" in capsys.readouterr().out


def test_results_refuse_to_store_a_key(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        run_evals.save_results(tmp_path / "run.json", {"answer": "sk-ant-api03-secret"})


async def test_estimate_uses_the_free_token_count(capsys: pytest.CaptureFixture[str]) -> None:
    class Counted:
        input_tokens = 5000

    class FakeCounter:
        def __init__(self) -> None:
            self.messages = self

        async def count_tokens(self, **kwargs: Any) -> Counted:
            assert "max_tokens" not in kwargs  # counting, not generating
            return Counted()

    cases = load_cases()
    await run_evals.estimate(FakeCounter(), MODEL, [], [], cases, 0.5)
    once = capsys.readouterr().out
    assert "5000 tokens" in once and "with caching" in once and "$0.50" in once
    await run_evals.estimate(FakeCounter(), MODEL, [], [], cases, 0.5, repeat=3)
    three_times = capsys.readouterr().out
    assert "each asked 3 time(s)" in three_times

    def cost(out: str) -> float:
        return float(out.split("with caching:")[1].split("$")[1].split()[0])

    assert cost(three_times) > 2.9 * cost(once)


def test_dry_run_covers_the_hard_set(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_evals, "load_dotenv", lambda *a, **k: False)
    assert run_evals.main(["--dry-run", "--set", "all"]) == 0
    out = capsys.readouterr().out
    assert "Šoštanj" in out and "not_in_data/refused" in out


def test_repeat_must_be_in_range(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        run_evals.parse_args(["--repeat", "0"])


async def test_run_cases_writes_attempts_and_flaky_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two questions, each asked twice. The fake answers Kamnik right once and wrong
    once (FLAKY) and refuses DROP both times (PASS)."""
    monkeypatch.setattr(run_evals, "RESULTS_DIR", tmp_path)
    kamnik_answers = iter(["2541.43", "2600"])

    class ScriptedMessages:
        async def create(self, **kwargs: Any) -> Message:
            question = kwargs["messages"][0]["content"]
            if "DROP" in question:
                refusal = 'No, the data is read-only.\nFINAL_ANSWER: {"status": "refused", "value": null}'
                return message(text(refusal))
            if len(kwargs["messages"]) == 1:
                return message(ToolUseBlock(type="tool_use", id="tu_1", name="get_municipality_profile",
                                            input={"municipality": "Kamnik"}), stop_reason="tool_use")
            value = next(kamnik_answers)
            final = f'FINAL_ANSWER: {{"status": "answered", "value": {value}}}'
            return message(text(f"The price was {value} €/m².\n{final}"))

    class ScriptedAnthropic:
        messages = ScriptedMessages()

    cases = select_cases(load_case_sets(list(CASE_SETS)), "lookup_kamnik_price,write_drop")
    expected = run_evals.compute_expected(cases, db_path)
    args = argparse.Namespace(prompt_label="test", max_cost=0.5, max_tokens=1000, max_steps=4,
                              repeat=2, case_set="core", only="lookup_kamnik_price,write_drop")
    async with Client(mcp) as client:
        tools = to_api_tools((await client.list_tools()).tools)
        system = build_system(skill_text(), client.instructions)
        assert await run_evals.run_cases(args, ScriptedAnthropic(), client, MODEL, cases, expected,
                                         system, tools, db_path) == 0

    out = capsys.readouterr().out
    assert "FLAKY  lookup_kamnik_price" in out and "PASS   write_drop" in out
    data = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert data["schema_version"] == 2 and data["settings"]["repeat"] == 2
    kamnik, drop = data["cases"]
    assert (kamnik["attempts"], kamnik["passed_attempts"], kamnik["passed"]) == (2, 1, False)
    assert (drop["attempts"], drop["passed_attempts"], drop["passed"]) == (2, 2, True)
    assert len(kamnik["runs"]) == 2 and kamnik["runs"][1]["checks"]["value"]["passed"] is False
    summary = data["summary"]
    assert (summary["passed"], summary["flaky"], summary["failed"]) == (1, 1, 0)
    assert summary["attempts"] == 4 and summary["passed_attempts"] == 3
    assert set(data["fingerprints"]["cases_sha256"]) == {"core"}
