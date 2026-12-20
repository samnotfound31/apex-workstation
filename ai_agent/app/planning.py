from typing import Annotated

from pydantic import Field, model_validator

from .models import ErrorCategory, Model, SymbolSearch, ToolFailure


class CostEstimate(Model):
    tool_calls: int = Field(
        ge=0,
        le=200,
        strict=True,
        description="Estimated research calls, excluding submit_analysis.",
    )
    model_turns: int = Field(ge=1, le=40, strict=True)


class Workstream(Model):
    role: str = Field(min_length=1, max_length=100)
    task: str = Field(min_length=1, max_length=2000)
    instructions: str = Field(
        default="Gather the requested evidence and cite tool results.",
        min_length=1,
        max_length=2000,
    )
    allowed_tools: list[str] = Field(max_length=24)
    cost: CostEstimate
    depends_on: list[Annotated[int, Field(ge=1, strict=True)]] = Field(
        default_factory=list,
        max_length=20,
        description="Optional 1-based positions of earlier workstreams whose results this assignment needs.",
    )


class ResearchPlan(Model):
    discover: list[SymbolSearch] = Field(
        default_factory=list,
        max_length=10,
        description="Optional discovery round. Send one query per company or candidate ticker before planning workstreams.",
    )
    workstreams: list[Workstream] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_dependencies(self):
        if bool(self.discover) == bool(self.workstreams):
            raise ValueError("Request either discovery or research workstreams")
        for position, stream in enumerate(self.workstreams, start=1):
            if any(dependency >= position for dependency in stream.depends_on):
                raise ValueError(
                    "A workstream can depend only on earlier positions in the plan"
                )
        return self


def check_plan_budget(
    plan: ResearchPlan,
    *,
    capacity: int,
    concurrency: int,
    tool_calls: int,
    child_turns: int,
    seconds_left: float,
    seconds_per_turn: int,
) -> None:
    streams = plan.workstreams
    if (
        len(streams) > capacity
        or sum(stream.cost.tool_calls + 1 for stream in streams) > tool_calls
        or any(stream.cost.model_turns > child_turns for stream in streams)
    ):
        raise ToolFailure(
            ErrorCategory.LIMIT,
            "plan_budget",
            "The proposed plan exceeds specialist capacity, model turns, or the shared tool-call budget. Combine or narrow assignments.",
        )

    # Approximate elapsed time by scheduling in dependency order onto the earliest free slot.
    finishes: list[int] = []
    slots = [0] * min(concurrency, len(streams))
    for stream in streams:
        slot = slots.index(min(slots))
        ready = max((finishes[index - 1] for index in stream.depends_on), default=0)
        end = max(slots[slot], ready) + stream.cost.model_turns
        slots[slot] = end
        finishes.append(end)
    if max(finishes) * seconds_per_turn > seconds_left:
        raise ToolFailure(
            ErrorCategory.LIMIT,
            "plan_duration",
            "The proposed work does not fit the remaining time after reserving synthesis time. Narrow the workstreams.",
        )
