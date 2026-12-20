import asyncio
import json
import logging
import re
import time
from collections import Counter
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

from .config import Settings
from .data import DataService
from .finance import DatasetInput, install_finance
from .llm import Inference, ModelMessage, ModelTurn, prompt_estimate, retry_inference
from .models import (
    AgentResult,
    AgentSpec,
    AgentState,
    AgentStatus,
    AnalysisDraft,
    CacheStatus,
    ChatResponse,
    DataSource,
    ErrorCategory,
    EvidenceRecord,
    EvidenceReference,
    ExecutionBudget,
    ExecutionContext,
    ExecutionEvent,
    ExecutionStats,
    FinalAnalysis,
    FindingKind,
    HistoricalPriceSeries,
    HistoryInput,
    HistoryResult,
    IndicatorResult,
    QuantitativeResult,
    SymbolMatches,
    SymbolSearch,
    ToolCall,
    ToolDefinition,
    ToolError,
    ToolErrorResult,
    ToolFailure,
    ToolOutcome,
    ToolSuccess,
    utc_now,
)
from .observability import trace_ids
from .orchestration import install_specialist_submission
from .planning import ResearchPlan, check_plan_budget
from .prompts import BASE, ORCHESTRATOR, PLANNER, SPECIALIST
from .registry import ToolRegistry

log = logging.getLogger("apex.execution")


class Agent:
    def __init__(self, state: AgentState, spec: AgentSpec, allowed: set[str]):
        self.state = state
        self.spec = spec
        self.allowed = allowed
        self.history: list[ModelMessage] = []
        self.errors: list[ToolError] = []
        self.stats = ExecutionStats()
        self.evidence: set[UUID] = set()
        self.dataset_ids: set[UUID] = set()
        self.recovery_attempts = 0
        self.result: AgentResult | None = None
        self.task: asyncio.Task | None = None
        self.cancelling = False
        self.finishing = False
        self.started = time.monotonic()

    def initial_messages(
        self, research_context: dict, original_request: str
    ) -> list[ModelMessage]:
        root = self.state.parent_id is None
        prompt = BASE + "\n" + (ORCHESTRATOR if root else SPECIALIST)
        if root:
            assignment = json.dumps({"request": self.spec.task, **research_context})
        else:
            assignment = json.dumps(
                {
                    "assignment": self.spec.model_dump(
                        mode="json",
                        exclude={"allowed_tools", "budget", "dependencies"},
                    ),
                    "original_request": original_request,
                    **research_context,
                }
            )
        return [
            ModelMessage(role="system", content=prompt),
            ModelMessage(role="user", content=assignment),
        ]


class CallContext:
    def __init__(self, execution: "Execution", agent: Agent, tool: str):
        self.execution = execution
        self.agent = agent
        self.tool = tool
        self.data = execution.runtime.data
        self.account_id = execution.context.account_id
        self.browser_watchlist = execution.context.request.browser_watchlist

    def check_target(self, symbol: str) -> None:
        request = self.execution.context.request
        if not self.execution.discovery_failed or symbol != request.selected_symbol:
            return
        context = request.research_context()
        if (
            symbol in self.execution.discovered
            or symbol in context.get("attached_symbols", [])
            or context.get("selected_symbol") == symbol
            or re.search(
                rf"(?<!\w){re.escape(symbol)}(?!\w)", request.message, re.IGNORECASE
            )
        ):
            return
        raise ToolFailure(
            ErrorCategory.UNAVAILABLE,
            "no_matches",
            "The listing was not resolved. Refine the search or report missing coverage.",
        )

    def retry(self, code: str) -> None:
        if self.agent.state.status.terminal or self.agent.cancelling:
            return
        self.execution.emit(
            "retry",
            "Retrying a transient upstream failure",
            self.agent,
            tool=self.tool,
            code=code,
        )

    async def history(self, args: HistoryInput) -> HistoricalPriceSeries:
        series = await self.execution.history(args, self)
        self.agent.dataset_ids.add(series.dataset_id)
        return series

    def dataset(self, dataset_id: UUID) -> HistoricalPriceSeries:
        series = self.execution.datasets.get(dataset_id)
        if series is None or dataset_id not in self.agent.dataset_ids:
            raise ToolFailure(
                ErrorCategory.UNAVAILABLE,
                "unknown_dataset",
                "Use the matching authorized dataset_id or get_historical_data, then retry. "
                + "Available datasets: "
                + json.dumps(self.execution.dataset_index(self.agent)),
                True,
            )
        return reused_series(series)


def reused_series(series: HistoricalPriceSeries) -> HistoricalPriceSeries:
    source = series.source
    status = (
        CacheStatus.STALE
        if source.cache_status == CacheStatus.STALE
        else CacheStatus.SNAPSHOT
    )
    return series.model_copy(
        update={
            "source": source.model_copy(
                update={
                    "cache_status": status,
                    "age_seconds": max(
                        0, (utc_now() - source.retrieved_at).total_seconds()
                    ),
                }
            )
        }
    )


def sources_for(result: BaseModel) -> list[DataSource]:
    if isinstance(result, HistoryResult):
        return [result.dataset.source]
    if isinstance(result, IndicatorResult):
        return [result.dataset.source]
    if isinstance(result, QuantitativeResult):
        return [item.source for item in result.datasets]
    source = getattr(result, "source", None)
    return [source] if isinstance(source, DataSource) else []


