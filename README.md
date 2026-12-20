# APEX Workstation
A read-only market research dashboard rebuilt from the supplied APEX HTML prototype. Phase 2 adds optional AI research backed by NVIDIA NIM.

## Run locally (Mac, Windows, Linux)
Install Node.js 22 or newer. In this folder:
```sh
npm run build
npm test
npm start
```
Open http://localhost:8080. No npm dependencies are required. The backend binds to localhost. No provider key is needed for the public-feed adapters, but their uptime, data entitlements and throttling are not guaranteed.

To use the official Twelve Data API for supported equities, FX and crypto, obtain your own key from https://twelvedata.com, then set the **server-side** environment variable `TWELVE_DATA_API_KEY` before starting. The app falls back to public feeds when unavailable. On macOS/Linux: `TWELVE_DATA_API_KEY=your_key npm start`; PowerShell: `$env:TWELVE_DATA_API_KEY="your_key"; npm start`. Never commit a key. Paid plans or exchange permissions may be necessary for non-US markets and intraday data.

## AI Research

Phase 2 runs as a separate FastAPI service. See [APEX AI setup and API contracts](ai_agent/README.md) to connect the dashboard’s AI Research sidebar.

Drag the left edge or focus the divider and use the arrow keys to resize it. Expand to focus on a report. Closing the sidebar preserves the draft, running stream and current report until you reload the page. Use Ctrl/Command + Enter to submit. The execution trace groups actual SSE events by agent. Each agent expands to show assignments, dependencies, tool calls, cache activity, errors and retries. On narrow screens the panel fills the viewport.

## Data contracts
GET /api/v1/health — process health, configured provider
GET /api/v1/instruments — instrument catalog with provider symbols
GET /api/v1/market/quotes?symbols=NVDA,AAPL,RELIANCE.NS — 1–8 symbols; per-symbol errors
GET /api/v1/market/quote?symbol=NVDA — provider quote, previous daily close, change, currency, source, time
GET /api/v1/market/history?symbol=NVDA&interval=1d — actual timestamped OHLCV, EMA9, RSI14
GET /api/v1/market/indicators?symbol=NVDA&interval=1d — indicator arrays
GET /api/v1/news?symbol=NVDA — related article titles, timestamps, publishers, links, retrieval timestamp and source
GET /api/v1/watchlist — authenticated personal instrument list
POST /api/v1/watchlist — add/remove/import symbols for the authenticated user

Intervals: 1m, 5m, 15m, 1h, 4h, 1d. Public 4h bars aggregate actual hourly bars on UTC boundaries (not exchange-session-aligned). Data may be delayed or historical; provider coverage varies. Public stock/futures/index/FX feeds use the unofficial Yahoo Finance chart endpoint, subject to changes and access restrictions. Crypto has a Coinbase Exchange public fallback (available products only). News uses Yahoo Finance search first, then Yahoo Finance RSS, Bing News RSS and Google News RSS as alternatives. Public feeds are not guaranteed; the hosted app retains timestamped successful news snapshots for up to three days and marks stale data. No price/news causality is inferred. If no data was received, the interface shows unavailable; the server retains short-lived cached snapshots and flags stale data when refresh fails. Cache is process-local and may reset. The hosted personal watchlist persists in D1, isolated by the authenticated Site user. Existing browser-local saves are imported on first successful connection. Local development uses browser storage. Level II depth and portfolio/broker integrations are deferred. Obtain licensed market-data access before distributing a production terminal or using it for trade decisions.

Automated tests use deterministic mocked provider payloads. Manual integration QA successfully fetched Yahoo Finance US and NSE equity data and Google News RSS, and rendered both daily and five-minute candles; Coinbase public candles were also reachable. A passing health endpoint does not mean provider connectivity is available.

## Commodity coverage
Aluminum (ALI=F) and U.S. Midwest hot-rolled coil steel (HRC=F) use separate Yahoo Finance futures mappings. Iron ore (IRON) and API2 Rotterdam coal (COAL) remain catalogued but deliberately unmapped until an exact, entitled data source is available. No steel price is represented as iron ore. Futures bars may be sparse, delayed or unavailable at some intervals. The chart clears on instrument/interval changes and rejects mismatched responses.

