"use client";

import { useEffect, useRef, useState } from "react";
import { Activity, ArrowUpRight, Check, ChevronDown, Clipboard, Download, FlaskConical, Plus, WalletCards } from "lucide-react";
import { api, displayTime, endpoint, post } from "@/lib/contracts";
import type { Backtest, Coverage, Host, Instrument, Point, Settings, Signal, Strategy, Wallet, WalletDetails } from "@/lib/contracts";
import type { Message, Translator } from "@/lib/locale";

export function ErrorText({ error }: { error: string | null }) {
  return error ? <p className="notice error" role="alert">{error}</p> : null;
}

function TextValue({ children }: { children: unknown }) {
  if (children == null) return <span>—</span>;
  return <bdi>{typeof children === "object" ? JSON.stringify(children) : String(children)}</bdi>;
}

function KeyValue({ label, value }: { label: string; value: unknown }) {
  return <div className="keyvalue"><dt>{label}</dt><dd><TextValue>{value}</TextValue></dd></div>;
}

export function RecordTable({ rows, t, action }: { rows: Record<string, unknown>[]; t: Translator; action?: (row: Record<string, unknown>) => React.ReactNode }) {
  const keys = [...new Set(rows.flatMap((row) => Object.keys(row)))];
  if (!rows.length) return <p className="muted">{t("No records")}</p>;
  return <div className="table-scroll"><table><thead><tr>{keys.map((key) => <th key={key}>{key.replaceAll("_", " ")}</th>)}{action && <th>{t("Orders")}</th>}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={String(row.id ?? index)}>
      {keys.map((key) => <td key={key}><TextValue>{row[key]}</TextValue></td>)}
      {action && <td>{action(row)}</td>}
    </tr>)}</tbody></table></div>;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

const percent = (value: number | null | undefined) => value == null ? "—" : `${(value * 100).toFixed(1)}%`;
const activeOrder = (order: Record<string, unknown>) => ["OPEN", "PARTIAL", "PENDING", "PARTIALLY_FILLED"].includes(String(order.status).toUpperCase());
const money = (values: Record<string, string>) => Object.entries(values).map(([currency, value]) => `${value} ${currency}`).join(" · ") || "—";
const portfolioPath = (walletId: string, asOf?: number) => endpoint(`/wallets/${encodeURIComponent(walletId)}`, { as_of: asOf });

export function SignalDesk({ t, signal, pending, displayError, policy, onPolicy, analyze, apply, applied, available }: {
  t: Translator;
  signal: Signal | null;
  pending: boolean;
  displayError: string | null;
  policy: "auto" | "manual";
  onPolicy: (policy: "auto" | "manual") => void;
  analyze: () => void;
  apply: () => void;
  applied: boolean;
  available: boolean;
}) {
  const preset = signal?.preset;
  return <section className="inspector-section">
    <div className="section-title"><span className="glyph"><Activity size={16} /></span><h2>{t("Signal desk")}</h2></div>
    <label className="subtle field-label">{t("Timeframe policy")}
      <select value={policy} onChange={(event) => onPolicy(event.target.value as "auto" | "manual")}>
        <option value="manual">{t("Timeframe")}</option><option value="auto">{t("Auto")}</option>
      </select>
    </label>
    {signal && <div className="signal-result">
      <div className="signal-status">
        <strong className={signal.direction === "BUY" ? "positive" : signal.direction === "SELL" ? "negative" : ""}>{t(signal.direction === "NO_TRADE" ? "No trade" : signal.direction)}</strong>
        <span className="badge" dir="ltr">{preset?.timeframe ?? signal.status}</span>
      </div>
      {signal.synthetic && <p className="subtle sample-copy">{t("Synthetic example for chart and paper testing")}</p>}
      {preset && <dl className="level-list">
        <KeyValue label={t("Entry")} value={preset.entry} /><KeyValue label={t("Stop loss")} value={preset.stop_loss} />
        {preset.take_profits.map((value, index) => <KeyValue key={index} label={`${t("Take profit")} ${index + 1}`} value={value} />)}
      </dl>}
      <dl className="level-list evidence">
        <KeyValue label={t("Observed win rate")} value={percent(signal.observed_win_rate)} />
        <KeyValue label={t("Calibrated probability")} value={percent(signal.calibrated_probability)} />
        {(signal.validation_sample_size ?? signal.sample_size) !== undefined && <KeyValue label={t("Samples")} value={signal.validation_sample_size ?? signal.sample_size} />}
        {signal.expires_at && <KeyValue label={t("Expires")} value={displayTime(signal.expires_at)} />}
      </dl>
      {signal.rejection_reasons.length > 0 && <ul className="reason-list">{signal.rejection_reasons.map((reason) => <li key={reason}>{reason.replaceAll("_", " ")}</li>)}</ul>}
      {signal.timeframe_candidates && <details className="timeframe-evidence"><summary>{t("Timeframe comparison")}</summary><pre dir="ltr">{JSON.stringify(signal.timeframe_candidates, null, 2)}</pre></details>}
      {preset && <button className="primary full" type="button" disabled={!available || pending || applied} onClick={apply}>
        {applied ? <Check size={15} /> : <ArrowUpRight size={15} />}{t(applied ? "Applied to chart" : "Apply setup")}
      </button>}
    </div>}
    <ErrorText error={displayError} />
    <button className={signal ? "secondary full" : "primary full"} type="button" disabled={pending} onClick={analyze}>
      <Activity size={15} />{t("Analyze setup")}{pending ? "…" : ""}
    </button>
  </section>;
}

