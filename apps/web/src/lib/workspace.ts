import type { Bar, ChartSetup, Signal, Workspace } from "./contracts.ts";

export const STORAGE_KEY = "tradebot-workspace-v1";
export const LOCALE_KEY = "tradebot-locale-v1";
export const TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d"] as const;

export function makeChart(instrumentId: string, timeframe: string): ChartSetup {
  return { instrumentId, timeframe, style: "candles", scale: "linear", indicators: [], drawings: [], signal: null };
}

export function defaults(instrumentId = "demo:crypto_spot:BTC-USD", timeframe = "1h"): Workspace {
  return { version: 1, layout: 1, active: 0, charts: [makeChart(instrumentId, timeframe)] };
}

export function serialize(workspace: Workspace): string {
  return JSON.stringify({ ...workspace, charts: workspace.charts.map((entry) => ({ ...entry, signal: null })) });
}

export function restore(value: string | null): Workspace | null {
  if (!value) return null;
  try {
    const workspace = JSON.parse(value) as Workspace;
    if (workspace.version !== 1 || ![1, 2, 4].includes(workspace.layout)) return null;
    if (!Array.isArray(workspace.charts) || workspace.charts.length < workspace.layout || workspace.charts.length > 4) return null;
    if (!Number.isInteger(workspace.active) || workspace.active < 0 || workspace.active >= workspace.layout) return null;
    if (!workspace.charts.every((chart) => (
      typeof chart.instrumentId === "string" && typeof chart.timeframe === "string" &&
      ["candles", "ohlc", "line", "area", "heikin"].includes(chart.style) &&
      ["linear", "log", "percent"].includes(chart.scale) && Array.isArray(chart.drawings) && Array.isArray(chart.indicators)
    ))) return null;
    return { ...workspace, charts: workspace.charts.map((entry) => ({ ...entry, signal: null })) };
  } catch {
    return null;
  }
}

export function changeLayout(workspace: Workspace, layout: Workspace["layout"], instruments: { id: string; timeframes: string[] }[]): Workspace {
  const charts = [...workspace.charts];
  for (let index = charts.length; index < layout; index += 1) {
    const instrument = instruments[index % instruments.length];
    const current = workspace.charts[workspace.active];
    charts.push(makeChart(instrument?.id ?? current.instrumentId, instrument?.timeframes.includes(current.timeframe)
      ? current.timeframe : instrument?.timeframes[0] ?? current.timeframe));
  }
  return { ...workspace, charts, layout, active: Math.min(workspace.active, layout - 1) };
}

export function visibleBars(bars: Bar[], count: number | null): Bar[] {
  return count == null ? bars : bars.slice(0, Math.max(0, count));
}

export function signalExpiry(signal: Signal): number {
  if (typeof signal.expires_at === "number") return signal.expires_at;
  return signal.expires_at ? Date.parse(signal.expires_at) / 1000 : NaN;
}

export function canApplySignal(signal: Signal, asOf: number, availableIndicators: Set<string>, instrument: { id: string; timeframes: string[]; synthetic: boolean } | undefined): boolean {
  const preset = signal.preset;
  if (!preset || !instrument || preset.instrument_id !== instrument.id || signal.synthetic !== instrument.synthetic) return false;
  if (!instrument.timeframes.includes(preset.timeframe) || signal.direction === "NO_TRADE") return false;
  if (!preset.indicators.every((indicator) => availableIndicators.has(indicator.id))) return false;
  const expiry = signalExpiry(signal);
  const generated = typeof signal.generated_at === "number" ? signal.generated_at : Date.parse(signal.generated_at) / 1000;
  if (!Number.isFinite(expiry) || !Number.isFinite(generated) || asOf < generated || asOf >= expiry) return false;
  const entry = Number(preset.entry);
  const stop = Number(preset.stop_loss);
  const targets = preset.take_profits.map(Number);
  if (targets.length < 1 || targets.length > 3 || ![entry, stop, ...targets].every((price) => Number.isFinite(price) && price > 0)) return false;
  const sign = signal.direction === "BUY" ? 1 : -1;
  return sign * (entry - stop) > 0 && targets.every((target, index) => sign * (target - (targets[index - 1] ?? entry)) > 0);
}

export function configureSignal(chart: ChartSetup, signal: Signal): ChartSetup {
  const preset = signal.preset;
  if (!preset) return chart;
  if (chart.signal?.signal_id === signal.signal_id && chart.instrumentId === preset.instrument_id &&
      chart.timeframe === preset.timeframe && JSON.stringify(chart.indicators) === JSON.stringify(preset.indicators)) return chart;
  const sameMarket = chart.instrumentId === preset.instrument_id && chart.timeframe === preset.timeframe;
  return { ...chart, instrumentId: preset.instrument_id, timeframe: preset.timeframe, indicators: preset.indicators,
    drawings: sameMarket ? chart.drawings : [], signal };
}
