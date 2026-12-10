using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.RegularExpressions;
using cAlgo.API;

namespace cAlgo.Plugins;

[Plugin(AccessRights = AccessRights.None)]
public sealed class TradeBotVisual : Plugin
{
    [Parameter("Feed URL", DefaultValue = "")]
    public string FeedUrl { get; set; } = "";

    [Parameter("Read-only installation token", DefaultValue = "")]
    public string InstallationToken { get; set; } = "";

    [Parameter("TradeBot instrument ID", DefaultValue = "")]
    public string InstrumentId { get; set; } = "";

    [Parameter("Broker symbol", DefaultValue = "")]
    public string BrokerSymbol { get; set; } = "";

    [Parameter("Offline synthetic fixture", DefaultValue = false)]
    public bool OfflineFixture { get; set; }

    private static readonly string[] WireKeys =
    {
        "schema", "synthetic", "host", "instrument_id", "venue", "symbol",
        "timeframe", "signal_id", "revision", "quote_epoch", "expires_epoch",
        "direction", "tick", "entry", "stop_loss", "tp1", "tp2", "tp3",
        "ema_length", "manual_indicators", "source"
    };

    private static readonly string[] LevelNames = { "Entry", "Stop", "TP1", "TP2", "TP3" };
    private static readonly Color[] LevelColors = { Color.CornflowerBlue, Color.Tomato, Color.MediumSeaGreen, Color.MediumSeaGreen, Color.MediumSeaGreen };
    private static readonly CultureInfo NumericCulture = CultureInfo.InvariantCulture;
    private static readonly Regex TokenFormat = new(@"\A[A-Za-z0-9_-]{32,128}\z");
    private static readonly Regex PriceFormat = new(@"\A[0-9]{1,13}(?:\.[0-9]{1,14})?\z");

    private readonly string _objectPrefix = "TradeBotVisual." + Guid.NewGuid().ToString("N") + ".";
    private Uri? _feedUri;
    private AspBlock? _block;
    private TextBlock? _status;
    private Button? _copy;
    private Button? _showChart;
    private ChartFrame? _frame;
    private Preset? _active;
    private string? _fixture;
    private string _lastPayload = "";
    private long _nextPoll;
    private int _delaySeconds = 10;
    private bool _allowFrameCreation = true;

    protected override void OnStart()
    {
        _block = Asp.SymbolTab.AddBlock(OfflineFixture ? "TradeBot Visual · SYNTHETIC FIXTURE" : "TradeBot Visual");
        _block.Height = 300;
        _status = new TextBlock { Text = "Waiting for a visual preset", TextWrapping = TextWrapping.Wrap };
        _copy = new Button { Text = "Copy chart levels", IsEnabled = false };
        _showChart = new Button { Text = "Show chart", IsEnabled = false };
        _copy.Click += _ => CopyLevels();
        _showChart.Click += _ => ShowChart();
        var panel = new StackPanel { Orientation = Orientation.Vertical };
        panel.AddChild(_status);
        panel.AddChild(_copy);
        panel.AddChild(_showChart);
        _block.Child = panel;

        if (string.IsNullOrWhiteSpace(InstrumentId) || string.IsNullOrWhiteSpace(BrokerSymbol) || !Symbols.Exists(BrokerSymbol))
        {
            Inactive("Configure an exact TradeBot instrument ID and an available broker symbol.");
            return;
        }

        if (OfflineFixture)
        {
            // Fixed independently generated values. The test stops drawing after one minute.
            if (InstrumentId != "fixture:EURUSD" || BrokerSymbol != "EURUSD")
            {
                Inactive("The synthetic test needs instrument fixture:EURUSD and symbol EURUSD.");
                return;
            }
            _fixture = CreateFixture(DateTimeOffset.UtcNow.ToUnixTimeSeconds());
        }
        else if (!TryConfigureFeed())
        {
            Inactive("Configure an HTTPS visual feed URL and a read-only installation token.");
            return;
        }

        Timer.Start(TimeSpan.FromSeconds(1));
    }

