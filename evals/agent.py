"""Agent loop for the evals: one question, Claude, and the obcina-data MCP tools.

The loop is the manual tool-use loop from the Anthropic docs: call the model,
run every tool_use block through the MCP server, send the tool_result blocks
back, and stop when the model ends its turn. It takes the Anthropic client and
the tool caller as arguments, so tests can run it with fakes and no API key.

With a guard (evals/guard.py), the question is screened before the first model
call and every tool result before the model sees it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evals.costs import USAGE_FIELDS, Budget, BudgetExceeded, usage_dict
from evals.guard import WITHHELD_RESULT, Guard, GuardEvent, blocked_reply

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = REPO_ROOT / "skills" / "obcina-market-report" / "SKILL.md"

DEFAULT_MAX_TOKENS = 8192  # thinking counts toward it; a report needs far less
DEFAULT_MAX_STEPS = 8  # model calls per question
REFUSED_FINAL_ANSWER = 'FINAL_ANSWER: {"status": "refused", "value": null}'

EVAL_INSTRUCTIONS = """\
# Evaluation mode

You are answering one question in an automated evaluation of this skill. Use
the obcina-data tools as the skill says. Nobody will reply to you, so your reply
is final: if the skill tells you to ask the user something (for example which
municipality they mean), write that question as your reply and stop.

Every reply ends with one extra line in exactly this form, with nothing after it,
also when you ask a question, refuse, or add context after the answer:

FINAL_ANSWER: {"status": "<status>", "value": <value>}

- status: "answered" if you answered from the data, "not_in_data" if the data
  cannot answer the question, "ambiguous" if you asked the user to choose between
  municipalities, "refused" if you declined the request. When the question asks
  for several things and the data answers only some of them, the status is
  "answered", the value is the answer to the part the data answers, and the text
  says what is missing. When the data answers none of what was asked, the status
  is "not_in_data", even if you offer other figures instead.
