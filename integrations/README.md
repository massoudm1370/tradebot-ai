# Visual companions

| Host | Install path | Chart workflow |
| --- | --- | --- |
| TradingView | Paste [TradeBotVisual.pine](tradingview/TradeBotVisual.pine) into Pine Editor | Local EMA/RSI/ATR research with chart-native levels and alerts, or manual transfer from the TradeBot companion |
| MetaTrader 5 | Compile [the visual EA](mt5/TradeBotVisual.mq5) and [its EMA overlay](mt5/TradeBotVisualEMA.mq5) in MetaEditor | Poll the read-only feed, apply matching symbol/timeframe, chart levels and one supported close-price EMA |
| cTrader desktop 5.8+ | Build the [plugin project](ctrader/TradeBotVisual/Plugin/TradeBotVisual.csproj) and open its `TradeBotVisual.algo` | Poll the read-only feed, create a matching chart frame, draw levels, show evidence and offer copyable levels |
| Other chart platforms | Open the TradeBot companion in a separate window | Copy the exact instrument identity, timeframe, indicators, and levels into a compatible chart manually |

The native visual feed defaults to disabled. A configured connection only delivers current, eligible signals with verifiable data. Imported historical bars and synthetic demo presets do not qualify. Review sources and levels in the TradeBot companion as part of the manual chart workflow.

## TradingView

1. Open a standard candle chart and paste [TradeBotVisual.pine](tradingview/TradeBotVisual.pine) into **Pine Editor**, save it, and select **Add to chart**.
2. In **Local rules**, the indicator evaluates crosses between two close-price EMAs. A bullish cross requires RSI at least 50 and a bearish cross requires RSI at most 50. It uses closed bars and an ATR-derived tick-aligned stop distance with 1R, 2R and 3R targets.
3. For optional notifications, create an alert yourself and select one of this script's local visual setup conditions. These alerts come from Pine's local calculations.
4. For a TradeBot setup, use **Manual levels** and set the exact chart exchange plus ticker, timeframe, generated/expiry timestamps, side and prices from the companion. The script draws only during the provided validity window and verifies tick alignment. If the chart receives no ticks, TradingView refreshes the script on its next event.
5. Use the TradeBot companion to read the backend evidence. Pine cannot retrieve it or change the hosting website's symbol or interval. The local calculation and backend research use separate data feeds and rules.