    protected override void OnTimer()
    {
        var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        if (_active is not null && _active.Expires <= now)
            Inactive("Visual preset expired.");
        if (Environment.TickCount64 < _nextPoll)
            return;

        try
        {
            if (OfflineFixture)
            {
                ApplyPayload(_fixture!);
                return;
            }
            var request = new HttpRequest(_feedUri!)
            {
                Method = HttpMethod.Get,
                Timeout = TimeSpan.FromMilliseconds(1500)
            };
            request.Headers.Add("Authorization", "Bearer " + InstallationToken);
            request.Headers.Add("Accept", "text/plain");
            var response = Http.Send(request);
            if (response.StatusCode == 204)
            {
                Inactive("No eligible visual preset.");
                ScheduleSuccess();
                return;
            }
            if (response.StatusCode != 200)
            {
                Retry("Feed unavailable (" + response.StatusCode.ToString(NumericCulture) + ").");
                return;
            }
            ApplyPayload(response.Body);
        }
        catch (Exception)
        {
            // Avoid capturing HTTP headers or credentials in terminal logs.
            Retry("Could not retrieve or apply the visual preset.");
        }
    }

    protected override void OnStop()
    {
        Timer.Stop();
        RemoveObjects();
        if (_block is not null)
            Asp.SymbolTab.RemoveBlock(_block);
    }

    private bool TryConfigureFeed()
    {
        if (!TokenFormat.IsMatch(InstallationToken)
            || !Uri.TryCreate(FeedUrl, UriKind.Absolute, out var url)
            || url.Scheme != Uri.UriSchemeHttps
            || url.UserInfo != ""
            || url.Query != ""
            || url.Fragment != ""
            || url.AbsolutePath != "/api/companion/feed")
            return false;
        _feedUri = url;
        return true;
    }

    private bool TryReadPreset(string? payload, out Preset? preset)
    {
        preset = null;
        if (string.IsNullOrEmpty(payload) || payload.Length > 4096)
            return false;
        var rows = payload.Split('\n');
        if (rows.Length != WireKeys.Length)
            return false;
        var fields = new Dictionary<string, string>(WireKeys.Length, StringComparer.Ordinal);
        for (int index = 0; index < WireKeys.Length; index++)
        {
            var prefix = WireKeys[index] + "=";
            if (!rows[index].StartsWith(prefix, StringComparison.Ordinal))
                return false;
            var value = rows[index][prefix.Length..];
            if (value.Length > 160)
                return false;
            foreach (char character in value)
                if (character < 32 || character > 126 || character == '=')
                    return false;
            fields.Add(WireKeys[index], value);
        }

        var timeframe = ParseTimeframe(fields["timeframe"]);
        if (fields["schema"] != "tradebot.visual.v1"
            || fields["synthetic"] != (OfflineFixture ? "1" : "0")
            || fields["host"] != "ctrader"
            || fields["instrument_id"] != InstrumentId
            || fields["symbol"] != BrokerSymbol
            || fields["venue"] == ""
            || fields["source"] == ""
            || fields["signal_id"] == ""
            || timeframe is null)
            return false;

        var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        if (!TryInteger(fields["revision"], 10, out var revision) || revision < 1
            || !TryInteger(fields["quote_epoch"], 12, out var quote) || quote <= 0 || quote > now
            || !TryInteger(fields["expires_epoch"], 12, out var expires) || expires <= now || expires - quote > 3600
            || fields["ema_length"] != "0")
            return false;

        var symbol = Symbols.GetSymbol(BrokerSymbol);
        if (symbol is null || !TryPrice(fields["tick"], out var tick) || tick != (decimal)symbol.TickSize
            || !TryPrice(fields["entry"], out var entry)
            || !TryPrice(fields["stop_loss"], out var stop)
            || !TryPrice(fields["tp1"], out var tp1)
            || !TryOptionalPrice(fields["tp2"], out var tp2)
            || !TryOptionalPrice(fields["tp3"], out var tp3))
            return false;

        decimal[] levels = { entry, stop, tp1, tp2, tp3 };
        foreach (var level in levels)
            if (level != 0 && (level % tick != 0 || level / tick > 1_000_000_000_000m))
                return false;
        if (tp3 > 0 && tp2 == 0)
            return false;

        var direction = fields["direction"];
        bool ordered = direction switch
        {
            "BUY" => stop < entry && entry < tp1 && (tp2 == 0 || tp2 >= tp1) && (tp3 == 0 || tp3 >= tp2),
            "SELL" => tp1 < entry && entry < stop && (tp2 == 0 || tp2 <= tp1) && (tp3 == 0 || tp3 <= tp2),
            _ => false
        };
        if (!ordered)
            return false;

        preset = new Preset(fields["venue"], fields["signal_id"], revision, direction, fields["source"],
            fields["timeframe"], timeframe, quote, expires, levels, fields["manual_indicators"]);
        return true;
    }