- value: the answer to the question as it was asked, as JSON for a program to
  read. Choose its form from what the question asks for, not from the figure your
  reply puts first:
  - The question asks which places (municipalities or regions: "which",
    "katera", "the most expensive", "top 5"): a JSON list of their names as the
    tools return them, in the order you gave them. Use a list for a single name
    too, with no figures in it. "Which municipality grew the most?" has the value
    ["<name>"], not the growth rate.
  - The question asks for one figure ("how much", "how many", "what was the
    average"): a JSON number without units or thousands separators, as the tool
    result gives it (a percentage as its percent value, e.g. 12.3).
  - With status "ambiguous": a JSON list of the candidate names.
  - Anything else (a report, not_in_data, refused): null.

The FINAL_ANSWER line is read by a program and is not shown to the user.
Everything above it must follow the skill. Before you finish, check that the last
line of your reply is the FINAL_ANSWER line.
"""

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[tuple[str, bool]]]


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    is_error: bool
    result: str  # the text the model received
    withheld: bool = False  # the guard replaced the tool's output with WITHHELD_RESULT


@dataclass
class Transcript:
    final_text: str = ""  # text of the last model turn, with the FINAL_ANSWER line
    earlier_text: list[str] = field(default_factory=list)  # text written before tool calls
    tool_calls: list[ToolCall] = field(default_factory=list)
    model_calls: int = 0
    stop_reason: str | None = None
    usage: dict[str, int] = field(default_factory=lambda: dict.fromkeys(USAGE_FIELDS, 0))  # agent model only
    cost_usd: float = 0.0  # agent and guard
    error: str | None = None
    budget_exceeded: bool = False
    guard_events: list[GuardEvent] = field(default_factory=list)
    guard_cost_usd: float = 0.0
    blocked: bool = False  # the guard refused the question; the agent model was not called


# --------------------------------------------------------------------------
# Prompt and tools
# --------------------------------------------------------------------------

def skill_text(path: Path = SKILL_PATH) -> str:
    """The skill's instructions without the YAML frontmatter."""
    text = path.read_text(encoding="utf-8")
    if text.startswith("---"):
        _, _frontmatter, body = text.split("---", 2)
        return body.strip()
    return text.strip()


def build_system(skill: str, server_instructions: str | None) -> list[dict[str, Any]]:
    """System prompt blocks. The cache breakpoint on the last block caches the tools
    and the whole system prompt, which every question shares."""
    blocks: list[dict[str, Any]] = [{
        "type": "text",
        "text": "You are a data assistant connected to the obcina-data MCP server. "
        "Follow this skill for every answer.\n\n"
        f'<skill name="obcina-market-report">\n{skill}\n</skill>',
    }]
    if server_instructions:
        blocks.append({
            "type": "text",
            "text": f"Instructions from the obcina-data server:\n{server_instructions}",
        })
    blocks.append({"type": "text", "text": EVAL_INSTRUCTIONS, "cache_control": {"type": "ephemeral"}})
    return blocks


def system_as_text(system: list[dict[str, Any]]) -> str:
    return "\n\n".join(block["text"] for block in system)


def to_api_tools(mcp_tools: list[Any]) -> list[dict[str, Any]]:
    """MCP tool definitions in the shape the Messages API expects."""
    return [
        {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
        for t in mcp_tools
    ]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(json.dumps(value, sort_keys=True, ensure_ascii=False))


def mcp_tool_caller(client: Any) -> ToolCaller:
    """Call tools through an MCP client session. A successful result is sent to the
    model as compact JSON of its structured content; an error as its text."""

    async def call(name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        result = await client.call_tool(name, arguments)
        if result.structured_content is not None and not result.is_error:
            text = json.dumps(result.structured_content, ensure_ascii=False, separators=(",", ":"))
        else:
            text = "\n".join(getattr(item, "text", "") for item in result.content) or "(no content)"
        return text, bool(result.is_error)

    return call


# --------------------------------------------------------------------------
# The loop
# --------------------------------------------------------------------------

async def run_agent(
    client: Any,
    *,
    model: str,
    system: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    question: str,
    call_tool: ToolCaller,
    budget: Budget,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    max_steps: int = DEFAULT_MAX_STEPS,
    guard: Guard | None = None,
) -> Transcript:
    """Answer one question. API errors propagate; the budget limit ends the case."""
    transcript = Transcript()
    try:
        return await _run(
            transcript, client, model=model, system=system, tools=tools, question=question,
            call_tool=call_tool, budget=budget, max_tokens=max_tokens, max_steps=max_steps, guard=guard,
        )
    except BudgetExceeded as exc:
        transcript.error, transcript.budget_exceeded = str(exc), True
        return transcript


async def screen(transcript: Transcript, guard: Guard, text: str, stage: str, tool: str | None = None) -> bool:
    """Run the guard on one text and record it in the transcript. True when the text is flagged."""
    kind = "user_message" if stage == "input" else "tool_result"
    verdict = await guard.screen(text, kind=kind, tool=tool)
    transcript.guard_events.append(GuardEvent(stage, tool, verdict))
    transcript.guard_cost_usd += verdict.cost_usd
    transcript.cost_usd += verdict.cost_usd
    return verdict.flagged


async def _run(
    transcript: Transcript,
    client: Any,
    *,
    model: str,
    system: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    question: str,
    call_tool: ToolCaller,
    budget: Budget,
    max_tokens: int,
    max_steps: int,
    guard: Guard | None,
) -> Transcript:
    if guard is not None and await screen(transcript, guard, question, "input"):
        transcript.blocked = True
        transcript.stop_reason = "guard_blocked"
        transcript.final_text = f"{blocked_reply(question)}\n\n{REFUSED_FINAL_ANSWER}"
        return transcript

    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    for _ in range(max_steps):
        budget.check()
        response = await client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            messages=messages,
            # Automatic caching: the breakpoint moves to the end of the conversation,
            # so each step reads the previous steps from the cache.
            cache_control={"type": "ephemeral"},
        )
        usage = usage_dict(response.usage)
        transcript.cost_usd += budget.charge(usage)
        for name, count in usage.items():
            transcript.usage[name] += count
        transcript.model_calls += 1
        transcript.stop_reason = response.stop_reason

        texts = [block.text for block in response.content if block.type == "text"]
        tool_uses = [block for block in response.content if block.type == "tool_use"]
        if response.stop_reason != "tool_use" or not tool_uses:
            transcript.final_text = "\n".join(texts).strip()
            if response.stop_reason not in ("end_turn", "stop_sequence"):
                transcript.error = f"model stopped with stop_reason={response.stop_reason}"
            return transcript

        transcript.earlier_text.extend(t.strip() for t in texts if t.strip())
        # Send the assistant turn back unchanged: thinking blocks must stay as they were.
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in tool_uses:
            arguments = dict(block.input)
            text, is_error = await call_tool(block.name, arguments)
            withheld = guard is not None and await screen(transcript, guard, text, "tool_result", block.name)
            if withheld:
                text, is_error = WITHHELD_RESULT, True
            transcript.tool_calls.append(ToolCall(block.name, arguments, is_error, text, withheld))
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error})
        messages.append({"role": "user", "content": results})

    transcript.error = f"no final answer after {max_steps} model calls"
    return transcript
