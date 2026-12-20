from datetime import UTC
from typing import Annotated, Protocol
from uuid import UUID

import numpy as np
import pandas as pd
from pydantic import Field, model_validator
from scipy.stats import linregress

from .data import DataService
from .models import (
    DatasetReference,
    Empty,
    ErrorCategory,
    HistoricalPriceSeries,
    HistoryInput,
    HistoryResult,
    IndicatorResult,
    Interval,
    MarketQuote,
    Model,
    NewsSearchResult,
    QuantitativeResult,
    Symbol,
    SymbolInput,
    SymbolMatches,
    SymbolSearch,
    ToolFailure,
    Watchlist,
)
from .registry import ToolRegistry


class FinanceContext(Protocol):
    data: DataService
    account_id: str | None
    browser_watchlist: list[str] | None

    async def history(self, args: HistoryInput) -> HistoricalPriceSeries: ...
    def dataset(self, dataset_id: UUID) -> HistoricalPriceSeries: ...
    def retry(self, code: str) -> None: ...
    def check_target(self, symbol: str) -> None: ...


class DatasetInput(Model):
    symbol: Symbol | None = Field(
        None, description="Expected symbol for dataset verification and recovery."
    )
    interval: Interval | None = Field(None, description="Expected history interval.")
    dataset_id: UUID = Field(
        description="Dataset ID from get_historical_data in this execution."
    )


class WindowInput(DatasetInput):
    window: int = Field(14, ge=2, le=150, strict=True)


class RSIInput(WindowInput):
    close_count: int | None = Field(
        None,
        ge=3,
        le=5000,
        strict=True,
        description="Exact number of latest closing prices to use, including RSI warm-up. Defaults to the full dataset.",
    )


class MACDInput(DatasetInput):
    fast: int = Field(12, ge=2, le=100, strict=True)
    slow: int = Field(26, ge=3, le=150, strict=True)
    signal: int = Field(9, ge=2, le=50, strict=True)


class ReturnsInput(DatasetInput):
    lookback: int | None = Field(
        None,
        ge=1,
        le=4999,
        strict=True,
        description="Number of close-to-close periods. Defaults to all available periods.",
    )

    close_count: int | None = Field(
        None,
        ge=2,
        le=5000,
        strict=True,
        description="Exact number of latest closing prices, including the starting close. Use this for requests expressed in closes. Mutually exclusive with lookback.",
    )

    @model_validator(mode="after")
    def one_window_unit(self):
        if self.lookback is not None and self.close_count is not None:
            raise ValueError("Specify close_count or lookback, not both")
        return self


class AnnualizedInput(ReturnsInput):
    periods_per_year: int = Field(
        252,
        ge=1,
        le=600000,
        strict=True,
        description="Annualization factor. Use 252 for daily equity sessions or 365 for daily crypto.",
    )


class SharpeInput(AnnualizedInput):
    risk_free_rate: Annotated[float, Field(ge=-0.99, le=1, strict=True)] = Field(
        0.0,
        description="Effective annual risk-free rate as a decimal.",
    )


class PairInput(Model):
    dataset_id: UUID
    benchmark_dataset_id: UUID = Field(
        description="A second dataset ID using the same interval."
    )


def verified_series(args: DatasetInput, ctx: FinanceContext) -> HistoricalPriceSeries:
    series = ctx.dataset(args.dataset_id)
    if (args.symbol and args.symbol != series.symbol) or (
        args.interval and args.interval != series.interval
    ):
        raise ToolFailure(
            ErrorCategory.UNAVAILABLE,
            "unknown_dataset",
            "Use the dataset for the requested symbol and interval.",
            True,
        )
    return series


def reference(series: HistoricalPriceSeries) -> DatasetReference:
    return DatasetReference.model_validate(series.model_dump(exclude={"candles"}))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ToolFailure(ErrorCategory.UNAVAILABLE, "insufficient_data", message)


def positive(prices: np.ndarray) -> None:
    require(
        bool(np.all(prices > 0)),
        "This calculation requires strictly positive closing prices.",
    )


def closes(series: HistoricalPriceSeries) -> np.ndarray:
    return np.array([candle.close for candle in series.candles], dtype=np.float64)


def recent_closes(prices: np.ndarray, count: int) -> np.ndarray:
    require(
        len(prices) >= count, "The requested close count exceeds the available history."
    )
    return prices[-count:]


def wilder(values: np.ndarray, window: int) -> float:
    average = float(np.mean(values[:window]))
    for value in values[window:]:
        average += (float(value) - average) / window
    return average