    private void ApplyPayload(string payload)
    {
        if (!TryReadPreset(payload, out var preset) || preset is null)
        {
            Retry("Preset expired, unsupported, or mismatched.");
            return;
        }
        _active = preset;
        _copy!.IsEnabled = true;
        _showChart!.IsEnabled = true;
        bool unchanged = _lastPayload == payload && FrameIsMapped(preset);
        _lastPayload = payload;
        if (!unchanged)
            ApplyChart(preset, activate: false);
        ScheduleSuccess();
    }

    private bool FrameIsMapped(Preset preset)
    {
        if (_frame is null)
            return false;
        var current = ChartManager.GetChartFrame(_frame.Id);
        return current is not null && current.Symbol.Name == BrokerSymbol && Equals(current.TimeFrame, preset.Timeframe);
    }

    private void ApplyChart(Preset preset, bool activate)
    {
        RemoveObjects();
        if (_frame is not null && ChartManager.GetChartFrame(_frame.Id) is null)
        {
            _frame = null;
            _allowFrameCreation = false;
        }
        if (_frame is null && (_allowFrameCreation || activate))
        {
            _frame = ChartManager.AddChartFrame(BrokerSymbol, preset.Timeframe);
            _allowFrameCreation = false;
            if (FrameIsMapped(preset))
                _frame.Activate();
        }

        if (_frame is not null && _frame.Symbol.Name == BrokerSymbol && !Equals(_frame.TimeFrame, preset.Timeframe))
            _frame.TryChangeTimeFrame(preset.Timeframe);

        if (!FrameIsMapped(preset))
        {
            _status!.Text = FormatPreset(preset) + "\nAwaiting a chart with the configured symbol and timeframe.";
            return;
        }

        var frame = _frame!;
        for (int index = 0; index < preset.Levels.Length; index++)
        {
            if (preset.Levels[index] > 0)
                frame.Chart.DrawHorizontalLine(_objectPrefix + LevelNames[index], (double)preset.Levels[index], LevelColors[index], 2);
        }
        var notice = OfflineFixture ? "TradeBot Visual · SYNTHETIC FIXTURE" : "TradeBot Visual · Read-only";
        frame.Chart.DrawStaticText(_objectPrefix + "status", notice + "\n" + FormatLevels(preset),
            VerticalAlignment.Top, HorizontalAlignment.Left, Color.LightSteelBlue);
        _status!.Text = FormatPreset(preset) + "\nLevels applied to the companion chart.";
        if (activate)
            frame.Activate();
    }

    private void ShowChart()
    {
        if (!HasCurrentPreset())
            return;
        try
        {
            if (_frame?.Symbol.Name != BrokerSymbol)
            {
                RemoveObjects();
                _frame = null;
            }
            ApplyChart(_active!, activate: true);
        }
        catch (Exception)
        {
            Retry("Could not open the companion chart.");
        }
    }

    private void CopyLevels()
    {
        if (HasCurrentPreset())
        {
            string label = OfflineFixture ? "SYNTHETIC FIXTURE · " : "";
            Clipboard.SetText(label + InstrumentId + " (" + BrokerSymbol + ")\n" + FormatPreset(_active!));
        }
    }

    private bool HasCurrentPreset()
    {
        if (_active is not null && DateTimeOffset.UtcNow.ToUnixTimeSeconds() < _active.Expires)
            return true;
        Inactive("Visual preset expired.");
        return false;
    }

    private void RemoveObjects()
    {
        if (_frame is null)
            return;
        var current = ChartManager.GetChartFrame(_frame.Id);
        if (current is null)
            return;
        foreach (string name in LevelNames)
            current.Chart.RemoveObject(_objectPrefix + name);
        current.Chart.RemoveObject(_objectPrefix + "status");
    }

