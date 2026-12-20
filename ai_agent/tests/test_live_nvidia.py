"""Hosted model tests. Use a deterministic mock for the market upstream."""

import os

import pytest
from test_runtime import execute, history_response, quote

from app.config import Settings
from app.llm import NvidiaInference
from app.models import AgentStatus

pytestmark = pytest.mark.live


@pytest.fixture
async def nim():
    if os.environ.get("APEX_RUN_LIVE_NVIDIA") != "1":
        pytest.skip("Set APEX_RUN_LIVE_NVIDIA=1 to allow hosted inference.")
    settings = Settings()
    if not settings.nvidia_api_key.get_secret_value():
        pytest.skip("NVIDIA_API_KEY is absent from the environment and .env.")
    model = NvidiaInference(settings)
    try:
        yield model
    finally:
        await model.close()


async def test_native_quote_is_delegated_to_one_specialist(nim):
    run = await execute(
        nim,
        lambda _: quote(),
        request="Use get_stock_quote for NVDA and report the provider quote in one cited finding.",
    )
    assert run.response().status in {AgentStatus.COMPLETED, AgentStatus.PARTIAL}
    assert len(run.agents) == 2
    assert run.root.stats.tool_calls == 0
    assert any(
        record.data.get("price") == 101.5 for record in run.response().analysis.evidence
    )


async def test_native_multi_turn_tool_execution(nim):
    run = await execute(
        nim,
        lambda _: history_response(),
        request="Fetch NVDA daily OHLCV. Use its returned dataset ID to calculate 14-period Wilder RSI. Cite the calculation.",
    )
    assert run.response().status in {AgentStatus.COMPLETED, AgentStatus.PARTIAL}
    assert any(
        metric.indicator == "rsi" and metric.values["rsi"] == 100
        for metric in run.root.result.calculated_metrics
    )
    history = next(
        event
        for event in run.events
        if event.kind == "data_retrieved" and event.tool == "get_historical_data"
    )
    calculation = next(
        event
        for event in run.events
        if event.kind == "tool_started" and event.tool == "calculate_rsi"
    )
    assert history.sequence < calculation.sequence
    assert history.parent_id == calculation.parent_id == run.root.state.id
    assert all(
        metric.dataset.dataset_id in run.datasets
        for metric in run.root.result.calculated_metrics
    )
    assert run.root.stats.tool_calls == 0


async def test_native_dynamic_creation_and_result_synthesis(nim):
    def upstream(request):
        return history_response() if request.url.path.endswith("/history") else quote()

    run = await execute(
        nim,
        upstream,
        request="Delegate the independent NVDA quote and NVDA daily RSI research to two distinct dynamically "
        "specified specialists, with minimal tools each. Wait, retrieve both child results, then "
        "synthesize the price and the RSI into separate cited findings.",
    )
    assert run.response().status in {AgentStatus.COMPLETED, AgentStatus.PARTIAL}
    children = list(run.agents.values())[1:]
    assert len(children) == 2
    assert run.root.stats.tool_calls == 0
    assert len({agent.state.role for agent in children}) == 2
    assert all(
        agent.result.analysis and agent.result.analysis.evidence for agent in children
    ), [
        (agent.state.role, agent.allowed, [err.code for err in agent.result.errors])
        for agent in children
    ]
    assert {item.reference.tool for item in run.response().analysis.evidence} >= {
        "get_stock_quote",
        "calculate_rsi",
    }
