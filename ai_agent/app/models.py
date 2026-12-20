import re
from datetime import UTC, datetime
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    HttpUrl,
    JsonValue,
    StrictBool,
    StringConstraints,
    model_validator,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Upstream(BaseModel):
    model_config = ConfigDict(extra="ignore")


class AgentStatus(StrEnum):
    QUEUED = "queued"
    WAITING = "waiting"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def terminal(self) -> bool:
        return self in TERMINAL_STATES


TERMINAL_STATES = frozenset(
    {
        AgentStatus.COMPLETED,
        AgentStatus.PARTIAL,
        AgentStatus.FAILED,
        AgentStatus.CANCELLED,
        AgentStatus.TIMED_OUT,
    }
)


class ErrorCategory(StrEnum):
    VALIDATION = "validation"
    PERMISSION = "permission"
    UPSTREAM = "upstream"
    UNAVAILABLE = "unavailable"
    LIMIT = "limit"
    TIMEOUT = "timeout"
    INTERNAL = "internal"
    DEPENDENCY = "dependency"


class ValidationIssue(Model):
    field: str
    code: str


class ToolError(Model):
    category: ErrorCategory
    code: str
    message: str
    retryable: bool = False
    tool: str | None = None
    validation: list[ValidationIssue] = Field(default_factory=list)
    upstream_status: int | None = None


class ToolFailure(Exception):
    def __init__(
        self,
        category: ErrorCategory,
        code: str,
        message: str,
        retryable: bool = False,
        *,
        upstream_status: int | None = None,
        validation: list[ValidationIssue] | None = None,
    ):
        super().__init__(code)
        self.error = ToolError(
            category=category,
            code=code,
            message=message,
            retryable=retryable,
            upstream_status=upstream_status,
            validation=validation or [],
        )


class ToolCall(Model):
    id: str
    name: str
    arguments: str


class ToolDefinition(Model):
    name: str
    description: str
    parameters: dict[str, JsonValue]
    output_schema: dict[str, JsonValue]
    permission: Literal["data", "finish"]
    timeout_seconds: float
    cache_policy: str


class CacheStatus(StrEnum):
    MISS = "miss"
    HIT = "hit"
    SHARED = "shared"
    STALE = "stale"
    SNAPSHOT = "snapshot"


class DataSource(Model):
    provider: str
    retrieved_at: AwareDatetime
    as_of: AwareDatetime | None = None
    cache_status: CacheStatus
    upstream_stale: bool = False
    age_seconds: FiniteFloat = Field(ge=0)
    freshness_ttl_seconds: FiniteFloat = Field(ge=0)


class EvidenceReference(Model):
    id: UUID
    tool: str
    sources: list[DataSource] = Field(default_factory=list)


class ToolResult(Model):
    evidence: EvidenceReference | None = None
    data: JsonValue


class ToolSuccess(ToolResult):
    ok: Literal[True] = True


class ToolErrorResult(Model):
    ok: Literal[False] = False
    error: ToolError


ToolOutcome = Annotated[ToolSuccess | ToolErrorResult, Field(discriminator="ok")]