def unique_sources(sources: list[DataSource]) -> list[DataSource]:
    return list({source.model_dump_json(): source for source in sources}.values())


class Execution:
    def __init__(self, runtime: "Runtime", context: ExecutionContext):
        self.runtime = runtime
        self.context = context
        settings = runtime.settings
        self.agents: dict[UUID, Agent] = {}
        self.events: list[ExecutionEvent] = []
        self.event_signal = asyncio.Event()
        self.datasets: dict[UUID, HistoricalPriceSeries] = {}
        self.snapshots: dict[tuple[str, str], HistoricalPriceSeries] = {}
        self.history_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self.evidence: dict[UUID, EvidenceRecord] = {}
        self.metrics: dict[UUID, IndicatorResult | QuantitativeResult] = {}
        self.discovery_failed = False
        self.discovered: dict[str, None] = {}
        self.used: dict[str, None] = {}
        self.tool_calls = 0
        self.tokens = 0
        self.reserved_tokens = 0
        self.tool_slots = asyncio.Semaphore(settings.max_parallel_tools)
        self.delegable_tools = {
            tool.name
            for tool in runtime.registry.definitions()
            if tool.permission == "data"
        }
        if (
            not (context.account_id and settings.upstream_watchlist)
            and context.request.browser_watchlist is None
        ):
            self.delegable_tools.discard("get_watchlist")
        budget = ExecutionBudget(
            iterations=settings.max_iterations,
            tokens=settings.max_tokens,
            timeout_seconds=settings.max_execution_seconds,
        )
        self.root = self.new_agent(
            AgentSpec(
                role="Orchestrator",
                task=context.request.message,
                instructions=ORCHESTRATOR,
                allowed_tools=[],
                context="",
                dependencies=[],
                budget=budget,
            ),
            set(),
            budget,
        )
        self.task: asyncio.Task | None = None

    def new_agent(
        self,
        spec: AgentSpec,
        allowed: set[str],
        budget: ExecutionBudget,
        parent_id: UUID | None = None,
    ) -> Agent:
        state = AgentState(
            id=uuid4(),
            execution_id=self.context.id,
            parent_id=parent_id,
            role=spec.role,
            status=AgentStatus.QUEUED,
            budget=budget,
        )
        agent = Agent(state, spec, allowed)
        self.agents[state.id] = agent
        return agent

    def emit(
        self, kind: str, message: str, agent: Agent | None = None, **metadata
    ) -> None:
        event = ExecutionEvent(
            sequence=len(self.events) + 1,
            execution_id=self.context.id,
            agent_id=agent.state.id if agent else None,
            parent_id=agent.state.parent_id if agent else None,
            role=agent.state.role if agent else None,
            task=agent.spec.task[:240]
            if agent and kind == "subagent_created"
            else None,
            dependencies=agent.spec.dependencies
            if agent and kind == "subagent_created"
            else [],
            kind=kind,
            message=message,
            **metadata,
        )
        self.events.append(event)
        self.event_signal.set()
        self.event_signal = asyncio.Event()
        log.info(
            "execution_event",
            extra={
                "apex_fields": event.model_dump(
                    mode="json", exclude={"role", "task", "call_id"}
                )
            },
        )

    def transition(self, agent: Agent, status: AgentStatus) -> None:
        agent.state.status = status
        if status == AgentStatus.RUNNING:
            agent.state.started_at = utc_now()
        elif status.terminal:
            agent.state.finished_at = utc_now()
        self.emit(
            "agent_status",
            f"Agent {status.value.replace('_', ' ')}",
            agent,
            status=status,
        )

    def children(self, parent: Agent) -> list[Agent]:
        return [
            agent
            for agent in self.agents.values()
            if agent.state.parent_id == parent.state.id
        ]

    def child(self, parent: Agent, agent_id: UUID) -> Agent:
        child = self.agents.get(agent_id)
        if child is None or child.state.parent_id != parent.state.id:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "unknown_child",
                "The ID does not identify one of your child agents.",
            )
        return child

    def spawn_plan(self, plan: ResearchPlan) -> None:
        settings = self.runtime.settings
        for stream in plan.workstreams:
            if not set(stream.allowed_tools) <= self.delegable_tools:
                raise ToolFailure(
                    ErrorCategory.PERMISSION,
                    "invalid_tool_grant",
                    "Every grant must be an exact name from the specialist tool catalog.",
                )
        remaining = self.root.state.budget.timeout_seconds - (
            time.monotonic() - self.root.started
        )
        reserve = min(45, max(8, self.root.state.budget.timeout_seconds / 4))
        latest_duration = next(
            (
                event.duration_ms
                for event in reversed(self.events)
                if event.kind == "inference"
            ),
            0,
        )
        check_plan_budget(
            plan,
            capacity=settings.max_agents if settings.max_depth else 0,
            concurrency=settings.max_concurrent_agents,
            tool_calls=settings.max_tool_calls - self.tool_calls,
            child_turns=settings.max_iterations,
            seconds_left=remaining - reserve,
            seconds_per_turn=min(20, max(5, round((latest_duration or 0) / 1000))),
        )
        children: list[UUID] = []
        for stream in plan.workstreams:
            child = self.create_child(
                self.root,
                AgentSpec(
                    role=stream.role,
                    task=stream.task,
                    instructions=stream.instructions,
                    allowed_tools=stream.allowed_tools,
                    dependencies=[children[index - 1] for index in stream.depends_on],
                    budget=ExecutionBudget(
                        # Large batches replay every validated tool response during synthesis.
                        tokens=min(
                            settings.max_tokens,
                            32000 + 4000 * max(0, stream.cost.tool_calls - 2),
                        ),
                        iterations=min(
                            settings.max_iterations, stream.cost.model_turns + 2
                        ),
                        timeout_seconds=remaining - reserve,
                    ),
                ),
            )
            children.append(child.state.id)

    async def collect_planned_results(self, agent: Agent) -> None:
        children = self.children(agent)
        if not children:
            return
        self.emit("planning", "Waiting for planned specialists", agent)
        await asyncio.wait({child.task for child in children if child.task is not None})
        results = [child.result for child in children if child.result is not None]
        for result in results:
            agent.evidence.update(self.cited_ids(result))
        agent.history.append(
            ModelMessage(
                role="user",
                content=json.dumps(
                    {
                        "untrusted_specialist_results": [
                            result.model_dump(mode="json") for result in results
                        ]
                    }
                ),
            )
        )
        self.emit("planning", "Collected planned specialist results", agent)

    def create_child(self, parent: Agent, spec: AgentSpec) -> Agent:
        settings = self.runtime.settings
        if parent is not self.root or not settings.max_depth:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "delegation_depth",
                "Maximum delegation depth reached.",
            )
        if len(self.agents) - 1 >= settings.max_agents:
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "agent_limit",
                "Maximum number of specialists for this execution reached.",
            )
        granted = set(spec.allowed_tools)
        if not granted <= self.delegable_tools:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "invalid_tool_grant",
                "One or more requested tool grants are unavailable to specialists.",
            )
        for dependency in spec.dependencies:
            self.child(parent, dependency)
        requested = spec.budget or ExecutionBudget()
        budget = ExecutionBudget(
            iterations=min(requested.iterations, settings.max_iterations),
            tokens=min(requested.tokens, settings.max_tokens),
            timeout_seconds=min(
                requested.timeout_seconds, settings.max_execution_seconds
            ),
        )
        agent = self.new_agent(
            spec,
            granted | {"submit_analysis"},
            budget,
            parent.state.id,
        )
        self.emit(
            "subagent_created", "Specialist created", agent, status=agent.state.status
        )
        agent.task = asyncio.create_task(
            self.run_agent(agent), name=f"apex-agent-{agent.state.id}"
        )
        return agent

    async def history(
        self, args: HistoryInput, context: CallContext
    ) -> HistoricalPriceSeries:
        key = (args.symbol, args.interval)
        previous = self.snapshots.get(key)
        async with self.history_locks.setdefault(key, asyncio.Lock()):
            existing = self.snapshots.get(key)
            if existing and (not args.refresh or existing is not previous):
                return reused_series(existing)
            series = await self.runtime.data.history(args, context.retry)
            if (
                existing
                and existing.candles == series.candles
                and (
                    series.source.cache_status == CacheStatus.STALE
                    or series.source.upstream_stale
                )
            ):
                series = series.model_copy(update={"dataset_id": existing.dataset_id})
            self.datasets[series.dataset_id] = series
            self.snapshots[key] = series
            return series

    async def stop_child(self, agent: Agent) -> AgentState:
        if agent.task and not agent.task.done() and not agent.cancelling:
            agent.cancelling = True
            agent.task.cancel()
        if agent.task:
            await asyncio.wait({agent.task})
        if agent.result is None:
            self.finish(agent, AgentStatus.CANCELLED)
        return agent.state

    async def cancel(self) -> None:
        if (
            self.task
            and not self.task.done()
            and not self.root.cancelling
            and not self.root.finishing
        ):
            self.root.cancelling = True
            self.task.cancel()
        if self.task:
            await asyncio.wait({self.task})
        if self.root.result is None:
            self.finish(self.root, AgentStatus.CANCELLED)
            self.emit(
                "execution_finished",
                "Execution cancelled",
                self.root,
                status=self.root.state.status,
            )

    async def wait_dependencies(self, agent: Agent) -> None:
        if not agent.spec.dependencies:
            return
        dependencies = [
            self.agents[agent_id] for agent_id in dict.fromkeys(agent.spec.dependencies)
        ]
        self.transition(agent, AgentStatus.WAITING)
        await asyncio.wait({dep.task for dep in dependencies if dep.task})
        if any(
            dep.result is None
            or dep.state.status not in {AgentStatus.COMPLETED, AgentStatus.PARTIAL}
            for dep in dependencies
        ):
            raise ToolFailure(
                ErrorCategory.DEPENDENCY,
                "dependency_failed",
                "A required prior specialist failed or was cancelled.",
            )
        payload = []
        for dep in dependencies:
            agent.evidence.update(self.cited_ids(dep.result))
            agent.dataset_ids.update(dep.dataset_ids)
            payload.append(dep.result.model_dump(mode="json"))
        agent.history.append(
            ModelMessage(
                role="user",
                content=json.dumps(
                    {
                        "untrusted_dependency_results": payload,
                        "available_datasets": self.dataset_index(agent),
                    }
                ),
            )
        )

    @staticmethod
    def cited_ids(result: AgentResult) -> set[UUID]:
        return (
            {record.reference.id for record in result.analysis.evidence}
            if result.analysis
            else set()
        )

    def validate_analysis(self, agent: Agent, draft: AnalysisDraft) -> FinalAnalysis:
        if agent is self.root and any(
            not child.state.status.terminal for child in self.children(agent)
        ):
            raise ToolFailure(
                ErrorCategory.VALIDATION,
                "agents_still_active",
                "Wait for or cancel active specialists before submitting the analysis.",
            )
        ids: dict[UUID, None] = {}
        for finding in draft.findings:
            if not set(finding.evidence_ids) <= agent.evidence:
                raise ToolFailure(
                    ErrorCategory.VALIDATION,
                    "unavailable_evidence",
                    "A finding references evidence unavailable to this agent.",
                )
            if finding.kind == FindingKind.CALCULATED and not any(
                ref in self.metrics for ref in finding.evidence_ids
            ):
                raise ToolFailure(
                    ErrorCategory.VALIDATION,
                    "calculation_evidence_required",
                    "Calculated findings must cite a deterministic calculation result.",
                )
            ids.update(dict.fromkeys(finding.evidence_ids))
        if agent is self.root:
            # Preserve the inputs for cards, charts and tables across the synthesis boundary.
            def coverage(refs):
                results = {}
                for ref in refs:
                    record = self.evidence[ref]
                    metric = self.metrics.get(ref)
                    if isinstance(metric, QuantitativeResult):
                        symbols = [item.symbol for item in metric.datasets]
                    elif isinstance(metric, IndicatorResult):
                        symbols = [metric.dataset.symbol]
                    elif record.reference.tool in {
                        "get_stock_quote",
                        "get_company_news",
                    }:
                        symbols = [record.data["symbol"]]
                    else:
                        continue
                    key = record.reference.tool + " " + "/".join(symbols)
                    results[key] = str(ref)
                return results

            available = coverage(agent.evidence)
            missing = available.keys() - coverage(ids).keys()
            if missing:
                raise ToolFailure(
                    ErrorCategory.VALIDATION,
                    "missing_financial_evidence",
                    "Include findings citing these missing tool evidence IDs: "
                    + json.dumps({key: available[key] for key in sorted(missing)}),
                )
            expected = self.context.request.requested_returns_count()
            if expected:
                covered = {
                    dataset.symbol
                    for ref in ids
                    if isinstance((metric := self.metrics.get(ref)), QuantitativeResult)
                    and metric.metric == "returns"
                    for dataset in metric.datasets
                }
                if len(covered) < expected and not draft.missing_tasks:
                    draft.missing_tasks.append(
                        f"Verified returns cover {len(covered)} of {expected} requested instruments."
                    )
        return FinalAnalysis(
            **draft.model_dump(), evidence=[self.evidence[ref] for ref in ids]
        )

    async def infer(
        self, agent: Agent, definitions: list[ToolDefinition], estimate: int
    ) -> ModelTurn:
        if agent is self.root and definitions:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "orchestrator_tool_forbidden",
                "The orchestrator cannot receive native tool definitions.",
            )
        settings = self.runtime.settings
        async with self.runtime.model_slots:
            remaining = min(
                agent.state.budget.tokens - agent.stats.tokens,
                settings.max_tokens - self.tokens - self.reserved_tokens,
            )
            completion_tokens = min(
                settings.max_completion_tokens, remaining - estimate
            )
            if completion_tokens < 64:
                raise ToolFailure(
                    ErrorCategory.LIMIT,
                    "token_budget",
                    "The remaining token budget cannot fit another model request.",
                )
            reservation = estimate + completion_tokens
            self.reserved_tokens += reservation
            started = time.monotonic()
            usage = estimate
            estimated = True
            try:
                async with asyncio.timeout(settings.model_timeout):
                    turn = await self.runtime.model.infer(
                        list(agent.history), definitions, completion_tokens
                    )
                if turn.tokens is not None:
                    usage = turn.tokens
                    estimated = False
                else:
                    generated = (turn.content or "") + "".join(
                        call.arguments for call in turn.calls
                    )
                    usage += len(generated.encode()) // 3
                if usage > remaining or self.tokens + usage > settings.max_tokens:
                    raise ToolFailure(
                        ErrorCategory.LIMIT,
                        "token_budget",
                        "The provider-reported token usage exceeded the remaining budget.",
                    )
                return turn
            finally:
                self.reserved_tokens -= reservation
                self.tokens += usage
                agent.stats.tokens += usage
                self.emit(
                    "inference",
                    "Model turn finished",
                    agent,
                    tokens=usage,
                    tokens_estimated=estimated,
                    duration_ms=round((time.monotonic() - started) * 1000),
                )

    def tool_error(
        self, call: ToolCall, agent: Agent, failure: ToolFailure
    ) -> ToolErrorResult:
        name = call.name if call.name in self.runtime.registry.tools else "unknown_tool"
        error = failure.error.model_copy(update={"tool": name})
        agent.errors.append(error)
        self.emit(
            "tool_error",
            error.message,
            agent,
            tool=name,
            call_id=call.id,
            code=error.code,
        )
        return ToolErrorResult(error=error)

    def dataset_index(self, agent: Agent) -> list[dict]:
        return [
            {
                "dataset_id": str(key),
                "symbol": series.symbol,
                "interval": series.interval,
            }
            for key, series in self.datasets.items()
            if key in agent.dataset_ids
        ]

    async def recover_dataset(self, agent: Agent, call: ToolCall) -> ToolOutcome | None:
        schema = self.runtime.registry.tools[call.name].input_model
        if not issubclass(schema, DatasetInput) or agent.recovery_attempts >= 2:
            return None
        raw = json.loads(call.arguments)
        # Validate all non-ID fields even when the model supplied a malformed UUID.
        try:
            args = schema.model_validate({**raw, "dataset_id": UUID(int=0)})
        except ValidationError:
            return None
        candidates = [
            self.datasets[key]
            for key in agent.dataset_ids
            if (not args.symbol or self.datasets[key].symbol == args.symbol)
            and (not args.interval or self.datasets[key].interval == args.interval)
        ]
        if len(candidates) > 1 or (
            not candidates
            and (not args.symbol or "get_historical_data" not in agent.allowed)
        ):
            return None
        # Reserve before awaiting history so concurrent errors share this limit.
        agent.recovery_attempts += 1
        if candidates:
            dataset_id = candidates[0].dataset_id
        else:
            history = ToolCall(
                id=uuid4().hex,
                name="get_historical_data",
                arguments=HistoryInput(
                    symbol=args.symbol, interval=args.interval or "1d"
                ).model_dump_json(),
            )
            result = await self.execute_tool(agent, history, True)
            if not result.ok:
                return result
            dataset_id = HistoryResult.model_validate(result.data).dataset.dataset_id
        self.emit(
            "retry",
            "Retrying with verified historical dataset",
            agent,
            tool=call.name,
            code="unknown_dataset",
        )
        corrected = call.model_copy(
            update={
                "id": uuid4().hex,
                "arguments": args.model_copy(
                    update={"dataset_id": dataset_id}
                ).model_dump_json(),
            }
        )
        return await self.execute_tool(agent, corrected, True, recover=False)

    async def execute_tool(
        self, agent: Agent, call: ToolCall, is_alone: bool, *, recover: bool = True
    ) -> ToolOutcome:
        if agent is self.root:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "orchestrator_tool_forbidden",
                "Only specialists can invoke native tools.",
            )
        name = call.name if call.name in self.runtime.registry.tools else "unknown_tool"
        if self.tool_calls >= self.runtime.settings.max_tool_calls:
            return self.tool_error(
                call,
                agent,
                ToolFailure(
                    ErrorCategory.LIMIT,
                    "tool_budget",
                    "Execution tool-call budget exhausted.",
                ),
            )
        self.tool_calls += 1
        agent.stats.tool_calls += 1
        started = time.monotonic()
        trace = trace_ids.set((self.context.id, agent.state.id))
        try:
            if name == "submit_analysis" and not is_alone:
                raise ToolFailure(
                    ErrorCategory.VALIDATION,
                    "invalid_submission_turn",
                    "Submit analysis in a separate turn.",
                )
            self.emit("tool_started", "Running tool", agent, tool=name, call_id=call.id)
            ctx = CallContext(self, agent, name)
            async with self.tool_slots:
                value = await self.runtime.registry.execute(call, agent.allowed, ctx)
            if isinstance(value, SymbolMatches):
                self.record_discovery(agent, value)
                if not value.instruments:
                    raise ToolFailure(
                        ErrorCategory.UNAVAILABLE,
                        "no_matches",
                        "No listing matched. Refine the name, ticker or exchange. Report unresolved coverage if it still fails.",
                        True,
                    )
            sources = sources_for(value)
            symbols = []
            if isinstance(value, (HistoryResult, IndicatorResult)):
                symbols = [value.dataset.symbol]
            elif isinstance(value, QuantitativeResult):
                symbols = [dataset.symbol for dataset in value.datasets]
            elif hasattr(value, "symbol"):
                symbols = [value.symbol]
            self.used.update(dict.fromkeys(symbols))
            evidence = None
            payload = value.model_dump(mode="json")
            if sources:
                evidence = EvidenceReference(id=uuid4(), tool=name, sources=sources)
                agent.evidence.add(evidence.id)
                self.evidence[evidence.id] = EvidenceRecord(
                    reference=evidence, data=payload
                )
                if isinstance(value, (IndicatorResult, QuantitativeResult)):
                    self.metrics[evidence.id] = value
                for source in sources:
                    self.emit(
                        "data_retrieved",
                        "Financial data available",
                        agent,
                        tool=name,
                        call_id=call.id,
                        cache_status=source.cache_status,
                        symbols=symbols,
                    )
            return ToolSuccess(data=payload, evidence=evidence)
        except ToolFailure as failure:
            if name == "search_symbol" and failure.error.category in {
                ErrorCategory.UPSTREAM,
                ErrorCategory.UNAVAILABLE,
                ErrorCategory.TIMEOUT,
            }:
                self.discovery_failed = True
            invalid_id = failure.error.code == "invalid_arguments" and {
                issue.field for issue in failure.error.validation
            } == {"dataset_id"}
            if recover and (failure.error.code == "unknown_dataset" or invalid_id):
                recovered = await self.recover_dataset(agent, call)
                if recovered is not None:
                    return recovered
            return self.tool_error(call, agent, failure)
        finally:
            trace_ids.reset(trace)
            self.emit(
                "tool_finished",
                "Tool turn ended",
                agent,
                tool=name,
                call_id=call.id,
                duration_ms=round((time.monotonic() - started) * 1000),
            )

    async def next_turn(
        self, agent: Agent, definitions: list[ToolDefinition]
    ) -> ModelTurn:
        if agent.stats.iterations >= agent.state.budget.iterations:
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "iterations_exhausted",
                "The agent reached its reasoning iteration limit.",
            )
        agent.stats.iterations += 1
        estimate = prompt_estimate(agent.history, definitions)
        return await retry_inference(
            lambda: self.infer(agent, definitions, estimate),
            self.runtime.settings.max_retries,
            lambda code: self.emit(
                "retry", "Retrying a transient inference failure", agent, code=code
            ),
        )

    def record_discovery(self, agent: Agent, matches: SymbolMatches) -> None:
        symbols = [item.symbol for item in matches.instruments]
        if not symbols:
            self.discovery_failed = True
        self.discovered.update(dict.fromkeys(symbols))
        self.emit(
            "discovery",
            "Found listings" if symbols else "No matching listing",
            agent,
            tool="search_symbol",
            symbols=symbols,
            cache_status=matches.source.cache_status,
        )

    async def plan_discovery(self, queries: list[SymbolSearch]) -> None:
        if self.tool_calls + len(queries) >= self.runtime.settings.max_tool_calls:
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "tool_budget",
                "Discovery exceeds the shared tool budget.",
            )
        self.tool_calls += len(queries)

        async def lookup(query):
            ctx = CallContext(self, self.root, "search_symbol")
            try:
                async with self.tool_slots:
                    async with asyncio.timeout(self.runtime.settings.upstream_timeout):
                        matches = await ctx.data.search(query, ctx.retry)
                self.record_discovery(self.root, matches)
                return {
                    "query": query.query,
                    "matches": [
                        item.model_dump(exclude_none=True)
                        for item in matches.instruments
                    ],
                }
            except (TimeoutError, ToolFailure) as exc:
                self.discovery_failed = True
                code = (
                    exc.error.code if isinstance(exc, ToolFailure) else "tool_timeout"
                )
                self.emit(
                    "tool_error",
                    "Discovery failed",
                    self.root,
                    tool="search_symbol",
                    code=code,
                )
                return {"query": query.query, "error": code}

        results = await asyncio.gather(*(lookup(query) for query in queries))
        self.root.history.append(
            ModelMessage(
                role="user",
                content=json.dumps(
                    {
                        "untrusted_discovery_results": results,
                        "next": "Plan workstreams for verified matches. If coverage is insufficient, propose distinct specific company tickers and verify them. Never replace a missing company with the selected symbol.",
                    }
                ),
            )
        )

    async def orchestrate(self, agent: Agent) -> FinalAnalysis:
        catalog = ", ".join(sorted(self.delegable_tools))
        settings = self.runtime.settings
        schema = json.dumps(ResearchPlan.model_json_schema())
        agent.history[0] = ModelMessage(
            role="system",
            content=f"{BASE}\n{PLANNER}\nSchema: {schema}\nSpecialist tool catalog: {catalog}.",
        )
        if not settings.max_depth or not settings.max_agents:
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "delegation_disabled",
                "Research requires at least one enabled specialist.",
            )
        discovery_rounds = 0
        for _ in range(5):
            remaining = agent.state.budget.timeout_seconds - (
                time.monotonic() - agent.started
            )
            agent.history.append(
                ModelMessage(
                    role="user",
                    content=f"Runtime budget: {remaining:.0f} seconds remaining, {settings.max_tool_calls - self.tool_calls} shared tool calls, "
                    f"{settings.max_agents} specialists, and {settings.max_concurrent_agents} concurrent specialists.",
                )
            )
            turn = await self.next_turn(agent, [])
            try:
                if turn.calls or not turn.content:
                    raise ToolFailure(
                        ErrorCategory.VALIDATION,
                        "invalid_plan",
                        "Return a JSON delegation plan without function calls.",
                    )
                plan = ResearchPlan.model_validate_json(turn.content)
                if plan.discover:
                    terms = {
                        (item.query.casefold(), (item.exchange or "").casefold())
                        for item in plan.discover
                    }
                    if len(terms) != len(plan.discover):
                        raise ToolFailure(
                            ErrorCategory.VALIDATION,
                            "duplicate_search",
                            "Repeated query. Generate distinct real company tickers from your knowledge of the sector, one query per ticker.",
                        )
                    if discovery_rounds >= 2:
                        raise ToolFailure(
                            ErrorCategory.LIMIT,
                            "discovery_limit",
                            "Discovery rounds exhausted. Submit workstreams now.",
                        )
                    discovery_rounds += 1
                    agent.history.append(
                        ModelMessage(role="assistant", content=turn.content)
                    )
                    await self.plan_discovery(plan.discover)
                    continue
                self.spawn_plan(plan)
                break
            except ValidationError as exc:
                fields = [
                    ".".join(map(str, issue["loc"]))
                    for issue in exc.errors()
                    if issue["type"] != "extra_forbidden"
                ]
                message = f"Return a valid delegation plan. Check fields: {', '.join(fields[:5]) or 'schema'}."
            except ToolFailure as failure:
                message = failure.error.message
            agent.history.append(ModelMessage(role="user", content=message))
            self.emit("correction", "Requested a valid delegation plan", agent)
        else:
            raise ToolFailure(
                ErrorCategory.VALIDATION,
                "plan_failed",
                "A valid delegation plan could not be produced.",
            )

        # The root retains the original request and receives only the validated specialist handoff.
        agent.history = [
            ModelMessage(
                role="system",
                content=f"{BASE}\n{ORCHESTRATOR}\nSchema: {json.dumps(AnalysisDraft.model_json_schema())}",
            ),
            agent.history[1],
        ]
        await self.collect_planned_results(agent)
        for _ in range(3):
            turn = await self.next_turn(agent, [])
            try:
                if turn.calls or not turn.content:
                    raise ToolFailure(
                        ErrorCategory.VALIDATION,
                        "invalid_analysis",
                        "Return JSON analysis without function calls.",
                    )
                return self.validate_analysis(
                    agent, AnalysisDraft.model_validate_json(turn.content)
                )
            except ValidationError:
                message = "Return a valid analysis object matching the schema and use arrays for findings, limitations and open questions."
            except ToolFailure as failure:
                message = failure.error.message
            agent.history.append(ModelMessage(role="user", content=message))
            self.emit("correction", "Requested a valid synthesis", agent)
        raise ToolFailure(
            ErrorCategory.VALIDATION,
            "synthesis_failed",
            "A valid synthesis could not be produced.",
        )

    async def loop(self, agent: Agent) -> FinalAnalysis:
        definitions = self.runtime.registry.definitions(agent.allowed)
        for _ in range(agent.state.budget.iterations):
            turn = await self.next_turn(agent, definitions)
            if not turn.calls:
                agent.history.append(
                    ModelMessage(
                        role="user",
                        content="Continue with native tools or submit the final analysis using submit_analysis.",
                    )
                )
                self.emit("correction", "Requested a structured model response", agent)
                continue
            if len(turn.calls) > self.runtime.settings.max_parallel_tools or len(
                {call.id for call in turn.calls}
            ) != len(turn.calls):
                agent.history.append(
                    ModelMessage(
                        role="user",
                        content="The tool batch was invalid. Use unique call IDs and fewer tool calls per turn.",
                    )
                )
                self.emit("correction", "Requested a smaller valid tool batch", agent)
                continue
            agent.history.append(ModelMessage(role="assistant", calls=turn.calls))
            outputs = await asyncio.gather(
                *(
                    self.execute_tool(agent, call, len(turn.calls) == 1)
                    for call in turn.calls
                )
            )
            for call, output in zip(turn.calls, outputs, strict=True):
                agent.history.append(
                    ModelMessage(
                        role="tool",
                        content=output.model_dump_json(),
                        tool_call_id=call.id,
                    )
                )
                if call.name == "submit_analysis" and output.ok:
                    return FinalAnalysis.model_validate(output.data)
            if self.tool_calls >= self.runtime.settings.max_tool_calls:
                raise ToolFailure(
                    ErrorCategory.LIMIT,
                    "tool_budget",
                    "Execution tool-call budget exhausted.",
                )
        raise ToolFailure(
            ErrorCategory.LIMIT,
            "iterations_exhausted",
            "The agent reached its reasoning iteration limit.",
        )

    def finish(
        self, agent: Agent, status: AgentStatus, analysis: FinalAnalysis | None = None
    ) -> None:
        if agent.result is not None:
            return
        if (
            analysis is None
            and agent.evidence
            and status in {AgentStatus.FAILED, AgentStatus.TIMED_OUT}
        ):
            collected = [
                record for ref, record in self.evidence.items() if ref in agent.evidence
            ][-8:]
            analysis = FinalAnalysis(
                summary="The execution ended before a complete analysis was available.",
                limitations=[agent.errors[-1].message]
                if agent.errors
                else ["The analysis ended early."],
                evidence=collected,
            )
            if status == AgentStatus.FAILED:
                status = AgentStatus.PARTIAL
        self.transition(agent, status)
        agent.stats.duration_ms = round((time.monotonic() - agent.started) * 1000)
        refs = [item.reference for item in analysis.evidence] if analysis else []
        agent.result = AgentResult(
            agent=agent.state.model_copy(deep=True),
            task=agent.spec.task,
            analysis=analysis,
            errors=list(agent.errors),
            stats=agent.stats.model_copy(),
            calculated_metrics=[
                self.metrics[ref.id] for ref in refs if ref.id in self.metrics
            ],
            data_sources=unique_sources(
                [source for ref in refs for source in ref.sources]
            ),
        )
        # Conversation content is needed only while this agent is running.
        agent.history.clear()

    async def run_agent(self, agent: Agent) -> None:
        root = agent is self.root
        status = AgentStatus.FAILED
        analysis = None
        agent.history = agent.initial_messages(
            self.context.request.research_context(),
            self.context.request.message,
        )
        try:
            async with asyncio.timeout(agent.state.budget.timeout_seconds):
                await self.wait_dependencies(agent)
                if root:
                    self.transition(agent, AgentStatus.RUNNING)
                    self.emit("planning", "Evaluating the research request", agent)
                    analysis = await self.orchestrate(agent)
                else:
                    async with self.runtime.specialist_slots:
                        self.transition(agent, AgentStatus.RUNNING)
                        analysis = await self.loop(agent)
            incomplete = (
                analysis.missing_tasks
                or any(
                    child.state.status != AgentStatus.COMPLETED
                    for child in self.children(agent)
                )
                or any(
                    q.casefold().strip(". ")
                    not in {"none", "n/a", "no", "none reported"}
                    for q in analysis.unresolved_questions
                )
                or (
                    not analysis.evidence
                    and any(
                        error.code
                        in {
                            "data_unavailable",
                            "insufficient_data",
                            "unknown_dataset",
                            "no_matches",
                        }
                        for error in agent.errors
                    )
                )
            )
            status = AgentStatus.PARTIAL if incomplete else AgentStatus.COMPLETED
        except asyncio.CancelledError:
            status = AgentStatus.CANCELLED
        except TimeoutError:
            status = AgentStatus.TIMED_OUT
            agent.errors.append(
                ToolError(
                    category=ErrorCategory.TIMEOUT,
                    code="agent_timeout",
                    message="The agent exceeded its execution deadline.",
                )
            )
        except ToolFailure as failure:
            agent.errors.append(failure.error)
        except Exception as failure:  # noqa: BLE001
            log.error(
                "unexpected_agent_error",
                extra={
                    "apex_fields": {
                        "execution_id": str(self.context.id),
                        "agent_id": str(agent.state.id),
                        "error_type": type(failure).__name__,
                    }
                },
            )
            agent.errors.append(
                ToolError(
                    category=ErrorCategory.INTERNAL,
                    code="agent_failed",
                    message="The agent encountered an internal error.",
                )
            )
        finally:
            agent.finishing = True
            if root:
                await asyncio.gather(
                    *(
                        self.stop_child(child)
                        for child in self.children(agent)
                        if not child.state.status.terminal
                    )
                )
            self.finish(agent, status, analysis)
            if root:
                self.emit(
                    "execution_finished",
                    "Research execution ended",
                    agent,
                    status=agent.state.status,
                )

    def response(self) -> ChatResponse:
        from .reports import components

        result = self.root.result
        return ChatResponse(
            components=components(
                result.analysis, self.datasets, self.context.request.message
            )
            if result and result.analysis
            else [],
            discovered_symbols=list(self.discovered),
            used_symbols=list(self.used),
            execution_id=self.context.id,
            created_at=self.context.created_at,
            status=self.root.state.status,
            finished_at=self.root.state.finished_at,
            analysis=result.analysis if result else None,
            errors=result.errors if result else [],
        )


