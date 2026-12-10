#property strict
#property version "1.00"
#property description "TradeBot visual companion for chart research."

input string FeedUrl = "";
input string FeedToken = "";
input string InstrumentId = "";
input string BrokerSymbol = "";
input bool OfflineFixture = false;

const string PREFIX = "TradeBotVisual.v1.";
const string FIXTURE_PATH = "TradeBotVisualFixture.txt";
string LocalStatus = "";
string AttachedEma = "";
int EmaHandle = INVALID_HANDLE;
ulong NextPoll = 0;
int DelaySeconds = 10;
datetime ActiveExpiry = 0;

struct VisualPreset
  {
   string venue;
   string timeframe;
   string signal_id;
   string revision;
   string direction;
   string source;
   string manual_indicators;
   datetime quote;
   datetime expires;
   double tick;
   double entry;
   double stop;
   double tp1;
   double tp2;
   double tp3;
   int ema_length;
  };

bool SafeToken(const string value)
  {
   int length = StringLen(value);
   if(length < 32 || length > 128)
      return false;
   for(int index = 0; index < length; index++)
     {
      ushort ch = StringGetCharacter(value, index);
      if(!((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
           (ch >= '0' && ch <= '9') || ch == '_' || ch == '-'))
         return false;
     }
   return true;
  }

bool SafeFeedUrl(const string url)
  {
   if(StringFind(url, "https://") != 0 || StringLen(url) > 400)
      return false;
   string path = "/api/companion/feed";
   int split = StringFind(url, "/", 8);
   if(split <= 8 || StringSubstr(url, split) != path)
      return false;
   for(int index = 8; index < split; index++)
     {
      ushort ch = StringGetCharacter(url, index);
      if(!((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') ||
           (ch >= '0' && ch <= '9') || ch == '.' || ch == '-' || ch == ':'))
         return false;
     }
   return true;
  }

ENUM_TIMEFRAMES HostPeriod(const string timeframe)
  {
   if(timeframe == "1m") return PERIOD_M1;
   if(timeframe == "5m") return PERIOD_M5;
   if(timeframe == "15m") return PERIOD_M15;
   if(timeframe == "30m") return PERIOD_M30;
   if(timeframe == "1h") return PERIOD_H1;
   if(timeframe == "4h") return PERIOD_H4;
   if(timeframe == "1d") return PERIOD_D1;
   if(timeframe == "1w") return PERIOD_W1;
   return PERIOD_CURRENT;
  }

bool WireValue(const string row, const string key, string &value)
  {
   string prefix = key + "=";
   if(StringFind(row, prefix) != 0)
      return false;
   value = StringSubstr(row, StringLen(prefix));
   if(StringLen(value) > 160)
      return false;
   for(int index = 0; index < StringLen(value); index++)
     {
      ushort ch = StringGetCharacter(value, index);
      if(ch < 32 || ch > 126 || ch == '=')
         return false;
     }
   return true;
  }

bool WireInteger(const string value, const int digits, long &number)
  {
   int length = StringLen(value);
   if(length < 1 || length > digits)
      return false;
   for(int index = 0; index < length; index++)
     {
      ushort ch = StringGetCharacter(value, index);
      if(ch < '0' || ch > '9')
         return false;
     }
   number = StringToInteger(value);
   return true;
  }

bool WirePrice(const string value, double &price)
  {
   int length = StringLen(value);
   if(length < 1 || length > 28)
      return false;
   bool decimal_point = false;
   for(int index = 0; index < length; index++)
     {
      ushort ch = StringGetCharacter(value, index);
      if(ch == '.' && !decimal_point && index > 0 && index < length - 1)
         decimal_point = true;
      else if(ch < '0' || ch > '9')
         return false;
     }
   price = StringToDouble(value);
   return MathIsValidNumber(price) && price > 0;
  }

bool OptionalPrice(const string value, double &price)
  {
   price = 0;
   return value == "" || WirePrice(value, price);
  }

bool ValidTick(const double price, const double tick)
  {
   double ticks = price / tick;
   return ticks > 0 && ticks <= 1e12 &&
          MathAbs(ticks - MathRound(ticks)) <= MathMax(1e-8, ticks * 3e-16);
  }

bool ParsePreset(const string payload, const datetime now, VisualPreset &out)
  {
   if(StringLen(payload) > 4096)
      return false;
   const string keys[] = {
      "schema", "synthetic", "host", "instrument_id", "venue", "symbol",
      "timeframe", "signal_id", "revision", "quote_epoch", "expires_epoch",
      "direction", "tick", "entry", "stop_loss", "tp1", "tp2", "tp3",
      "ema_length", "manual_indicators", "source"
   };
   string lines[], values[21];
   if(StringSplit(payload, '\n', lines) != ArraySize(keys))
      return false;
   for(int index = 0; index < ArraySize(keys); index++)
     {
      if(!WireValue(lines[index], keys[index], values[index]))
         return false;
     }
   if(values[0] != "tradebot.visual.v1" || values[1] != (OfflineFixture ? "1" : "0") ||
      values[2] != "mt5" || values[3] != InstrumentId || values[4] == "" ||
      values[5] != BrokerSymbol || HostPeriod(values[6]) == PERIOD_CURRENT ||
      values[7] == "" || values[20] == "")
      return false;

   long revision, quote, expires, ema;
   if(!WireInteger(values[8], 10, revision) || revision < 1 ||
      !WireInteger(values[9], 12, quote) || !WireInteger(values[10], 12, expires) ||
      quote <= 0 || quote > now || expires <= now || expires - quote > 3600 ||
      !WireInteger(values[18], 3, ema) || ema == 1 || ema > 500)
      return false;

   double host_tick = SymbolInfoDouble(BrokerSymbol, SYMBOL_TRADE_TICK_SIZE);
   if(!WirePrice(values[12], out.tick) || host_tick <= 0 ||
      MathAbs(host_tick - out.tick) > out.tick * 1e-9 ||
      !WirePrice(values[13], out.entry) || !WirePrice(values[14], out.stop) ||
      !WirePrice(values[15], out.tp1) || !OptionalPrice(values[16], out.tp2) ||
      !OptionalPrice(values[17], out.tp3))
      return false;
   if(!ValidTick(out.entry, out.tick) || !ValidTick(out.stop, out.tick) ||
      !ValidTick(out.tp1, out.tick) || (out.tp2 > 0 && !ValidTick(out.tp2, out.tick)) ||
      (out.tp3 > 0 && (out.tp2 == 0 || !ValidTick(out.tp3, out.tick))))
      return false;
   if(values[11] == "BUY")
     {
      if(!(out.stop < out.entry && out.entry < out.tp1) ||
         (out.tp2 > 0 && out.tp2 < out.tp1) || (out.tp3 > 0 && out.tp3 < out.tp2))
         return false;
     }
   else if(values[11] == "SELL")
     {
      if(!(out.tp1 < out.entry && out.entry < out.stop) ||
         (out.tp2 > 0 && out.tp2 > out.tp1) || (out.tp3 > 0 && out.tp3 > out.tp2))
         return false;
     }
   else
      return false;

   out.venue = values[4];
   out.timeframe = values[6];
   out.signal_id = values[7];
   out.revision = values[8];
   out.quote = (datetime)quote;
   out.expires = (datetime)expires;
   out.direction = values[11];
   out.ema_length = (int)ema;
   out.manual_indicators = values[19];
   out.source = values[20];
   return true;
  }

void ShowStatus(const string status)
  {
   string name = PREFIX + "STATUS";
   string heading = OfflineFixture ? "TradeBot Visual [SYNTHETIC FIXTURE] " : "TradeBot Visual ";
   if(ObjectFind(0, name) < 0 && !ObjectCreate(0, name, OBJ_LABEL, 0, 0, 0))
      return;
   ObjectSetInteger(0, name, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, name, OBJPROP_XDISTANCE, 14);
   ObjectSetInteger(0, name, OBJPROP_YDISTANCE, 36);
   ObjectSetInteger(0, name, OBJPROP_COLOR, clrLightSteelBlue);
   ObjectSetInteger(0, name, OBJPROP_FONTSIZE, 10);
   ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false);
   ObjectSetString(0, name, OBJPROP_TEXT, heading + status);
   if(status != LocalStatus)
      Print(heading + status);
   LocalStatus = status;
   ChartRedraw();
  }

void ClearIndicator()
  {
   if(AttachedEma != "")
     {
      ChartIndicatorDelete(0, 0, AttachedEma);
      AttachedEma = "";
     }
   if(EmaHandle != INVALID_HANDLE)
     {
      IndicatorRelease(EmaHandle);
      EmaHandle = INVALID_HANDLE;
     }
  }

void ClearVisual()
  {
   ObjectDelete(0, PREFIX + "ENTRY");
   ObjectDelete(0, PREFIX + "STOP");
   ObjectDelete(0, PREFIX + "TP1");
   ObjectDelete(0, PREFIX + "TP2");
   ObjectDelete(0, PREFIX + "TP3");
   ClearIndicator();
   ActiveExpiry = 0;
  }

bool SetIndicator(const int length)
  {
   if(length == 0)
     {
      ClearIndicator();
      return true;
     }
   string label = "TradeBot Visual EMA (" + IntegerToString(length) + ")";
   if(AttachedEma == label)
     {
      for(int index = 0; index < ChartIndicatorsTotal(0, 0); index++)
        {
         if(ChartIndicatorName(0, 0, index) == label)
            return true;
        }
     }
   ClearIndicator();
   EmaHandle = iCustom(BrokerSymbol, _Period, "TradeBotVisualEMA", length);
   if(EmaHandle == INVALID_HANDLE || !ChartIndicatorAdd(0, 0, EmaHandle))
     {
      ClearIndicator();
      return false;
     }
   AttachedEma = label;
   return true;
  }

bool DrawLevel(const string title, const double price, const color line_color)
  {
   string name = PREFIX + title;
   if(price == 0)
     {
      ObjectDelete(0, name);
      return true;
     }
   if(ObjectFind(0, name) < 0 && !ObjectCreate(0, name, OBJ_HLINE, 0, 0, price))
      return false;
   int price_digits = (int)SymbolInfoInteger(BrokerSymbol, SYMBOL_DIGITS);
   return ObjectSetDouble(0, name, OBJPROP_PRICE, price) &&
          ObjectSetInteger(0, name, OBJPROP_COLOR, line_color) &&
          ObjectSetInteger(0, name, OBJPROP_SELECTABLE, false) &&
          ObjectSetString(0, name, OBJPROP_TEXT, title) &&
          ObjectSetString(0, name, OBJPROP_TOOLTIP, title + " " + DoubleToString(price, price_digits)) &&
          ObjectFind(0, name) >= 0;
  }

string ReadFixture()
  {
   int file = FileOpen(FIXTURE_PATH, FILE_READ | FILE_ANSI | FILE_TXT, 0, CP_UTF8);
   if(file == INVALID_HANDLE)
      return "";
   if(FileSize(file) > 4096)
     {
      FileClose(file);
      return "";
     }
   string payload = "";
   while(!FileIsEnding(file))
     {
      if(payload != "")
         payload += "\n";
      payload += FileReadString(file);
     }
   FileClose(file);
   return payload;
  }

void Retry(const string status)
  {
   ClearVisual();
   ShowStatus(status);
   DelaySeconds = (int)MathMin(120, DelaySeconds * 2);
   NextPoll = GetTickCount64() + (ulong)DelaySeconds * 1000;
  }

int OnInit()
  {
   if(InstrumentId == "" || BrokerSymbol == "" || !SymbolSelect(BrokerSymbol, true))
     {
      Print("TradeBot Visual requires an explicit instrument and available broker symbol.");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(!OfflineFixture && (!SafeFeedUrl(FeedUrl) || !SafeToken(FeedToken) || MQLInfoInteger(MQL_TESTER)))
     {
      Print("TradeBot Visual needs a provisioned HTTPS feed URL and installation token. Use an offline fixture in Strategy Tester.");
      return INIT_PARAMETERS_INCORRECT;
     }
   NextPoll = GetTickCount64() + 3500;
   ShowStatus("Waiting for a visual preset");
   return EventSetTimer(1) ? INIT_SUCCEEDED : INIT_FAILED;
  }

void OnTimer()
  {
   datetime now = TimeGMT();
   if(ActiveExpiry > 0 && now >= ActiveExpiry)
     {
      ClearVisual();
      ShowStatus("Visual preset expired");
     }
   if(GetTickCount64() < NextPoll)
      return;

   string payload;
   if(OfflineFixture)
      payload = ReadFixture();
   else
     {
      char data[], result[];
      string headers;
      string request_headers = "Authorization: Bearer " + FeedToken + "\r\nAccept: text/plain\r\n";
      int status = WebRequest("GET", FeedUrl, request_headers, 1500, data, result, headers);
      if(status == 204)
        {
         ClearVisual();
         ShowStatus("No eligible visual preset");
         DelaySeconds = 10;
         NextPoll = GetTickCount64() + 10000;
         return;
        }
      if(status != 200 || ArraySize(result) > 4096)
        {
         Retry("Feed unavailable (status " + IntegerToString(status) + ")");
         return;
        }
      payload = CharArrayToString(result, 0, -1, CP_UTF8);
     }

   VisualPreset preset;
   now = TimeGMT();
   if(!ParsePreset(payload, now, preset))
     {
      Retry("Preset expired, unsupported, or mismatched");
      return;
     }

   ENUM_TIMEFRAMES period = HostPeriod(preset.timeframe);
   if(_Symbol != BrokerSymbol || _Period != period)
     {
      ClearVisual();
      if(!ChartSetSymbolPeriod(0, BrokerSymbol, period))
        {
         Retry("Could not change the chart symbol or timeframe");
         return;
        }
      ShowStatus("Chart change requested. Waiting for the new chart.");
      NextPoll = GetTickCount64() + 3500;
      return;
     }

   if(!DrawLevel("ENTRY", preset.entry, clrCornflowerBlue) ||
      !DrawLevel("STOP", preset.stop, clrTomato) ||
      !DrawLevel("TP1", preset.tp1, clrMediumSeaGreen) ||
      !DrawLevel("TP2", preset.tp2, clrMediumSeaGreen) ||
      !DrawLevel("TP3", preset.tp3, clrMediumSeaGreen))
     {
      Retry("Could not apply chart levels");
      return;
     }

   bool indicator_applied = SetIndicator(preset.ema_length);
   string ema = !indicator_applied ? " | EMA failed" :
                preset.ema_length > 0 ? " | EMA " + IntegerToString(preset.ema_length) : "";
   string manual = preset.manual_indicators != "" ? " | manual: " + preset.manual_indicators : "";
   double risk_reward = MathAbs(preset.tp1 - preset.entry) / MathAbs(preset.entry - preset.stop);
   string details = preset.direction + " " + preset.signal_id + " v" + preset.revision +
                    " | " + preset.venue + " / " + preset.source +
                    " | TP1 R:R " + DoubleToString(risk_reward, 2) +
                    " | quote " + TimeToString(preset.quote, TIME_MINUTES | TIME_SECONDS) + " UTC" +
                    " | expires " + TimeToString(preset.expires, TIME_MINUTES | TIME_SECONDS) + " UTC";
   ShowStatus(details + ema + manual);
   ActiveExpiry = preset.expires;
   DelaySeconds = 10;
   NextPoll = GetTickCount64() + 10000;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   ClearVisual();
   ObjectDelete(0, PREFIX + "STATUS");
   ChartRedraw();
  }