def exponential(values: np.ndarray, span: int) -> pd.Series:
    return pd.Series(values).ewm(span=span, adjust=False, min_periods=span).mean()


def indicator(
    name: str, args: DatasetInput, series: HistoricalPriceSeries
) -> IndicatorResult:
    values = closes(series)
    if isinstance(args, RSIInput) and args.close_count is not None:
        values = recent_closes(values, args.close_count)
    window = args.window if isinstance(args, WindowInput) else None
    if window is not None:
        require(
            len(values) >= window, f"The calculation needs at least {window} candles."
        )
    match name:
        case "sma":
            metrics = {"sma": np.mean(values[-window:])}
            method = "Arithmetic mean of the most recent closing prices."
        case "ema":
            metrics = {"ema": exponential(values, window).iloc[-1]}
            method = (
                "Recursively weighted closing prices, initialized with the first close."
            )
        case "rsi":
            require(
                len(values) > window,
                "Wilder RSI requires a full window of price changes.",
            )
            delta = np.diff(values)
            gain = wilder(np.maximum(delta, 0), window)
            loss = wilder(np.maximum(-delta, 0), window)
            rsi = (
                50.0
                if gain == loss == 0
                else 100.0
                if loss == 0
                else 100 - 100 / (1 + gain / loss)
            )
            metrics = {"rsi": rsi}
            method = "Wilder-smoothed close changes. An unchanged series has RSI 50."
        case "macd":
            if args.fast >= args.slow:
                raise ToolFailure(
                    ErrorCategory.VALIDATION,
                    "invalid_period_order",
                    "MACD fast period must be shorter than slow period.",
                )
            require(
                len(values) >= args.slow + args.signal - 1,
                "MACD requires enough closes to warm up the slow and signal lines.",
            )
            line = exponential(values, args.fast) - exponential(values, args.slow)
            signal = (
                line.dropna()
                .ewm(span=args.signal, adjust=False, min_periods=args.signal)
                .mean()
                .iloc[-1]
            )
            macd = line.iloc[-1]
            metrics = {"macd": macd, "signal": signal, "histogram": macd - signal}
            method = f"EMA({args.fast}) minus EMA({args.slow}) and its EMA({args.signal}) signal."
        case "bollinger_bands":
            tail = values[-window:]
            mean, spread = np.mean(tail), 2 * np.std(tail)
            metrics = {"middle": mean, "upper": mean + spread, "lower": mean - spread}
            method = "Most recent close window, population standard deviation, two standard deviations per band."
        case "atr":
            high = np.array([candle.high for candle in series.candles])
            low = np.array([candle.low for candle in series.candles])
            ranges = high - low
            ranges[1:] = np.maximum.reduce(
                [ranges[1:], abs(high[1:] - values[:-1]), abs(low[1:] - values[:-1])]
            )
            metrics = {"atr": wilder(ranges, window)}
            method = "Wilder-smoothed true range. The first candle uses high minus low."
        case "volume":
            volume = [candle.volume for candle in series.candles[-window:]]
            require(
                all(value is not None for value in volume),
                "Provider volume is missing for one or more required candles.",
            )
            mean = float(np.mean(volume))
            metrics = {
                "latest_volume": volume[-1],
                "mean_volume": mean,
                "total_volume": sum(volume),
            }
            if mean > 0:
                metrics["latest_to_mean"] = volume[-1] / mean
            method = "Reported candle volume over the most recent window, including the latest candle."
        case _:
            raise AssertionError("Unregistered indicator")
    return IndicatorResult(
        indicator=name,
        dataset=reference(series),
        window=window,
        close_count=len(values) if name == "rsi" else None,
        values=metrics,
        method=method,
    )