    private void Inactive(string reason)
    {
        RemoveObjects();
        _active = null;
        _lastPayload = "";
        _status!.Text = reason;
        _copy!.IsEnabled = false;
        _showChart!.IsEnabled = false;
    }

    private void Retry(string reason)
    {
        Inactive(reason);
        _delaySeconds = Math.Min(120, _delaySeconds * 2);
        _nextPoll = Environment.TickCount64 + _delaySeconds * 1000;
    }

    private void ScheduleSuccess()
    {
        _delaySeconds = 10;
        _nextPoll = Environment.TickCount64 + _delaySeconds * 1000;
    }

    private static bool TryInteger(string value, int digits, out long number)
    {
        number = 0;
        return value.Length > 0 && value.Length <= digits
            && long.TryParse(value, NumberStyles.None, NumericCulture, out number);
    }

    private static bool TryPrice(string value, out decimal amount)
    {
        amount = 0;
        return PriceFormat.IsMatch(value)
            && decimal.TryParse(value, NumberStyles.AllowDecimalPoint, NumericCulture, out amount)
            && amount > 0;
    }

    private static bool TryOptionalPrice(string value, out decimal amount)
    {
        amount = 0;
        return value == "" || TryPrice(value, out amount);
    }

    private static TimeFrame? ParseTimeframe(string interval) => interval switch
    {
        "1m" => TimeFrame.Minute,
        "5m" => TimeFrame.Minute5,
        "15m" => TimeFrame.Minute15,
        "30m" => TimeFrame.Minute30,
        "1h" => TimeFrame.Hour,
        "4h" => TimeFrame.Hour4,
        "1d" => TimeFrame.Daily,
        "1w" => TimeFrame.Weekly,
        _ => null
    };

    private static string FormatLevels(Preset preset)
    {
        var levels = new List<string>();
        for (int index = 0; index < preset.Levels.Length; index++)
            if (preset.Levels[index] > 0)
                levels.Add(LevelNames[index] + " " + preset.Levels[index].ToString(NumericCulture));
        return string.Join(" · ", levels);
    }

    private static string FormatPreset(Preset preset)
    {
        var quote = DateTimeOffset.FromUnixTimeSeconds(preset.Quote).ToString("u", NumericCulture);
        var expires = DateTimeOffset.FromUnixTimeSeconds(preset.Expires).ToString("u", NumericCulture);
        var risk = Math.Abs(preset.Levels[0] - preset.Levels[1]);
        var reward = Math.Abs(preset.Levels[2] - preset.Levels[0]);
        var manual = preset.ManualIndicators == "" ? "" : "\nManual indicators: " + preset.ManualIndicators;
        return preset.Direction + " · " + preset.Interval + " · " + preset.SignalId + " v" + preset.Revision.ToString(NumericCulture)
            + "\n" + preset.Venue + " / " + preset.Source + "\n" + FormatLevels(preset)
            + "\nTP1 R:R " + (reward / risk).ToString("0.00", NumericCulture)
            + "\nQuote " + quote + "\nExpires " + expires + manual;
    }

    private static string CreateFixture(long quote)
    {
        return string.Join("\n", new[]
        {
            "schema=tradebot.visual.v1", "synthetic=1", "host=ctrader", "instrument_id=fixture:EURUSD",
            "venue=TEST", "symbol=EURUSD", "timeframe=1h", "signal_id=fixture-1", "revision=1",
            "quote_epoch=" + quote.ToString(NumericCulture), "expires_epoch=" + (quote + 60).ToString(NumericCulture),
            "direction=BUY", "tick=0.00001", "entry=1.10000", "stop_loss=1.09900", "tp1=1.10100",
            "tp2=1.10200", "tp3=1.10300", "ema_length=0", "manual_indicators=ema, rsi", "source=Synthetic example"
        });
    }

    private sealed record Preset(
        string Venue, string SignalId, long Revision, string Direction, string Source,
        string Interval, TimeFrame Timeframe, long Quote, long Expires, decimal[] Levels,
        string ManualIndicators);
}