export function PaperTicket({ t, instrument, timeframe, signal, ready, onDetails, details, asOf }: {
  t: Translator;
  instrument: Instrument | undefined;
  timeframe: string;
  signal: Signal | null;
  ready: boolean;
  onDetails: (details: WalletDetails | null) => void;
  details: WalletDetails | null;
  asOf?: number;
}) {
  const [wallets, setWallets] = useState<Wallet[]>([]);
  const [walletId, setWalletId] = useState("");
  const [newWallet, setNewWallet] = useState(false);
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("10000");
  const [currency, setCurrency] = useState("USD");
  const [sideChoice, setSide] = useState<"BUY" | "SELL">("BUY");
  const [quantity, setQuantity] = useState("");
  const [orderType, setOrderType] = useState<"MARKET" | "LIMIT">("MARKET");
  const [limit, setLimit] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [receipt, setReceipt] = useState(false);
  const previous = useRef<{ key: string; payload: string } | null>(null);
  const scope = useRef({ walletId, asOf });
  useEffect(() => { scope.current = { walletId, asOf }; }, [walletId, asOf]);
  const canWrite = ready && !pending;
  const portfolioReady = details?.wallet.id === walletId;

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    api<Wallet[]>("/wallets").then((value) => {
      if (!cancelled) {
        setWallets(value);
        setWalletId((current) => current && value.some((wallet) => wallet.id === current) ? current : value[0]?.id ?? "");
      }
    }).catch((failure) => { if (!cancelled) setError(errorMessage(failure)); });
    return () => { cancelled = true; };
  }, [ready]);

  useEffect(() => {
    if (!walletId) return;
    let cancelled = false;
    api<WalletDetails>(portfolioPath(walletId, asOf)).then((value) => {
      if (!cancelled) { onDetails(value); setError(null); }
    }).catch((failure) => { if (!cancelled) { onDetails(null); setError(errorMessage(failure)); } });
    return () => { cancelled = true; };
  }, [walletId, onDetails, asOf]);

  useEffect(() => {
    setQuantity("");
    setLimit("");
    setSide("BUY");
    setOrderType("MARKET");
  }, [instrument?.id, timeframe]);

  useEffect(() => {
    if (!signal?.preset || signal.direction === "NO_TRADE") return;
    setSide(signal.direction);
    setOrderType("MARKET");
    setLimit(signal.preset.entry);
    setReceipt(false);
  }, [signal]);

  function key(payload: unknown) {
    const encoded = JSON.stringify(payload);
    if (previous.current?.payload !== encoded) previous.current = { payload: encoded, key: crypto.randomUUID() };
    return previous.current.key;
  }

  async function createWallet(event: React.FormEvent) {
    event.preventDefault();
    if (!canWrite) return;
    setPending(true);
    setError(null);
    const input = { name: name.trim() || undefined, amount, currency: currency.toUpperCase() };
    try {
      const result = await api<Wallet | { wallet: Wallet }>("/wallets", post("POST", { ...input, idempotency_key: key(input) }));
      const wallet = "wallet" in result ? result.wallet : result;
      setWallets((current) => [...current.filter((entry) => entry.id !== wallet.id), wallet]);
      setWalletId(wallet.id);
      setNewWallet(false);
      previous.current = null;
    } catch (failure) {
      setError(errorMessage(failure));
    } finally { setPending(false); }
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!canWrite || !instrument?.synthetic || !walletId || !portfolioReady) return;
    const input = {
      instrument_id: instrument.id, timeframe, confirmed: true, side: sideChoice, quantity,
      order_type: orderType, limit_price: orderType === "LIMIT" ? limit : undefined,
      signal_id: signal?.direction === sideChoice ? signal.signal_id : undefined, as_of: asOf,
    };
    setPending(true);
    setError(null);
    setReceipt(false);
    try {
      await api(`/wallets/${encodeURIComponent(walletId)}/orders`, post("POST", { ...input, idempotency_key: key({ walletId, ...input }) }));
      const fresh = await api<WalletDetails>(portfolioPath(walletId, asOf));
      if (scope.current.walletId === walletId && scope.current.asOf === asOf) { onDetails(fresh); setReceipt(true); }
      previous.current = null;
      setQuantity("");
    } catch (failure) {
      setError(errorMessage(failure));
    } finally { setPending(false); }
  }

  async function advance() {
    if (!walletId || !instrument?.synthetic || !canWrite || !portfolioReady) return;
    setPending(true);
    setError(null);
    try {
      await api(`/wallets/${encodeURIComponent(walletId)}/advance`, post("POST", { instrument_id: instrument.id, timeframe, as_of: asOf }));
      const fresh = await api<WalletDetails>(portfolioPath(walletId, asOf));
      if (scope.current.walletId === walletId && scope.current.asOf === asOf) onDetails(fresh);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally { setPending(false); }
  }

  async function suggestedQuantity() {
    if (!signal || !walletId || !canWrite || !portfolioReady) return;
    setPending(true);
    setError(null);
    try {
      const result = await api<{ suggested_quantity: string }>("/presets/paper-draft", post("POST", {
        wallet_id: walletId, signal_id: signal.signal_id, as_of: asOf,
      }));
      if (scope.current.walletId === walletId && scope.current.asOf === asOf) setQuantity(result.suggested_quantity);
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setPending(false); }
  }

  return <section className="inspector-section paper-ticket">
    <div className="section-title"><span className="glyph"><WalletCards size={16} /></span><h2>{t("Paper ticket")}</h2>
      <button className="icon-btn title-end" type="button" title={t("New virtual wallet")} aria-label={t("New virtual wallet")} aria-expanded={newWallet}
        onClick={() => setNewWallet((open) => !open)}><Plus size={16} /></button>
    </div>
    {asOf !== undefined && <p className="notice">{t("Paper replay portfolio")}</p>}
    {instrument && !instrument.synthetic && <p className="notice">{t("Only fixture markets support paper orders")}</p>}
    <ErrorText error={error} />
    {newWallet || !wallets.length ? <form className="stack" onSubmit={createWallet}>
      <label>{t("Wallet name")}<input value={name} onChange={(event) => setName(event.target.value)} placeholder={t("New virtual wallet")} maxLength={70} /></label>
      <div className="field-pair">
        <label>{t("Starting capital")}<input dir="ltr" required inputMode="decimal" pattern="[0-9]+([.][0-9]+)?" value={amount} onChange={(event) => setAmount(event.target.value)} /></label>
        <label>{t("Currency")}<input dir="ltr" required pattern="[A-Za-z0-9]{2,12}" value={currency} onChange={(event) => setCurrency(event.target.value)} /></label>
      </div>
      <button className="secondary full" type="submit" disabled={!canWrite}><Plus size={15} />{t("Create wallet")}</button>
    </form> : <form className="stack" onSubmit={submit}>
      <label>{t("Paper simulation")}
        <select value={walletId} onChange={(event) => { setWalletId(event.target.value); onDetails(null); setReceipt(false); }}>
          {wallets.map((wallet) => <option value={wallet.id} key={wallet.id}>{wallet.name} · {wallet.currency}</option>)}
        </select>
      </label>
      {details?.wallet.id === walletId && <dl className="level-list">
        <KeyValue label={t("Cash")} value={money(details.cash)} />
        <KeyValue label={t("Realized P&L")} value={money(details.realized_pnl)} />
      </dl>}
      <div className="field-pair">
        <label>{t("Side")}<select value={sideChoice} onChange={(event) => setSide(event.target.value as "BUY" | "SELL")}>
          <option value="BUY">{t("BUY")}</option><option value="SELL">{t("SELL")}</option></select></label>
        <label>{t("Quantity")}<input dir="ltr" required inputMode="decimal" pattern="[0-9]+([.][0-9]+)?" value={quantity}
          placeholder={instrument?.quantity_step ?? ""} onChange={(event) => setQuantity(event.target.value)} /></label>
      </div>
      <label>{t("Order type")}<select value={orderType} onChange={(event) => setOrderType(event.target.value as "MARKET" | "LIMIT")}>
        <option value="MARKET">{t("Market")}</option><option value="LIMIT">{t("Limit")}</option></select></label>
      {orderType === "LIMIT" && <label>{t("Limit price")}<input dir="ltr" required inputMode="decimal" pattern="[0-9]+([.][0-9]+)?" value={limit} onChange={(event) => setLimit(event.target.value)} /></label>}
      {signal?.direction === "BUY" && sideChoice === "BUY" && instrument?.synthetic && <button className="secondary full" type="button"
        disabled={!canWrite || !portfolioReady} onClick={() => void suggestedQuantity()}>{t("Suggest risk-sized quantity")}</button>}
      <button className={sideChoice === "BUY" ? "primary full" : "danger full"} type="submit" disabled={!canWrite || !instrument?.synthetic || !portfolioReady}>
        {t(sideChoice === "BUY" ? "Confirm simulated BUY" : "Confirm simulated SELL")}
      </button>
      {details?.orders.some(activeOrder) &&
        <button className="secondary full" type="button" disabled={!canWrite} onClick={advance}>{t("Refresh data")}</button>}
      {receipt && <p className="notice positive" role="status">{t("Paper order recorded")}</p>}
    </form>}
  </section>;
}

