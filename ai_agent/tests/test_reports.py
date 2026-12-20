from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import (
    ChatResponse,
    HistoricalPriceSeries,
    FinalAnalysis,
    EvidenceRecord,
    EvidenceReference,
    PlotLine,
)
from app.reports import components


def test_common_dates_and_cited_drawdown():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    datasets = {}
    analysis = FinalAnalysis(summary="Comparison")
    for symbol, prices in [("XAU", [10, 20, 15]), ("XAG", [5, 4, 6])]:
        candles = [
            dict(
                time=start + timedelta(days=i), open=v, high=v, low=v, close=v, volume=1
            )
            for i, v in enumerate(prices)
        ]
        series = HistoricalPriceSeries(
            dataset_id=uuid4(),
            symbol=symbol,
            interval="1d",
            currency="USD",
            count=3,
            first_time=start,
            last_time=candles[-1]["time"],
            candles=candles,
            source=dict(
                provider="fixture",
                retrieved_at=start,
                cache_status="hit",
                age_seconds=0,
                freshness_ttl_seconds=60,
            ),
        )
        datasets[series.dataset_id] = series
        analysis.evidence.append(
            EvidenceRecord(
                reference=EvidenceReference(id=uuid4(), tool="get_historical_data"),
                data={"dataset": series.model_dump(mode="json", exclude={"candles"})},
            )
        )
    (chart,) = components(analysis, datasets, "compare returns")
    assert chart.mode == "normalized"
    assert [p[1] for p in chart.lines[0].points] == pytest.approx([0, 100, 50])
    (draw,) = components(analysis, datasets, "drawdown")
    assert [p[1] for p in draw.lines[0].points] == pytest.approx([0, 0, -25])
    assert [p[1] for p in draw.lines[1].points] == pytest.approx([0, -20, 0])
    assert not components(analysis, datasets, "latest quote")
    assert not components(analysis, {}, "chart")
    with pytest.raises(ValidationError):
        PlotLine(symbol="XAU", evidence_id=uuid4(), points=[(start, 1), (start, 2)])


def test_legacy_response_and_discriminator():
    old = dict(
        status="completed",
        execution_id=uuid4(),
        created_at=datetime.now(UTC),
        analysis={"summary": "A legacy response"},
    )
    assert ChatResponse(**old).components == []
    with pytest.raises(ValidationError):
        ChatResponse(**old, components=[{"type": "unknown"}])


@pytest.mark.parametrize(
    "missing, expected", [([], "completed"), (["Second quote"], "partial")]
)
async def test_caveat_is_distinct_from_incomplete_work(missing, expected):
    from test_runtime import SpecialistModel, call, execute, quote, results, turn

    class Worker:
        async def infer(self, messages, tools, max_tokens):
            prior = results(messages)
            if not prior:
                return turn(call("get_stock_quote", symbol="NVDA"))
            return turn(
                call(
                    "submit_analysis",
                    summary="Quote retrieved.",
                    missing_tasks=missing,
                    findings=[
                        dict(
                            kind="observed",
                            statement="Quote observed.",
                            evidence_ids=[prior[0]["evidence"]["id"]],
                        )
                    ],
                    limitations=["Source is delayed."],
                )
            )

    run = await execute(
        SpecialistModel(Worker(), ["get_stock_quote"]), lambda _: quote()
    )
    result = run.response()
    assert result.status == expected
    assert result.components[0].value == 101.5
    assert not any(c.type == "chart" for c in result.components)
    specialist = next(e for e in run.events if e.kind == "subagent_created")
    assert (
        specialist.role
        and specialist.task
        and specialist.parent_id == run.root.state.id
    )
