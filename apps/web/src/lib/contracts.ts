export type Instrument = {
  id: string;
  symbol: string;
  venue: string;
  asset_class: string;
  tick_size: string;
  quantity_step: string;
  quote_currency: string;
  chain?: string;
  contract?: string;
  timeframes: string[];
  synthetic: boolean;
  source: string;
  live_feed?: boolean;
  training_archive?: boolean;
};

export type MarketQuote = {
  instrument_id: string;
  source: string;
  status: "live" | "stale" | "waiting" | "unavailable" | "unconfigured";
  price?: string;
  observed_at?: number;
};

export type Bar = {
  time: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
};

export type Coverage = {
  source: string;
  synthetic: boolean;
  count: number;
  available_start: number | string | null;
  available_end: number | string | null;
  gaps?: number | unknown[];
  license?: string;
  calendar?: string;
  session_status?: string;
};

export type Bars = { bars: Bar[]; coverage: Coverage };
export type IndicatorParameters = Record<string, number | string | boolean>;
export type IndicatorChoice = { id: string; parameters: IndicatorParameters };
export type Indicator = {
  id: string;
  name: string;
  version: string;
  pane: string;
  parameters: Record<string, unknown>;
  warmup?: number;
};

export type Point = { time: number; value: number | string | null };
export type IndicatorSeries = {
  id: string;
  pane: string;
  series: Record<string, Point[]>;
};

export type Preset = {
  instrument_id: string;
  timeframe: string;
  indicators: IndicatorChoice[];
  entry: string;
  stop_loss: string;
  take_profits: string[];
};

export type Signal = {
  signal_id: string;
  direction: "BUY" | "SELL" | "NO_TRADE";
  status: string;
  synthetic: boolean;
  generated_at: string | number;
  expires_at: string | number | null;
  observed_win_rate?: number | null;
  calibrated_probability?: number | null;
  rejection_reasons: string[];
  preset: Preset | null;
  validation_sample_size?: number;
  sample_size?: number;
  window_as_of?: number;
  timeframe?: string;
  timeframe_candidates?: Record<string, unknown>;
  confidence_bounds?: unknown;
  model_id?: string | null;
  data_quality?: Record<string, unknown>;
  candidate_timeframes?: unknown;
};

export type Strategy = { id: string; name: string; version: string };
export type Backtest = {
  id: string;
  metrics: Record<string, unknown>;
  trades: Record<string, unknown>[];
  equity: Point[];
};

export type Settings = {
  target_observed_win_rate: number;
  min_calibrated_probability: number;
  min_closed_trades: number;
  max_acceptable_drawdown: number;
  quote_max_age_seconds: number;
  allowed_timeframes: string[];
  locale: "en" | "fa";
  risk_per_paper_trade: number;
};

export type Wallet = { id: string; name: string; currency: string };
export type WalletDetails = {
  wallet: Wallet;
  cash: Record<string, string>;
  clock: null | { mode: "demo" | "replay"; as_of: number | null };
  positions: Record<string, unknown>[] | Record<string, unknown>;
  orders: Record<string, unknown>[];
  fills: Record<string, unknown>[];
  ledger: Record<string, unknown>[];
  realized_pnl: Record<string, string>;
};

export type Host = {
  host: string;
  label?: string;
  version?: string;
  capabilities: Record<string, string>;
  limitations: string[];
};

export type PriceScale = "linear" | "log" | "percent";
export type ChartStyle = "candles" | "ohlc" | "line" | "area" | "heikin";
export type DrawingTool = "cursor" | "horizontal" | "trend" | "rectangle" | "fibonacci" | "annotation" | "measure";

export type Anchor = { time: number; price: number };
export type Drawing = {
  id: string;
  kind: Exclude<DrawingTool, "cursor">;
  anchors: Anchor[];
  label: string;
  visible: boolean;
};

export type ChartSetup = {
  instrumentId: string;
  timeframe: string;
  style: ChartStyle;
  scale: PriceScale;
  indicators: IndicatorChoice[];
  drawings: Drawing[];
  signal: Signal | null;
};

export type Workspace = {
  version: 1;
  layout: 1 | 2 | 4;
  active: number;
  charts: ChartSetup[];
};

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (init?.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (init?.method && init.method !== "GET") headers.set("X-TradeBot-Request", "1");
  const response = await fetch(`/api${path}`, { ...init, headers, cache: "no-store" });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const reason = data?.detail ?? data?.message;
    throw new Error(typeof reason === "string" ? reason : response.statusText || String(response.status));
  }
  return response.json();
}

export function endpoint(path: string, params: Record<string, string | number | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  return `${path}?${query}`;
}

export function post(method: "POST" | "PATCH", body: unknown): RequestInit {
  return { method, body: JSON.stringify(body) };
}

export function epoch(value: number | string | null | undefined): number {
  if (value == null) return NaN;
  if (typeof value === "number") return value;
  return Date.parse(value) / 1000;
}

export function displayTime(value: number | string | null | undefined): string {
  const seconds = epoch(value);
  return Number.isFinite(seconds) ? new Date(seconds * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "—";
}