def quant(
    name: str, args: ReturnsInput, series: HistoricalPriceSeries
) -> QuantitativeResult:
    prices = closes(series)
    if args.close_count is not None:
        prices = recent_closes(prices, args.close_count)
    elif args.lookback is not None:
        prices = recent_closes(prices, args.lookback + 1)
    require(len(prices) >= 2, "At least two closes are required.")
    positive(prices)
    returns = prices[1:] / prices[:-1] - 1
    match name:
        case "returns":
            values = {
                "total_return": prices[-1] / prices[0] - 1,
                "mean_period_return": np.mean(returns),
            }
            method = "Simple close-to-close returns in decimal units. Prices come from the upstream OHLCV feed."
        case "volatility":
            require(
                len(returns) >= 2, "Sample volatility requires at least two returns."
            )
            values = {
                "annualized_volatility": np.std(returns, ddof=1)
                * np.sqrt(args.periods_per_year)
            }
            method = f"Sample standard deviation of simple returns scaled by sqrt({args.periods_per_year}); decimal units."
        case "drawdown":
            path = prices / np.maximum.accumulate(prices) - 1
            values = {"max_drawdown": np.min(path), "latest_drawdown": path[-1]}
            method = "Close relative to its running peak, in decimal units."
        case "sharpe_ratio":
            require(len(returns) >= 2, "Sharpe ratio requires at least two returns.")
            volatility = np.std(returns, ddof=1)
            require(
                volatility > 0,
                "Sharpe ratio is undefined when return volatility is zero.",
            )
            risk_free = (1 + args.risk_free_rate) ** (1 / args.periods_per_year) - 1
            values = {
                "annualized_sharpe": (np.mean(returns) - risk_free)
                / volatility
                * np.sqrt(args.periods_per_year)
            }
            method = f"Mean period excess return divided by sample volatility, annualized over {args.periods_per_year} periods."
        case _:
            raise AssertionError("Unregistered metric")
    return QuantitativeResult(
        metric=name,
        datasets=[reference(series)],
        observations=len(returns),
        close_count=len(prices),
        values=values,
        method=method,
    )


def paired(
    name: str, first: HistoricalPriceSeries, second: HistoricalPriceSeries
) -> QuantitativeResult:
    require(
        first.interval == second.interval,
        "Cross-asset calculations require matching candle intervals.",
    )
    if first.interval == "1d":
        left = pd.Series(
            closes(first), index=[c.time.astimezone(UTC).date() for c in first.candles]
        )
        right = pd.Series(
            closes(second),
            index=[c.time.astimezone(UTC).date() for c in second.candles],
        )
    else:
        left = pd.Series(closes(first), index=[c.time for c in first.candles])
        right = pd.Series(closes(second), index=[c.time for c in second.candles])
    require(
        left.index.is_unique and right.index.is_unique,
        "A feed has multiple closes for one alignment timestamp.",
    )
    aligned = pd.concat([left, right], axis=1, join="inner").sort_index().to_numpy()
    require(
        len(aligned) >= (2 if name == "performance" else 3),
        "Not enough overlapping closes.",
    )
    positive(aligned)
    x, y = (aligned[1:] / aligned[:-1] - 1).T
    match name:
        case "performance":
            a, b = aligned[-1] / aligned[0] - 1
            values = {
                "asset_return": a,
                "benchmark_return": b,
                "return_difference": a - b,
            }
            method = "Close-to-close performance over the shared date range, decimal units and no currency conversion."
        case "correlation":
            require(
                np.std(x) > 0 and np.std(y) > 0,
                "Correlation is undefined for constant returns.",
            )
            values = {"correlation": np.corrcoef(x, y)[0, 1]}
            method = "Pearson correlation of aligned close-to-close returns."
        case "covariance":
            values = {"covariance": np.cov(x, y, ddof=1)[0, 1]}
            method = "Sample covariance of aligned close-to-close decimal returns."
        case "beta":
            require(
                np.std(y) > 0,
                "Beta is undefined for a benchmark with constant returns.",
            )
            values = {"beta": linregress(y, x).slope}
            method = "OLS slope of asset returns on benchmark returns."
        case _:
            raise AssertionError("Unregistered paired metric")
    return QuantitativeResult(
        metric=name,
        datasets=[reference(first), reference(second)],
        observations=len(x),
        values=values,
        method=method
        + " Daily candles align by UTC date and intraday candles by exact timestamp.",
    )