def normalize_symbol(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Symbol = Annotated[
    str,
    StringConstraints(
        strict=True, min_length=1, max_length=24, pattern=r"^[A-Z0-9^][A-Z0-9_.^/=\-]*$"
    ),
    BeforeValidator(normalize_symbol),
]
Interval = Literal["1m", "5m", "15m", "1h", "4h", "1d"]


class Empty(Model):
    pass


class SymbolInput(Model):
    symbol: Symbol = Field(
        description="Exact APEX or provider symbol returned by search_symbol."
    )
    refresh: StrictBool = Field(
        default=False, description="Refresh the AI cache for this request."
    )


class HistoryInput(SymbolInput):
    interval: Interval = "1d"


class MarketQuote(Model):
    symbol: Symbol
    price: FiniteFloat
    currency: str | None
    previous_close: FiniteFloat | None = Field(
        validation_alias=AliasChoices("previous_close", "previousClose")
    )
    change_pct: FiniteFloat | None = Field(
        validation_alias=AliasChoices("change_pct", "changePct")
    )
    source: DataSource


def epoch_ms(value: object) -> object:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    return value


class OHLCVCandle(Model):
    time: Annotated[AwareDatetime, BeforeValidator(epoch_ms)]
    open: FiniteFloat
    high: FiniteFloat
    low: FiniteFloat
    close: FiniteFloat
    volume: Annotated[FiniteFloat, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if self.low > min(self.open, self.close) or self.high < max(
            self.open, self.close
        ):
            raise ValueError("OHLC values fall outside the candle range")
        return self


class DatasetReference(Model):
    currency: str | None = None
    dataset_id: UUID
    symbol: Symbol
    interval: Interval
    count: int = Field(gt=0)
    first_time: AwareDatetime
    last_time: AwareDatetime
    source: DataSource


def require_ordered_candles(candles: list[OHLCVCandle]) -> None:
    if any(a.time >= b.time for a, b in pairwise(candles)):
        raise ValueError("History must contain unique, ordered timestamps")


class HistoricalPriceSeries(DatasetReference):
    candles: list[OHLCVCandle] = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def ordered(self):
        require_ordered_candles(self.candles)
        if (self.count, self.first_time, self.last_time) != (
            len(self.candles),
            self.candles[0].time,
            self.candles[-1].time,
        ):
            raise ValueError("History metadata does not match its candles")
        return self


class HistoryResult(Model):
    dataset: DatasetReference
    recent_candles: list[OHLCVCandle] = Field(max_length=10)


class NewsArticle(Model):
    headline: str = Field(min_length=1, max_length=1500)
    publisher: str = Field(
        validation_alias=AliasChoices("publisher", "source"), max_length=300
    )
    url: HttpUrl
    published_at: AwareDatetime = Field(
        validation_alias=AliasChoices("published_at", "time")
    )


class NewsSearchResult(Model):
    symbol: Symbol
    articles: list[NewsArticle] = Field(max_length=15)
    source: DataSource


class Instrument(Upstream):
    industry: str | None = None
    symbol: Symbol
    name: str
    exchange: str
    category: str
    unit: str | None = None


class SymbolSearch(Model):
    exchange: str | None = Field(None, min_length=1, max_length=60)
    query: str = Field(min_length=1, max_length=100)
    limit: int = Field(8, ge=1, le=20, strict=True)


class SymbolMatches(Model):
    instruments: list[Instrument]
    source: DataSource


class Watchlist(Model):
    symbols: list[Symbol] = Field(max_length=100)
    mode: Literal["local", "account", "browser_snapshot"]
    source: DataSource


class IndicatorResult(Model):
    indicator: str
    dataset: DatasetReference
    window: int | None = None
    close_count: int | None = Field(default=None, ge=1)
    values: dict[str, FiniteFloat]
    method: str


class QuantitativeResult(Model):
    metric: str
    datasets: list[DatasetReference]
    observations: int
    close_count: int | None = Field(default=None, ge=2)
    values: dict[str, FiniteFloat]
    method: str


class CompanyProfile(Model):
    symbol: Symbol
    name: str
    source: DataSource


class FinancialStatement(Model):
    symbol: Symbol
    kind: Literal["income", "balance_sheet", "cash_flow"]
    period_ended: AwareDatetime
    currency: str
    metrics: dict[str, FiniteFloat]
    source: DataSource


class FindingKind(StrEnum):
    OBSERVED = "observed"
    CALCULATED = "calculated"
    INTERPRETATION = "interpretation"
    UNCERTAINTY = "uncertainty"


class AnalysisFinding(Model):
    kind: FindingKind
    statement: str = Field(min_length=1, max_length=1600)
    evidence_ids: list[UUID] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def requires_evidence(self):
        if (
            self.kind in {FindingKind.OBSERVED, FindingKind.CALCULATED}
            and not self.evidence_ids
        ):
            raise ValueError("Observed and calculated findings require evidence IDs")
        return self


class AnalysisDraft(Model):
    missing_tasks: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list,
        max_length=12,
        description="Only requested deliverables that could not be completed. Use [] for normal caveats.",
    )
    summary: str = Field(
        min_length=1,
        max_length=4500,
        description="Concise synthesis. Put factual figures in cited findings.",
    )
    findings: list[AnalysisFinding] = Field(default_factory=list, max_length=20)
    limitations: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )
    unresolved_questions: list[Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=list, max_length=12
    )


class EvidenceRecord(Model):
    reference: EvidenceReference
    data: JsonValue


class FinalAnalysis(AnalysisDraft):
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class ExecutionBudget(Model):
    iterations: int = Field(8, ge=1, le=40, strict=True)
    tokens: int = Field(32000, ge=64, le=2000000, strict=True)
    timeout_seconds: float = Field(100, gt=0, le=900, strict=True)


class AgentSpec(Model):
    role: str = Field(min_length=1, max_length=100)
    task: str = Field(min_length=1, max_length=8000)
    instructions: str = Field(min_length=1, max_length=2000)
    allowed_tools: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        max_length=48
    )
    context: str = Field(default="", max_length=3500)
    dependencies: list[UUID] = Field(default_factory=list, max_length=20)
    budget: ExecutionBudget | None = None


class AgentState(Model):
    id: UUID
    parent_id: UUID | None = None
    execution_id: UUID
    role: str
    status: AgentStatus
    budget: ExecutionBudget
    created_at: AwareDatetime = Field(default_factory=utc_now)
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None


class ExecutionStats(Model):
    iterations: int = 0
    tool_calls: int = 0
    tokens: int = 0
    duration_ms: int = 0