## Free commodity benchmark series
Australian coal (COAL_AU, PCOALAUUSDM) and global iron ore (IRON_BENCH, PIORECRUSDM) use the public FRED CSV export of IMF Primary Commodity Prices (© IMF; accessed via FRED). These monthly USD/metric ton averages are NOT ICE API2 or SGX futures. Their latest observations and month-on-month changes are returned without a simulated daily quote. Request history with interval=1mo; the output contains observations (time, value), not OHLCV. The chart only enables a monthly line mode. The existing futures remain distinct and unavailable without an entitled provider. Public CSV availability is not guaranteed; the app caches each series for one hour and reports upstream failures.

If FRED CSV is unreachable, try the same series' public data table; when both fail, a verified 36-month source-table snapshot (Dec 2023–Nov 2026, retrieved 2026-12-20) is shown with stale status and retrieval date. The source remains IMF via FRED and the snapshot is not presented as refreshed.

The unavailable original COAL and IRON futures are hidden from normal market browsing and ticker search. Existing saved futures and API identifiers remain intact; their detail page offers a clearly labelled link to the separate, free benchmark.

## Official FRED API (optional, free key)
Request a dedicated application key at https://fredaccount.stlouisfed.org/apikeys and review https://fred.stlouisfed.org/docs/api/terms_of_use.html. For personal use, configure the server-only environment variable `FRED_API_KEY` (Sites production secret, or shell environment for local Node). Never put the value in source or frontend code. The official JSON observations endpoint is tried first, followed by the public CSV/table and verified dated fallback. The API reports `providerAccess` and `officialApiState`; health reports configuration only, not upstream availability. Monthly benchmark frequency does not change. FRED requires each application user to use their own key; do not enable a shared personal key for a multi-user API service.

Hosted FRED refresh is restricted to a signed-in ChatGPT account matching the server-only `FRED_OWNER_EMAIL` secret. Other visitors can read shared observations persisted in D1 (migration 0001), or the public/dated fallback before the first successful official refresh. The owner can sign in from the benchmark view and reload the page; successful official requests are cached for one hour and survive Worker restarts. No background refresh is scheduled. The API key and owner email never enter client bundles or benchmark cache records. Local Node has no hosted verified identity and uses public feeds.

## Deploy to Vercel

[Import the GitHub project](https://vercel.com/new) with the repository root as the project root. The build publishes dashboard assets and the Vercel function handles market and research API routes. Public market feeds work without a key, subject to provider availability. Watchlists use browser storage on this deployment and shared D1 storage is available only in the existing Sites integration.

To enable research, deploy the `ai_agent` directory as a long-running Docker web service with one worker. [Create a Render web service](https://dashboard.render.com/select-repo?type=web). Set the root directory to `ai_agent` and use Docker. Choose a service that stays running because execution state and cached datasets are in memory.

| Location | Variable | Value |
|---|---|---|
| FastAPI service | `NVIDIA_API_KEY` | [NVIDIA API key](https://build.nvidia.com/) |
| FastAPI service | `GATEWAY_TOKEN` | A secret you generate locally with `openssl rand -hex 32` |
| FastAPI service | `SECURE_COOKIES` | `true` |
| FastAPI service | `APEX_UPSTREAM_URL` | Your HTTPS Vercel deployment URL |
| Vercel | `APEX_AI_URL` | Your HTTPS FastAPI service URL |
| Vercel | `APEX_AI_GATEWAY_TOKEN` | The same secret as `GATEWAY_TOKEN` |
| Vercel, optional | `TWELVE_DATA_API_KEY` | [Twelve Data key](https://twelvedata.com/account/api-keys) |

Enter secrets through the hosting dashboards and redeploy Vercel after changing its environment variables. Enable AI access only for your intended audience because research consumes the configured NVIDIA quota.
