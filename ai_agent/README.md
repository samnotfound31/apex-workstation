# APEX AI Phase 2

APEX AI is the asynchronous research backend for APEX Market Workstation. It runs independently in FastAPI and consumes the existing Node.js data API. The dashboard's **AI Research** button opens a resizable sidebar for ad hoc research, progress, cancellation, and cited results.

## Run locally

Use Node 22+, Python 3.12+, and [uv](https://docs.astral.sh/uv/). From the workstation root, run the following in the first terminal.

```sh
npm run build
APEX_AI_URL=http://127.0.0.1:8091 npm start
```

In a second terminal, from the workstation root:

```sh
cd ai_agent
uv sync --locked --python 3.12
cp -n .env.example .env
# Set NVIDIA_API_KEY in .env or export it in this terminal.
uv run uvicorn app.main:app --host 127.0.0.1 --port 8091
```

Open the workstation at <http://localhost:8080>. The Python service exposes OpenAPI at <http://127.0.0.1:8091/docs>. The default hosted model is `nvidia/nemotron-3.5-super-vl-120b-a12b`. FastAPI reads credentials server-side. Node talks to FastAPI, and FastAPI talks to the existing market and news endpoints. For a market feed with different permissions, configure the provider on the Node side as described in the workstation README.

## Research reports

Execution responses retain the original analysis and add a discriminated components array. The server constructs metrics, comparisons, timelines, charts and findings from cited tools. The model never supplies chart coordinates. Price charts use the original close and currency when available. Daily comparisons intersect UTC dates, rebase each series to zero percent at the first shared close, and exclude unmatched dates. Drawdown measures the percentage below the running peak. A missing snapshot or incompatible intervals omit the chart. No extra inference or provider requests are needed.

An unfinished specialist, missing requested task, unanswered question or unavailable data without evidence can make a result partial. Routine methodology caveats alone allow completion. Events include roles, brief assignments, dependency IDs and tool call IDs. The dashboard reconnects using SSE replay and falls back to polling when streaming fails repeatedly.

## Architecture

- **Delegation-only orchestrator.** The root model returns a validated JSON plan, including dynamically defined specialist roles, assignments, dependencies, cost estimates and requested grants. Python checks the plan and starts the specialists. The root receives their structured results and returns a validated JSON synthesis. Neither root request includes native tool definitions, and the dispatcher rejects root tool calls.
- **Specialist native tools.** Only a generated specialist receives NVIDIA function schemas. Its request contains exactly the granted data tools and the required `submit_analysis` protocol. Denied tools, invalid arguments and missing data return structured errors. Even a single quote uses one specialist.
- **Bounded specialists.** Each specialist has an isolated model history and per-agent time and token allowances. Independent workstreams can run concurrently. Dependencies refer to earlier workstreams and only supply cited results, preventing dependency cycles. The orchestrator runs outside specialist slots. All inference calls share a process-wide concurrency limit. Research executions require at least one available specialist (`MAX_DEPTH=1`, `MAX_AGENTS>=1`).
- **Shared data.** One pooled HTTP client, a rate limiter, and a bounded TTL/LRU cache serve all executions in the process. In-flight loads are shielded from individual consumer cancellation. Refresh bypasses the Python cache and still honors Node and provider freshness policies. Execution-scoped dataset IDs keep calculations on a consistent snapshot. A successful history refresh yields a new ID and leaves old IDs available for comparisons. A fallback to the same stale history keeps its ID and marks the snapshot stale.
- **Evidence.** Results include provider names, as-of and retrieval timestamps, cache status, and structured tool values. A raw APEX timestamp can predate the Python TTL when upstream serves a cached snapshot or the market is closed. Findings carry typed observations, calculations, interpretations, or uncertainties, and the runtime checks that citations exist and were available to the submitting agent. Calculations require a deterministic metric citation. Narrative claims are model-generated, so compare them with the attached tool payloads for exact figures.
- **Operations.** JSON logs and SSE events include execution and agent IDs, tool timings, cache and deduplication status, model usage when reported, estimated usage otherwise, upstream calls, retries, and lifecycle changes. Prompt text and hidden reasoning are excluded from traces. Proposed child grants, tool calls, iteration counts, duration, retry counts, aggregate estimated or measured tokens, and upstream request rates are enforced in the application. The token estimate can differ from the provider tokenizer.

The dashboard records **Specialist created** when the runtime starts each workstream. Every **Running tool** event carries the specialist's agent ID and the orchestrator's parent ID. Estimated costs guide scheduling, and actual calls remain subject to runtime budgets.

## Data coverage

| Capability | Source |
| --- | --- |
| Instrument search, quotes, daily and intraday OHLCV | APEX instrument catalog and existing Yahoo Finance, Twelve Data and Coinbase adapters |
| Company-related headlines and article links | Existing APEX news endpoint and its provider fallbacks |
| Returns, volatility, correlation, covariance, beta, drawdown, Sharpe ratio, performance comparisons | NumPy, Pandas and SciPy on APEX OHLCV |
| SMA, EMA, Wilder RSI, MACD, Bollinger bands, Wilder ATR, volume analysis | Deterministic calculations on a shared OHLCV dataset |
| Watchlist | Explicit opt-in browser snapshot locally, or an authenticated account watchlist over a trusted upstream connection |

RSI and single-asset return metrics accept `close_count` to use an exact number of latest closes. The legacy `lookback` option counts close-to-close periods, so one extra starting close is used. Pair calculations align daily candles by UTC date and intraday candles by exact timestamp. Rates and returns use decimal units. Annualized tools accept periods per year, which defaults to 252. Comparative returns use source prices without currency conversion. Arbitrary history ranges, exchange market status, full article bodies, free-text news search, fundamentals, earnings, portfolios and trading lack a verified upstream implementation. Public market feed access depends on provider coverage, entitlement, and availability.

## API

All AI routes are under `/api/v1/ai`. Send `{"message":"What is the latest NVDA quote?","selected_symbol":"NVDA"}` as JSON. `selected_symbol` is optional. Local browser clients may explicitly attach `browser_watchlist`; it is scoped to that execution. Use a cookie jar for local API sessions.

| Method and path | Result |
| --- | --- |
| `POST /chat` | Wait for a typed `ChatResponse` |
| `POST /executions` | Start analysis and return HTTP 202 with the execution ID |
| `GET /executions/{id}` | Current state, completed analysis when available, and structured errors |
| `GET /executions/{id}/agents` | Agent IDs, parent IDs, generated roles, status, timestamps and budgets |
| `GET /executions/{id}/events` | SSE with event names, numeric IDs, typed event payloads and keep-alives. Replay with `Last-Event-ID` |
| `POST /executions/{id}/cancel` | Cancel and await execution and child cleanup |
| `GET /tools` | Function contracts, output schemas, permissions and unavailable capabilities |
| `GET /health` | Process health at the service root |
| `GET /ready` | Local inference configuration and upstream APEX health at the service root |

Examples from a local FastAPI client:

```sh
curl -c /tmp/apex-ai.cookies -b /tmp/apex-ai.cookies \
  -H 'Content-Type: application/json' \
  -d '{"message":"Compare daily NVDA returns and recent company headlines."}' \
  http://127.0.0.1:8091/api/v1/ai/executions
# Use the execution_id from the response.
curl -N -b /tmp/apex-ai.cookies \
  http://127.0.0.1:8091/api/v1/ai/executions/EXECUTION_ID/events
```

## Deployment and limits

Local Node and FastAPI are designed to bind to loopback. For public deployment, put FastAPI behind a trusted gateway with TLS and authentication, set `GATEWAY_TOKEN` on FastAPI to the same secret as Node's `APEX_AI_GATEWAY_TOKEN`, and enable `SECURE_COOKIES`. Configure the gateway to stream responses without buffering and to impose request quotas for authenticated users. The gateway strips client-provided APEX identity headers and only forwards the Site-injected account when `APEX_AI_FORWARD_SITE_ACCOUNT=1` is configured. Enable that flag only where the hosting layer guarantees the authenticity of `oai-authenticated-user-id`. The local Node adapter discards that header.

Account watchlists require `UPSTREAM_WATCHLIST=true` and a private upstream that authenticates the original account and accepts the trusted Site account header from the service. Confirm the identity handoff for the deployment before enabling it. Browser watchlists remain opt-in. Portfolio data is unavailable. NVIDIA receives the research request and the data returned to agents, including any authorized watchlist if the agent uses it.

Run a single FastAPI worker. Execution storage, session ownership records, datasets, rate limits, and cache are process-local. Execution history is short-lived and lost on restart. Shared storage and a distributed rate limiter are needed before horizontal scaling. `/ready` checks configuration and APEX reachability; hosted model access is exercised by the live tests. The total execution deadline and provider availability can yield partial results. This checkout did not contain the earlier NVIDIA compatibility scripts, so the live tests here exercise the production adapter directly.

## Verification

```sh
uv run pytest -q -m 'not live'
APEX_RUN_LIVE_NVIDIA=1 uv run pytest -q -m live -rs
cd ..
npm run build
npm test
```

The deterministic tests use scripted model turns and mock upstream responses. The opt-in live suite sends actual requests to NVIDIA to exercise native tools, multi-turn execution, and dynamic specialist creation with mocked financial data. It requires `NVIDIA_API_KEY` and may incur inference charges.
