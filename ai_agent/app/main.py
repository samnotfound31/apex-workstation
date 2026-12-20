import asyncio
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Settings
from .data import DataService
from .llm import Inference, NvidiaInference, UnconfiguredInference
from .models import (
    AgentList,
    CapabilityList,
    ChatRequest,
    ChatResponse,
    ErrorCategory,
    ExecutionContext,
    ExecutionView,
    Health,
    ToolFailure,
    Upstream,
)
from .observability import configure_logging
from .orchestration import UNAVAILABLE
from .runtime import Execution, Runtime

AI = "/api/v1/ai"
COOKIE = "apex_ai_session"
SESSION = re.compile(r"[A-Za-z0-9_-]{43}")
ACCOUNT = re.compile(r"[A-Za-z0-9_.@:-]{1,160}")


class PayloadLimit:
    def __init__(self, app: ASGIApp, limit: int = 32_768):
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not scope["path"].startswith(AI + "/")
        ):
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.limit:
                return await JSONResponse(
                    {"detail": "Request body exceeds 32 KiB."}, 413
                )(scope, receive, send)
            if not message.get("more_body"):
                break

        sent = False

        async def receive_once():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        return await self.app(scope, receive_once, send)


@dataclass(frozen=True)
class Principal:
    owner: str
    account: str | None = None
    new_session: bool = False


class UpstreamHealth(Upstream):
    status: str


