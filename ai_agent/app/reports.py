"""Compose presentation only from validated, cited tool records and local snapshots."""

import re
from datetime import UTC

from .finance import chart_values
from .models import (
    ChartSpecification,
    ComparisonTable,
    Finding,
    MetricCard,
    NewsSearchResult,
    PlotLine,
    Timeline,
)

RATIOS = {
    "total_return",
    "mean_period_return",
    "annualized_volatility",
    "max_drawdown",
    "latest_drawdown",
}


def components(analysis, datasets, question):
    cards, output, histories = [], [], {}
    for record in analysis.evidence:
        data, ref = record.data, record.reference.id
        if not isinstance(data, dict):
            continue

        def card(asset, label, value, unit, evidence_id=ref):
            cards.append(
                MetricCard(
                    asset=asset,
                    label=label,
                    value=value,
                    unit=unit,
                    evidence_id=evidence_id,
                )
            )

        if "price" in data and "symbol" in data:
            card(data["symbol"], "Price", data["price"], data.get("currency") or "")
            if data.get("change_pct") is not None:
                card(data["symbol"], "Change", data["change_pct"], "%")
        if data.get("articles"):
            news = NewsSearchResult.model_validate(data)
            output.append(
                Timeline(
                    evidence_id=ref,
                    articles=sorted(
                        news.articles, key=lambda a: a.published_at, reverse=True
                    ),
                )
            )
        refs = data.get("datasets") or (
            [data["dataset"]] if data.get("dataset") else []
        )
        if not refs:
            continue
        asset = " / ".join(item["symbol"] for item in refs)
        for key, value in data.get("values", {}).items():
            label = (
                key.replace("_", " ").upper()
                if key == "rsi"
                else key.replace("_", " ").capitalize()
            )
            if data.get("window"):
                label += f" ({data['window']})"
            card(
                asset,
                label,
                value * 100 if key in RATIOS else value,
                "%" if key in RATIOS else "",
            )
        for item in refs:
            series = datasets.get(item["dataset_id"])
            if series is None:
                from uuid import UUID

                series = datasets.get(UUID(item["dataset_id"]))
            if not series:
                continue
            count = data.get("close_count") or series.count
            rank = (
                2
                if data.get("metric") in {"returns", "drawdown"}
                else int(bool(data.get("close_count")))
            )
            if series.symbol not in histories or histories[series.symbol][0] < rank:
                histories[series.symbol] = (rank, series, ref, series.candles[-count:])
    if len({c.asset for c in cards}) > 1:
        output.insert(0, ComparisonTable(rows=cards))
    else:
        output = cards + output
    question = question.split("APEX instrument context:")[0].lower()
    compare = len(histories) > 1
    mode = (
        "drawdown" if "drawdown" in question else "normalized" if compare else "price"
    )
    if histories and re.search(
        r"chart|plot|histor|trend|drawdown|performance|over time|graph|compare|returns",
        question,
    ):
        snapshots = list(histories.values())
        series_maps = []
        for _, series, ref, candles in snapshots:
            by_time = {c.time.astimezone(UTC): c.close for c in candles}
            if compare and series.interval == "1d":
                by_time = {
                    t.replace(hour=0, minute=0, second=0, microsecond=0): v
                    for t, v in by_time.items()
                }
            series_maps.append(by_time)
        times = sorted(set.intersection(*(set(m) for m in series_maps)))
        if (
            len(times) >= 2
            and len({s.interval for _, s, _, _ in snapshots}) == 1
            and (mode == "price" or all(m[t] > 0 for m in series_maps for t in times))
        ):
            lines = []
            for (_, series, ref, _), values in zip(snapshots, series_maps):
                path = chart_values([values[t] for t in times], mode)
                lines.append(
                    PlotLine(
                        symbol=series.symbol,
                        evidence_id=ref,
                        points=list(zip(times, path)),
                    )
                )
            output.append(
                ChartSpecification(
                    mode=mode,
                    unit=(snapshots[0][1].currency or "") if mode == "price" else "%",
                    lines=lines,
                )
            )
    return output + [Finding(**f.model_dump()) for f in analysis.findings]
