import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Literal, Protocol, cast

import httpx
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, OpenAIError
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam
from pydantic import Field, ValidationError

from .config import Settings
from .models import ErrorCategory, Model, ToolCall, ToolDefinition, ToolFailure


class ModelMessage(Model):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None
    calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None

    def wire(self) -> dict:
        message = {"role": self.role, "content": self.content}
        if self.calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in self.calls
            ]
        if self.tool_call_id is not None:
            message["tool_call_id"] = self.tool_call_id
        return message


class ModelTurn(Model):
    content: str | None = Field(default=None, max_length=50000)
    calls: list[ToolCall] = Field(default_factory=list, max_length=64)
    tokens: int | None = Field(default=None, ge=0)


class Inference(Protocol):
    async def infer(
        self, messages: list[ModelMessage], tools: list[ToolDefinition], max_tokens: int
    ) -> ModelTurn: ...


def tool_wire(tool: ToolDefinition) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


class NvidiaInference:
    def __init__(
        self, settings: Settings, *, http_client: httpx.AsyncClient | None = None
    ):
        self.settings = settings
        self.client = AsyncOpenAI(
            base_url=str(settings.nvidia_base_url),
            api_key=settings.nvidia_api_key.get_secret_value(),
            max_retries=0,
            http_client=http_client,
            timeout=settings.model_timeout,
        )

    async def infer(
        self, messages: list[ModelMessage], tools: list[ToolDefinition], max_tokens: int
    ) -> ModelTurn:
        options = {}
        if tools:
            options = {
                "tools": cast(
                    list[ChatCompletionToolParam], [tool_wire(tool) for tool in tools]
                ),
                "tool_choice": "auto",
                "parallel_tool_calls": True,
            }
        else:
            options = {"response_format": {"type": "json_object"}}
        try:
            completion = await self.client.chat.completions.create(
                model=self.settings.nvidia_model,
                messages=cast(
                    list[ChatCompletionMessageParam],
                    [message.wire() for message in messages],
                ),
                stream=False,
                max_tokens=max_tokens,
                extra_body={"reasoning_effort": "low" if tools else "none"},
                **options,
            )
            message = completion.choices[0].message
            calls = [
                ToolCall(
                    id=call.id,
                    name=call.function.name,
                    arguments=call.function.arguments,
                )
                for call in (message.tool_calls or [])
                if call.type == "function"
            ]
            return ModelTurn(
                content=message.content,
                calls=calls,
                tokens=completion.usage.total_tokens if completion.usage else None,
            )
        except APIConnectionError as exc:
            raise ToolFailure(
                ErrorCategory.UPSTREAM,
                "inference_transport",
                "NVIDIA inference could not be reached.",
                True,
            ) from exc
        except APIStatusError as exc:
            raise ToolFailure(
                ErrorCategory.UPSTREAM,
                "inference_http",
                "NVIDIA could not process the inference request.",
                exc.status_code in {408, 429} or exc.status_code >= 500,
                upstream_status=exc.status_code,
            ) from exc
        except (OpenAIError, ValidationError, IndexError, AttributeError) as exc:
            raise ToolFailure(
                ErrorCategory.UPSTREAM,
                "invalid_inference",
                "NVIDIA returned an invalid inference response.",
            ) from exc

    async def close(self) -> None:
        await self.client.close()


def prompt_estimate(messages: list[ModelMessage], tools: list[ToolDefinition]) -> int:
    wire = {
        "messages": [msg.wire() for msg in messages],
        "tools": [tool_wire(tool) for tool in tools],
    }
    return len(json.dumps(wire, ensure_ascii=False).encode()) // 3 + 16 * len(messages)


async def retry_inference(
    invoke: Callable[[], Awaitable[ModelTurn]],
    retries: int,
    report: Callable[[str], None],
) -> ModelTurn:
    for attempt in range(retries + 1):
        try:
            return await invoke()
        except TimeoutError as exc:
            error = ToolFailure(
                ErrorCategory.TIMEOUT,
                "inference_timeout",
                "The model call timed out.",
                True,
            )
            error.__cause__ = exc
        except ToolFailure as exc:
            error = exc
        if not error.error.retryable or attempt == retries:
            raise error
        report(error.error.code)
        await asyncio.sleep(0.35 * 2**attempt)
    raise AssertionError("retry policy did not terminate")


class UnconfiguredInference:
    async def infer(
        self, messages: list[ModelMessage], tools: list[ToolDefinition], max_tokens: int
    ) -> ModelTurn:
        raise ToolFailure(
            ErrorCategory.UNAVAILABLE,
            "model_unconfigured",
            "NVIDIA inference is not configured.",
        )
