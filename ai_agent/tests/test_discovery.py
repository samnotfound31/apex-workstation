import json
from uuid import uuid4

import httpx
import pytest
from test_runtime import (
    SpecialistModel,
    call,
    execute,
    finish,
    history_response,
    json_turn,
    results,
    specialist_results,
    synthesize,
    turn,
    workstream,
)

from app.models import AgentStatus, ChatRequest, ChatResponse


@pytest.mark.parametrize(
    ("question", "names", "expected"),
    [
        ("Find Starbucks returns data.", ["Starbucks"], ["SBUX"]),
        (
            "Compare Starbucks and McDonald's.",
            ["Starbucks", "McDonald's"],
            ["SBUX", "MCD"],
        ),
        ("Calculate the RSI of this stock.", [], ["NVDA"]),
        ("Compare this stock with Infosys.", ["Infosys"], ["NVDA", "INFY"]),
        (
            "Discover five semiconductor companies and compare their returns.",
            ["AMD", "Broadcom", "Intel", "TSMC", "Qualcomm"],
            ["AMD", "AVGO", "INTC", "TSM", "QCOM"],
        ),
    ],
)
async def test_selected_context_discovery_calculation_and_reports(
    question, names, expected
):
    listings = dict(zip(names, expected[-len(names) :] if names else [], strict=True))
    requested = []
    searches = []
    metric = "calculate_rsi" if "RSI" in question else "calculate_returns"

    def upstream(request):
        if request.url.path.endswith("/instruments"):
            term = request.url.params["q"]
            searches.append(term)
            name = next(name for name in names if name.casefold() == term)
            return httpx.Response(
                200,
                json={
                    "instruments": [
                        {
                            "name": name,
                            "symbol": listings[name],
                            "category": "equities",
                            "exchange": "NASDAQ",
                        }
                    ]
                },
            )
        assert request.url.path.endswith("/history")
        symbol = request.url.params["symbol"]
        requested.append(symbol)
        return httpx.Response(200, json=history_response().json() | {"symbol": symbol})

    class Planner:
        async def infer(self, messages, tools, max_tokens):
            context = json.loads(messages[1].content)
            assert context.get("selected_symbol") == (
                "NVDA" if "this stock" in question else None
            )
            if not tools:
                children = specialist_results(messages)
                if children is not None:
                    return synthesize(children)
                discovery = next(
                    (
                        json.loads(m.content)["untrusted_discovery_results"]
                        for m in messages
                        if "untrusted_discovery_results" in (m.content or "")
                    ),
                    None,
                )
                if names and discovery is None:
                    return json_turn({"discover": [{"query": name} for name in names]})
                targets = [item["matches"][0]["symbol"] for item in discovery or []]
                if context.get("selected_symbol"):
                    targets.insert(0, context["selected_symbol"])
                return json_turn(
                    {
                        "workstreams": [
                            workstream(
                                "Analyst",
                                ",".join(targets),
                                ["get_historical_data", metric],
                                calls=2 * len(targets),
                            )
                        ]
                    }
                )
            prior = results(messages)
            symbols = context["assignment"]["task"].split(",")
            if not prior:
                return turn(*(call("get_historical_data", symbol=s) for s in symbols))
            if len(prior) == len(symbols):
                return turn(
                    *(
                        call(metric, dataset_id=result["data"]["dataset"]["dataset_id"])
                        for result in prior
                    )
                )
            return turn(
                call(
                    "submit_analysis",
                    summary="Cited calculations.",
                    findings=[
                        {
                            "kind": "calculated",
                            "statement": "Calculated from history.",
                            "evidence_ids": [r["evidence"]["id"]],
                        }
                        for r in prior[len(symbols) :]
                    ],
                )
            )

    run = await execute(
        Planner(),
        upstream,
        request=ChatRequest(message=question, selected_symbol="NVDA"),
    )
    report = ChatResponse.model_validate_json(run.response().model_dump_json())
    assert report.status == AgentStatus.COMPLETED
    assert sorted(requested) == sorted(expected) == sorted(report.used_symbols)
    assert sorted(searches) == sorted(name.casefold() for name in names)
    assert set(report.discovered_symbols) == set(listings.values())
    assert len(run.root.result.calculated_metrics) == len(expected)
    assert all(e.reference.tool == metric for e in report.analysis.evidence)
    if len(expected) > 1:
        assert report.components[0].type == "comparison"
        chart = next(c for c in report.components if c.type == "chart")
        assert {line.symbol for line in chart.lines} == set(expected)


@pytest.mark.parametrize("dependency", [True, False])
async def test_unknown_dataset_recovers_from_dependency_or_fetches_once(dependency):
    hits = []

    class Model:
        async def infer(self, messages, tools, max_tokens):
            if not tools:
                children = specialist_results(messages)
                if children is not None:
                    return synthesize(children)
                streams = []
                if dependency:
                    streams.append(
                        workstream(
                            "History", "Collect history", ["get_historical_data"]
                        )
                    )
                grants = (
                    ["calculate_returns"]
                    if dependency
                    else ["calculate_returns", "get_historical_data"]
                )
                streams.append(
                    workstream(
                        "Returns",
                        "Calculate returns",
                        grants,
                        dependencies=[1] if dependency else [],
                    )
                )
                return json_turn({"workstreams": streams})
            prior = results(messages)
            if "Collect history" in messages[1].content:
                if not prior:
                    return turn(call("get_historical_data", symbol="NVDA"))
                # The dependency omits the history citation. Its authorized handle must still transfer.
                return turn(finish("Collected history."))
            if not prior:
                if dependency:
                    assert (
                        json.loads(messages[-1].content)["available_datasets"][0][
                            "symbol"
                        ]
                        == "NVDA"
                    )
                return turn(
                    call(
                        "calculate_returns",
                        dataset_id=str(uuid4()),
                        symbol="NVDA",
                        lookback=5,
                    )
                )
            assert prior[-1]["ok"]
            return turn(
                finish("Calculated returns.", prior[-1]["evidence"]["id"], "calculated")
            )

    def upstream(request):
        hits.append(request.url.params["symbol"])
        return history_response()

    run = await execute(Model(), upstream, max_parallel_tools=1)
    assert run.response().status == AgentStatus.COMPLETED
    assert hits == ["NVDA"]
    assert run.root.result.calculated_metrics[0].datasets[0].dataset_id in run.datasets
    assert any(
        event.kind == "retry" and event.code == "unknown_dataset"
        for event in run.events
    )
    assert run.tool_calls == (5 if dependency else 4)