export function PaperLedger({ t, details, onDetails, asOf }: { t: Translator; details: WalletDetails | null; onDetails: (value: WalletDetails | null) => void; asOf?: number }) {
  const [tab, setTab] = useState<"Orders" | "Fills" | "Positions" | "Ledger">("Orders");
  const [error, setError] = useState<string | null>(null);
  const scope = useRef({ id: details?.wallet.id, asOf });
  useEffect(() => { scope.current = { id: details?.wallet.id, asOf }; }, [details?.wallet.id, asOf]);
  if (!details) return <p className="muted">{t("Choose or create a wallet")}</p>;
  const positions = Array.isArray(details.positions) ? details.positions : Object.entries(details.positions ?? {}).map(([instrument, data]) => ({
    instrument, ...(typeof data === "object" && data != null ? data : { quantity: data }),
  }));
  const rows = { Orders: details.orders, Fills: details.fills, Positions: positions, Ledger: details.ledger }[tab];
  const detailsId = details.wallet.id;

  async function cancel(order: Record<string, unknown>) {
    setError(null);
    const path = `/wallets/${encodeURIComponent(detailsId)}`;
    try {
      await api(`${path}/orders/${encodeURIComponent(String(order.id ?? order.order_id))}`, { method: "DELETE" });
      const fresh = await api<WalletDetails>(portfolioPath(detailsId, asOf));
      if (scope.current.id === detailsId && scope.current.asOf === asOf) onDetails(fresh);
    } catch (failure) { setError(errorMessage(failure)); }
  }

  return <>
    <div className="panel-tabs">{(["Orders", "Fills", "Positions", "Ledger"] as const).map((name) =>
      <button type="button" key={name} onClick={() => setTab(name)} aria-pressed={tab === name}>{t(name)}</button>)}</div>
    <ErrorText error={error} />
    <RecordTable rows={rows ?? []} t={t} action={tab === "Orders" ? (order) => activeOrder(order)
      ? <button className="secondary" type="button" onClick={() => void cancel(order)}>{t("Cancel")}</button> : null : undefined} />
  </>;
}

