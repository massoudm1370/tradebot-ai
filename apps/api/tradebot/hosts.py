"""Read-only host capability negotiation and installation-scoped visual feed."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock

from .market import TIMEFRAMES


_INSTALL_HOSTS = {"mt5", "ctrader"}
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_INSTRUMENT_ID = re.compile(r"[A-Za-z0-9:_.@/+\-]{1,160}")
_HOST_SYMBOL = re.compile(r"[A-Za-z0-9_.@#/+\-]{1,40}")
_PRICE = re.compile(r"[0-9]{1,13}(?:\.[0-9]{1,14})?")
_PRINTABLE = re.compile(r"[ -<>-~]{1,100}")
_VISUAL_OPS = (
    "select_symbol",
    "set_timeframe",
    "add_indicator",
    "apply_indicator_parameters",
    "draw_levels",
    "show_signal_panel",
    "native_order_draft",
)


def capability_matrix() -> list[dict]:
    """Describe implemented paths; availability is never an application receipt."""
    rows = (
        (
            "tradebot", "TradeBot web", "1", ("SUPPORTED",) * 7,
            ("Paper simulation is the only order draft supported by this application.",),
        ),
        (
            "tradingview", "TradingView Pine", "Pine v6",
            ("MANUAL", "NOT_SUPPORTED", "MANUAL", "MANUAL", "MANUAL", "MANUAL", "NOT_SUPPORTED"),
            (
                "Pine calculates its own levels. Transfer backend levels manually using script inputs.",
                "Pine cannot fetch the TradeBot feed or change the website chart timeframe.",
                "Open the TradeBot companion alongside the chart for evidence and export.",
            ),
        ),
        (
            "mt5", "MetaTrader 5", "Visual EA v1",
            ("SUPPORTED", "SUPPORTED", "SUPPORTED", "SUPPORTED", "SUPPORTED", "SUPPORTED", "NOT_SUPPORTED"),
            (
                "Requires an HTTPS allowlist and an explicit, matching broker symbol mapping.",
                "Native close-price EMA overlay supports one length per preset. Other indicators use the companion export.",
                "WebRequest requires an EA or script and is unavailable in Strategy Tester.",
            ),
        ),
        (
            "ctrader", "cTrader Desktop", "Visual plugin v1 / cTrader 5.8+",
            ("SUPPORTED", "SUPPORTED", "MANUAL", "MANUAL", "SUPPORTED", "SUPPORTED", "NOT_SUPPORTED"),
            (
                "Requires an explicit, matching broker symbol mapping on cTrader Windows or Mac.",
                "Indicator parameters are available in the companion export for manual entry.",
            ),
        ),
        (
            "generic", "Other platforms", "Copy and export",
            ("MANUAL", "MANUAL", "MANUAL", "MANUAL", "MANUAL", "MANUAL", "NOT_SUPPORTED"),
            ("Copy instrument, timeframe, indicators, and levels into a compatible chart manually.",),
        ),
    )
    out = []
    for host, label, version, values, limitations in rows:
        capabilities = dict(zip(_VISUAL_OPS, values, strict=True))
        capabilities.update(
            read_backend_ai_signal="SUPPORTED" if host in {"tradebot", *_INSTALL_HOSTS} else "NOT_SUPPORTED",
            draw_backend_ml_levels="SUPPORTED" if host in {"tradebot", *_INSTALL_HOSTS} else "MANUAL",
            real_order_submission="NOT_SUPPORTED",
        )
        if host == "tradingview":
            capabilities.update(draw_backend_ml_levels="NOT_SUPPORTED", draw_pine_computed_levels="SUPPORTED")
        out.append({
            "host": host,
            "label": label,
            "version": version,
            "read_only": True,
            "symbol_mapping_status": "NATIVE" if host == "tradebot" else (
                "INSTALLATION_REQUIRED" if host in _INSTALL_HOSTS else "MANUAL"
            ),
            "capabilities": capabilities,
            "limitations": list(limitations),
        })
    return out


def preview_host_operations(host: str, instrument_id: str, timeframe: str, binding: HostBinding | None = None) -> dict:
    """Preview host operations without asserting that any platform change occurred."""
    capability = next((row for row in capability_matrix() if row["host"] == host), None)
    if capability is None:
        raise ValueError("Unknown chart host")
    if _INSTRUMENT_ID.fullmatch(instrument_id) is None or timeframe not in TIMEFRAMES:
        raise ValueError("Invalid chart preset identity")
    mapped = binding is not None and (binding.host, binding.instrument_id, binding.timeframe) == (
        host, instrument_id, timeframe,
    )
    operations = []
    for operation in _VISUAL_OPS:
        support = capability["capabilities"][operation]
        state = "ready" if support == "SUPPORTED" else support.lower()
        if state == "ready" and host in _INSTALL_HOSTS and not mapped:
            state = "mapping_required"
        operations.append({"operation": operation, "state": state})
    return {
        "host": host,
        "instrument_id": instrument_id,
        "timeframe": timeframe,
        "symbol_mapping_status": "MATCHED" if mapped else capability["symbol_mapping_status"],
        "operations": operations,
    }


@dataclass(frozen=True)
class HostBinding:
    host: str
    instrument_id: str
    host_symbol: str
    timeframe: str
    price_tick: Decimal
    max_quote_age_seconds: int = 120

    @classmethod
    def load(cls, row: dict) -> HostBinding:
        host = row["host"]
        instrument_id = row["instrument_id"]
        host_symbol = row["host_symbol"]
        timeframe = row["timeframe"]
        tick = _price(row["price_tick"])
        max_age = row.get("max_quote_age_seconds", 120)
        if (
            host not in _INSTALL_HOSTS
            or _INSTRUMENT_ID.fullmatch(instrument_id) is None
            or instrument_id.startswith("demo:")
            or _HOST_SYMBOL.fullmatch(host_symbol) is None
            or timeframe not in TIMEFRAMES
            or tick is None
            or type(max_age) is not int
            or not 1 <= max_age <= 3600
        ):
            raise ValueError("Invalid visual host binding")
        return cls(host, instrument_id, host_symbol, timeframe, tick, max_age)


class CompanionRegistry:
    """Store digests for narrowly scoped visual feed tokens."""

    def __init__(self, installs: tuple[tuple[str, HostBinding], ...] = ()):
        self._installs = installs
        self._last_request: dict[int, float] = {}
        self._lock = Lock()

    @property
    def configured(self) -> bool:
        return bool(self._installs)

    @classmethod
    def from_env(cls) -> CompanionRegistry:
        raw = os.getenv("TRADEBOT_COMPANION_INSTALLS")
        return cls.from_json(raw) if raw else cls()

    @classmethod
    def from_json(cls, raw: str) -> CompanionRegistry:
        try:
            rows = json.loads(raw)
            if not isinstance(rows, list) or len(rows) > 100:
                raise ValueError("Invalid installation list")
            installs = []
            seen = set()
            for row in rows:
                digest = row["token_sha256"]
                if _DIGEST.fullmatch(digest) is None or digest in seen:
                    raise ValueError("Invalid token digest")
                binding = HostBinding.load(row)
                installs.append((digest, binding))
                seen.add(digest)
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError("Invalid TRADEBOT_COMPANION_INSTALLS configuration") from error
        return cls(tuple(installs))

    def authenticate(self, authorization: str | None) -> HostBinding | None:
        if not isinstance(authorization, str):
            return None
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or _TOKEN.fullmatch(token) is None:
            return None
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        match = None
        for saved_digest, binding in self._installs:
            if hmac.compare_digest(digest, saved_digest):
                match = binding
        return match

    def allow_request(self, binding: HostBinding, *, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        with self._lock:
            install = id(binding)
            last = self._last_request.get(install)
            if last is not None and current - last < 3:
                return False
            self._last_request[install] = current
            return True

    def render(self, binding: HostBinding, signal: dict, instrument: dict, *, now: int | None = None) -> str | None:
        """Serialize a verified, current, compatible visual preset, or return no overlay."""
        current = int(time.time()) if now is None else now
        quality = signal.get("data_quality")
        if (
            signal.get("status") != "ELIGIBLE"
            or signal.get("eligible") is not True
            or signal.get("synthetic") is not False
            or instrument.get("synthetic") is not False
            or signal.get("instrument_id") != binding.instrument_id
            or instrument.get("id") != binding.instrument_id
            or signal.get("selected_timeframe") != binding.timeframe
            or not isinstance(quality, dict)
            or quality.get("fresh") is not True
            or quality.get("synthetic") is not False
        ):
            return None

        quote = signal.get("quote_timestamp")
        generated = signal.get("generated_at")
        expiry = signal.get("expires_at")
        if any(type(timestamp) is not int for timestamp in (quote, generated, expiry)):
            return None
        expiry = min(expiry, quote + binding.max_quote_age_seconds)
        if not 0 < quote <= generated <= current < expiry:
            return None

        direction = signal.get("direction")
        tick = _price(signal.get("price_tick"))
        if (
            not isinstance(direction, str)
            or direction not in {"BUY", "SELL"}
            or tick != binding.price_tick
            or _price(instrument.get("tick_size")) != tick
            or signal.get("quote_currency") != instrument.get("quote_currency")
        ):
            return None

        targets = signal.get("take_profits")
        if not isinstance(targets, list) or not 1 <= len(targets) <= 3:
            return None
        raw_prices = [signal.get("entry"), signal.get("stop_loss"), *targets]
        prices = [_price(value) for value in raw_prices]
        if any(value is None or value / tick > 10**12 or value % tick for value in prices):
            return None
        entry, stop, *profits = prices
        if direction == "BUY" and not stop < entry < profits[0]:
            return None
        if direction == "SELL" and not profits[0] < entry < stop:
            return None
        if profits != sorted(profits, reverse=direction == "SELL"):
            return None

        signal_id = signal.get("signal_id")
        revision = signal.get("signal_version")
        venue = instrument.get("venue")
        data_source = quality.get("source")
        if (
            not isinstance(signal_id, str)
            or _INSTRUMENT_ID.fullmatch(signal_id) is None
            or type(revision) is not int
            or not 1 <= revision <= 10**9
            or not _wire_text(venue)
            or not _wire_text(data_source)
        ):
            return None

        ema_length, manual_indicators = _indicator_fields(signal.get("indicators"), binding.host)
        tp1, tp2, tp3 = [*targets, *([""] * (3 - len(targets)))]
        fields = {
            "schema": "tradebot.visual.v1",
            "synthetic": "0",
            "host": binding.host,
            "instrument_id": binding.instrument_id,
            "venue": venue,
            "symbol": binding.host_symbol,
            "timeframe": binding.timeframe,
            "signal_id": signal_id,
            "revision": str(revision),
            "quote_epoch": str(quote),
            "expires_epoch": str(expiry),
            "direction": direction,
            "tick": format(tick, "f"),
            "entry": raw_prices[0],
            "stop_loss": raw_prices[1],
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "ema_length": str(ema_length),
            "manual_indicators": manual_indicators,
            "source": data_source,
        }
        return "\n".join(f"{key}={value}" for key, value in fields.items())


def _price(value: object) -> Decimal | None:
    if isinstance(value, str) and _PRICE.fullmatch(value):
        price = Decimal(value)
        if price > 0:
            return price
    return None


def _wire_text(value: object) -> bool:
    return isinstance(value, str) and _PRINTABLE.fullmatch(value) is not None


def _indicator_fields(indicators: object, host: str) -> tuple[int, str]:
    ema_length = 0
    manual = []
    if not isinstance(indicators, list):
        return ema_length, ""
    for indicator in indicators[:16]:
        if not isinstance(indicator, dict):
            continue
        name = indicator.get("id")
        if not isinstance(name, str) or re.fullmatch(r"[a-z0-9_]{1,24}", name) is None:
            continue
        params = indicator.get("parameters", {})
        if host == "mt5" and name == "ema" and not ema_length and isinstance(params, dict):
            length = params.get("length")
            if (
                type(length) is int
                and 2 <= length <= 500
                and params.get("source", "close") == "close"
                and set(params) <= {"length", "source"}
            ):
                ema_length = length
                continue
        details = []
        if isinstance(params, dict):
            for key, value in list(params.items())[:5]:
                if not isinstance(key, str) or re.fullmatch(r"[a-z0-9_]{1,24}", key) is None:
                    continue
                if type(value) not in {int, float, str}:
                    continue
                text = str(value)
                if len(text) <= 24 and _wire_text(text):
                    details.append(f"{key}: {text}")
        description = f"{name} ({', '.join(details)})" if details else name
        if description not in manual:
            manual.append(description)
    return ema_length, ", ".join(manual)[:100]
