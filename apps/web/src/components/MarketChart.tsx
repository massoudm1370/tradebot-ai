"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { AreaSeries, BarSeries, CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle, PriceScaleMode, createChart } from "lightweight-charts";
import type { IChartApi, ISeriesApi, SeriesAttachedParameter, SeriesType, Time, UTCTimestamp } from "lightweight-charts";
import type { Anchor, Bar, ChartSetup, Drawing, IndicatorSeries, Instrument, Signal } from "@/lib/contracts";
import type { Translator } from "@/lib/locale";

const rising = "#2ac6a0";
const falling = "#f27c86";
const lineColors = ["#a38dff", "#e7b46b", "#5dacf6", "#ef91c7", "#58cbbb"];
const tstamp = (time: number) => time as UTCTimestamp;
type ChartSeries = ISeriesApi<SeriesType, Time>;
type MediaCoordinates = { context: CanvasRenderingContext2D; mediaSize: { width: number; height: number } };
type OverlayTarget = { useMediaCoordinateSpace: (draw: (scope: MediaCoordinates) => void) => void };

class ChartDrawings {
  private host: SeriesAttachedParameter | null = null;
  private drawings: Drawing[] = [];
  private signal: Signal | null = null;
  private preview: Anchor | null = null;
  private view = {
    renderer: () => ({ draw: (target: OverlayTarget) => target.useMediaCoordinateSpace(({ context, mediaSize }) => this.render(context, mediaSize.width)) }),
    zOrder: () => "top" as const,
  };

  attached(host: SeriesAttachedParameter) {
    this.host = host;
  }

  detached() {
    this.host = null;
  }

  paneViews() {
    return [this.view];
  }

  set(drawings: Drawing[], signal: Signal | null, preview: Anchor | null) {
    this.drawings = drawings;
    this.signal = signal;
    this.preview = preview;
    this.host?.requestUpdate();
  }

  private render(context: CanvasRenderingContext2D, width: number) {
    const host = this.host;
    if (!host) return;
    const y = (price: number) => host.series.priceToCoordinate(price);
    const point = (anchor: Anchor) => ({ x: host.chart.timeScale().timeToCoordinate(tstamp(anchor.time)), y: y(anchor.price) });
    const text = (value: string, x: number, y: number) => {
      context.setLineDash([]);
      context.fillText(value, x, y);
    };
    const stroke = (ax: number, ay: number, bx: number, by: number) => {
      context.beginPath();
      context.moveTo(ax, ay);
      context.lineTo(bx, by);
      context.stroke();
    };

    context.save();
    context.lineWidth = 1;
    context.font = "11px ui-monospace, monospace";
    const preset = this.signal?.preset;
    if (preset) {
      const entry = y(Number(preset.entry));
      const stop = y(Number(preset.stop_loss));
      const target = y(Number(preset.take_profits.at(-1)));
      if (entry !== null && stop !== null && target !== null) {
        const left = width * .58;
        context.fillStyle = "#2ac6a012";
        context.fillRect(left, Math.min(entry, target), width - left, Math.abs(target - entry));
        context.fillStyle = "#f27c8614";
        context.fillRect(left, Math.min(entry, stop), width - left, Math.abs(stop - entry));
      }
    }

    for (const drawing of this.drawings.filter((entry) => entry.visible)) {
      const a = point(drawing.anchors[0]);
      const b = drawing.anchors[1] ? point(drawing.anchors[1]) : null;
      if (a.x === null || a.y === null) continue;
      context.strokeStyle = "#a797fb";
      context.fillStyle = "#c2b5ff";
      context.setLineDash(drawing.kind === "horizontal" || drawing.kind === "measure" ? [5, 5] : []);
      if (drawing.kind === "horizontal") {
        stroke(0, a.y, width, a.y);
        text(drawing.label || drawing.anchors[0].price.toPrecision(6), 12, a.y - 7);
      } else if (drawing.kind === "annotation") {
        context.fillStyle = "#a797fb";
        context.fillRect(a.x - 3, a.y - 3, 6, 6);
        text(drawing.label, a.x + 7, a.y - 7);
      } else if (b && b.x !== null && b.y !== null) {
        const left = Math.min(a.x, b.x);
        const top = Math.min(a.y, b.y);
        const boxWidth = Math.abs(b.x - a.x);
        const boxHeight = Math.abs(b.y - a.y);
        if (drawing.kind === "rectangle") {
          context.fillStyle = "#a797fb24";
          context.fillRect(left, top, boxWidth, boxHeight);
          context.strokeRect(left, top, boxWidth, boxHeight);
        } else if (drawing.kind === "fibonacci") {
          const prices = [0, .236, .382, .5, .618, .786, 1];
          for (const ratio of prices) {
            const row = a.y + (b.y - a.y) * ratio;
            stroke(left, row, left + boxWidth, row);
            text(String(ratio), left + 4, row - 4);
          }
        } else {
          stroke(a.x, a.y, b.x, b.y);
          if (drawing.kind === "measure") {
            const percent = (drawing.anchors[1].price / drawing.anchors[0].price - 1) * 100;
            text(`${percent.toFixed(2)}%`, b.x + 4, b.y - 7);
          }
        }
      }
    }

    if (this.preview) {
      const p = point(this.preview);
      if (p.x !== null && p.y !== null) {
        context.fillStyle = "#a797fb";
        context.fillRect(p.x - 3, p.y - 3, 6, 6);
      }
    }
    context.restore();
  }
}

