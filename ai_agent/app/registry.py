import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

from .models import (
    ErrorCategory,
    ToolCall,
    ToolDefinition,
    ToolFailure,
    ValidationIssue,
)

log = logging.getLogger("apex.tools")


@dataclass(frozen=True)
class RegisteredTool[Context]:
    definition: ToolDefinition
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[BaseModel, Context], Awaitable[BaseModel]]


class ToolRegistry[Context]:
    def __init__(self):
        self._tools: dict[str, RegisteredTool[Context]] = {}

    def add[I: BaseModel, O: BaseModel](
        self,
        name: str,
        description: str,
        input_model: type[I],
        output_model: type[O],
        handler: Callable[[I, Context], Awaitable[O]],
        *,
        permission: Literal["data", "finish"] = "data",
        timeout: float = 8,
        cache: str = "none",
    ) -> None:
        if name in self._tools:
            raise ValueError(f"Duplicate tool: {name}")
        self._tools[name] = RegisteredTool(
            ToolDefinition(
                name=name,
                description=description,
                parameters=input_model.model_json_schema(),
                output_schema=output_model.model_json_schema(mode="serialization"),
                permission=permission,
                timeout_seconds=timeout,
                cache_policy=cache,
            ),
            input_model,
            output_model,
            handler,
        )

    @property
    def tools(self) -> Mapping[str, RegisteredTool[Context]]:
        return self._tools

    def definitions(self, allowed: set[str] | None = None) -> list[ToolDefinition]:
        return [
            item.definition
            for name, item in self._tools.items()
            if allowed is None or name in allowed
        ]

    async def execute(
        self, call: ToolCall, allowed: set[str], context: Context
    ) -> BaseModel:
        tool = self._tools.get(call.name)
        if tool is None:
            raise ToolFailure(
                ErrorCategory.UNAVAILABLE,
                "unknown_tool",
                "This tool is unavailable. Consult the available tool list.",
            )
        if call.name not in allowed:
            raise ToolFailure(
                ErrorCategory.PERMISSION,
                "tool_forbidden",
                "This agent does not have permission to run the tool.",
            )
        if len(call.arguments.encode()) > 24_000:
            raise ToolFailure(
                ErrorCategory.LIMIT,
                "arguments_too_large",
                "Tool arguments exceed the size limit.",
            )
        try:
            args = tool.input_model.model_validate_json(call.arguments)
        except ValidationError as exc:
            errors = exc.errors(
                include_input=False, include_context=False, include_url=False
            )
            allowed_fields = set(tool.input_model.model_fields)
            for schema in tool.definition.parameters.get("$defs", {}).values():
                allowed_fields.update(schema.get("properties", {}))
            details = [
                ValidationIssue(
                    field=".".join(
                        str(part)
                        if isinstance(part, int) or part in allowed_fields
                        else "?"
                        for part in item["loc"]
                    )
                    or "arguments",
                    code=item["type"],
                )
                for item in errors[:12]
            ]
            raise ToolFailure(
                ErrorCategory.VALIDATION,
                "invalid_arguments",
                "Arguments did not match the tool schema. Review the reported fields and retry with corrected values.",
                validation=details,
            ) from exc
        try:
            async with asyncio.timeout(tool.definition.timeout_seconds):
                result = await tool.handler(args, context)
                payload = result.model_dump(mode="json", warnings="error")
                return tool.output_model.model_validate(payload)
        except TimeoutError as exc:
            raise ToolFailure(
                ErrorCategory.TIMEOUT,
                "tool_timeout",
                "The tool exceeded its time budget.",
                True,
            ) from exc
        except ToolFailure:
            raise
        except ValidationError as exc:
            raise ToolFailure(
                ErrorCategory.UPSTREAM,
                "invalid_tool_output",
                "The tool produced missing or invalid data.",
            ) from exc
        except Exception as exc:
            log.error(
                "unexpected_tool_error",
                extra={
                    "apex_fields": {"tool": call.name, "error_type": type(exc).__name__}
                },
            )
            raise ToolFailure(
                ErrorCategory.INTERNAL,
                "tool_failed",
                "The tool encountered an internal error.",
            ) from exc