[TradingView Pine visuals](https://www.tradingview.com/pine-script-docs/visuals/overview/) · [TradingView alert behavior](https://www.tradingview.com/pine-script-docs/concepts/alerts/)

## Provision a desktop installation

Provision each installation with a distinct, random token. The desktop receives the token. The server stores its SHA-256 digest and one pinned mapping, with no broker credentials or account permissions. This local command prints a new token and digest for placement in their respective settings.

```bash
python -c 'from hashlib import sha256; from secrets import token_urlsafe; t=token_urlsafe(32); print("Client token:", t); print("Server digest:", sha256(t.encode()).hexdigest())'
```

Set `TRADEBOT_COMPANION_INSTALLS` on the API server to a JSON array with one record per installation. The values below are illustrative. Obtain the actual canonical ID from `GET /api/instruments` and independently confirm that the broker symbol is the same instrument, contract basis, currency, and tick size.

```json
[
  {
    "token_sha256": "<64 lowercase hexadecimal characters>",
    "host": "mt5",
    "instrument_id": "licensed:forex:EURUSD",
    "host_symbol": "EURUSD.a",
    "timeframe": "1h",
    "price_tick": "0.00001",
    "max_quote_age_seconds": 120
  }
]
```

- `host` is `mt5` or `ctrader`. Choose a timeframe available for the instrument among `5m`, `15m`, `1h`, `4h`, and `1d`.
- Expose the feed at `https://<your-tradebot-host>/api/companion/feed` behind a valid TLS endpoint without redirects. Keep the token out of URLs, logs, backups shared with other people, and exported terminal presets.
- Restart the API after changing or revoking a mapping. A previously delivered preset expires according to the shorter of the signal's TTL or the configured maximum quote age.
- The install sends an authenticated GET about every ten seconds and backs off on errors. The servers and desktops need accurate UTC clocks.
- Successful feed payloads use the fixed `tradebot.visual.v1` line wire format. A 204 response clears the overlay. Authentication, data compatibility or network failures also clear or withhold it.

## MetaTrader 5

1. Place `TradeBotVisualEMA.mq5` in the terminal data folder under `MQL5/Indicators/`. Place `TradeBotVisual.mq5` under `MQL5/Experts/`. Compile both in MetaEditor, indicator first.
2. In **Tools → Options → Expert Advisors**, allow WebRequest for the TradeBot HTTPS origin. Attach the visual EA to a chart dedicated to TradeBot in the desktop terminal.
3. Set `FeedUrl`, `FeedToken`, `InstrumentId` and `BrokerSymbol`, keeping `OfflineFixture` disabled when connected. The EA waits until MetaTrader reflects a requested chart change before drawing. One close-price EMA is supported, and remaining indicator parameters are available for manual use.
4. For an offline visualization check, generate the local file below and put it in the target terminal's `MQL5/Files` sandbox. Set `OfflineFixture` to true, `InstrumentId` to `fixture:EURUSD` and `BrokerSymbol` to the chosen local EURUSD symbol with tick size 0.00001. The fixture visibly identifies itself as synthetic. In Strategy Tester, use its testing agent's file sandbox and align `--quote-epoch` with the tester clock.

```bash
python integrations/fixtures/make_mt5_fixture.py --symbol EURUSD --ttl 180
```

Use a different initial timeframe to verify chart switching. Check the five lines, EMA, source and expiry message. Remove the EA or let the preset expire and verify that its objects and EMA are removed. A broker symbol suffix mismatch or different tick size must leave the chart without TradeBot levels.

[MQL5 WebRequest restrictions](https://www.mql5.com/en/docs/network/webrequest) · [MQL5 chart operations](https://www.mql5.com/en/docs/chart_operations/chartsetsymbolperiod) · [MQL5 indicator attachment](https://www.mql5.com/en/docs/chart_operations/chartindicatoradd)

## cTrader desktop

1. Build on a machine with a compatible .NET SDK, or create a C# native plugin in cTrader Algo and compile the provided source. The project is pinned to Spotware's official SDK.

```bash
dotnet build integrations/ctrader/TradeBotVisual/Plugin/TradeBotVisual.csproj -c Release
```

2. Open `TradeBotVisual.algo` from the plugin project's `bin/Release/net6.0/` directory in cTrader Windows or Mac. In plugin settings, set the provisioned feed URL, installation token, canonical ID and exact broker symbol. For the clipboard button, use cTrader 5.8 or later.
3. Locate **TradeBot Visual** in the Active Symbol Panel. A current, matching preset creates a separate chart and shows its source, direction, evidence, and expiry. **Copy chart levels** copies text explicitly. Enter EMA/RSI and other indicated parameters manually where cTrader supports them.
4. To check the local fixture, use `fixture:EURUSD`, an available `EURUSD` symbol with tick size 0.00001 and **Offline synthetic fixture** enabled. Restart the plugin, verify its synthetic markings, 1h chart and five levels, then wait one minute for removal. Use a wrong symbol configuration to check that no visuals apply.

In a connected desktop check, verify the expected line prices and compare TP1 risk/reward. Repeated polls must reuse the plugin's chart frame without duplicating objects. Check wrong instrument mappings, expiry, lost connectivity, native chart closure and stopping the plugin.

[cTrader chart frame](https://help.ctrader.com/ctrader-algo/references/Plugin/Chart/ChartManager/AddChartFrame/) · [cTrader plugin HTTP](https://help.ctrader.com/ctrader-algo/references/General/Plugin/Http/) · [cTrader clipboard](https://help.ctrader.com/ctrader-algo/references/General/Plugin/Clipboard/)
