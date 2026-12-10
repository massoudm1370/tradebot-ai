import { strict as assert } from "node:assert";
import test from "node:test";
import { canApplySignal, changeLayout, configureSignal, defaults, restore, serialize, visibleBars } from "../src/lib/workspace.ts";
import type { Bar, Signal } from "../src/lib/contracts.ts";

const first = { id: "demo:crypto_spot:BTC-USD", timeframes: ["5m", "1h"], synthetic: true };
const second = { id: "test:crypto_spot:BTC-USD", timeframes: ["15m"], synthetic: false };
const signal: Signal = {
  signal_id: "example",
  direction: "BUY",
  status: "DEMO",
  synthetic: true,
  generated_at: 1700000000,
  expires_at: 1700003600,
  rejection_reasons: [],
  preset: {
    instrument_id: first.id, timeframe: "5m", indicators: [{ id: "ema", parameters: { length: 42, source: "close" } }],
    entry: "16.01", stop_loss: "14.00", take_profits: ["18.02", "20.03"],
  },
};
const bar = (time: number, close = "1.00"): Bar => ({ time, open: close, close, high: close, low: close, volume: "100.0" });

test("layout persists four independent charts but strips expiring signals", () => {
  const extended = changeLayout(defaults(first.id), 4, [first, second]);
  assert.equal(extended.charts[1].instrumentId, second.id);
  assert.equal(extended.charts[1].timeframe, "15m");
  extended.charts[0].drawings = [{ id: "a", kind: "horizontal", anchors: [{ time: 60, price: 42 }], visible: true, label: "example" }];
  extended.charts[0].signal = signal;
  const restored = restore(serialize(extended));
  assert.ok(restored);
  assert.deepEqual(restored.charts[0].drawings, extended.charts[0].drawings);
  assert.equal(restored.charts[0].signal, null);
  assert.equal(restore(JSON.stringify({ ...extended, active: 12 })), null);
});

test("applying a preset changes the timeframe and indicator parameters exactly once", () => {
  const current = defaults(first.id).charts[0];
  const next = configureSignal(current, signal);
  assert.equal(next.timeframe, "5m");
  assert.deepEqual(next.indicators[0].parameters, { length: 42, source: "close" });
  assert.equal(configureSignal(next, signal), next);
});

test("wrong venues, missing indicators, noncausal and expired signals cannot apply", () => {
  assert.equal(canApplySignal(signal, 1700000001, new Set(["ema"]), first), true);
  assert.equal(canApplySignal(signal, 1699999999, new Set(["ema"]), first), false);
  assert.equal(canApplySignal(signal, 1700003600, new Set(["ema"]), first), false);
  assert.equal(canApplySignal(signal, 1700000001, new Set(["ema"]), second), false);
  assert.equal(canApplySignal(signal, 1700000001, new Set(), first), false);
  assert.equal(canApplySignal({ ...signal, preset: { ...signal.preset!, take_profits: ["14.00"] } }, 1700000001, new Set(["ema"]), first), false);
});

test("replay stepping and rewind expose only bars before the cursor", () => {
  const tape = [bar(60), bar(120), bar(180, "999.00")];
  assert.deepEqual(visibleBars(tape, 1), [tape[0]]);
  assert.deepEqual(visibleBars(tape, 2), [tape[0], tape[1]]);
  assert.deepEqual(visibleBars(tape, 1), [tape[0]]);
  assert.equal(visibleBars(tape, null), tape);
});
