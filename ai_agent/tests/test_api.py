import json

import httpx
from test_runtime import SpecialistModel, call, finish, quote, results, turn

from app.config import Settings
from app.main import create_app
from app.models import ChatResponse, ExecutionEvent


class QuoteModel:
    async def infer(self, messages, tools, max_tokens):
        prior = results(messages)
        if prior:
            return turn(finish("Provider quote.", prior[-1]["evidence"]["id"]))
        return turn(call("get_stock_quote", symbol="NVDA"))


async def test_chat_execution_sse_and_cross_session_isolation():
    app = create_app(
        Settings(max_retries=0),
        model=SpecialistModel(QuoteModel(), ["get_stock_quote"]),
        upstream=httpx.MockTransport(lambda _: quote()),
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as user:
            reply = await user.post(
                "/api/v1/ai/chat", json={"message": "Price of NVDA?"}
            )
            assert reply.status_code == 200
            response = ChatResponse.model_validate(reply.json())
            assert response.analysis.evidence[0].data["price"] == 101.5
            path = f"/api/v1/ai/executions/{response.execution_id}"
            stream = await user.get(path + "/events", headers={"Last-Event-ID": "2"})
            events = [
                ExecutionEvent.model_validate(json.loads(line[6:]))
                for line in stream.text.splitlines()
                if line.startswith("data: ")
            ]
            assert min(event.sequence for event in events) == 3
            assert events[-1].kind == "execution_finished"
            assert len((await user.get(path + "/agents")).json()["agents"]) == 2

            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as stranger:
                assert (await stranger.get(path)).status_code == 404
                assert (await stranger.post(path + "/cancel")).status_code == 404


async def test_gateway_rejects_spoofed_principal_and_oversized_body():
    app = create_app(
        Settings(gateway_token="internal-shared-test-token"),
        model=SpecialistModel(QuoteModel(), ["get_stock_quote"]),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        endpoint = "/api/v1/ai/executions"
        spoofed = await client.post(
            endpoint,
            headers={"X-APEX-Account": "victim"},
            json={"message": "Hello"},
        )
        assert spoofed.status_code == 403
        headers = {"X-APEX-Gateway-Token": "internal-shared-test-token"}
        oversized = await client.post(
            endpoint, headers=headers, json={"message": "x" * 33000}
        )
        assert oversized.status_code == 413


async def test_disconnected_chat_cancels_inference():
    import asyncio

    started = asyncio.Event()
    cancelled = asyncio.Event()

    class BlockingModel:
        async def infer(self, messages, tools, max_tokens):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

    app = create_app(Settings(), model=BlockingModel())
    body_sent = False

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b'{"message":"Wait"}'}
        await started.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    uri = "/api/v1/ai/chat"
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(
            app(
                {
                    "type": "http",
                    "method": "POST",
                    "scheme": "http",
                    "path": uri,
                    "raw_path": uri.encode(),
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                },
                receive,
                send,
            ),
            timeout=2,
        )
        assert cancelled.is_set()
        execution = next(iter(app.state.runtime.executions.values()))
        assert execution.response().status == "cancelled"
