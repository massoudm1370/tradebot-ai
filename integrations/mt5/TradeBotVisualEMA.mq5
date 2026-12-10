#property strict
#property version "1.00"
#property indicator_chart_window
#property indicator_buffers 1
#property indicator_plots 1
#property indicator_type1 DRAW_LINE
#property indicator_color1 clrDarkTurquoise
#property indicator_label1 "TradeBot Visual EMA"

input int Length = 20;
double EmaBuffer[];
int MovingAverage = INVALID_HANDLE;

int OnInit()
  {
   if(Length < 2 || Length > 500)
      return INIT_PARAMETERS_INCORRECT;
   if(!SetIndexBuffer(0, EmaBuffer, INDICATOR_DATA))
      return INIT_FAILED;
   IndicatorSetString(INDICATOR_SHORTNAME, "TradeBot Visual EMA (" + IntegerToString(Length) + ")");
   PlotIndexSetInteger(0, PLOT_DRAW_BEGIN, Length - 1);
   MovingAverage = iMA(_Symbol, _Period, Length, 0, MODE_EMA, PRICE_CLOSE);
   return MovingAverage == INVALID_HANDLE ? INIT_FAILED : INIT_SUCCEEDED;
  }

int OnCalculate(const int rates_total, const int prev_calculated, const int begin, const double &price[])
  {
   if(rates_total < Length || BarsCalculated(MovingAverage) < rates_total)
      return prev_calculated;
   int count = prev_calculated <= 0 || prev_calculated > rates_total ? rates_total : rates_total - prev_calculated + 1;
   return CopyBuffer(MovingAverage, 0, 0, count, EmaBuffer) == count ? rates_total : prev_calculated;
  }

void OnDeinit(const int reason)
  {
   if(MovingAverage != INVALID_HANDLE)
      IndicatorRelease(MovingAverage);
  }
