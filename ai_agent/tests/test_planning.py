import pytest
from pydantic import ValidationError
from test_runtime import workstream

from app.models import ToolFailure
from app.planning import ResearchPlan, check_plan_budget


def test_runtime_checks_time_tool_and_concurrency_budgets():
    plan = ResearchPlan(
        workstreams=[
            workstream(
                symbol,
                f"Gather quote and news for {symbol}",
                ["get_stock_quote", "get_company_news"],
                calls=4,
            )
            for symbol in ("BTC", "ETH")
        ]
    )
    limits = {
        "capacity": 2,
        "concurrency": 2,
        "tool_calls": 20,
        "child_turns": 3,
        "seconds_left": 55,
        "seconds_per_turn": 10,
    }
    check_plan_budget(plan, **limits)
    for constraint in (
        {"seconds_left": 20},
        {"tool_calls": 9},
        {"concurrency": 1},
        {"capacity": 1},
        {"child_turns": 2},
    ):
        with pytest.raises(ToolFailure):
            check_plan_budget(plan, **(limits | constraint))


def test_workstreams_can_only_depend_on_earlier_positions():
    with pytest.raises(ValidationError, match="earlier positions"):
        ResearchPlan(workstreams=[workstream("A", "Task", [], dependencies=[1])])