export function DataCoverage({ t, coverage, instrument }: { t: Translator; coverage: Coverage | null; instrument: Instrument | undefined }) {
  if (!instrument || !coverage) return <p className="muted">{t("No observations")}</p>;
  return <dl className="key-grid">
    <KeyValue label={t("Market identity")} value={instrument.id} /><KeyValue label={t("Source")} value={coverage.source} />
    <KeyValue label={t("First")} value={displayTime(coverage.available_start)} /><KeyValue label={t("Latest")} value={displayTime(coverage.available_end)} />
    <KeyValue label={t("Observations")} value={coverage.count} /><KeyValue label={t("Gaps")} value={Array.isArray(coverage.gaps) ? coverage.gaps.length : coverage.gaps} />
    <KeyValue label={t("License")} value={coverage.license} /><KeyValue label={t("Calendar")} value={coverage.calendar} />
  </dl>;
}

function EquityChart({ points, label }: { points: Point[]; label: string }) {
  const plot = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = plot.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;
    const values = points.filter(({ value }) => value != null && Number.isFinite(Number(value)));
    if (values.length < 2) return;
    const draw = () => {
      const ratio = window.devicePixelRatio || 1;
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      canvas.width = width * ratio;
      canvas.height = height * ratio;
      context.scale(ratio, ratio);
      const min = Math.min(...values.map(({ value }) => Number(value)));
      const max = Math.max(...values.map(({ value }) => Number(value)));
      const span = values[values.length - 1].time - values[0].time || 1;
      context.strokeStyle = "#26363a";
      for (const fraction of [.25, .5, .75]) {
        context.beginPath();
        context.moveTo(0, fraction * height);
        context.lineTo(width, fraction * height);
        context.stroke();
      }
      context.strokeStyle = "#52d8b5";
      context.lineWidth = 2;
      context.beginPath();
      values.forEach((point, index) => {
        const x = 6 + (point.time - values[0].time) / span * (width - 12);
        const y = height - 8 - (max === min ? .5 : (Number(point.value) - min) / (max - min)) * (height - 16);
        if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
      });
      context.stroke();
    };
    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    draw();
    return () => observer.disconnect();
  }, [points]);
  return <div className="equity-chart" dir="ltr"><h3>{label}</h3><canvas ref={plot} role="img" aria-label={label} /></div>;
}