function barData(bars: Bar[], heikin: boolean) {
  let priorOpen = 0;
  let priorClose = 0;
  return bars.map((bar, index) => {
    const open = Number(bar.open);
    const high = Number(bar.high);
    const low = Number(bar.low);
    const close = Number(bar.close);
    if (!heikin) return { time: tstamp(bar.time), open, high, low, close };
    const derivedClose = (open + high + low + close) / 4;
    const derivedOpen = index === 0 ? (open + close) / 2 : (priorOpen + priorClose) / 2;
    priorOpen = derivedOpen;
    priorClose = derivedClose;
    return { time: tstamp(bar.time), open: derivedOpen, high: Math.max(high, derivedOpen, derivedClose), low: Math.min(low, derivedOpen, derivedClose), close: derivedClose };
  });
}

function priceSeries(chart: IChartApi, style: ChartSetup["style"]): ChartSeries {
  if (style === "line") return chart.addSeries(LineSeries, { color: rising, lineWidth: 2 });
  if (style === "area") return chart.addSeries(AreaSeries, { lineColor: rising, topColor: "#2ac6a04d", bottomColor: "#2ac6a003", lineWidth: 2 });
  if (style === "ohlc") return chart.addSeries(BarSeries, { upColor: rising, downColor: falling });
  return chart.addSeries(CandlestickSeries, { upColor: rising, downColor: falling, wickUpColor: rising, wickDownColor: falling, borderVisible: false });
}

