import json

import httpx
from test_runtime import execute, quote, workstream

from app.config import Settings
from app.llm import NvidiaInference
from app.models import AgentStatus


async def test_only_specialist_requests_send_native_tool_definitions():
    received = []

    def nim(request):
        body = json.loads(request.content)
        received.append(body)
        position = len(received)
        assert request.url.path == "/v1/chat/completions"
        assert body["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"

        message = {
            "role": "assistant",
            "reasoning_content": "Internal-only token fixture",
        }
        if position in {1, 4}:
            assert not {"tools", "tool_choice", "parallel_tool_calls"} & body.keys()
            assert body["response_format"] == {"type": "json_object"}
            if position == 1:
                payload = {
                    "workstreams": [
                        workstream("Quote", "Get NVDA quote.", ["get_stock_quote"])
                    ]
                }
            else:
                payload = json.loads(body["messages"][-1]["content"])[
                    "untrusted_specialist_results"
                ][0]["analysis"]
                payload.pop("evidence")
            message["content"] = json.dumps(payload)
        else:
            assert body["parallel_tool_calls"] is True
            assert "response_format" not in body
            assert {item["function"]["name"] for item in body["tools"]} == {
                "get_stock_quote",
                "submit_analysis",
            }
            if position == 2:
                name, args = "get_stock_quote", {"symbol": "NVDA"}
            else:
                assistant, tool = body["messages"][-2:]
                assert "reasoning_content" not in assistant
                assert assistant["tool_calls"][0]["id"] == "call-2"
                assert tool["role"] == "tool" and tool["tool_call_id"] == "call-2"
                result = json.loads(tool["content"])
                assert result["data"]["price"] == 101.5
                name, args = (
                    "submit_analysis",
                    {
                        "summary": "Quote returned.",
                        "findings": [
                            {
                                "kind": "observed",
                                "statement": "Quote returned.",
                                "evidence_ids": [result["evidence"]["id"]],
                            }
                        ],
                    },
                )
            message["content"] = None
            message["tool_calls"] = [
                {
                    "id": f"call-{position}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ]
        return httpx.Response(
            200,
            json={
                "id": f"nim-{position}",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls"
                        if "tool_calls" in message
                        else "stop",
                        "message": message,
                    }
                ],
                "usage": {
                    "prompt_tokens": 62,
                    "completion_tokens": 8,
                    "total_tokens": 70,
                },
            },
        )

    model = NvidiaInference(
        Settings(nvidia_api_key="fixture"),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(nim)),
    )
    try:
        execution = await execute(model, lambda _: quote())
    finally:
        await model.close()
    assert len(received) == 4
    assert execution.response().status == AgentStatus.COMPLETED
    assert execution.root.stats.tool_calls == 0
    assert execution.root.result.stats.tokens == 140
    assert all(
        "Internal-only" not in event.model_dump_json() for event in execution.events
    )