class AgentResult(Model):
    agent: AgentState
    task: str
    analysis: FinalAnalysis | None = None
    errors: list[ToolError] = Field(default_factory=list)
    stats: ExecutionStats
    calculated_metrics: list[IndicatorResult | QuantitativeResult] = Field(
        default_factory=list
    )
    data_sources: list[DataSource] = Field(default_factory=list)


class ChatRequest(Model):
    message: str = Field(min_length=1, max_length=8000, strict=True)
    scope: Literal["autonomous", "selected", "watchlist", "custom"] = "autonomous"
    selected_symbol: Symbol | None = None
    instruments: list[Symbol] = Field(default_factory=list, max_length=100)
    browser_watchlist: list[Symbol] | None = Field(default=None, max_length=100)

    def requested_returns_count(self) -> int | None:
        if not re.search(r"\breturns?\b", self.message, re.IGNORECASE):
            return None
        numbers = [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
        ]
        match = re.search(
            r"\b(\d{1,3}|" + "|".join(numbers) + r")\s+(?:[\w-]+\s+){0,3}"
            r"(?:companies|stocks|equities|instruments|tickers|firms)\b",
            self.message.casefold(),
        )
        if not match:
            return None
        value = match[1]
        return int(value) if value.isdigit() else numbers.index(value) + 1

    def research_context(self) -> dict:
        context = {"scope": self.scope}
        # Hide incidental UI state from every model turn, including synthesis.
        if self.scope in {"custom", "watchlist"}:
            context["attached_symbols"] = list(dict.fromkeys(self.instruments))
        elif self.selected_symbol and (
            self.scope == "selected"
            or re.search(
                r"\b(?:(?:this|current|selected|active|that)(?:\s+\w+)?\s+"
                r"(?:stock|asset|security|ticker|symbol|company|instrument|equity|chart|one)"
                r"|(?:compare|analyze|research|of|for) it|its (?:rsi|returns?|price|volatility))\b",
                self.message,
                re.IGNORECASE,
            )
        ):
            context["selected_symbol"] = self.selected_symbol
        return context


class ExecutionContext(Model):
    id: UUID
    owner: str = Field(exclude=True, repr=False)
    account_id: str | None = Field(default=None, exclude=True, repr=False)
    request: ChatRequest
    created_at: AwareDatetime = Field(default_factory=utc_now)


class ExecutionEvent(Model):
    symbols: list[Symbol] = Field(default_factory=list)
    role: str | None = None
    task: str | None = None
    dependencies: list[UUID] = Field(default_factory=list)
    call_id: str | None = None
    sequence: int
    execution_id: UUID
    agent_id: UUID | None = None
    parent_id: UUID | None = None
    kind: str
    message: str
    at: AwareDatetime = Field(default_factory=utc_now)
    status: AgentStatus | None = None
    tool: str | None = None
    duration_ms: int | None = None
    tokens: int | None = None
    tokens_estimated: bool | None = None
    cache_status: CacheStatus | None = None
    code: str | None = None


class ExecutionView(Model):
    execution_id: UUID
    status: AgentStatus
    created_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class MetricCard(Model):
    type: Literal["metric"] = "metric"
    label: str
    asset: str
    value: FiniteFloat
    unit: str
    evidence_id: UUID


class ComparisonTable(Model):
    type: Literal["comparison"] = "comparison"
    rows: list[MetricCard] = Field(min_length=2)


class PlotLine(Model):
    symbol: Symbol
    evidence_id: UUID
    points: list[tuple[AwareDatetime, FiniteFloat]] = Field(
        min_length=2, max_length=5000
    )

    @model_validator(mode="after")
    def ordered(self):
        if any(a[0] >= b[0] for a, b in pairwise(self.points)):
            raise ValueError("Chart times must increase")
        return self


class ChartSpecification(Model):
    type: Literal["chart"] = "chart"
    mode: Literal["price", "normalized", "drawdown"]
    unit: str
    lines: list[PlotLine] = Field(min_length=1)


class Timeline(Model):
    type: Literal["timeline"] = "timeline"
    evidence_id: UUID
    articles: list[NewsArticle]


class Finding(AnalysisFinding):
    type: Literal["finding"] = "finding"


ReportComponent = Annotated[
    MetricCard | ComparisonTable | ChartSpecification | Timeline | Finding,
    Field(discriminator="type"),
]


class ChatResponse(ExecutionView):
    discovered_symbols: list[Symbol] = Field(default_factory=list)
    used_symbols: list[Symbol] = Field(default_factory=list)
    components: list[ReportComponent] = Field(default_factory=list)
    analysis: FinalAnalysis | None = None
    errors: list[ToolError] = Field(default_factory=list)


class AgentList(Model):
    agents: list[AgentState]


class CapabilityList(Model):
    tools: list[ToolDefinition]
    unavailable: list[str]


class Health(Model):
    status: Literal["ok", "ready", "unavailable"]
    inference_configured: bool | None = None
    upstream_reachable: bool | None = None
