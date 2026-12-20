from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.finance import ReturnsInput, RSIInput, indicator, paired, quant
from app.models import CacheStatus, DataSource, HistoricalPriceSeries, OHLCVCandle


def series(symbol, start, closes):
    candles = [
        OHLCVCandle(
            time=start + timedelta(days=index),
            open=close,
            high=close,
            low=close,
            close=close,
        )
        for index, close in enumerate(closes)
    ]
    return HistoricalPriceSeries(
        dataset_id=uuid4(),
        symbol=symbol,
        interval="1d",
        count=len(candles),
        first_time=candles[0].time,
        last_time=candles[-1].time,
        candles=candles,
        source=DataSource(
            provider="Fixture",
            retrieved_at=candles[-1].time,
            cache_status=CacheStatus.MISS,
            age_seconds=0,
            freshness_ttl_seconds=600,
        ),
    )


@pytest.mark.parametrize(
    ("metric", "field", "expected"),
    [
        ("correlation", "correlation", 1.0),
        ("covariance", "covariance", 0.005),
        ("beta", "beta", 2.0),
        ("performance", "return_difference", 0.38775),
    ],
)
def test_paired_metrics_align_on_utc_date(metric, field, expected):
    asset = series(
        "NVDA",
        datetime(2025, 1, 2, tzinfo=timezone(timedelta(hours=2))),
        [100, 110, 132, 171.6],
    )
    benchmark = series(
        "AAPL",
        datetime.fromisoformat("2025-01-01T16:00:00+00:00"),
        [100, 105, 115.5, 132.825],
    )
    result = paired(metric, asset, benchmark)
    assert result.observations == 3
    assert result.values[field] == pytest.approx(expected)


def test_close_count_applies_exact_window_to_rsi_and_drawdown():
    asset = series(
        "BTC",
        datetime.fromisoformat("2025-01-01T00:00:00+00:00"),
        [1000, *range(100, 130)],
    )
    rsi = indicator(
        "rsi", RSIInput(dataset_id=asset.dataset_id, window=14, close_count=30), asset
    )
    drawdown = quant(
        "drawdown", ReturnsInput(dataset_id=asset.dataset_id, close_count=30), asset
    )
    assert rsi.close_count == drawdown.close_count == 30
    assert drawdown.observations == 29
    assert rsi.values["rsi"] == 100
    assert drawdown.values["max_drawdown"] == 0
    legacy = quant(
        "drawdown", ReturnsInput(dataset_id=asset.dataset_id, lookback=30), asset
    )
    assert legacy.close_count == 31
    assert legacy.values["max_drawdown"] == pytest.approx(-0.9)
