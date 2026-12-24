"""One Claude agent: a plain tool loop over the Messages API.

The engine decides when an agent runs, for how long and for how much. This file only
turns one step into a conversation: send, run the tools it asked for, repeat, submit.
The conversation is saved after every turn and is only ever added to, never edited.
"""

from __future__ import annotations

import json
import os
import time

import anthropic

from ..core.engine import Context, FatalAgentError, StartOver
from ..core.tools import TOOL_SPECS, ToolDenied, ToolError
from .prices import cost, most_it_could_cost
from .prompts import system_prompt

MAX_TOKENS = 12_000
OPEN_SERVER = os.environ.get("NIGHTSHIFT_OPEN_SERVER", "http://localhost:11434")      # where Ollama listens


def key_is_set() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


class BadStop(RuntimeError):
    """The model stopped in a way that leaves no usable answer. The engine may retry."""


class ClaudeAgent:
    max_tokens = MAX_TOKENS

    def __init__(self, role: str, model: str, effort: str = "medium", client=None):
        self.role, self.model, self.effort = role, model, effort
        self.client = client or shared_client()

    async def run(self, ctx: Context):
        tools = [_tool(name, *TOOL_SPECS[name]) for name in sorted(ctx.tools.allowed)]
        tools.append(_tool("submit", "Hand in your final answer.", clean_schema(ctx.node.contract.model_json_schema())))
        system = system_prompt(self.role)
        messages = ctx.saved["messages"] if ctx.saved else [{"role": "user", "content": _brief(ctx)}]

        while (turn := sum(m["role"] == "assistant" for m in messages) + 1) <= ctx.limits.turns:
            reply = await self._ask(ctx, system, tools, messages, turn)
            if reply.stop_reason not in ("tool_use", "end_turn"):
                # max_tokens, refusal, schema_enforcement_failed: discard it and run none of its calls
                raise BadStop(f"the model stopped with {reply.stop_reason}")
            messages.append({"role": "assistant", "content": [block.to_dict(mode="json") for block in reply.content]})
            calls = [b for b in reply.content if b.type == "tool_use"] if reply.stop_reason == "tool_use" else []
            results, answer = [], None
            for call in calls:
                text, failed = "", False
                if call.name == "submit":
                    problems = ctx.check(call.input)
                    if not problems:
                        answer = call.input
                    else:
                        ctx.emit("submission_returned", problems=problems)
                        text, failed = "Not accepted:\n- " + "\n- ".join(problems) + "\nFix these and submit again.", True
                else:
                    try:
                        text = json.dumps(ctx.tools.call(call.name, call.input), ensure_ascii=False)
                    except (ToolDenied, ToolError) as error:
                        text, failed = str(error), True
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": text or "ok", "is_error": failed})
            if answer is not None:
                return answer
            left = ctx.limits.turns - turn
            if not calls:
                results.append({"type": "text", "text": "Please call submit with your answer."})
            elif left <= 2:
                results.append({"type": "text", "text": f"You have {left} turn(s) left. Submit now."})
            messages.append({"role": "user", "content": results})
            ctx.save({"messages": messages})
        raise StartOver(f"no accepted answer within {ctx.limits.turns} turns")

    def _options(self) -> dict:
        return {"output_config": {"effort": self.effort}, "cache_control": {"type": "ephemeral"}}

    async def _ask(self, ctx: Context, system: str, tools: list, messages: list, turn: int):
        size = len(system) + len(json.dumps(tools)) + len(json.dumps(messages, ensure_ascii=False))
        reservation = ctx.budget.reserve(ctx.node.id, most_it_could_cost(self.model, size, self.max_tokens))
        began = time.monotonic()
        try:
            reply = await self.client.messages.create(
                model=self.model, max_tokens=self.max_tokens, system=system, tools=tools, messages=messages, **self._options())
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
            ctx.budget.settle(reservation, 0, {})
            raise FatalAgentError("The API refused the key in ANTHROPIC_API_KEY.") from error
        except (anthropic.BadRequestError, anthropic.NotFoundError) as error:
            ctx.budget.settle(reservation, 0, {})
            raise FatalAgentError(f"The API rejected the request: {error.message}") from error
        except anthropic.APIStatusError:                # rate limits and server errors, after the SDK's own retries
            ctx.budget.settle(reservation, 0, {})
            raise
        # A timeout or lost connection leaves the reservation in place: the call may have been billed.
        u = reply.usage
        usage = {"input": u.input_tokens, "output": u.output_tokens,
                 "cache_write": u.cache_creation_input_tokens or 0, "cache_read": u.cache_read_input_tokens or 0}
        usd = cost(self.model, usage)
        ctx.budget.settle(reservation, usd, usage)
        ctx.emit("model_call", turn=turn, usd=round(usd, 6), seconds=round(time.monotonic() - began, 2), stop=reply.stop_reason, **usage)
        return reply


class OpenModelAgent(ClaudeAgent):
    """The same agent, talking to an open model on this machine through Ollama.

    Ollama accepts Anthropic's message format, so only the options differ. It does not
    enforce tool schemas, which leaves that job to the engine's own checks.
    """

    max_tokens = 4_000          # a processor without a graphics card writes a few words a second

    def __init__(self, role: str, model: str, client=None):
        super().__init__(role, model, client=client or open_client())

    def _options(self) -> dict:
        return {"thinking": {"type": "disabled"}, "extra_body": {"temperature": 0.3}}


_client = None
_open_client = None


def open_client():
    global _open_client
    if _open_client is None:
        _open_client = anthropic.AsyncAnthropic(base_url=OPEN_SERVER, api_key="not-needed", auth_token=None, timeout=1800, max_retries=1)
    return _open_client


def shared_client():
    global _client
    if not key_is_set():
        raise FatalAgentError("ANTHROPIC_API_KEY is not set.")
    if _client is None:
        _client = anthropic.AsyncAnthropic(timeout=120, max_retries=2)      # reads the key from the environment
    return _client


def _tool(name: str, description: str, schema: dict) -> dict:
    return {"name": name, "description": description, "input_schema": schema, "strict": True}


def _brief(ctx: Context) -> str:
    parts = [f"Alert: {ctx.alert['title']}\n{ctx.alert['detail']}\nRaised at {ctx.alert['raised_at']}. Records cover {ctx.alert['window']}.",
             f"Your task: {ctx.node.task}"]
    for name, output in ctx.inputs.items():
        parts.append(f"Handed over from {name}:\n{json.dumps(output, ensure_ascii=False)}")
    if ctx.missing:
        parts.append(f"These steps failed, so their view is missing: {', '.join(ctx.missing)}. Allow for that.")
    if ctx.feedback:
        parts.append("Your previous answer was rejected:\n- " + "\n- ".join(ctx.feedback))
    return "\n\n".join(parts)


def clean_schema(schema: dict) -> dict:
    """Pydantic's schema, limited to the JSON Schema features that strict tools support."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].split("/")[-1]])
        out = {k: walk(v) for k, v in node.items() if k not in ("$defs", "title", "default", "properties")}
        if "properties" in node:            # property names are data, not keywords, so they are never dropped
            out["properties"] = {name: walk(value) for name, value in node["properties"].items()}
            out["required"] = list(node["properties"])
            out["additionalProperties"] = False
        return out

    return walk(schema)
