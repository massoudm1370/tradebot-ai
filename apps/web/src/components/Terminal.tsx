"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Activity, CandlestickChart, ChartNoAxesCombined, ChevronDown, CircleHelp, Clock3, Crosshair, Focus, FolderOpen, Layers3, LayoutGrid, List, Magnet, Minus, Pause, PencilLine, Play, Redo2, RefreshCw, RotateCcw, Ruler, Save, Search, SkipForward, Square, TrendingUp, Undo2, X } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import MarketChart from "./MarketChart";
import { CompanionPanel, DataCoverage, ErrorText, PaperLedger, PaperTicket, ResearchPanel, SettingsPanel, SignalDesk } from "./Panels";
import { api, displayTime, endpoint, post } from "@/lib/contracts";
import type { Anchor, Bars, ChartSetup, ChartStyle, Drawing, DrawingTool, Indicator, IndicatorChoice, IndicatorParameters, IndicatorSeries, Instrument, MarketQuote, PriceScale, Settings, Signal, WalletDetails, Workspace } from "@/lib/contracts";
import { translator } from "@/lib/locale";
import type { Locale, Message, Translator } from "@/lib/locale";
import { LOCALE_KEY, STORAGE_KEY, canApplySignal, changeLayout, configureSignal, defaults, restore, serialize, visibleBars } from "@/lib/workspace";

const styles: { key: ChartStyle; label: Message }[] = [
  { key: "candles", label: "Candles" }, { key: "ohlc", label: "OHLC bars" }, { key: "line", label: "Line" },
  { key: "area", label: "Area" }, { key: "heikin", label: "Heikin-Ashi" },
];
const scales: { key: PriceScale; label: Message }[] = [
  { key: "linear", label: "Linear" }, { key: "log", label: "Logarithmic" }, { key: "percent", label: "Percentage" },
];
const tools: { key: DrawingTool; label: Message; icon: LucideIcon }[] = [
  { key: "cursor", label: "Crosshair", icon: Crosshair }, { key: "horizontal", label: "Horizontal line", icon: Minus },
  { key: "trend", label: "Trend line", icon: TrendingUp }, { key: "rectangle", label: "Rectangle", icon: Square },
  { key: "fibonacci", label: "Fibonacci", icon: Layers3 }, { key: "annotation", label: "Annotation", icon: PencilLine },
  { key: "measure", label: "Measure", icon: Ruler },
];

const marketKey = (id: string, timeframe: string) => `${id}\u0000${timeframe}`;
const message = (error: unknown) => error instanceof Error ? error.message : String(error);

function IconButton({ icon: Icon, label, onClick, active, disabled }: { icon: LucideIcon; label: string; onClick: () => void; active?: boolean; disabled?: boolean }) {
  return <button className="icon-btn" type="button" aria-label={label} title={label} onClick={onClick} aria-pressed={active} disabled={disabled}><Icon size={17} /></button>;
}

function IndicatorEditor({ t, catalog, applied, onAdd, onRemove }: { t: Translator; catalog: Indicator[]; applied: IndicatorChoice[]; onAdd: (value: IndicatorChoice) => void; onRemove: (id: string) => void }) {
  const [selected, setSelected] = useState("");
  const entry = catalog.find((item) => item.id === selected);
  const existing = applied.find((item) => item.id === selected);
  const parameters = Object.entries(entry?.parameters ?? {}).map(([key, spec]) => {
    const descriptor = typeof spec === "object" && spec ? spec as Record<string, unknown> : null;
    const value = existing?.parameters[key] ?? descriptor?.default ?? spec;
    const min = Number(descriptor?.min ?? descriptor?.minimum ?? (key === "multiplier" ? .1 : selected === "vwap" ? 0 : 1));
    const max = Number(descriptor?.max ?? descriptor?.maximum ?? (key === "multiplier" ? 20 : 500));
    const options = descriptor?.choices ?? descriptor?.enum ?? (key === "source" ? ["open", "high", "low", "close"] : null);
    return { key, value, min, max, options };
  });

  function select(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    const data = new FormData(event.currentTarget);
    const values: IndicatorParameters = {};
    for (const { key, value } of parameters) {
      const field = data.get(key);
      if (field !== null && field !== "") values[key] = typeof value === "number" ? Number(field) : String(field);
    }
    onAdd({ id: selected, parameters: values });
  }

  return <div className="chart-popover">
    <form className="stack" onSubmit={select}>
      <label>{t("Select an indicator")}<select value={selected} onChange={(event) => setSelected(event.target.value)}>
        <option value="">{t("Select an indicator")}</option>
        {catalog.map((item) => <option value={item.id} key={item.id}>{item.name ?? item.id}</option>)}
      </select></label>
      {entry && <div className="parameter-fields" key={selected}>
        {parameters.map(({ key, value, min, max, options }) => <label key={key}>{key.replaceAll("_", " ")}
          {Array.isArray(options) ? <select name={key} defaultValue={String(value)}>{options.map((option) => <option key={String(option)}>{String(option)}</option>)}</select>
            : <input name={key} defaultValue={typeof value === "string" || typeof value === "number" ? value : ""} type={typeof value === "number" ? "number" : "text"}
              min={typeof value === "number" ? min : undefined} max={typeof value === "number" ? max : undefined} step={key === "multiplier" ? "any" : 1} dir="ltr" />}
        </label>)}
      </div>}
      <button className="primary full" type="submit" disabled={!selected}>{t(existing ? "Update" : "Add")}</button>
    </form>
    {applied.length > 0 && <ul className="object-list">{applied.map((indicator) => <li key={indicator.id}>
      <button className="plain grow" type="button" onClick={() => setSelected(indicator.id)}>{catalog.find((item) => item.id === indicator.id)?.name ?? indicator.id}</button>
      <button className="icon-btn" type="button" aria-label={`${t("Remove")} ${indicator.id}`} onClick={() => onRemove(indicator.id)}><X size={14} /></button>
    </li>)}</ul>}
  </div>;
}