async def test_search_failure_never_falls_back_to_selection():
    class Worker:
        async def infer(self, messages, tools, max_tokens):
            assert "NVDA" not in messages[1].content
            prior = results(messages)
            if not prior:
                return turn(
                    call("search_symbol", query="Unlisted Example", exchange="NYSE")
                )
            assert prior[-1]["error"]["code"] == "no_matches"
            if len(prior) == 1:
                return turn(call("get_stock_quote", symbol="NVDA"))
            return turn(finish("Listing unavailable."))

    def upstream(request):
        assert request.url.params["exchange"] == "nyse"
        return httpx.Response(200, json={"instruments": []})

    run = await execute(
        SpecialistModel(Worker(), ["search_symbol", "get_stock_quote"]),
        upstream,
        request=ChatRequest(message="Find Unlisted Example", selected_symbol="NVDA"),
    )
    assert run.response().status == AgentStatus.PARTIAL
    assert run.response().used_symbols == []
    assert [e.code for e in run.events if e.kind == "tool_error"] == [
        "no_matches",
        "no_matches",
    ]


def test_scope_excludes_unattached_instruments():
    for scope in ("custom", "watchlist"):
        request = ChatRequest(
            message="Compare these",
            scope=scope,
            selected_symbol="NVDA",
            instruments=["SBUX", "MCD", "SBUX"],
        )
        assert request.research_context() == {
            "scope": scope,
            "attached_symbols": ["SBUX", "MCD"],
        }


async def test_ambiguous_dataset_requires_a_symbol_and_reuses_the_correct_series():
    hits = []

    def upstream(request):
        symbol = request.url.params["symbol"]
        hits.append(symbol)
        return httpx.Response(200, json=history_response().json() | {"symbol": symbol})

    class Worker:
        async def infer(self, messages, tools, max_tokens):
            prior = results(messages)
            if not prior:
                return turn(
                    call("get_historical_data", symbol="SBUX"),
                    call("get_historical_data", symbol="MCD"),
                )
            if len(prior) == 2:
                return turn(call("calculate_returns", dataset_id=str(uuid4())))
            if len(prior) == 3:
                error = prior[-1]["error"]
                assert error["code"] == "unknown_dataset" and error["retryable"]
                assert all(
                    item["data"]["dataset"]["dataset_id"] in error["message"]
                    for item in prior[:2]
                )
                return turn(
                    call("calculate_returns", dataset_id="missing", symbol="MCD")
                )
            assert prior[-1]["data"]["datasets"][0]["symbol"] == "MCD"
            return turn(
                finish("Correct listing.", prior[-1]["evidence"]["id"], "calculated")
            )

    run = await execute(
        SpecialistModel(Worker(), ["get_historical_data", "calculate_returns"]),
        upstream,
    )
    assert run.response().status == AgentStatus.COMPLETED
    assert sorted(hits) == ["MCD", "SBUX"]


async def test_recovery_obeys_global_tool_budget():
    class Worker:
        async def infer(self, messages, tools, max_tokens):
            return turn(
                call("calculate_returns", dataset_id=str(uuid4()), symbol="NVDA")
            )

    run = await execute(
        SpecialistModel(Worker(), ["get_historical_data", "calculate_returns"]),
        lambda _: history_response(),
        max_tool_calls=3,
    )
    assert run.tool_calls == 3
    assert run.response().status == AgentStatus.PARTIAL
    assert run.children(run.root)[0].result.errors[-1].code == "tool_budget"
    assert len(run.datasets) == 1


async def test_incomplete_comparison_preserves_citations_and_reports_missing_coverage():
    class Worker:
        async def infer(self, messages, tools, max_tokens):
            prior = results(messages)
            if not prior:
                return turn(call("get_historical_data", symbol="NVDA"))
            if len(prior) == 1:
                return turn(
                    call(
                        "calculate_returns",
                        dataset_id=prior[0]["data"]["dataset"]["dataset_id"],
                    )
                )
            return turn(
                finish("Returns calculated.", prior[-1]["evidence"]["id"], "calculated")
            )

    class IncompleteSynthesis(SpecialistModel):
        async def infer(self, messages, tools, max_tokens):
            if (
                not tools
                and specialist_results(messages)
                and "missing tool evidence" not in messages[-1].content
            ):
                return json_turn({"summary": "No citations."})
            return await super().infer(messages, tools, max_tokens)

    run = await execute(
        IncompleteSynthesis(Worker(), ["get_historical_data", "calculate_returns"]),
        lambda _: history_response(),
        request="Compare returns for three technology companies.",
    )
    assert run.response().status == AgentStatus.PARTIAL
    assert run.response().analysis.evidence[0].reference.tool == "calculate_returns"
    assert "1 of 3" in run.response().analysis.missing_tasks[0]
    assert any(event.kind == "correction" for event in run.events)
