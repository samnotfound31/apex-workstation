import asyncio
import logging
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import AwareDatetime, Field, FiniteFloat, ValidationError, field_validator

from .cache import AsyncCache, Cache
from .config import Settings
from .models import (
    CacheStatus,
    DataSource,
    ErrorCategory,
    HistoricalPriceSeries,
    HistoryInput,
    Instrument,
    Interval,
    MarketQuote,
    NewsArticle,
    NewsSearchResult,
    OHLCVCandle,
    Symbol,
    SymbolInput,
    SymbolMatches,
    SymbolSearch,
    ToolFailure,
    Upstream,
    Watchlist,
    require_ordered_candles,
    utc_now,
)

log = logging.getLogger("apex.upstream")


def retry_after(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - utc_now()).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return 0
    return max(0, min(seconds, 30))


class Feed(Upstream):
    source: str = Field(min_length=1, max_length=200)
    retrievedAt: AwareDatetime
    asOf: AwareDatetime | None = None
    cache: Literal["fresh", "stale"] | None = None


class QuoteFeed(Feed):
    symbol: Symbol
    price: FiniteFloat
    currency: str | None = None
    previousClose: FiniteFloat | None = None
    changePct: FiniteFloat | None = None


class HistoryFeed(Feed):
    currency: str | None = None
    symbol: Symbol
    interval: Interval
    candles: list[OHLCVCandle] = Field(min_length=1, max_length=5000)

    @field_validator("candles")
    @classmethod
    def ordered_candles(cls, candles: list[OHLCVCandle]) -> list[OHLCVCandle]:
        require_ordered_candles(candles)
        return candles


class NewsFeed(Feed):
    symbol: Symbol
    articles: list[NewsArticle] = Field(min_length=1, max_length=15)


class Catalog(Upstream):
    instruments: list[Instrument] = Field(max_length=5000)
    retrieved_at: AwareDatetime = Field(default_factory=utc_now)


class AccountWatchlist(Upstream):
    mode: Literal["local", "account"]
    symbols: list[Symbol] = Field(max_length=100)