def create_app(
    settings: Settings | None = None,
    *,
    model: Inference | None = None,
    upstream: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    config = settings or Settings()
    cookie = "__Host-" + COOKIE if config.secure_cookies else COOKIE
    gateway_token = config.gateway_token.get_secret_value()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        configure_logging()
        async with httpx.AsyncClient(
            transport=upstream,
            timeout=config.upstream_timeout,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        ) as client:
            data = DataService(config, client)
            configured_model = (
                NvidiaInference(config)
                if model is None and config.nvidia_api_key.get_secret_value()
                else None
            )
            inference = model or configured_model
            application.state.inference_configured = inference is not None
            application.state.runtime = Runtime(
                config,
                data,
                inference or UnconfiguredInference(),
            )
            application.state.data = data
            try:
                yield
            finally:
                await application.state.runtime.close()
                await data.cache.close()
                if configured_model:
                    await configured_model.close()

    application = FastAPI(title="APEX AI", version="1.0.0", lifespan=lifespan)
    application.add_middleware(PayloadLimit)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [
            {
                "field": ".".join(str(part) for part in error["loc"][:3]),
                "code": error["type"],
            }
            for error in exc.errors()[:12]
        ]
        return JSONResponse(
            {"detail": "Request validation failed.", "errors": errors}, 422
        )

    def principal(request: Request) -> Principal:
        provided = request.headers.get("X-APEX-Gateway-Token", "")
        if gateway_token and not secrets.compare_digest(
            provided.encode(), gateway_token.encode()
        ):
            raise HTTPException(403, "Trusted APEX gateway required.")
        site = request.headers.get("Sec-Fetch-Site")
        if request.method == "POST" and site and site not in {"same-origin", "none"}:
            raise HTTPException(403, "Same-origin request required.")
        account = request.headers.get("X-APEX-Account") if gateway_token else None
        if account:
            if not ACCOUNT.fullmatch(account):
                raise HTTPException(400, "Invalid account identity.")
            return Principal("account:" + account, account)
        session = request.cookies.get(cookie, "")
        if SESSION.fullmatch(session):
            return Principal("browser:" + session)
        return Principal("browser:" + secrets.token_urlsafe(32), new_session=True)

    PrincipalDependency = Annotated[Principal, Depends(principal)]

    def runtime(request: Request) -> Runtime:
        return request.app.state.runtime

    def start(
        request: Request, response: Response, body: ChatRequest, user: Principal
    ) -> Execution:
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise HTTPException(415, "Use application/json for this endpoint.")
        if user.account is not None and body.browser_watchlist is not None:
            raise HTTPException(
                422, "Account sessions use the configured account watchlist."
            )
        if not request.app.state.inference_configured:
            raise HTTPException(503, "NVIDIA inference is not configured.")
        try:
            execution = runtime(request).start(
                ExecutionContext(
                    id=uuid4(),
                    owner=user.owner,
                    account_id=user.account,
                    request=body,
                )
            )
        except ToolFailure as exc:
            if exc.error.category == ErrorCategory.LIMIT:
                raise HTTPException(
                    429, exc.error.message, headers={"Retry-After": "5"}
                ) from exc
            raise
        if user.new_session:
            response.set_cookie(
                cookie,
                user.owner.removeprefix("browser:"),
                httponly=True,
                secure=config.secure_cookies,
                samesite="strict",
            )
        response.headers["Cache-Control"] = "no-store"
        return execution

    def lookup(request: Request, execution_id: UUID, user: Principal) -> Execution:
        service = runtime(request)
        service.prune()
        execution = service.executions.get(execution_id)
        if execution is None or execution.context.owner != user.owner:
            raise HTTPException(404, "Execution not found.")
        return execution

    @application.post(AI + "/chat", response_model=ChatResponse)
    async def chat(
        request: Request,
        response: Response,
        body: ChatRequest,
        user: PrincipalDependency,
    ):
        execution = start(request, response, body, user)

        async def disconnected():
            while (await request.receive())["type"] != "http.disconnect":
                continue

        watcher = asyncio.create_task(disconnected())
        try:
            completed, _ = await asyncio.wait(
                {execution.task, watcher},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if watcher in completed and not execution.task.done():
                await execution.cancel()
        except asyncio.CancelledError:
            await execution.cancel()
            raise
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        return execution.response()

    @application.post(AI + "/executions", response_model=ExecutionView, status_code=202)
    async def begin(
        request: Request,
        response: Response,
        body: ChatRequest,
        user: PrincipalDependency,
    ):
        return start(request, response, body, user).response()

    @application.get(AI + "/executions/{execution_id}", response_model=ChatResponse)
    async def execution(
        request: Request,
        response: Response,
        execution_id: UUID,
        user: PrincipalDependency,
    ):
        response.headers["Cache-Control"] = "no-store"
        return lookup(request, execution_id, user).response()

    @application.get(AI + "/executions/{execution_id}/agents", response_model=AgentList)
    async def agents(
        request: Request,
        response: Response,
        execution_id: UUID,
        user: PrincipalDependency,
    ):
        current = lookup(request, execution_id, user)
        response.headers["Cache-Control"] = "no-store"
        return AgentList(agents=[agent.state for agent in current.agents.values()])

    @application.get(
        AI + "/executions/{execution_id}/events", response_class=StreamingResponse
    )
    async def events(request: Request, execution_id: UUID, user: PrincipalDependency):
        current = lookup(request, execution_id, user)
        last = request.headers.get("Last-Event-ID", "0")
        if (
            not last.isascii()
            or not last.isdigit()
            or len(last) > 8
            or int(last) > len(current.events)
        ):
            raise HTTPException(400, "Invalid Last-Event-ID.")
        index = int(last)

        async def stream():
            nonlocal index
            while True:
                signal = current.event_signal
                while index < len(current.events):
                    event = current.events[index]
                    index += 1
                    yield f"id: {event.sequence}\nevent: {event.kind}\ndata: {event.model_dump_json()}\n\n"
                if (
                    current.root.state.status.terminal
                    or await request.is_disconnected()
                ):
                    return
                try:
                    await asyncio.wait_for(signal.wait(), 12)
                except TimeoutError:
                    yield ": keep-alive\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    @application.post(
        AI + "/executions/{execution_id}/cancel", response_model=ChatResponse
    )
    async def cancel(
        request: Request,
        response: Response,
        execution_id: UUID,
        user: PrincipalDependency,
    ):
        current = lookup(request, execution_id, user)
        await current.cancel()
        response.headers["Cache-Control"] = "no-store"
        return current.response()

    @application.get(AI + "/tools", response_model=CapabilityList)
    async def tools(request: Request, user: PrincipalDependency):
        service = runtime(request)
        return CapabilityList(
            tools=service.registry.definitions(), unavailable=UNAVAILABLE
        )

    @application.get("/health", response_model=Health, response_model_exclude_none=True)
    async def health():
        return Health(status="ok")

    @application.get("/ready", response_model=Health)
    async def ready(request: Request, response: Response):
        configured = request.app.state.inference_configured
        try:
            async with asyncio.timeout(3):
                upstream_health = await request.app.state.data.read(
                    "health", UpstreamHealth
                )
            reachable = upstream_health.status == "ok"
        except (TimeoutError, ToolFailure):
            reachable = False
        status = configured and reachable
        if not status:
            response.status_code = 503
        return Health(
            status="ready" if status else "unavailable",
            inference_configured=configured,
            upstream_reachable=reachable,
        )

    return application


app = create_app()
