"""The Claude tool loop against a stand-in API. No network, no cost, no claim about model quality."""
import json

import anthropic
import httpx2
import pytest
from anthropic.types import Message
from conftest import of

from nightshift.agents.claude import ClaudeAgent, OpenModelAgent, clean_schema
from nightshift.agents.prices import cost
from nightshift.agents.prompts import BACKGROUND
from nightshift.core.contracts import Diagnosis, Findings, Plan, Review
from nightshift.shop.catalogue import FORBIDDEN


def reply(*blocks, stop="tool_use"):
    content = [{"type": "tool_use", "id": f"t{i}", "name": b[0], "input": b[1]} if isinstance(b, tuple) else {"type": "text", "text": b}
               for i, b in enumerate(blocks)]
    return Message.model_validate({"id": "m", "type": "message", "role": "assistant", "model": "x", "content": content, "stop_reason": stop,
                                   "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 100}})


class FakeAPI:
    def __init__(self, *script):
        self.script, self.requests, self.messages = list(script), [], self

    async def create(self, **request):
        self.requests.append(json.loads(json.dumps(request)))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(request) if callable(item) else item


def status_error(kind, code):
    request = httpx2.Request("POST", "https://api.example")
    return kind("no", response=httpx2.Response(code, request=request), body=None)


GOOD = ("submit", {"findings": [], "looks_normal": ["nothing odd"]})


def run_logs(go, *script, limits=None):
    api = FakeAPI(*script)
    run, events, _ = go(logs=ClaudeAgent("logs", "claude-sonnet-5-6", client=api), limits=limits)
    return api, run, [e for e in events if e["node"] == "logs"]


def test_tools_run_and_results_go_back(go):
    api, _, events = run_logs(go, reply(("log_summary", {}), ("search_logs", {"contains": "KeyError", "level": None, "component": None, "from_time": None, "to_time": None})), reply(GOOD))
    results = api.requests[1]["messages"][-1]["content"]
    assert [r["type"] for r in results] == ["tool_result"] * 2 and "KeyError" in results[1]["content"]
    assert [e["data"]["tool"] for e in of(events, "tool_called")] == ["log_summary", "search_logs"]
    assert of(events, "model_call")[0]["data"]["usd"] == pytest.approx(0.003)
    assert api.requests[1]["messages"][:1] == api.requests[0]["messages"]       # history is only added to


def test_an_agent_is_only_offered_its_own_tools_and_is_refused_others(go):
    api, _, events = run_logs(go, reply(("read_metric", {"name": "disk_used_pct"})), reply(GOOD))
    assert {t["name"] for t in api.requests[0]["tools"]} == {"log_summary", "search_logs", "submit"}
    assert api.requests[1]["messages"][-1]["content"][0]["is_error"] and len(of(events, "tool_denied")) == 1


def test_an_unsupported_claim_is_returned_in_the_same_conversation(go):
    bad = ("submit", {"findings": [{"claim": "x", "suggests": "dns_failure", "confidence": "high",
                                    "evidence": [{"source": "log", "ref": "L99999", "quote": "made up"}]}], "looks_normal": []})
    api, _, events = run_logs(go, reply(bad), reply(GOOD))
    assert "does not exist" in api.requests[1]["messages"][-1]["content"][0]["content"]
    assert len(of(events, "node_started")) == 1 and of(events, "node_finished")


@pytest.mark.parametrize("stop", ["max_tokens", "refusal", "schema_enforcement_failed"])
def test_a_cut_off_reply_is_discarded_and_its_tools_do_not_run(stop, go):
    api, _, events = run_logs(go, reply(("log_summary", {}), stop=stop), reply(GOOD))
    assert not of(events, "tool_called") and stop in of(events, "node_retry")[0]["data"]["reason"]
    assert len(api.requests[1]["messages"]) == 1


def test_prose_instead_of_an_answer_gets_a_reminder(go):
    api, _, events = run_logs(go, reply("All fine!", stop="end_turn"), reply(GOOD))
    assert "call submit" in api.requests[1]["messages"][-1]["content"][0]["text"] and of(events, "node_finished")


def test_endless_tool_calls_run_out_of_turns(go):
    _, _, events = run_logs(go, *[reply(("log_summary", {}))] * 3, limits={"turns": 3, "attempts": 1})
    assert "3 turns" in of(events, "node_failed")[0]["data"]["reason"]


def test_a_server_error_is_retried_from_the_saved_turn(go):
    api, _, events = run_logs(go, reply(("log_summary", {})), status_error(anthropic.InternalServerError, 500), reply(GOOD))
    assert len(api.requests[2]["messages"]) == 3 and of(events, "node_finished")     # the first turn was not paid for again


def test_a_bad_key_stops_the_run_and_costs_nothing(go):
    _, run, _ = run_logs(go, status_error(anthropic.AuthenticationError, 401))
    assert "refused the key" in run["reason"] and run["status"] == "stopped"
    assert go.store.db.execute("SELECT actual FROM spend").fetchall()[0][0] == 0


def test_the_cap_blocks_a_call_before_it_is_sent(go):
    api, run, _ = run_logs(go, reply(GOOD), limits={"cap_usd": 0.05})
    assert api.requests == [] and "spending cap" in run["reason"]


def test_schemas_use_only_supported_features():
    allowed = {"type", "properties", "required", "additionalProperties", "items", "enum", "minItems", "description"}

    def keys(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "properties":
                    for inner in v.values():
                        yield from keys(inner)
                else:
                    yield k
                    yield from keys(v)
        elif isinstance(node, list):
            for v in node:
                yield from keys(v)
    for contract in (Plan, Findings, Diagnosis, Review):
        assert set(keys(clean_schema(contract.model_json_schema()))) <= allowed


def test_prices_and_prompts():
    assert cost("claude-opus-5-6", {"input": 1e6, "cache_write": 0, "cache_read": 1e6, "output": 1e6}) == pytest.approx(24.2)
    assert cost("claude-haiku-5-5", {"input": 200_000, "cache_write": 0, "cache_read": 0, "output": 0}) == pytest.approx(0.1)
    assert not any(name in BACKGROUND for name in FORBIDDEN)


@pytest.mark.parametrize("agent", [ClaudeAgent, OpenModelAgent])
def test_the_real_library_accepts_and_sends_our_request(agent, go):
    """The stand-in above takes any argument. This one goes through the real client, stopping only at the network."""
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=reply(GOOD).model_dump(mode="json"))
    client = anthropic.AsyncAnthropic(api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(answer)))
    run, _, _ = go(logs=agent("logs", "some-model" if agent is OpenModelAgent else "claude-sonnet-5-6", client=client))
    assert len(sent) == 1 and sent[0]["max_tokens"] == agent.max_tokens
    assert (sent[0].get("temperature") == 0.3) == (agent is OpenModelAgent)


def test_open_models_cost_nothing():
    assert cost("qwen3.5:4b", {"input": 9999, "cache_write": 0, "cache_read": 0, "output": 9999}) == 0