function ObjectTree({ t, drawings, change }: { t: Translator; drawings: Drawing[]; change: (drawings: Drawing[]) => void }) {
  return <div className="chart-popover">
    {drawings.length ? <ul className="object-list">{drawings.map((item) => <li key={item.id}>
      <span className="grow">{item.label || t(tools.find(({ key }) => key === item.kind)?.label ?? "Objects")}</span>
      <button type="button" className="secondary small" onClick={() => change(drawings.map((entry) => entry.id === item.id ? { ...entry, visible: !entry.visible } : entry))}>{t(item.visible ? "Hide" : "Show")}</button>
      <button type="button" className="icon-btn" aria-label={t("Remove")} onClick={() => change(drawings.filter((entry) => entry.id !== item.id))}><X size={14} /></button>
    </li>)}</ul> : <p className="subtle">{t("No chart objects")}</p>}
  </div>;
}

const navigation = ["Terminal", "Research", "Companions", "Settings"] as const;
const bottom = ["Replay", "Paper ledger", "Data coverage"] as const;

export default function Terminal() {
  const [workspace, setWorkspace] = useState<Workspace>(defaults);
  const [locale, setLocale] = useState<Locale>("en");
  const t = useMemo(() => translator(locale), [locale]);
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [marketQuote, setMarketQuote] = useState<MarketQuote | null>(null);
  const [catalog, setCatalog] = useState<Indicator[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [globalError, setGlobalError] = useState<string | null>(null);
  const [page, setPage] = useState<typeof navigation[number]>("Terminal");
  const [section, setSection] = useState<typeof bottom[number]>("Replay");
  const [query, setQuery] = useState("");
  const [marketOpen, setMarketOpen] = useState(false);
  const [popover, setPopover] = useState<"Indicators" | "Objects" | null>(null);
  const [wallet, setWallet] = useState<WalletDetails | null>(null);
  const [chartAction, setChartAction] = useState<{ type: "draw"; tool: DrawingTool; preview: Anchor | null; label: string }>({ type: "draw", tool: "cursor", preview: null, label: "" });
  const [snap, setSnap] = useState(false);
  const [fit, setFit] = useState(0);
  const [syncTime, setSyncTime] = useState<number | null>(null);
  const [undo, setUndo] = useState<Workspace[]>([]);
  const [redo, setRedo] = useState<Workspace[]>([]);
  const [toast, setToast] = useState<string | null>(null);
  const [bars, setBars] = useState<Record<string, Bars>>({});
  const [marketErrors, setMarketErrors] = useState<Record<string, string>>({});
  const [refresh, setRefresh] = useState(0);
  const [replay, setReplay] = useState<number | null>(null);
  const [replayClock, setReplayClock] = useState<number | undefined>();
  const [speed, setSpeed] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [policy, setPolicy] = useState<"auto" | "manual">("manual");
  const [decision, setDecision] = useState<{ signal: Signal; asOf: number | undefined; market: string } | null>(null);
  const [pendingSignal, setPendingSignal] = useState(false);
  const [signalError, setSignalError] = useState<string | null>(null);
  const [clock, setClock] = useState(() => Date.now() / 1000);
  const [indicatorData, setIndicatorData] = useState<Record<number, { signature: string; values: IndicatorSeries[]; errors: string[] }>>({});
  const previous = useRef({ bars, refresh });
  const current = workspace.charts[workspace.active];
  const instrument = instruments.find(({ id }) => id === current.instrumentId);
  const liveInstrumentId = instrument?.live_feed ? instrument.id : undefined;
  const activeKey = marketKey(current.instrumentId, current.timeframe);
  const activeBars = bars[activeKey];
  const total = activeBars?.bars.length ?? 0;
  const replaying = replay !== null;
  const asOf = replay === null ? undefined : replayClock ?? activeBars?.bars[replay - 1]?.time;
  const context = useRef({ workspace, asOf });
  useEffect(() => { context.current = { workspace, asOf }; }, [workspace, asOf]);
  const effectiveBars = bars[activeKey];
  const scopedWallet = wallet && (asOf !== undefined
    ? !wallet.clock || wallet.clock.mode === "replay" && (wallet.clock.as_of ?? Infinity) <= asOf
    : !wallet.clock || wallet.clock.mode === "demo") ? wallet : null;
  const availableIndicators = useMemo(() => new Set(catalog.map(({ id }) => id)), [catalog]);
  const marketSignature = useMemo(() => JSON.stringify(workspace.charts.slice(0, workspace.layout).map((setup) => [setup.instrumentId, setup.timeframe])), [workspace.charts, workspace.layout]);
  const indicatorSignature = useMemo(() => JSON.stringify(workspace.charts.slice(0, workspace.layout)
    .map((setup) => [setup.instrumentId, setup.timeframe, setup.indicators] as const)), [workspace.charts, workspace.layout]);
  const decisionHere = decision?.market === current.instrumentId && (decision.asOf === asOf || (replaying && decision.asOf !== undefined && asOf !== undefined && decision.asOf <= asOf))
    ? decision : null;
  const signalClock = asOf ?? clock;
  const canApply = !!decisionHere && canApplySignal(decisionHere.signal, signalClock, availableIndicators, instrument);
  const activeSignal = current.signal && canApplySignal(current.signal, signalClock, availableIndicators, instrument) ? current.signal : null;

  useEffect(() => {
    const savedLocale = localStorage.getItem(LOCALE_KEY);
    if (savedLocale === "fa") setLocale("fa");
    let cancelled = false;
    api<Settings>("/settings").then((value) => {
      if (!cancelled) {
        setSettings(value);
        if (!savedLocale && value.locale === "fa") setLocale("fa");
      }
    }).catch((failure) => { if (!cancelled) setGlobalError(message(failure)); });
    api<Instrument[]>("/instruments").then((value) => {
      if (cancelled) return;
      setInstruments(value);
      setWorkspace((previous) => value.some(({ id }) => id === previous.charts[0].instrumentId) || !value[0]
        ? previous : defaults(value[0].id, value[0].timeframes[0]));
    }).catch((failure) => { if (!cancelled) setGlobalError(message(failure)); }).finally(() => { if (!cancelled) setLoaded(true); });
    api<Indicator[]>("/indicators").then((value) => { if (!cancelled) setCatalog(value); })
      .catch(() => undefined);
    const timer = setInterval(() => setClock(Date.now() / 1000), 5000);
    return () => { cancelled = true; clearInterval(timer); };
  }, []);

  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === "fa" ? "rtl" : "ltr";
  }, [locale]);

  useEffect(() => {
    previous.current.bars = bars;
  }, [bars]);

  useEffect(() => {
    if (!liveInstrumentId || replaying) return;
    const request = new AbortController();
    async function refreshQuote() {
      try {
        const value = await api<MarketQuote>(endpoint("/quote", { instrument_id: liveInstrumentId }), { signal: request.signal });
        if (!request.signal.aborted) setMarketQuote(value);
      } catch {
        if (!request.signal.aborted) {
          setMarketQuote((prior) => prior && prior.instrument_id === liveInstrumentId
            ? { ...prior, status: "stale" } : null);
        }
      }
    }
    void refreshQuote();
    const timer = setInterval(() => void refreshQuote(), 2500);
    return () => { request.abort(); clearInterval(timer); };
  }, [liveInstrumentId, replaying]);

  useEffect(() => {
    if (replaying) return;
    const activeIds = new Set(instruments.filter(({ live_feed }) => live_feed).map(({ id }) => id));
    const markets = JSON.parse(marketSignature) as [string, string][];
    if (!markets.some(([id]) => activeIds.has(id))) return;
    const timer = setInterval(() => setRefresh((value) => value + 1), 120_000);
    return () => clearInterval(timer);
  }, [instruments, marketSignature, replaying]);

  useEffect(() => {
    if (!instruments.length) return;
    const request = new AbortController();
    const available = new Set(instruments.map(({ id }) => id));
    const requested = JSON.parse(marketSignature) as [string, string][];
    const force = previous.current.refresh !== refresh;
    previous.current.refresh = refresh;
    const unique = new Map(requested.map(([id, timeframe]) => [marketKey(id, timeframe), { id, timeframe }]));
    for (const [key, { id, timeframe }] of unique) {
      if (!available.has(id) || (!force && previous.current.bars[key])) continue;
      setMarketErrors((current) => ({ ...current, [key]: "" }));
      api<Bars>(endpoint("/bars", { instrument_id: id, timeframe }), { signal: request.signal })
        .then((value) => { if (!request.signal.aborted) setBars((current) => ({ ...current, [key]: value })); })
        .catch((failure) => {
          if (!request.signal.aborted) {
            setMarketErrors((current) => ({ ...current, [key]: message(failure) }));
            setBars((current) => { const next = { ...current }; delete next[key]; return next; });
          }
        });
    }
    return () => request.abort();
  }, [instruments, marketSignature, refresh]);

  useEffect(() => {
    if (replaying && asOf === undefined) return;
    const request = new AbortController();
    const requested = JSON.parse(indicatorSignature) as [string, string, IndicatorChoice[]][];
    requested.forEach(async ([instrument_id, timeframe, indicators], index) => {
      const signature = JSON.stringify([instrument_id, timeframe, indicators, asOf]);
      const results = await Promise.allSettled(indicators.map(({ id, parameters }) => api<IndicatorSeries>("/indicator-series", {
        ...post("POST", { instrument_id, timeframe, indicator_id: id, parameters, as_of: asOf }), signal: request.signal,
      })));
      if (request.signal.aborted) return;
      const values = results.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
      const errors = results.flatMap((result, offset) => result.status === "rejected" ? [`${indicators[offset].id}: ${message(result.reason)}`] : []);
      setIndicatorData((current) => ({ ...current, [index]: { signature, values, errors } }));
    });
    return () => request.abort();
  }, [indicatorSignature, asOf, replaying, refresh]);

  useEffect(() => {
    if (!playing || !replaying || !total) return;
    const timer = setInterval(() => {
      setReplayClock(undefined);
      setReplay((value) => value === null ? null : Math.min(total, value + 1));
    }, 1000 / speed);
    return () => clearInterval(timer);
  }, [playing, replaying, total, speed]);

  useEffect(() => {
    if (replay !== null && replay >= total) setPlaying(false);
  }, [replay, total]);

  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 4200);
    return () => clearTimeout(timer);
  }, [toast]);

  const onCrosshair = useCallback((time: number | null) => setSyncTime(time), []);

  function transition(next: Workspace, withUndo = false) {
    if (withUndo && next !== workspace) {
      setUndo((current) => [...current.slice(-29), workspace]);
      setRedo([]);
    }
    setWorkspace(next);
  }

  function edit(chart: ChartSetup, withUndo = false) {
    if (chart === current) return;
    const charts = [...workspace.charts];
    charts[workspace.active] = chart;
    transition({ ...workspace, charts }, withUndo);
  }

  function resetReplay() {
    setReplay(null);
    setReplayClock(undefined);
    setWallet(null);
    setPlaying(false);
    setDecision(null);
    setSignalError(null);
    setChartAction((value) => ({ ...value, preview: null }));
  }

  function switchMarket(next: Instrument, timeframe = current.timeframe) {
    const nextFrame = next.timeframes.includes(timeframe) ? timeframe : next.timeframes[0];
    if (next.id !== current.instrumentId || nextFrame !== current.timeframe) {
      resetReplay();
      edit({ ...current, instrumentId: next.id, timeframe: nextFrame, drawings: [], signal: null }, true);
    }
    setMarketOpen(false);
    setQuery("");
  }

  function switchChart(index: number) {
    if (index === workspace.active) return;
    resetReplay();
    setWorkspace({ ...workspace, active: index });
  }

  function chooseLayout(layout: Workspace["layout"]) {
    if (replaying && layout !== workspace.layout) resetReplay();
    transition(changeLayout(workspace, layout, instruments), true);
  }

  function rewind(history: "undo" | "redo") {
    const source = history === "undo" ? undo : redo;
    const item = source.at(-1);
    if (!item) return;
    if (history === "undo") {
      setUndo(source.slice(0, -1));
      setRedo((current) => [...current, workspace]);
    } else {
      setRedo(source.slice(0, -1));
      setUndo((current) => [...current, workspace]);
    }
    if (item.charts[item.active].instrumentId !== current.instrumentId || item.charts[item.active].timeframe !== current.timeframe) resetReplay();
    setWorkspace(item);
  }

  function draw(point: Anchor) {
    const { tool, preview, label } = chartAction;
    if (tool === "cursor") return;
    const one = tool === "horizontal" || tool === "annotation";
    if (!one && !preview) {
      setChartAction((value) => ({ ...value, preview: point }));
      return;
    }
    const drawing: Drawing = { id: crypto.randomUUID(), kind: tool, anchors: one ? [point] : [preview!, point], label: label.trim(), visible: true };
    edit({ ...current, drawings: [...current.drawings, drawing] }, true);
    setChartAction((value) => ({ ...value, preview: null, label: "" }));
  }

  function updateIndicator(indicator: IndicatorChoice) {
    edit({ ...current, indicators: [...current.indicators.filter(({ id }) => id !== indicator.id), indicator] }, true);
  }

  function toggleReplay() {
    if (replaying) { resetReplay(); return; }
    if (!total) return;
    setReplayClock(undefined);
    setWallet(null);
    setReplay(Math.max(1, total - Math.min(120, Math.floor(total / 2))));
    setDecision(null);
    if (current.signal) edit({ ...current, signal: null });
    setSection("Replay");
  }

  async function analyze() {
    if (!instrument || pendingSignal || !settings) return;
    if (replaying && asOf === undefined) return;
    setPendingSignal(true);
    setSignalError(null);
    try {
      const signal = await api<Signal>(endpoint("/signals", { instrument_id: instrument.id, timeframe: policy === "auto" ? "AUTO" : current.timeframe, as_of: asOf }));
      setDecision({ signal, asOf, market: instrument.id });
      setClock(Date.now() / 1000);
    } catch (failure) { setSignalError(message(failure)); }
    finally { setPendingSignal(false); }
  }

  async function apply() {
    if (!decisionHere || !canApply || pendingSignal || !decisionHere.signal.preset) return;
    const selected = instruments.find(({ id }) => id === decisionHere.signal.preset?.instrument_id);
    if (!selected) return;
    setPendingSignal(true);
    setSignalError(null);
    try {
      const receipt = await api<{ preset: Signal["preset"] }>("/presets/applications", post("POST", { signal_id: decisionHere.signal.signal_id, as_of: decisionHere.asOf }));
      if (!receipt.preset) throw new Error(t("Setup unavailable or expired"));
      if (context.current.workspace !== workspace || context.current.asOf !== asOf) return;
      const signal = { ...decisionHere.signal, preset: receipt.preset, window_as_of: decisionHere.asOf };
      const next = configureSignal(current, signal);
      if (replaying && next.timeframe !== current.timeframe) {
        const tape = await api<Bars>(endpoint("/bars", { instrument_id: next.instrumentId, timeframe: next.timeframe }));
        if (context.current.workspace !== workspace || context.current.asOf !== asOf) return;
        const end = tape.bars.filter(({ time }) => asOf !== undefined && time <= asOf).length;
        if (!end) throw new Error(t("Setup unavailable or expired"));
        setBars((current) => ({ ...current, [marketKey(next.instrumentId, next.timeframe)]: tape }));
        setReplayClock(asOf);
        setReplay(end);
      }
      edit(next, true);
      setToast(t("Applied to chart"));
    } catch (failure) { setSignalError(message(failure)); }
    finally { setPendingSignal(false); }
  }

  function changeLanguage() {
    const nextLocale = locale === "en" ? "fa" : "en";
    setLocale(nextLocale);
    localStorage.setItem(LOCALE_KEY, nextLocale);
    if (settings) void api<Settings>("/settings", post("PATCH", { locale: nextLocale })).then(setSettings).catch(() => undefined);
  }

  function loadLayout() {
    const saved = restore(localStorage.getItem(STORAGE_KEY));
    if (saved) {
      const valid = saved.charts.slice(0, saved.layout).every((chart) => instruments.some((candidate) =>
        chart.instrumentId === candidate.id && candidate.timeframes.includes(chart.timeframe)));
      if (valid) { resetReplay(); transition(saved, true); setToast(t("Layout restored")); return; }
    }
    setToast(t("No saved layout"));
  }

  const filtered = instruments.filter((entry) => [entry.symbol, entry.venue, entry.asset_class, entry.id]
    .some((value) => value.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())));
  const sourceReady = Boolean(effectiveBars && effectiveBars.bars.length && !marketErrors[activeKey]);
  const last = replaying ? asOf : effectiveBars?.bars.at(-1)?.time;
  const symbol = instrument?.symbol;
  const coverage = replaying && effectiveBars && replay !== null ? {
    ...effectiveBars.coverage, count: replay, available_end: asOf ?? null, gaps: undefined,
  } : effectiveBars?.coverage ?? null;
  const timeframes = instrument?.timeframes ?? [];
  const allowed = settings?.allowed_timeframes ?? timeframes;
  const quote = liveInstrumentId && !replaying && marketQuote?.instrument_id === liveInstrumentId ? marketQuote : null;
  const lastClose = replaying ? effectiveBars?.bars[replay! - 1]?.close : liveInstrumentId
    ? quote?.price : effectiveBars?.bars.at(-1)?.close;
  const sourceStatus: Message = instrument?.synthetic ? "Synthetic data" : !liveInstrumentId || replaying
    ? "Historical data" : quote?.status === "live" ? "Live price" : quote?.price
    ? "Last received price" : quote?.status === "unavailable" || quote?.status === "unconfigured"
    ? "Live feed unavailable" : "Waiting for live price";

  return <div className="terminal" dir={locale === "fa" ? "rtl" : "ltr"}>
    <header className="global-nav">
      <button type="button" className="brand" onClick={() => setPage("Terminal")} aria-label="TradeBot AI">
        <span className="brand-glyph"><Activity size={21} strokeWidth={2.2} /></span><span className="brand-word" dir="ltr">TradeBot <b>AI</b></span>
      </button>
      <nav aria-label={t("Terminal")} className="top-tabs">{navigation.map((name) =>
        <button type="button" key={name} onClick={() => setPage(name)} aria-current={page === name ? "page" : undefined}>{t(name)}</button>)}</nav>
      <div className="global-actions">
        <span className="badge paper"><span />{t("Paper only")}</span>
        <button type="button" className="language" aria-label={t("Switch language")} onClick={changeLanguage}>{locale === "en" ? "فارسی" : "English"}</button>
      </div>
    </header>

    {globalError && <p className="global-error" role="alert">{t("Market unavailable")} · {globalError}</p>}
    <div className="market-bar">
      <div className="market-picker">
        <button type="button" className="market-button" onClick={() => setMarketOpen((value) => !value)} aria-label={t("Search markets")} aria-expanded={marketOpen}>
          <div className="market-monogram" dir="ltr">{symbol?.slice(0, 1) || <Search size={16} />}</div>
          <span><strong dir="ltr">{symbol ?? t(loaded ? "Choose instrument" : "Loading markets…")}</strong><small>{instrument ? `${instrument.venue} · ${instrument.asset_class.replaceAll("_", " ")}` : t("Market")}</small></span>
          <ChevronDown size={15} />
        </button>
        {marketOpen && <div className="market-dropdown">
          <label className="search-field"><Search size={16} /><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Escape") setMarketOpen(false); if (event.key === "Enter" && filtered[0]) switchMarket(filtered[0]); }}
            aria-label={t("Search markets")} placeholder={t("Search symbol, venue or contract")} /></label>
          {filtered.length ? <ul>{filtered.map((entry) => <li key={entry.id}><button type="button" onClick={() => switchMarket(entry)}>
            <strong><bdi>{entry.symbol}</bdi></strong><small><bdi>{entry.venue} · {entry.asset_class.replaceAll("_", " ")}</bdi></small>
          </button></li>)}</ul> : <p className="muted">{t("No matching markets")}</p>}
        </div>}
      </div>
      {lastClose && <div className="market-quote" dir="ltr"><strong>{lastClose}</strong><span>{instrument?.quote_currency}</span></div>}
      <div className="timeframes" aria-label={t("Timeframe")}>{timeframes.map((timeframe) => <button type="button" key={timeframe}
        aria-pressed={current.timeframe === timeframe} aria-label={`${t("Timeframe")} ${timeframe}`}
        disabled={!allowed.includes(timeframe) || pendingSignal} onClick={() => instrument && switchMarket(instrument, timeframe)}>{timeframe}</button>)}</div>
      <div className="market-source">
        {instrument && <span className={quote?.status === "live" || !instrument.synthetic && !liveInstrumentId ? "badge connected" : "badge amber"}>
          <span />{t(sourceStatus)}</span>}
        <span className="source-time" dir="ltr">{displayTime(replaying || !liveInstrumentId ? last : quote?.observed_at)}</span>
        <IconButton icon={RefreshCw} label={t("Refresh data")} onClick={() => setRefresh((value) => value + 1)} disabled={replaying} />
      </div>
    </div>

    {page === "Terminal" && <>
      <div className="workspace">
        <aside className="tool-rail" aria-label={t("Objects")}>
          {tools.map(({ key, label, icon }) => <IconButton key={key} icon={icon} label={t(label)} active={chartAction.tool === key}
            onClick={() => setChartAction((value) => ({ ...value, tool: key, preview: null }))} />)}
          <div className="tool-separator" />
          <IconButton icon={Magnet} label={t("Snap to OHLC")} active={snap} onClick={() => setSnap((value) => !value)} />
          <IconButton icon={Undo2} label={t("Undo")} disabled={!undo.length} onClick={() => rewind("undo")} />
          <IconButton icon={Redo2} label={t("Redo")} disabled={!redo.length} onClick={() => rewind("redo")} />
          <IconButton icon={Focus} label={t("Fit chart")} onClick={() => setFit((value) => value + 1)} />
        </aside>

        <main className="chart-workspace" aria-label={t("Chart workspace")}>
          <div className="chart-toolbar">
            <label className="select-control"><CandlestickChart size={16} /><select aria-label={t("Chart style")} value={current.style}
              onChange={(event) => edit({ ...current, style: event.target.value as ChartStyle }, true)}>{styles.map(({ key, label }) => <option key={key} value={key}>{t(label)}</option>)}</select></label>
            <label className="select-control scale-select"><select aria-label={t("Scale")} value={current.scale}
              onChange={(event) => edit({ ...current, scale: event.target.value as PriceScale }, true)}>{scales.map(({ key, label }) => <option key={key} value={key}>{t(label)}</option>)}</select></label>
            <div className="toolbar-menu">
              <button type="button" className="soft-btn" onClick={() => setPopover(popover === "Indicators" ? null : "Indicators")} aria-label={t("Indicators")} aria-expanded={popover === "Indicators"}>
                <ChartNoAxesCombined size={16} /> <span>{t("Indicators")}</span>{current.indicators.length > 0 && <b>{current.indicators.length}</b>}
              </button>
              {popover === "Indicators" && <IndicatorEditor t={t} catalog={catalog} applied={current.indicators} onAdd={updateIndicator}
                onRemove={(id) => edit({ ...current, indicators: current.indicators.filter((entry) => entry.id !== id) }, true)} />}
            </div>
            <div className="toolbar-menu">
              <button type="button" className="soft-btn" onClick={() => setPopover(popover === "Objects" ? null : "Objects")} aria-label={t("Objects")} aria-expanded={popover === "Objects"}>
                <Layers3 size={16} /> <span>{t("Objects")}</span>
              </button>
              {popover === "Objects" && <ObjectTree t={t} drawings={current.drawings} change={(drawings) => edit({ ...current, drawings }, true)} />}
            </div>
            <div className="layout-actions">
              <label className="select-control layout-picker"><LayoutGrid size={15} /><select dir="ltr" aria-label={t("Layout")} value={workspace.layout}
                onChange={(event) => chooseLayout(Number(event.target.value) as Workspace["layout"])}>{[1, 2, 4].map((layout) => <option key={layout} value={layout}>{layout}</option>)}</select></label>
              <IconButton icon={Save} label={t("Save layout")} onClick={() => { localStorage.setItem(STORAGE_KEY, serialize(workspace)); setToast(t("Layout saved")); }} />
              <IconButton icon={FolderOpen} label={t("Load layout")} onClick={loadLayout} />
            </div>
          </div>
          {chartAction.tool !== "cursor" && <div className="draw-instructions">
            <span>{t(chartAction.preview ? "Click to place the second point" : "Click to place the first point")}</span>
            {chartAction.tool === "annotation" && <input value={chartAction.label} aria-label={t("Drawing label")} placeholder={t("Drawing label")}
              onChange={(event) => setChartAction((current) => ({ ...current, label: event.target.value }))} maxLength={70} />}
          </div>}
          <div className={`chart-grid layout-${workspace.layout}`}>
            {workspace.charts.slice(0, workspace.layout).map((setup, index) => {
              const entry = instruments.find(({ id }) => id === setup.instrumentId);
              const key = marketKey(setup.instrumentId, setup.timeframe);
              const tape = bars[key];
              const selected = workspace.active === index;
              const visible = selected ? visibleBars(tape?.bars ?? [], replay) : replaying
                ? (tape?.bars.filter(({ time }) => asOf !== undefined && time <= asOf) ?? []) : tape?.bars ?? [];
              const diagnostic = marketErrors[key];
              const signature = JSON.stringify([setup.instrumentId, setup.timeframe, setup.indicators, asOf]);
              const reads = indicatorData[index]?.signature === signature ? indicatorData[index] : null;
              const setupSignal = setup.signal && canApplySignal(setup.signal, signalClock, availableIndicators, entry) ? setup.signal : null;
              const visibleSetup = replaying ? { ...setup, drawings: setup.drawings.filter(({ anchors }) => anchors.every(({ time }) => asOf !== undefined && time <= asOf)), signal: setupSignal }
                : setupSignal === setup.signal ? setup : { ...setup, signal: setupSignal };
              return <div key={index} className={`chart-frame ${selected ? "active-chart" : ""}`}>
                {workspace.layout > 1 && <button className="chart-select" type="button" aria-pressed={selected} onClick={() => switchChart(index)}
                  aria-label={`${t("Select chart")} ${index + 1}`}>{index + 1}</button>}
                {entry && visible.length > 0 ? <MarketChart bars={visible} instrument={entry} setup={visibleSetup} indicators={reads?.values ?? []}
                  active={selected} onPointer={selected ? draw : () => switchChart(index)} snap={snap} preview={selected ? chartAction.preview : null}
                  livePrice={entry.id === quote?.instrument_id && quote.status === "live" ? quote.price : undefined}
                  fit={selected ? fit : 0} t={t} syncTime={syncTime} onCrosshair={onCrosshair} />
                  : <div className="chart-empty"><CandlestickChart size={29} /><p>{diagnostic || (tape || loaded && !entry ? t("No observations") : t("Fetching chart…"))}</p></div>}
                {reads?.errors.length ? <div className="chart-error" role="status">{t("Indicator unavailable")} · {reads.errors.join(" · ")}</div> : null}
              </div>;
            })}
          </div>
          <div className="axis-status"><span><span className={replaying ? "clock-on" : ""}><Clock3 size={13} /></span>{t(replaying ? "Historical replay" : "Latest observations")}</span>
            <span dir="ltr">{displayTime(last)}</span>
          </div>
          <div className="bottom-panel">
            <div className="panel-tabs">{bottom.map((item) => <button type="button" key={item} onClick={() => setSection(item)} aria-pressed={section === item}>{t(item)}</button>)}</div>
            <div className="panel-body">
              {section === "Replay" && <div className="replay-controls">
                <button className={replaying ? "secondary" : "primary"} type="button" disabled={!sourceReady} onClick={toggleReplay}>
                  {replaying ? <X size={15} /> : <Clock3 size={15} />}{t(replaying ? "Exit replay" : "Enter replay")}</button>
                {replaying && <>
                  <IconButton icon={playing ? Pause : Play} label={t(playing ? "Pause" : "Play")} disabled={replay >= total} onClick={() => setPlaying((value) => !value)} />
                  <IconButton icon={SkipForward} label={t("Step")} disabled={replay >= total} onClick={() => { setPlaying(false); setReplayClock(undefined); setReplay(Math.min(total, replay + 1)); }} />
                  <IconButton icon={RotateCcw} label={t("Reset")} onClick={() => { setPlaying(false); setReplayClock(undefined); setReplay(Math.max(1, total - Math.min(120, Math.floor(total / 2)))); }} />
                  <input aria-label={t("Seek")} dir="ltr" type="range" min="1" max={total} value={Math.min(replay, total)}
                    onChange={(event) => { setPlaying(false); setReplayClock(undefined); setReplay(Number(event.target.value)); }} />
                  <select aria-label={t("Speed")} dir="ltr" value={speed} onChange={(event) => setSpeed(Number(event.target.value))}>
                    {[.5, 1, 2, 4, 8].map((value) => <option key={value} value={value}>{value}×</option>)}</select>
                </>}
              </div>}
              {section === "Data coverage" && <DataCoverage t={t} instrument={instrument} coverage={coverage} />}
              {section === "Paper ledger" && <PaperLedger t={t} details={scopedWallet} onDetails={setWallet} asOf={asOf} />}
            </div>
          </div>
        </main>

        <aside className="inspector">
          <section className="inspector-section watchlist">
            <div className="section-title"><span className="glyph"><List size={16} /></span><h2>{t("Watchlist")}</h2>
              <IconButton icon={Search} label={t("Search markets")} onClick={() => setMarketOpen((value) => !value)} /></div>
            <div className="watchlist-entries">{instruments.map((entry) => <button key={entry.id} type="button" aria-pressed={entry.id === instrument?.id} onClick={() => switchMarket(entry)}>
              <strong><bdi>{entry.symbol}</bdi></strong><small><bdi>{entry.venue}</bdi></small>
              {entry.id === instrument?.id && <span className="watch-dot" />}
            </button>)}</div>
          </section>
          <SignalDesk t={t} signal={decisionHere?.signal ?? null} pending={pendingSignal || !settings || !sourceReady}
            displayError={signalError} policy={policy} onPolicy={(value) => { setPolicy(value); setDecision(null); }}
            available={canApply} applied={activeSignal?.signal_id === decisionHere?.signal.signal_id && !!activeSignal}
            analyze={() => void analyze()} apply={() => void apply()} />
          <PaperTicket t={t} instrument={sourceReady ? instrument : undefined} timeframe={current.timeframe} signal={activeSignal?.window_as_of === asOf ? activeSignal : null} details={scopedWallet}
            onDetails={setWallet} ready={settings !== null && (!replaying || asOf !== undefined)} asOf={asOf} />
        </aside>
      </div>
      <footer className="footer"><span><CircleHelp size={13} />{t("Paper simulation")}</span><a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a></footer>
    </>}
    {page === "Research" && <ResearchPanel t={t} instrument={instrument} timeframe={current.timeframe} asOf={asOf} ready={settings !== null} />}
    {page === "Companions" && <CompanionPanel t={t} signal={decisionHere?.signal ?? null} active={canApply} />}
    {page === "Settings" && <SettingsPanel t={t} settings={settings} onSaved={setSettings} />}
    {toast && <div className="toast" role="status">{toast}</div>}
  </div>;
}