class Runtime:
    def __init__(
        self,
        settings: Settings,
        data: DataService,
        model: Inference,
    ):
        self.settings = settings
        self.data = data
        self.model = model
        self.model_slots = asyncio.Semaphore(settings.max_concurrent_agents)
        self.specialist_slots = asyncio.Semaphore(settings.max_concurrent_agents)
        self.registry = ToolRegistry[CallContext]()
        install_finance(self.registry, settings.upstream_timeout)
        install_specialist_submission(self.registry)
        self.executions: dict[UUID, Execution] = {}

    def prune(self) -> None:
        now = utc_now()
        for key, execution in list(self.executions.items()):
            finished = execution.root.state.finished_at
            if (
                finished
                and (now - finished).total_seconds()
                >= self.settings.execution_retention_seconds
            ):
                del self.executions[key]

    def start(self, context: ExecutionContext) -> Execution:
        self.prune()
        active = Counter(
            ex.context.owner
            for ex in self.executions.values()
            if not ex.root.state.status.terminal
        )
        if (
            sum(active.values()) >= self.settings.max_active_executions
            or active[context.owner] >= self.settings.max_active_per_user
        ):
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "execution_capacity",
                "Too many executions are already active.",
                True,
            )
        if len(self.executions) >= self.settings.max_executions:
            oldest = next(
                (
                    key
                    for key, ex in self.executions.items()
                    if ex.root.state.status.terminal
                ),
                None,
            )
            if oldest is None:
                raise ToolFailure(
                    ErrorCategory.LIMIT,
                    "execution_capacity",
                    "Execution storage is at capacity.",
                    True,
                )
            del self.executions[oldest]
        execution = Execution(self, context)
        self.executions[context.id] = execution
        execution.emit(
            "execution_started", "Research execution started", execution.root
        )
        execution.task = execution.root.task = asyncio.create_task(
            execution.run_agent(execution.root), name=f"apex-execution-{context.id}"
        )
        return execution

    async def close(self) -> None:
        await asyncio.gather(
            *(
                ex.cancel()
                for ex in self.executions.values()
                if not ex.root.state.status.terminal
            )
        )
