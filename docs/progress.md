# Release verification

This implementation follows the Visual Plugin v3 brief, including its order boundary and official host capability model. The earlier prompt pack also informed historical ingestion, research and acceptance checks.

| Area | Verified behavior | Open acceptance items |
| --- | --- | --- |
| Visual terminal | Native chart styles and indicators, local workspace layouts, plotted setup levels, historical chart replay, instrument switching and FA/EN controls. Chromium exercised keyboard controls, historical indicator cutoffs and layouts at 375, 768, 1024 and 1440 pixels. | Advanced chart aggregations and a 10,000-visible-bar benchmark. |
| Market data | Fixed demo labels, canonical asset IDs, closed bars, coverage and gaps, market schedule import, immutable history imports and resumable public backfill. Live checks imported four Binance candles, received a Binance kline stream event and retrieved exact-mint DEX pairs. A Parquet write/import/read round trip passed. | Licensed equity/FX live feeds, corporate-action reconciliation, live verification of persisted closed WebSocket bars. The public Binance quote call returned HTTP 503 during the smoke check. |
| Paper accounting | Explicit confirmation, duplicate-request handling, multi-currency balances, exact Decimal fills, fees, partial execution, FIFO outcomes, monotonic replay clock and append-only ledger. Network-guarded tests confirmed a paper BUY and SELL make no outbound connections. | Short-side simulation and production reconciliation. |
| Research | 13 indicators, 10 strategy hypotheses, next-bar backtests, conservative same-bar stop/target handling, train-only preprocessing, chronological purges, logistic calibration, independent settings and immutable experiment evidence. | Operational live shadow evidence collection and model approval. This version returns `NO_TRADE` for genuine data without independently verified eligibility. |
| TradingView | Pine v6 source for locally calculated or manually entered visual levels, with explicit manual web companion capability reporting. | Compile, alert setup and rendering verification in TradingView. |
| MetaTrader 5 | MQL5 visual EA, helper indicator and offline test fixtures. Automated contract tests cover expiry, mapping and unsupported operations. | Compile and chart acceptance in MetaEditor and MT5 desktop. |
| cTrader | C# plugin compiled using .NET SDK 8.0.422 against Spotware's `cTrader.Automate` 1.0.21. Automated server-side host tests cover visual handoff and rejection paths. | Desktop installation and runtime chart acceptance. |
| Operations | FastAPI and Next.js run locally, with container definitions and verification workflows. The hosted chart UI shows an explicit degraded state on unavailable data. | Docker runtime acceptance, network deployments, shared accounts, MFA, TimescaleDB and Redis operations. |

## Executed locally

- 56 backend unit and integration tests passed. Four frontend workspace tests passed along with TypeScript and the Next.js production build.
- Chromium confirmed keyboard market selection, drawing placement and undo/redo, two-chart layout restoration, causal replay and indicator calculation, an explicitly confirmed replay buy, rewind protection for its wallet, and a visible unavailable-data state. A separate end-to-end run applied a chart setup, filled a simulated BUY and SELL, confirmed the fills and closed outcome survived reload, ran a backtest, and opened the companion and settings panels.
- cTrader Release compilation produced `TradeBotVisual.algo` with zero errors and zero warnings.

## Verification commands

```bash
PYTHONPATH=apps/api python -m unittest discover -s tests -v
npm --prefix apps/web test
npm --prefix apps/web run typecheck
npm --prefix apps/web run build
dotnet build integrations/ctrader/TradeBotVisual/Plugin/TradeBotVisual.csproj --configuration Release
```

See the platform-specific installation instructions, test fixture and manual acceptance steps. [Platform companions](../integrations/README.md)
