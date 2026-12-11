# Market data and dataset provenance

TradeBot reads stored, closed OHLCV bars. The built-in BTC-USD, ETH-USD, SPY and EUR-USD fixtures have `demo:` identities, a `synthetic: true` flag and a fixed end date for repeatable replay. The synthetic timeframes are independent research fixtures. Imported data has a separate identity and never upgrades the demo feed to live.

## Live display and the gold training archive

The live display uses Twelve Data for XAU/USD, BTC/USD, ETH/USD, SPY and EUR/USD. It streams price events to the API and refreshes closed provider candles separately. The market bar marks a quote stale when the connection drops or the price event is more than two minutes old. Missing volume in live FX or commodity candles is represented as zero for chart compatibility. Live subscriptions and data access depend on the account plan. See the [Twelve Data streaming documentation](https://twelvedata.com/docs/websocket/websocket-getting-started).

The training archive uses the OANDA v20 XAU/USD midpoint candle endpoint. Its volume is the number of price updates during the candle. The importer stores OHLC and tick counts as decimal strings, aligns bars to UTC and records candle close times. Research in real-data mode accepts a stored XAU/USD archive. The current interactive model fits on up to 3,600 recent labelled examples per experiment even when there is more history in SQLite.

With Docker Desktop running, open the repository in VS Code. Set these entries in the repository's local `.env` file alongside any existing settings. Use account credentials that are entitled to the requested market data.

```dotenv
TRADEBOT_REAL_DATA_ONLY=1
TRADEBOT_TWELVE_DATA_KEY=
TRADEBOT_OANDA_ENVIRONMENT=practice
TRADEBOT_OANDA_TOKEN=
```

Set the environment to `live` for an OANDA live token. A key for Twelve Data enables the real-data market selector automatically. `TRADEBOT_REAL_DATA_ONLY=1` also keeps that selector in real-data mode if the live key is absent. The credentials stay in the API container. The web app receives market data and feed status.

In the Windows TradeBot Compose project, rebuild, then import the five timeframes into the existing volume.

```powershell
docker compose -p tradebot-ai-main up --build --wait
docker compose -p tradebot-ai-main exec -T api python -m tradebot.market_cli --db /var/lib/tradebot/market.sqlite3 gold-backfill
```

The command requests a rolling ten-calendar-year window. Each imported page commits its data and resume cursor together. Run the same command again to continue after a connection failure. Use `--start` and `--end` with explicit UTC timestamps to pin a research window, or `--timeframe 5m` for a smaller verification. Use `--recheck` to fetch the requested range again and check it against existing immutable bars.

The JSON summary gives the first and last stored close, the actual bar count and the gaps inside each requested series. The cadence gap count includes scheduled closures. Check coverage against the requested dates and your provider's market calendar. Empty provider windows are reported and missing bars are left empty. In the browser, reload the market selector and choose the OANDA XAU/USD entry to train. For account and entitlement details, see the [OANDA v20 introduction](https://developer.oanda.com/rest-live-v20/introduction/) and [candle data definitions](https://developer.oanda.com/rest-live-v20/instrument-df/).

| Data source | Available workflow | Recorded evidence |
| --- | --- | --- |
| Binance Spot public data | Registered instrument metadata, historical REST OHLCV, closed WebSocket candles and a REST quote snapshot | Exchange symbol, price and quantity increments, close time, public source and dataset bounds |
| DEX Screener | Read-only pair discovery by token address on Solana and selected EVM chains | Chain, mint, pair address, USD snapshot, reported liquidity and local observation time |
| Entitled crypto, DEX, equity, ETF or FX CSV/Parquet | Local file import | Operator-supplied source, license, timezone, calendar name, adjustment type and import hash |

## Local file import

Run commands from the repository root. The default application datastore is `.tradebot-data/market.sqlite3`. If `TRADEBOT_DATA_DIR` is set, pass that directory's `market.sqlite3` to `--db`.

```bash
export PYTHONPATH=apps/api
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 register \
  --venue research-feed --asset-class equity --symbol AAPL \
  --base-currency AAPL --quote-currency USD --tick-size 0.01 --quantity-step 1 \
  --calendar XNYS --market-timezone America/New_York
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 import-csv \
  research-feed:equity:AAPL 1d ./authorized-aapl.csv \
  --source 'Licensed historical equity dataset' --license 'Internal research entitlement' \
  --adjustment split_dividend --requested-start 2024-01-01T00:00:00Z
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 coverage research-feed:equity:AAPL 1d
```

CSV and Parquet require `time,open,high,low,close,volume`. `time` is the candle **close**, expressed as integer Unix seconds or an ISO-8601 datetime with an explicit UTC offset. Import prices and volumes as text or exact decimal values. For Parquet, use `import-parquet` with a local file and install `pyarrow` into the backend Python environment. Supported resolutions are `5m`, `15m`, `1h`, `4h` and `1d`.

The importer rejects future bars, invalid numbers and conflicting duplicates. It deduplicates identical records and stores each file or normalized batch SHA-256. A batch that conflicts with stored values rolls back. Store corrections under a separate versioned venue identity to preserve original research inputs. Register DEX instruments with both `--chain` and `--contract`; token symbols alone can collide.

To check an entitled exchange calendar directly, import an `open,close` CSV. Explicit half-open coverage bounds tell TradeBot which dates it can classify. Each window uses the same timestamp syntax as candles. A gap within coverage is closed. Time outside supplied coverage has an unknown session state.

```bash
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 import-sessions \
  research-feed:equity:AAPL ./authorized-xnys-sessions.csv \
  --covered-start 2024-01-01T00:00:00Z --covered-end 2024-02-01T00:00:00Z \
  --source 'Licensed exchange schedule'
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 session-status \
  research-feed:equity:AAPL --as-of 2024-01-02T14:30:00Z
```

Import session files before their corresponding bars to reject candles that close during a known closure. Schedule ranges are immutable and appendable. Exchange holidays or halts are represented only when the sourced windows account for them.

## Public read-only data

```bash
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 binance-backfill BTCUSDT 1h \
  --start 2024-01-01T00:00:00Z --end 2024-02-01T00:00:00Z --pages 5
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 binance-quote BTCUSDT
python -m tradebot.market_cli --db .tradebot-data/market.sqlite3 binance-stream BTCUSDT 1h
python -m tradebot.market_cli dex-pairs solana So11111111111111111111111111111111111111112
```

Omitting `--start` targets a ten-year lookback. The command commits one page at a time and reports the next cursor when its page limit is reached. Rerun the same request to resume append ingestion. Use `--no-resume` and a bounded range to revisit internal gaps. `finished_request` describes the provider request, while `coverage` shows the earliest and latest bars actually available. Listing dates and provider retention can limit history. [Binance public market-data hosts](https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only) · [Binance Spot Market REST documentation](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints)

Streaming requires Python `websockets>=13` and network access to the Binance public stream host. The collector persists only exchange-confirmed closed candles, reconnects with backoff and attempts REST catch-up after a gap. Use historical backfill first to populate a longer window. [Binance WebSocket market streams](https://developers.binance.com/docs/binance-spot-api-docs/web-socket-streams)

The Binance quote output distinguishes trade event time from the separate book snapshot observation time. DEX Screener's token-pair snapshot has a local observation time and does not provide a quote event timestamp. Both outputs are for inspection and report `verified_for_signals: false`. [DEX Screener API reference](https://docs.dexscreener.com/api/reference)

## Coverage and limitations

Coverage reports the requested start, actual start and end, bar count, source, license, timezone and recorded corporate-action adjustment. Expected missing bars are calculated for UTC 24/7 series. For session-based assets, the operator records the calendar and adjustment policy and can add sourced session windows. TradeBot preserves the dataset’s published split and dividend adjustment metadata. Corporate-action calculations and independently sourced halt detection are pending. Scheduled licensed equity/ETF and FX ingestion, DEX historical bars and provider-backed signal eligibility remain outside the implemented feed workflows.

```bash
PYTHONPATH=apps/api python -m unittest discover -s tests -p test_market.py -v
```
