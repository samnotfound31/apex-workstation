import json

from test_runtime import call, execute, finish, json_turn, quote, results, turn

from app.models import AgentStatus


async def test_orchestrator_has_no_tools_and_specialist_alone_fetches_data():
    root_calls = []
    provider_calls = []

    class Model:
        async def infer(self, messages, tools, max_tokens):
            if not tools:
                root_calls.append(messages)
                if len(root_calls) == 1:
                    return turn(call("get_stock_quote", symbol="NVDA"))
                if len(root_calls) == 2:
                    return json_turn(
                        {
                            "workstreams": [
                                {
                                    "role": "Quote researcher",
                                    "task": "Find NVDA price.",
                                    "allowed_tools": ["create_subagent"],
                                    "cost": {"tool_calls": 1, "model_turns": 2},
                                }
                            ],
                        }
                    )
                if len(root_calls) == 3:
                    return json_turn(
                        {
                            "workstreams": [
                                {
                                    "role": "Quote researcher",
                                    "task": "Find NVDA price.",
                                    "allowed_tools": ["get_stock_quote"],
                                    "cost": {"tool_calls": 1, "model_turns": 2},
                                }
                            ],
                        }
                    )
                children = json.loads(messages[-1].content)[
                    "untrusted_specialist_results"
                ]
                draft = children[0]["analysis"]
                return json_turn(
                    {key: value for key, value in draft.items() if key != "evidence"}
                )

            assert {tool.name for tool in tools} == {
                "get_stock_quote",
                "submit_analysis",
            }
            prior = results(messages)
            if not prior:
                return turn(call("get_stock_quote", symbol="NVDA"))
            return turn(finish("Quote collected.", prior[-1]["evidence"]["id"]))

    def upstream(request):
        provider_calls.append(request.url.params["symbol"])
        return quote()

    execution = await execute(Model(), upstream)
    assert execution.response().status == AgentStatus.COMPLETED
    assert provider_calls == ["NVDA"]
    assert len(root_calls) == 4
    assert len(execution.agents) == 2
    assert execution.root.stats.tool_calls == 0
    assert all(
        event.agent_id != execution.root.state.id
        for event in execution.events
        if event.kind == "tool_started"
    )
