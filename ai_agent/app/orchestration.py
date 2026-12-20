from __future__ import annotations

from typing import TYPE_CHECKING

from .models import AnalysisDraft, FinalAnalysis
from .registry import ToolRegistry

if TYPE_CHECKING:
    from .runtime import CallContext


UNAVAILABLE = [
    "Full article text and free-text financial news search",
    "Exchange market status and unrestricted historical date ranges",
    "Company fundamentals, financial statements, earnings and ratios",
    "Portfolio, broker integrations and order execution",
]


def install_specialist_submission(registry: ToolRegistry) -> None:
    async def submit(draft: AnalysisDraft, ctx: CallContext) -> FinalAnalysis:
        return ctx.execution.validate_analysis(ctx.agent, draft)

    registry.add(
        "submit_analysis",
        "Finish the specialist assignment with typed findings and evidence IDs. Cite deterministic calculation evidence for calculated findings.",
        AnalysisDraft,
        FinalAnalysis,
        submit,
        permission="finish",
    )