def install_finance(
    registry: ToolRegistry, upstream_timeout: float, allow_watchlist: bool = True
) -> None:
    async def quote(args: SymbolInput, ctx: FinanceContext) -> MarketQuote:
        ctx.check_target(args.symbol)
        return await ctx.data.quote(args, ctx.retry)

    async def history(args: HistoryInput, ctx: FinanceContext) -> HistoryResult:
        ctx.check_target(args.symbol)
        series = await ctx.history(args)
        return HistoryResult(
            dataset=reference(series), recent_candles=series.candles[-5:]
        )

    async def news(args: SymbolInput, ctx: FinanceContext) -> NewsSearchResult:
        ctx.check_target(args.symbol)
        return await ctx.data.news(args, ctx.retry)

    async def symbols(args: SymbolSearch, ctx: FinanceContext) -> SymbolMatches:
        return await ctx.data.search(args, ctx.retry)

    async def watchlist(args: Empty, ctx: FinanceContext) -> Watchlist:
        return await ctx.data.watchlist(
            ctx.account_id, ctx.browser_watchlist, ctx.retry
        )

    registry.add(
        "search_symbol",
        "Discover global listings by ticker, company name or exchange. Check the name and venue and use the returned symbol.",
        SymbolSearch,
        SymbolMatches,
        symbols,
        timeout=upstream_timeout,
        cache="catalog TTL",
    )
    registry.add(
        "get_stock_quote",
        "Get the latest provider quote and timestamps for a supported APEX instrument.",
        SymbolInput,
        MarketQuote,
        quote,
        timeout=upstream_timeout,
        cache="quote TTL",
    )
    registry.add(
        "get_historical_data",
        "Get a reusable OHLCV dataset ID and the five latest candles. Use the ID for calculations.",
        HistoryInput,
        HistoryResult,
        history,
        timeout=upstream_timeout,
        cache="intraday/daily TTL and execution snapshot",
    )
    registry.add(
        "get_company_news",
        "Read APEX headlines, publisher links and publication times for a symbol; article bodies are unavailable.",
        SymbolInput,
        NewsSearchResult,
        news,
        timeout=upstream_timeout,
        cache="news TTL",
    )
    if allow_watchlist:
        registry.add(
            "get_watchlist",
            "Retrieve the watchlist authorized for this execution, when supplied or available.",
            Empty,
            Watchlist,
            watchlist,
            timeout=upstream_timeout,
            cache="no shared cache",
        )

    def indicator_handler(metric: str):
        async def run(args: DatasetInput, ctx: FinanceContext) -> IndicatorResult:
            return indicator(metric, args, verified_series(args, ctx))

        return run

    for metric, schema, description in [
        ("sma", WindowInput, "Simple moving average of closing prices"),
        ("ema", WindowInput, "Exponential moving average of closing prices"),
        ("rsi", RSIInput, "Wilder relative strength index"),
        ("macd", MACDInput, "Moving average convergence divergence"),
        (
            "bollinger_bands",
            WindowInput,
            "Bollinger bands using two population standard deviations",
        ),
        ("atr", WindowInput, "Wilder average true range"),
        ("volume", WindowInput, "Latest, mean and total observed volume"),
    ]:
        name = "analyse_volume" if metric == "volume" else "calculate_" + metric
        registry.add(
            name,
            description + " from a historical dataset ID.",
            schema,
            IndicatorResult,
            indicator_handler(metric),
            cache="execution dataset",
        )

    def quant_handler(metric: str):
        async def run(args: ReturnsInput, ctx: FinanceContext) -> QuantitativeResult:
            return quant(metric, args, verified_series(args, ctx))

        return run

    for metric, schema in [
        ("returns", ReturnsInput),
        ("volatility", AnnualizedInput),
        ("drawdown", ReturnsInput),
        ("sharpe_ratio", SharpeInput),
    ]:
        registry.add(
            "calculate_" + metric,
            "Calculate " + metric.replace("_", " ") + " from a historical dataset ID.",
            schema,
            QuantitativeResult,
            quant_handler(metric),
            cache="execution dataset",
        )

    def pair_handler(metric: str):
        async def run(args: PairInput, ctx: FinanceContext) -> QuantitativeResult:
            return paired(
                metric,
                ctx.dataset(args.dataset_id),
                ctx.dataset(args.benchmark_dataset_id),
            )

        return run

    for metric in ("correlation", "covariance", "beta", "performance"):
        name = (
            "compare_asset_performance"
            if metric == "performance"
            else "calculate_" + metric
        )
        registry.add(
            name,
            "Calculate " + metric + " from two aligned historical dataset IDs.",
            PairInput,
            QuantitativeResult,
            pair_handler(metric),
            cache="execution datasets",
        )


def chart_values(prices: list[float], mode: str) -> list[float]:
    """Transform aligned, ordered closes with the same peak convention as quant."""
    values = np.asarray(prices, dtype=float)
    if mode == "price":
        return prices
    positive(values)
    if mode == "normalized":
        return (100 * (values / values[0] - 1)).tolist()
    if mode == "drawdown":
        return (100 * (values / np.maximum.accumulate(values) - 1)).tolist()
    raise ValueError("Unknown chart mode")
