# TradeBot AI

TradeBot AI is a self-hosted research terminal for charting, historical replay, strategy evaluation and simulated trading. It includes a read-only companion workflow for TradingView, MetaTrader 5 and cTrader.

**All TradeBot orders settle in a virtual ledger.** The app starts with conspicuously labeled synthetic market data and sample chart setups. Real-dataset analysis remains available after import. A native companion can receive only a verified, current, eligible visual setup for its mapped instrument.

[راهنمای فارسی](README_FA.md) · [Market data](docs/market-data.md) · [Platform companions](integrations/README.md) · [Verification and coverage](docs/progress.md)

## Local development

Use Python 3.12 and Node.js 24. From the repository root, start the API.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r apps/api/requirements-dev.txt
PYTHONPATH=apps/api uvicorn tradebot.main:create_app --factory --host 127.0.0.1 --port 8000
```

In a second terminal, start the web app.

```bash
cd apps/web
npm ci
npm run dev
```

Open [the web workspace](http://127.0.0.1:3000). Next.js forwards requests under `/api` to FastAPI. The [API reference](http://127.0.0.1:3000/api/docs) is available at the same origin. Requests that change state require `X-TradeBot-Request: 1`. Reuse the browser's signed session cookie to keep settings, experiment records and wallets together.

```bash
docker compose up --build
```

Compose binds the workspace to loopback and keeps a named data volume. For a different API upstream, set `TRADEBOT_API_URL` when building the web app. Use `TRADEBOT_DATA_DIR` to choose another data directory for the standalone API. If serving across a network, deploy behind an authenticated HTTPS access layer and set `TRADEBOT_SECURE_COOKIES=1`.

## Workflow

1. Open a demo market and choose a timeframe. Select indicators, draw levels or save a multi-chart workspace.
2. Run the signal planner. Apply the synthetic research setup to the chart to see its indicators, Entry, SL and target levels.
3. Create a paper portfolio in the market's quote currency. Confirm each simulated BUY or SELL through the ticket. Inspect cash, fills, fees and realized results.
4. Switch to replay to review bars and signals at a historical cursor. Use a separate replay portfolio. A replay portfolio follows its saved clock.
5. Compare strategy backtests and review chronological model experiments. Import licensed historical data or use supported public-market tooling to extend a dataset.
6. Open the companion panel for host capabilities, visual setup and copy workflows. Follow the platform's installation guide for the native source.

## Architecture

| Layer | Implementation |
| --- | --- |
| Visual workspace | Next.js, TypeScript, Lightweight Charts and FA/EN |
| Research API | FastAPI contracts, exact Decimal prices, point-in-time analysis, strategy and indicator registries |
| Storage | SQLite market history, signed session records, versioned settings and transactional append-only paper accounting |
| Data collection | Local CSV/Parquet tooling, Binance public backfill and streaming, DEX Screener pair discovery |
| Platform companions | Pine v6, MetaTrader 5 MQL5 and cTrader C# source with scoped visual feeds |

SQLite keeps the self-hosted workflow lightweight and independently reproducible. Browser sessions are local identities. PostgreSQL/TimescaleDB, Redis deployments, MFA and cross-device accounts are future production work. Chronological training produces research experiments. Genuine setups require separately verified quote, holdout and shadow evidence. The shipped application withholds genuine eligibility pending the operational approval pipeline.

## Verification

```bash
PYTHONPATH=apps/api python -m unittest discover -s tests -v
cd apps/web
npm ci
npm test
npm run typecheck
npm run build
```

[Lightweight Charts](https://tradingview.github.io/lightweight-charts/) is used under the project's open-source license with chart attribution. TradeBot has its own interface. [Official charting library options](https://www.tradingview.com/free-charting-libraries/).