class DataService:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        *,
        cache: AsyncCache[Feed | Catalog] | None = None,
    ):
        self.settings = settings
        self.client = client
        self.base = str(settings.apex_upstream_url).rstrip("/")
        self.cache = cache or Cache[Feed | Catalog](
            settings.cache_size,
            settings.stale_grace,
            max_inflight=settings.max_cache_inflight,
        )
        self.next_request = 0.0

    async def _pace(self) -> None:
        while (delay := self.next_request - time.monotonic()) > 0:
            await asyncio.sleep(delay)
        # No await between checking and reserving on the service's event loop.
        self.next_request = time.monotonic() + 1 / self.settings.upstream_rps

    async def read[T: Upstream](
        self,
        path: str,
        schema: type[T],
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        retry: Callable[[str], None] | None = None,
    ) -> T:
        for attempt in range(self.settings.max_retries + 1):
            await self._pace()
            started = time.monotonic()
            status = None
            delay = 0.25 * 2**attempt
            try:
                async with self.client.stream(
                    "GET",
                    self.base + "/api/v1/" + path,
                    params=params,
                    headers=headers,
                ) as response:
                    status = response.status_code
                    if status in {400, 401, 403, 404}:
                        raise ToolFailure(
                            ErrorCategory.UNAVAILABLE,
                            "data_unavailable",
                            "APEX has no accessible data for this request.",
                            upstream_status=status,
                        )
                    if status == 429:
                        delay = max(
                            delay, retry_after(response.headers.get("Retry-After", "0"))
                        )
                        self.next_request = max(
                            self.next_request, time.monotonic() + delay
                        )
                    if not response.is_success:
                        raise ToolFailure(
                            ErrorCategory.UPSTREAM,
                            "rate_limited" if status == 429 else "upstream_http",
                            "The APEX data service could not provide this data.",
                            status == 429 or status >= 500,
                            upstream_status=status,
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 2_000_000:
                            raise ToolFailure(
                                ErrorCategory.UPSTREAM,
                                "payload_too_large",
                                "The APEX payload exceeded its size limit.",
                            )
                    return schema.model_validate_json(body)
            except (httpx.TransportError, httpx.DecodingError):
                failure = ToolFailure(
                    ErrorCategory.UPSTREAM,
                    "upstream_transport",
                    "The APEX data service could not be reached.",
                    True,
                )
            except (ValidationError, ValueError, OverflowError, OSError):
                failure = ToolFailure(
                    ErrorCategory.UNAVAILABLE,
                    "invalid_upstream_data",
                    "APEX returned missing or invalid financial data.",
                )
            except ToolFailure as exc:
                failure = exc
            finally:
                log.info(
                    "upstream_request",
                    extra={
                        "apex_fields": {
                            "path": path,
                            "status_code": status,
                            "duration_ms": round((time.monotonic() - started) * 1000),
                        }
                    },
                )
            if not failure.error.retryable or attempt == self.settings.max_retries:
                raise failure
            if retry:
                retry(failure.error.code)
            await asyncio.sleep(delay)
        raise AssertionError("retry policy did not terminate")

    async def snapshot[T: Feed | Catalog](
        self,
        path: str,
        schema: type[T],
        params: dict[str, str],
        ttl: float,
        refresh: bool,
        retry: Callable[[str], None],
    ) -> tuple[T, CacheStatus]:
        key = f"{self.base}/{path}:{sorted(params.items())}"

        async def load() -> T:
            feed = await self.read(path, schema, params, retry=retry)
            if isinstance(feed, (HistoryFeed, QuoteFeed, NewsFeed)):
                self.require_match(feed.symbol, params["symbol"])
            if isinstance(feed, HistoryFeed):
                self.require_match(feed.interval, params["interval"])
            return feed

        return await self.cache.get(key, ttl, load, refresh=refresh)

    @staticmethod
    def source(
        provider: str,
        retrieved: AwareDatetime,
        ttl: float,
        status: CacheStatus,
        as_of: AwareDatetime | None = None,
        upstream_stale: bool = False,
    ) -> DataSource:
        return DataSource(
            provider=provider,
            retrieved_at=retrieved,
            as_of=as_of,
            cache_status=status,
            upstream_stale=upstream_stale,
            age_seconds=max(0, (utc_now() - retrieved).total_seconds()),
            freshness_ttl_seconds=ttl,
        )

    def feed_source(
        self,
        feed: Feed,
        ttl: float,
        status: CacheStatus,
        as_of: AwareDatetime | None = None,
    ) -> DataSource:
        return self.source(
            feed.source,
            feed.retrievedAt,
            ttl,
            status,
            as_of or feed.asOf,
            feed.cache == "stale",
        )

    @staticmethod
    def require_match(actual: str, requested: str) -> None:
        if actual != requested:
            raise ToolFailure(
                ErrorCategory.UPSTREAM,
                "mismatched_data",
                "APEX returned data for a different instrument or interval.",
            )

    async def quote(
        self, args: SymbolInput, retry: Callable[[str], None]
    ) -> MarketQuote:
        ttl = self.settings.quote_ttl
        feed, status = await self.snapshot(
            "market/quote", QuoteFeed, {"symbol": args.symbol}, ttl, args.refresh, retry
        )
        return MarketQuote(
            symbol=feed.symbol,
            price=feed.price,
            currency=feed.currency,
            previous_close=feed.previousClose,
            change_pct=feed.changePct,
            source=self.feed_source(feed, ttl, status),
        )

    async def history(
        self, args: HistoryInput, retry: Callable[[str], None]
    ) -> HistoricalPriceSeries:
        ttl = (
            self.settings.daily_ttl
            if args.interval == "1d"
            else self.settings.intraday_ttl
        )
        feed, status = await self.snapshot(
            "market/history",
            HistoryFeed,
            {"symbol": args.symbol, "interval": args.interval},
            ttl,
            args.refresh,
            retry,
        )
        return HistoricalPriceSeries(
            dataset_id=uuid4(),
            currency=feed.currency,
            symbol=feed.symbol,
            interval=feed.interval,
            count=len(feed.candles),
            first_time=feed.candles[0].time,
            last_time=feed.candles[-1].time,
            source=self.feed_source(feed, ttl, status, feed.candles[-1].time),
            candles=feed.candles,
        )

    async def news(
        self, args: SymbolInput, retry: Callable[[str], None]
    ) -> NewsSearchResult:
        ttl = self.settings.news_ttl
        feed, status = await self.snapshot(
            "news", NewsFeed, {"symbol": args.symbol}, ttl, args.refresh, retry
        )
        return NewsSearchResult(
            symbol=feed.symbol,
            articles=feed.articles,
            source=self.feed_source(
                feed,
                ttl,
                status,
                max(article.published_at for article in feed.articles),
            ),
        )

    async def search(
        self, args: SymbolSearch, retry: Callable[[str], None]
    ) -> SymbolMatches:
        ttl = self.settings.catalog_ttl
        feed, status = await self.snapshot(
            "instruments", Catalog, {}, ttl, False, retry
        )
        query = args.query.casefold()
        matches = [
            item
            for item in feed.instruments
            if any(
                query in text.casefold()
                for text in (item.symbol, item.name, item.exchange)
            )
        ]
        matches.sort(
            key=lambda item: (
                item.symbol.casefold() != query,
                not item.symbol.casefold().startswith(query),
            )
        )
        return SymbolMatches(
            instruments=matches[: args.limit],
            source=self.source(
                "APEX instrument catalog", feed.retrieved_at, ttl, status
            ),
        )

    async def watchlist(
        self,
        account: str | None,
        browser: list[str] | None,
        retry: Callable[[str], None],
    ) -> Watchlist:
        if browser is not None and account is None:
            return Watchlist(
                symbols=list(dict.fromkeys(browser)),
                mode="browser_snapshot",
                source=self.source(
                    "User-supplied browser watchlist",
                    utc_now(),
                    0,
                    CacheStatus.SNAPSHOT,
                ),
            )
        if account is not None and self.settings.upstream_watchlist:
            feed = await self.read(
                "watchlist",
                AccountWatchlist,
                headers={"oai-authenticated-user-id": account},
                retry=retry,
            )
            if feed.mode == "account":
                return Watchlist(
                    symbols=feed.symbols,
                    mode=feed.mode,
                    source=self.source(
                        "APEX account watchlist", utc_now(), 0, CacheStatus.MISS
                    ),
                )
        raise ToolFailure(
            ErrorCategory.UNAVAILABLE,
            "watchlist_unavailable",
            "No authorized watchlist was provided for this execution.",
        )