export function ResearchPanel({ t, instrument, timeframe, asOf, ready }: { t: Translator; instrument: Instrument | undefined; timeframe: string; asOf: number | undefined; ready: boolean }) {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [strategy, setStrategy] = useState("");
  const [result, setResult] = useState<Backtest | null>(null);
  const [models, setModels] = useState<Record<string, unknown>[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [capital, setCapital] = useState("10000");
  const [fees, setFees] = useState("10");
  const [slippage, setSlippage] = useState("5");
  const lookup = useRef({ instrumentId: instrument?.id, timeframe, asOf });
  useEffect(() => { lookup.current = { instrumentId: instrument?.id, timeframe, asOf }; }, [instrument?.id, timeframe, asOf]);
  const modelRows = models.filter((model) => asOf === undefined || (
    typeof model.context === "object" && model.context != null &&
    typeof (model.context as Record<string, unknown>).coverage_end === "number" &&
    Number((model.context as Record<string, unknown>).coverage_end) <= asOf
  )).map((model) => {
    const context = model.context as Record<string, unknown> | undefined;
    const result = model.result as Record<string, unknown> | undefined;
    return {
      experiment: model.experiment_id,
      market: context?.instrument_id,
      timeframe: context?.timeframe,
      coverage_end: displayTime(context?.coverage_end as number | undefined),
      observations: context?.observations,
      lifecycle: model.lifecycle,
      status: result?.status,
      shadow_candidate: result?.shadow_candidate,
    };
  });

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    api<Strategy[]>("/strategies").then((values) => { if (!cancelled) { setStrategies(values); setStrategy(values[0]?.id ?? ""); } })
      .catch((failure) => { if (!cancelled) setError(errorMessage(failure)); });
    api<Record<string, unknown>[] | { experiments: Record<string, unknown>[] }>("/models").then((values) => {
      if (!cancelled) setModels(Array.isArray(values) ? values : values.experiments ?? []);
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [ready]);

  useEffect(() => {
    setResult(null);
  }, [instrument?.id, timeframe, asOf]);

  async function run(model: boolean) {
    if (!instrument) return;
    setPending(true);
    setError(null);
    const base = { instrument_id: instrument.id, timeframe, as_of: asOf };
    try {
      const isCurrent = () => lookup.current.instrumentId === instrument.id && lookup.current.timeframe === timeframe && lookup.current.asOf === asOf;
      if (model) {
        const value = await api<Record<string, unknown>>("/models/experiments", post("POST", base));
        if (isCurrent()) setModels((prior) => [value, ...prior]);
      } else {
        const value = await api<Backtest>("/backtests", post("POST", { ...base, strategy_id: strategy, capital, fee_bps: fees, slippage_bps: slippage }));
        if (isCurrent()) setResult(value);
      }
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setPending(false); }
  }

  return <div className="page-panel">
    <div className="page-heading"><FlaskConical size={20} /><h1>{t("Research")}</h1></div>
    <ErrorText error={error} />
    <form className="study-controls" onSubmit={(event) => { event.preventDefault(); void run(false); }}>
      <label>{t("Strategy")}<select value={strategy} onChange={(event) => setStrategy(event.target.value)}>
        {strategies.map((entry) => <option key={entry.id} value={entry.id}>{entry.name} · {entry.version}</option>)}
      </select></label>
      <label>{t("Starting capital")}<input dir="ltr" type="number" step="any" min=".01" required value={capital} onChange={(event) => setCapital(event.target.value)} /></label>
      <label>{t("Fee (bps)")}<input dir="ltr" type="number" step="any" min="0" required value={fees} onChange={(event) => setFees(event.target.value)} /></label>
      <label>{t("Slippage (bps)")}<input dir="ltr" type="number" step="any" min="0" required value={slippage} onChange={(event) => setSlippage(event.target.value)} /></label>
      <button className="primary" type="submit" disabled={!instrument || !strategy || pending}>{t("Run backtest")}</button>
      {instrument?.synthetic && <span className="badge amber">{t("Synthetic data")}</span>}
    </form>
    {result && <section className="study-result">
      <h2>{t("Backtest")}</h2>
      <dl className="key-grid">{Object.entries(result.metrics).map(([key, value]) => <KeyValue key={key} label={key.replaceAll("_", " ")} value={value} />)}</dl>
      {result.equity.length > 1 && <EquityChart points={result.equity} label={t("Equity")} />}
      <RecordTable rows={result.trades} t={t} />
    </section>}
    <section className="study-result">
      <div className="section-title"><h2>{t("Training experiments")}</h2><button className="secondary title-end" type="button"
        disabled={!instrument || pending || !(instrument.training_archive || instrument.synthetic)}
        onClick={() => void run(true)}>{t("Run experiment")}</button></div>
      {instrument && !instrument.training_archive && !instrument.synthetic &&
        <p className="muted">{t("Select the historical XAU/USD market to train.")}</p>}
      {modelRows.length ? <RecordTable rows={modelRows} t={t} /> : <p className="muted">{t("No saved experiments")}</p>}
    </section>
  </div>;
}

export function CompanionPanel({ t, signal, active }: { t: Translator; signal: Signal | null; active: boolean }) {
  const [hosts, setHosts] = useState<Host[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    let cancelled = false;
    api<Host[]>("/hosts").then((values) => { if (!cancelled) setHosts(values); })
      .catch((failure) => { if (!cancelled) setError(errorMessage(failure)); });
    return () => { cancelled = true; };
  }, []);

  const payload = active && signal?.preset ? { signal_id: signal.signal_id, synthetic: signal.synthetic,
    expires_at: signal.expires_at, direction: signal.direction, ...signal.preset } : null;
  const manifest = payload ? JSON.stringify(payload, null, 2) : "";

  async function copy() {
    try {
      await navigator.clipboard.writeText(manifest);
      setCopied(true);
    } catch (failure) { setError(errorMessage(failure)); }
  }

  function download() {
    const url = URL.createObjectURL(new Blob([manifest], { type: "application/json" }));
    const anchor = Object.assign(document.createElement("a"), { href: url, download: "tradebot-chart-preset.json" });
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return <div className="page-panel">
    <div className="page-heading"><ArrowUpRight size={20} /><h1>{t("External chart companion")}</h1></div>
    <ErrorText error={error} />
    {payload ? <div className="companion-manifest">
      <div className="study-controls"><button className="secondary" type="button" onClick={() => void copy()}><Clipboard size={16} />{t(copied ? "Preset copied" : "Copy levels")}</button>
        <button className="secondary" type="button" onClick={download}><Download size={16} />{t("Export preset")}</button></div>
      <pre dir="ltr">{manifest}</pre>
    </div> : <p className="muted">{t("Get current setup on Terminal to copy levels.")}</p>}
    <h2>{t("Host capabilities")}</h2>
    <div className="host-grid">{hosts.map((host) => <section key={host.host}>
      <h3>{host.label ?? host.host} <small>{host.version}</small></h3>
      <dl>{Object.entries(host.capabilities).map(([key, value]) => <KeyValue key={key} label={key.replaceAll("_", " ")} value={value} />)}</dl>
      {host.limitations.length > 0 && <ul className="reason-list">{host.limitations.map((value) => <li key={value}>{value}</li>)}</ul>}
    </section>)}</div>
  </div>;
}

const settingsFields: { key: keyof Pick<Settings, "target_observed_win_rate" | "min_calibrated_probability" | "min_closed_trades" | "max_acceptable_drawdown" | "quote_max_age_seconds" | "risk_per_paper_trade">;
  label: Message; step: number; min: number; max: number }[] = [
  { key: "target_observed_win_rate", label: "Minimum observed win rate", step: .01, min: .5, max: .99 },
  { key: "min_calibrated_probability", label: "Minimum calibrated probability", step: .01, min: .5, max: .99 },
  { key: "min_closed_trades", label: "Minimum closed trades", step: 1, min: 30, max: 10000 },
  { key: "max_acceptable_drawdown", label: "Maximum drawdown", step: .01, min: .01, max: .8 },
  { key: "quote_max_age_seconds", label: "Quote maximum age (seconds)", step: 1, min: 10, max: 3600 },
  { key: "risk_per_paper_trade", label: "Risk per paper trade", step: .001, min: .001, max: .10 },
];

export function SettingsPanel({ t, settings, onSaved }: { t: Translator; settings: Settings | null; onSaved: (settings: Settings) => void }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setSaved(false);
    const data = new FormData(event.currentTarget);
    const body = Object.fromEntries(settingsFields.map(({ key }) => [key, Number(data.get(key))]));
    const allowed = data.getAll("timeframe");
    if (!allowed.length) { setError(t("Allowed timeframes")); return; }
    setPending(true);
    try {
      onSaved(await api<Settings>("/settings", post("PATCH", { ...body, allowed_timeframes: allowed })));
      setSaved(true);
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setPending(false); }
  }

  return <div className="page-panel">
    <div className="page-heading"><ChevronDown size={20} /><h1>{t("Settings")}</h1></div>
    <ErrorText error={error} />
    {settings ? <form className="settings-form" onSubmit={save}>
      {settingsFields.map(({ key, label, step, min, max }) => <label key={key}>{t(label)}<input name={key} type="number" dir="ltr"
        min={min} max={max} step={step} defaultValue={settings[key]} required /></label>)}
      <fieldset><legend>{t("Allowed timeframes")}</legend>
        {["5m", "15m", "1h", "4h", "1d"].map((timeframe) => <label key={timeframe}><input type="checkbox" name="timeframe"
          value={timeframe} defaultChecked={settings.allowed_timeframes.includes(timeframe)} /> <bdi>{timeframe}</bdi></label>)}
      </fieldset>
      <button type="submit" className="primary" disabled={pending}>{t("Save settings")}</button>
      {saved && <p role="status" className="notice positive">{t("Settings saved")}</p>}
    </form> : <p className="muted">{t("Could not load settings")}</p>}
  </div>;
}