export default function MarketChart({ bars, instrument, setup, indicators, active, onPointer, snap, preview, fit, t, syncTime, onCrosshair, livePrice }: {
  bars: Bar[];
  instrument: Instrument;
  setup: ChartSetup;
  indicators: IndicatorSeries[];
  active: boolean;
  onPointer: (point: Anchor) => void;
  snap: boolean;
  preview: Anchor | null;
  fit: number;
  t: Translator;
  syncTime: number | null;
  onCrosshair: (time: number | null) => void;
  livePrice?: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  const api = useRef<IChartApi | null>(null);
  const price = useRef<ChartSeries | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const drawings = useRef<ChartDrawings | null>(null);
  const priceLines = useRef<ReturnType<ChartSeries["createPriceLine"]>[]>([]);
  const known = useRef(new Map<number, Bar>());
  const callback = useRef({ onPointer, snap, onCrosshair, active });
  const [hover, setHover] = useState<Bar | null>(null);
  const previous = useRef<{ first: number; last: number; count: number } | null>(null);
  const overlaySeries = useRef<ChartSeries[]>([]);

  useLayoutEffect(() => {
    callback.current = { onPointer, snap, onCrosshair, active };
  }, [onPointer, snap, onCrosshair, active]);

  useLayoutEffect(() => {
    if (!host.current) return;
    const chart = createChart(host.current, {
      autoSize: true,
      layout: { attributionLogo: true, background: { type: ColorType.Solid, color: "#10171b" }, textColor: "#8ba0a2", fontFamily: "ui-monospace, monospace",
        fontSize: 11, panes: { separatorColor: "#243136", separatorHoverColor: "#35484b" } },
      grid: { horzLines: { color: "#1d2b30", style: LineStyle.Solid }, vertLines: { color: "#1d2b30", style: LineStyle.Solid } },
      rightPriceScale: { borderColor: "#26363a", scaleMargins: { top: .15, bottom: .24 }, minimumWidth: 57 },
      timeScale: { borderColor: "#26363a", rightOffset: 7, timeVisible: true, secondsVisible: false, minBarSpacing: 1.5 },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#6d8385", style: LineStyle.LargeDashed, labelBackgroundColor: "#405356" },
        horzLine: { color: "#6d8385", style: LineStyle.LargeDashed, labelBackgroundColor: "#405356" },
      },
    });
    const primary = priceSeries(chart, setup.style);
    const volumeSeries = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceScaleId: "", lastValueVisible: false, priceLineVisible: false });
    volumeSeries.priceScale().applyOptions({ scaleMargins: { top: .77, bottom: 0 } });
    const primitive = new ChartDrawings();
    primary.attachPrimitive(primitive);
    api.current = chart;
    price.current = primary;
    volume.current = volumeSeries;
    drawings.current = primitive;
    priceLines.current = [];
    overlaySeries.current = [];
    previous.current = null;

    chart.subscribeCrosshairMove((event) => {
      const time = typeof event.time === "number" ? event.time : null;
      setHover(time === null ? null : known.current.get(time) ?? null);
      if (callback.current.active) callback.current.onCrosshair(time);
    });
    chart.subscribeClick((event) => {
      if (typeof event.time !== "number" || (event.paneIndex ?? 0) !== 0 || !event.point) return;
      const current = known.current.get(event.time);
      const pointer = primary.coordinateToPrice(event.point.y);
      if (!current || pointer === null || pointer <= 0) return;
      const levels = [current.open, current.high, current.low, current.close].map(Number);
      const nearest = levels.reduce((best, level) => Math.abs(level - pointer) < Math.abs(best - pointer) ? level : best);
      callback.current.onPointer({ time: event.time, price: callback.current.snap ? nearest : pointer });
    });
    return () => {
      chart.remove();
      api.current = null;
      price.current = null;
      volume.current = null;
      drawings.current = null;
    };
  }, [setup.style, instrument.id, setup.timeframe]);

  useLayoutEffect(() => {
    const chart = api.current;
    const primary = price.current;
    if (!chart || !primary) return;
    const tick = instrument.tick_size;
    const decimal = tick.includes(".") ? tick.split(".")[1].length : 0;
    primary.applyOptions({ priceFormat: { type: "price", precision: decimal, minMove: Number(tick) } });
    chart.priceScale("right").applyOptions({ mode: ({ linear: PriceScaleMode.Normal, log: PriceScaleMode.Logarithmic, percent: PriceScaleMode.Percentage })[setup.scale] });
  }, [instrument.tick_size, instrument.id, setup.scale, setup.style, setup.timeframe]);

  useLayoutEffect(() => {
    const chart = api.current;
    const primary = price.current;
    if (!chart || !primary || !volume.current) return;
    known.current = new Map(bars.map((bar) => [bar.time, bar]));
    const first = bars[0]?.time ?? 0;
    const last = bars.at(-1)?.time ?? 0;
    const prior = previous.current;
    const advance = prior && prior.first === first && prior.count + 1 === bars.length && last > prior.last;
    const values = setup.style === "line" || setup.style === "area"
      ? bars.map((bar) => ({ time: tstamp(bar.time), value: Number(bar.close) }))
      : barData(bars, setup.style === "heikin");
    const volumes = bars.map((bar) => ({ time: tstamp(bar.time), value: Number(bar.volume), color: Number(bar.close) >= Number(bar.open) ? "#2ac6a04f" : "#f27c864d" }));
    if (advance) {
      primary.update(values[values.length - 1]);
      volume.current.update(volumes[volumes.length - 1]);
    } else {
      primary.setData(values);
      volume.current.setData(volumes);
    }
    if (bars.length && (!prior || prior.first !== first || prior.count === 0 || bars.length < prior.count)) {
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - 105), to: bars.length + 7 });
    } else if (advance) {
      chart.timeScale().scrollToRealTime();
    }
    previous.current = { first, last, count: bars.length };
  }, [bars, setup.style, instrument.id, setup.timeframe]);

  useLayoutEffect(() => {
    if (fit) api.current?.timeScale().fitContent();
  }, [fit]);

  useLayoutEffect(() => {
    const chart = api.current;
    const last = bars.at(-1)?.time;
    if (!chart) return;
    for (const series of overlaySeries.current) chart.removeSeries(series);
    overlaySeries.current = [];
    let index = 0;
    let pane = 0;
    for (const indicator of indicators) {
      if (indicator.pane !== "overlay" && indicator.pane !== "price") pane += 1;
      const paneIndex = indicator.pane === "overlay" || indicator.pane === "price" ? 0 : pane;
      for (const points of Object.values(indicator.series)) {
        const series = chart.addSeries(LineSeries, { color: lineColors[index++ % lineColors.length], lineWidth: 1, priceLineVisible: false, lastValueVisible: false }, paneIndex);
        series.setData(points
          .filter((point) => point.value != null && Number.isFinite(Number(point.value)) && last != null && point.time <= last)
          .map(({ time, value }) => ({ time: tstamp(time), value: Number(value) })));
        overlaySeries.current.push(series);
      }
      if (paneIndex) chart.panes()[paneIndex]?.setHeight(Math.max(66, (host.current?.clientHeight ?? 340) / 5));
    }
  }, [indicators, bars, setup.style, instrument.id, setup.timeframe]);

  useLayoutEffect(() => {
    drawings.current?.set(setup.drawings, setup.signal, preview);
    const primary = price.current;
    if (!primary) return;
    for (const line of priceLines.current) primary.removePriceLine(line);
    priceLines.current = [];
    const preset = setup.signal?.preset;
    if (!preset) return;
    const levels = [{ label: t("Entry"), price: preset.entry, color: "#b1a1ff" }, { label: t("Stop loss"), price: preset.stop_loss, color: falling },
      ...preset.take_profits.map((value, index) => ({ label: `TP ${index + 1}`, price: value, color: rising }))];
    for (const level of levels) {
      priceLines.current.push(primary.createPriceLine({ price: Number(level.price), color: level.color, title: level.label,
        axisLabelVisible: true, lineWidth: 1, lineStyle: LineStyle.Dashed }));
    }
  }, [setup.drawings, setup.signal, preview, t, setup.style, instrument.id, setup.timeframe]);

  useLayoutEffect(() => {
    const primary = price.current;
    if (!primary || !livePrice) return;
    const line = primary.createPriceLine({ price: Number(livePrice), color: "#5dacf6",
      title: t("Live price"), axisLabelVisible: true, lineWidth: 1, lineStyle: LineStyle.Dotted });
    return () => { if (primary === price.current) primary.removePriceLine(line); };
  }, [livePrice, t, setup.style, instrument.id, setup.timeframe]);

  useLayoutEffect(() => {
    if (active || !api.current || !price.current) return;
    const bar = syncTime === null ? null : known.current.get(syncTime);
    if (bar) api.current.setCrosshairPosition(Number(bar.close), tstamp(bar.time), price.current);
    else api.current.clearCrosshairPosition();
  }, [syncTime, active]);

  const last = bars.at(-1);
  const bar = hover && last && hover.time <= last.time && hover.time >= bars[0].time && known.current.has(hover.time) ? hover : last;
  return (
    <div className="chart-visual" dir="ltr">
      {bar && <div className="chart-stats" aria-label="OHLC">
        <b>{instrument.symbol} <span>·</span> {setup.timeframe}</b>
        <span>O <em>{bar.open}</em></span><span>H <em>{bar.high}</em></span>
        <span>L <em>{bar.low}</em></span><span>C <em>{bar.close}</em></span>
      </div>}
      <div className="chart-canvas" ref={host} aria-label={`${instrument.symbol} ${setup.timeframe} chart`} role="img" />
    </div>
  );
}
