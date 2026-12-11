"""Closed-bar storage with explicit, immutable dataset provenance."""

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import random
import re
import sqlite3
import time
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
BAR_FIELDS = ("time", "open", "high", "low", "close", "volume")
ASSET_CLASSES = {"crypto_spot", "dex_token", "equity", "etf", "forex"}
ADJUSTMENTS = {"raw", "split", "dividend", "split_dividend", "unknown"}
DEMO_END = 1767225600  # 2026-01-01T00:00:00Z, reproducible fixture end.
DEMO_COUNT = 600
DEMO_SOURCE = "Synthetic demo fixture"
DIMENSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,95}\Z")
SOLANA_MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}\Z")
EVM_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\Z")
MAX_IMPORT_ROWS = 100_000


class MarketDataProvider(Protocol):
    """Historical provider contract deliberately exposes read-only data methods."""

    read_only: bool
    source: str
    license: str

    def bars(self, instrument: Mapping, timeframe: str, *, start: int, end: int) -> list[dict]: ...


def _decimal(value: object, field: str, *, zero_ok: bool = False) -> Decimal:
    if isinstance(value, bool) or len(str(value)) > 96:
        raise ValueError(f"Invalid {field}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"Invalid {field}") from error
    if not number.is_finite() or number < 0 or (number == 0 and not zero_ok):
        raise ValueError(f"Invalid {field}")
    if number != 0 and (number.adjusted() > 19 or number.as_tuple().exponent < -24):
        raise ValueError(f"Unsupported precision or magnitude for {field}")
    return number


def _number_text(value: Decimal) -> str:
    if not value:
        return "0"
    rendered = format(value, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _dimension(value: str, field: str) -> str:
    if not isinstance(value, str) or not DIMENSION.fullmatch(value):
        raise ValueError(f"Invalid {field}")
    return value


def _text(value: str, field: str, length: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > length:
        raise ValueError(f"Invalid {field}")
    return value.strip()


def timestamp(value: object) -> int:
    """Parse integral UTC seconds or an ISO-8601 datetime with explicit offset."""
    if isinstance(value, bool):
        raise ValueError("Invalid timestamp")
    if isinstance(value, int):
        result = value
    elif isinstance(value, datetime):
        return timestamp(value.isoformat())
    elif isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 11:
        result = int(value)
    elif isinstance(value, str) and len(value) <= 64:
        try:
            instant = datetime.fromisoformat(value)
            if instant.utcoffset() is None or instant.microsecond:
                raise ValueError("Expected an offset and whole seconds")
            seconds = instant.timestamp()
            if not seconds.is_integer():
                raise ValueError("Expected whole epoch seconds")
            result = int(seconds)
        except (ValueError, OverflowError) as error:
            raise ValueError("Expected UTC seconds or ISO-8601 with offset") from error
    else:
        raise ValueError("Invalid timestamp")
    if not 0 <= result <= 32_503_680_000:
        raise ValueError("Timestamp out of range; expected seconds, not milliseconds")
    return result


def timeframe_seconds(timeframe: str) -> int:
    try:
        return TIMEFRAMES[timeframe]
    except (KeyError, TypeError) as error:
        raise ValueError("Unsupported timeframe") from error


def make_instrument(
    *, venue: str, asset_class: str, symbol: str, base_currency: str, quote_currency: str,
    tick_size: object, quantity_step: object, chain: str | None = None,
    contract: str | None = None, calendar: str = "unknown", market_timezone: str = "UTC",
    source: str = "Imported datasets",
) -> dict:
    """Build an identity from venue, asset class and (for DEX) chain + contract."""
    venue = _dimension(venue, "venue").lower()
    if venue == "demo":
        raise ValueError("Demo namespace is reserved")
    if asset_class not in ASSET_CLASSES:
        raise ValueError("Unsupported asset class")
    symbol = _dimension(symbol, "symbol").upper()
    instrument_id = f"{venue}:{asset_class}:{symbol}"
    if asset_class == "dex_token":
        chain = _dimension(chain, "chain").lower()
        contract = _dimension(contract, "contract")
        if chain == "solana" and not SOLANA_MINT.fullmatch(contract):
            raise ValueError("Invalid Solana mint")
        if EVM_ADDRESS.fullmatch(contract):
            contract = contract.lower()
        instrument_id = f"{venue}:{asset_class}:{chain}:{contract}:{symbol}"
    elif chain is not None or contract is not None:
        raise ValueError("Only DEX instruments use chain/contract identity")
    market_timezone = _text(market_timezone, "timezone", 65)
    try:
        ZoneInfo(market_timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("Expected an IANA market timezone") from error
    if calendar == "24/7" and asset_class not in {"crypto_spot", "dex_token"}:
        raise ValueError("Session-dependent markets require a market calendar")
    return {
        "id": instrument_id, "symbol": symbol, "venue": venue, "asset_class": asset_class,
        "tick_size": _number_text(_decimal(tick_size, "tick size")),
        "quantity_step": _number_text(_decimal(quantity_step, "quantity step")),
        "base_currency": _dimension(base_currency, "base currency").upper(),
        "quote_currency": _dimension(quote_currency, "quote currency").upper(),
        "chain": chain, "contract": contract, "calendar": _text(calendar, "calendar", 80),
        "market_timezone": market_timezone, "synthetic": False,
        "source": _text(source, "source", 200),
    }


def _demo_instrument(symbol: str, asset_class: str, denomination: str, tick: str, step: str) -> dict:
    metadata = make_instrument(
        venue="fixture", asset_class=asset_class, symbol=symbol, base_currency=denomination,
        quote_currency="USD", tick_size=tick, quantity_step=step,
        calendar="24/7" if asset_class == "crypto_spot" else "synthetic UTC weekdays",
        source=DEMO_SOURCE,
    )
    return {**metadata, "id": f"demo:{asset_class}:{symbol}", "venue": "demo", "synthetic": True,
            "timeframes": list(TIMEFRAMES) if asset_class == "crypto_spot" else ["1d"]}


DEMO_INSTRUMENTS = (
    _demo_instrument("BTC-USD", "crypto_spot", "BTC", "0.01", "0.000001"),
    _demo_instrument("ETH-USD", "crypto_spot", "ETH", "0.01", "0.0001"),
    _demo_instrument("SPY", "equity", "SPY", "0.01", "0.001"),
    _demo_instrument("EUR-USD", "forex", "EUR", "0.00001", "1"),
)
DEMO_BASE = {"BTC-USD": 65_000, "ETH-USD": 3_300, "SPY": 490, "EUR-USD": 1.075}


@lru_cache(maxsize=12)
def _demo_bars(symbol: str, timeframe: str) -> tuple[tuple, ...]:
    """Deterministic, explicitly synthetic market paths per fixture time series."""
    randomizer = random.Random(f"tradebot-v3:{symbol}:{timeframe}")
    step = timeframe_seconds(timeframe)
    base = DEMO_BASE[symbol]
    scale = 5 if symbol == "EUR-USD" else 2
    close = base * .9
    bar_time = DEMO_END
    times = []
    while len(times) < DEMO_COUNT:
        if symbol not in {"SPY", "EUR-USD"} or datetime.fromtimestamp(bar_time - 1, timezone.utc).weekday() < 5:
            times.append(bar_time)
        bar_time -= step
    result = []
    for index, bar_time in enumerate(reversed(times)):
        previous = close
        trend = (0.0011, -0.0007, 0.0004, 0.0014, -0.0012, 0.0007)[index // 28 % 6]
        volatility = 0.0011 if symbol == "EUR-USD" else 0.0058
        close = max(base * .4, previous * (1 + trend + randomizer.gauss(0, volatility)))
        high = max(previous, close) * (1 + randomizer.uniform(.0002, volatility))
        low = min(previous, close) * (1 - randomizer.uniform(.0002, volatility))
        volume = randomizer.lognormvariate(5, .45) * (1 + abs(close / previous - 1) * 55)
        result.append((bar_time, *(f"{v:.{scale}f}" for v in (previous, high, low, close)), f"{volume:.4f}"))
    return tuple(result)


def _validate_bar(row: Mapping, step: int, *, as_of: int, calendar: str) -> tuple:
    if not isinstance(row, Mapping) or any(row.get(field) is None for field in BAR_FIELDS):
        raise ValueError("Each bar requires time, open, high, low, close and volume")
    close_at = timestamp(row["time"])
    if close_at > as_of:
        raise ValueError("Future or unclosed bar")
    if calendar == "24/7" and close_at % step:
        raise ValueError("24/7 bar close is not aligned to the requested UTC timeframe")
    opened, high, low, close = (_decimal(row[field], field) for field in BAR_FIELDS[1:5])
    volume = _decimal(row["volume"], "volume", zero_ok=True)
    if high < max(opened, close, low) or low > min(opened, close):
        raise ValueError("OHLC range is inconsistent")
    return close_at, *(_number_text(value) for value in (opened, high, low, close, volume))


def _in_windows(windows: list[tuple], starts: list[int], point: int) -> bool:
    index = bisect_right(starts, point) - 1
    return index >= 0 and point < windows[index][1]


class MarketStore:
    def __init__(self, db_path: str | Path):
        self._file = str(db_path)
        self._memory = self._file == ":memory:"
        if self._memory:
            self._file = f"file:market-{uuid4().hex}?mode=memory&cache=shared"
            self._keeper = sqlite3.connect(self._file, uri=True, check_same_thread=False)
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS market_instruments (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS market_series (
                    instrument_id TEXT NOT NULL REFERENCES market_instruments(id), timeframe TEXT NOT NULL,
                    source TEXT NOT NULL, license TEXT NOT NULL, adjustment TEXT NOT NULL,
                    PRIMARY KEY (instrument_id, timeframe)
                );
                CREATE TABLE IF NOT EXISTS market_imports (
                    sha TEXT NOT NULL, instrument_id TEXT NOT NULL, timeframe TEXT NOT NULL,
                    imported_at INTEGER NOT NULL, requested_start INTEGER,
                    PRIMARY KEY (instrument_id, timeframe, sha),
                    FOREIGN KEY (instrument_id, timeframe) REFERENCES market_series(instrument_id, timeframe)
                );
                CREATE TABLE IF NOT EXISTS market_backfills (
                    instrument_id TEXT NOT NULL, timeframe TEXT NOT NULL,
                    requested_start INTEGER NOT NULL, next_start INTEGER NOT NULL,
                    PRIMARY KEY (instrument_id, timeframe, requested_start),
                    FOREIGN KEY (instrument_id, timeframe) REFERENCES market_series(instrument_id, timeframe)
                );
                CREATE TABLE IF NOT EXISTS market_calendar_ranges (
                    instrument_id TEXT NOT NULL REFERENCES market_instruments(id),
                    covered_start INTEGER NOT NULL, covered_end INTEGER NOT NULL,
                    source TEXT NOT NULL, sha TEXT NOT NULL,
                    PRIMARY KEY (instrument_id, covered_start)
                );
                CREATE TABLE IF NOT EXISTS market_sessions (
                    instrument_id TEXT NOT NULL, open_time INTEGER NOT NULL, close_time INTEGER NOT NULL,
                    covered_start INTEGER NOT NULL,
                    PRIMARY KEY (instrument_id, open_time),
                    FOREIGN KEY (instrument_id, covered_start)
                        REFERENCES market_calendar_ranges(instrument_id, covered_start)
                );
                CREATE TABLE IF NOT EXISTS market_bars (
                    instrument_id TEXT NOT NULL, timeframe TEXT NOT NULL, time INTEGER NOT NULL,
                    open TEXT NOT NULL, high TEXT NOT NULL, low TEXT NOT NULL, close TEXT NOT NULL,
                    volume TEXT NOT NULL, import_sha TEXT NOT NULL,
                    PRIMARY KEY (instrument_id, timeframe, time),
                    FOREIGN KEY (instrument_id, timeframe, import_sha)
                        REFERENCES market_imports(instrument_id, timeframe, sha)
                );
            """)

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self._file, uri=self._memory, timeout=10)) as db:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def register_instrument(self, **metadata) -> dict:
        instrument = make_instrument(**metadata)
        payload = json.dumps(instrument, sort_keys=True)
        with self._connection() as db:
            db.execute("INSERT OR IGNORE INTO market_instruments VALUES (?, ?)", (instrument["id"], payload))
            (saved,) = db.execute("SELECT payload FROM market_instruments WHERE id = ?", (instrument["id"],)).fetchone()
            if payload != saved:
                raise ValueError("Instrument metadata is immutable")
        return self.instrument(instrument["id"])

    def instrument(self, instrument_id: str) -> dict:
        for item in self.instruments():
            if item["id"] == instrument_id:
                return item
        raise KeyError(f"Unknown instrument {instrument_id}")

    def instruments(self) -> list[dict]:
        with self._connection() as db:
            instruments = db.execute("SELECT id, payload FROM market_instruments ORDER BY id").fetchall()
            series = db.execute("SELECT instrument_id, timeframe FROM market_series").fetchall()
        timeframes: dict[str, set[str]] = {}
        for instrument_id, timeframe in series:
            timeframes.setdefault(instrument_id, set()).add(timeframe)
        return [
            *({**demo, "timeframes": list(demo["timeframes"])} for demo in DEMO_INSTRUMENTS),
            *({**json.loads(raw), "timeframes": [tf for tf in TIMEFRAMES if tf in timeframes.get(identifier, ())]}
              for identifier, raw in instruments),
        ]

    def register_sessions(self, instrument_id: str, windows: Iterable[Mapping], *,
                          covered_start: int | str, covered_end: int | str, source: str) -> dict:
        """Record immutable, half-open UTC session windows with explicit coverage bounds."""
        instrument = self.instrument(instrument_id)
        if instrument["synthetic"] or instrument["calendar"] in {"24/7", "unknown"}:
            raise ValueError("Session windows require an imported instrument with a named calendar")
        start, end = timestamp(covered_start), timestamp(covered_end)
        if end <= start:
            raise ValueError("Session coverage must be ordered")
        source = _text(source, "calendar source", 200)
        parsed = []
        for window in windows:
            if len(parsed) >= MAX_IMPORT_ROWS or not isinstance(window, Mapping) or set(window) != {"open", "close"}:
                raise ValueError("Session windows require open and close fields within the import row limit")
            opened, closed = timestamp(window["open"]), timestamp(window["close"])
            if not start <= opened < closed <= end:
                raise ValueError("Session must be inside the stated coverage bounds")
            parsed.append((opened, closed))
        parsed.sort()
        if any(left[1] > right[0] for left, right in zip(parsed, parsed[1:])):
            raise ValueError("Session windows overlap")
        digest = hashlib.sha256(json.dumps(parsed, separators=(",", ":")).encode()).hexdigest()
        starts = [row[0] for row in parsed]
        key = (instrument_id, start, end, source, digest)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            overlapping = db.execute("""
                SELECT instrument_id, covered_start, covered_end, source, sha FROM market_calendar_ranges
                WHERE instrument_id=? AND covered_start < ? AND covered_end > ?
            """, (instrument_id, end, start)).fetchall()
            if overlapping and overlapping != [key]:
                raise ValueError("Calendar coverage ranges cannot overlap")
            if not overlapping:
                old_bars = db.execute("SELECT DISTINCT time FROM market_bars WHERE instrument_id=? AND time>? AND time<=?",
                                      (instrument_id, start, end))
                if any(not _in_windows(parsed, starts, close_at - 1) for (close_at,) in old_bars):
                    raise ValueError("Calendar conflicts with stored candle close times")
                db.execute("INSERT INTO market_calendar_ranges VALUES (?, ?, ?, ?, ?)", key)
                db.executemany("INSERT INTO market_sessions VALUES (?, ?, ?, ?)",
                               ((instrument_id, opened, closed, start) for opened, closed in parsed))
        return {"instrument_id": instrument_id, "covered_start": start, "covered_end": end,
                "source": source, "window_count": len(parsed), "sha256": digest}

    def session_status(self, instrument_id: str, *, as_of: int | str | None = None) -> dict:
        """Calendar status only. A 24/7 schedule does not verify real venue availability."""
        instrument = self.instrument(instrument_id)
        instant = int(time.time()) if as_of is None else timestamp(as_of)
        status = "UNKNOWN"
        source = None
        if instrument["calendar"] == "24/7":
            status, source = "OPEN", "24/7 scheduled market hours"
        elif not instrument["synthetic"]:
            with self._connection() as db:
                covered = db.execute("""
                    SELECT source FROM market_calendar_ranges
                    WHERE instrument_id=? AND covered_start<=? AND covered_end>?
                """, (instrument_id, instant, instant)).fetchone()
                if covered:
                    (source,) = covered
                    opened = db.execute("""
                        SELECT 1 FROM market_sessions WHERE instrument_id=? AND open_time<=? AND close_time>?
                    """, (instrument_id, instant, instant)).fetchone()
                    status = "OPEN" if opened else "CLOSED"
        return {"market_session_status": status, "calendar": instrument["calendar"],
                "source": source, "as_of": instant, "synthetic": instrument["synthetic"]}

    def bars(self, instrument_id: str, timeframe: str, *, as_of: int | str | None = None,
             limit: int | None = None) -> list[dict]:
        timeframe_seconds(timeframe)
        cutoff = int(time.time()) if as_of is None else min(timestamp(as_of), int(time.time()))
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
            raise ValueError("Limit must be a positive integer")
        instrument = self.instrument(instrument_id)
        if instrument["synthetic"]:
            if timeframe not in instrument["timeframes"]:
                return []
            result = [row for row in _demo_bars(instrument["symbol"], timeframe) if row[0] <= cutoff]
            return [dict(zip(BAR_FIELDS, row)) for row in (result if limit is None else result[-limit:])]
        with self._connection() as db:
            rows = db.execute("""
                SELECT time, open, high, low, close, volume FROM market_bars
                WHERE instrument_id = ? AND timeframe = ? AND time <= ? ORDER BY time DESC LIMIT ?
            """, (instrument_id, timeframe, cutoff, -1 if limit is None else limit)).fetchall()
        return [dict(zip(BAR_FIELDS, row)) for row in reversed(rows)]

    def import_csv(self, instrument_id: str, timeframe: str, content: str, *, source: str,
                   license: str, adjustment: str = "unknown", requested_start: int | str | None = None) -> dict:
        if not isinstance(content, str) or len(content) > 25_000_000:
            raise ValueError("CSV exceeds the 25 MB character limit")
        content = content.removeprefix("\ufeff")
        reader = csv.DictReader(io.StringIO(content), strict=True)
        try:
            if sorted(reader.fieldnames or []) != sorted(BAR_FIELDS):
                raise ValueError("CSV headers must be time,open,high,low,close,volume")
            return self.import_bars(instrument_id, timeframe, reader, source=source, license=license,
                                    adjustment=adjustment, requested_start=requested_start,
                                    import_sha=hashlib.sha256(content.encode()).hexdigest())
        except csv.Error as error:
            raise ValueError(f"Malformed CSV: {error}") from error

    def import_parquet(self, instrument_id: str, timeframe: str, path: str | Path, *, source: str,
                       license: str, adjustment: str = "unknown", requested_start: int | str | None = None) -> dict:
        """Optional local-file importer. Timestamp columns use the same CSV contract."""
        try:
            from pyarrow.parquet import ParquetFile
        except ImportError as error:
            raise ValueError("Optional Parquet import requires pyarrow") from error
        file = Path(path)
        if file.stat().st_size > 50_000_000:
            raise ValueError("Parquet file exceeds 50 MB limit")
        with file.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
            handle.seek(0)
            parquet = ParquetFile(handle)
            if parquet.metadata.num_rows > MAX_IMPORT_ROWS or sorted(parquet.schema_arrow.names) != sorted(BAR_FIELDS):
                raise ValueError("Parquet must use the exact OHLCV schema and row limit")
            rows = (row for batch in parquet.iter_batches(columns=list(BAR_FIELDS)) for row in batch.to_pylist())
            return self.import_bars(instrument_id, timeframe, rows, source=source, license=license,
                                    adjustment=adjustment, requested_start=requested_start, import_sha=digest)

    def backfill_cursor(self, instrument_id: str, timeframe: str, *, requested_start: int) -> int:
        """Only a completed, earlier-starting provider page advances a resume cursor."""
        with self._connection() as db:
            (next_start,) = db.execute("""
                SELECT max(next_start) FROM market_backfills
                WHERE instrument_id=? AND timeframe=? AND requested_start <= ?
            """, (instrument_id, timeframe, requested_start)).fetchone()
        return max(requested_start, next_start or requested_start)

    def archive_summary(self, instrument_id: str, timeframe: str, *, start: int, end: int) -> dict:
        """Measure available closed bars and cadence gaps, including scheduled closures."""
        step = timeframe_seconds(timeframe)
        with self._connection() as db:
            count, first, last, gaps, largest = db.execute("""
                WITH series AS (
                    SELECT time, time - lag(time) OVER (ORDER BY time) AS elapsed
                    FROM market_bars
                    WHERE instrument_id=? AND timeframe=? AND time BETWEEN ? AND ?
                )
                SELECT count(*), min(time), max(time),
                    count(CASE WHEN elapsed > ? THEN 1 END), max(elapsed)
                FROM series
            """, (instrument_id, timeframe, start, end, step)).fetchone()
        return {"count": count, "first": first, "last": last, "gaps_including_closures": gaps,
                "longest_interval_seconds": largest}

    def import_bars(self, instrument_id: str, timeframe: str, rows: Iterable[Mapping], *, source: str,
                    license: str, adjustment: str = "unknown", requested_start: int | str | None = None,
                    import_sha: str | None = None, backfill_page: bool = False,
                    include_coverage: bool = True) -> dict:
        instrument = self.instrument(instrument_id)
        if instrument["synthetic"]:
            raise ValueError("Synthetic fixtures cannot be replaced or mixed with imported bars")
        series = (_text(source, "source", 200), _text(license, "license", 250), adjustment)
        if adjustment not in ADJUSTMENTS:
            raise ValueError("Unsupported corporate-action adjustment")
        step = timeframe_seconds(timeframe)
        now = int(time.time())
        validated: dict[int, tuple] = {}
        for index, row in enumerate(rows):
            if index >= MAX_IMPORT_ROWS:
                raise ValueError(f"Imports are limited to {MAX_IMPORT_ROWS} rows")
            if isinstance(row, Mapping) and None in row:
                raise ValueError("CSV row contains unexpected columns")
            bar = _validate_bar(row, step, as_of=now, calendar=instrument["calendar"])
            duplicate = validated.setdefault(bar[0], bar)
            if duplicate != bar:
                raise ValueError(f"Conflicting records at {bar[0]}")
        if not validated:
            raise ValueError("No closed bars in import")
        normalized = sorted(validated.values())
        if import_sha is None:
            import_sha = hashlib.sha256(json.dumps(normalized, separators=(",", ":")).encode()).hexdigest()
        if not re.fullmatch(r"[0-9a-f]{64}", import_sha):
            raise ValueError("Expected SHA-256 import hash")
        start = None if requested_start is None else timestamp(requested_start)
        if start is not None and start > normalized[0][0]:
            raise ValueError("Requested start is after the first supplied bar")
        if backfill_page and start is None:
            raise ValueError("Backfill page requires an explicit requested start")
        key = (instrument_id, timeframe)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            first, last = normalized[0][0] - 1, normalized[-1][0] - 1
            ranges = db.execute("""
                SELECT covered_start, covered_end FROM market_calendar_ranges
                WHERE instrument_id=? AND covered_start<=? AND covered_end>? ORDER BY covered_start
            """, (instrument_id, last, first)).fetchall()
            if ranges:
                windows = db.execute("""
                    SELECT open_time, close_time FROM market_sessions
                    WHERE instrument_id=? AND open_time<=? AND close_time>? ORDER BY open_time
                """, (instrument_id, last, first)).fetchall()
                range_starts = [row[0] for row in ranges]
                open_starts = [row[0] for row in windows]
                for close_at in validated:
                    insession = close_at - 1  # A close exactly on the boundary belongs to the ending session.
                    if _in_windows(ranges, range_starts, insession) and not _in_windows(windows, open_starts, insession):
                        raise ValueError(f"Candle closes outside the sourced market schedule at {close_at}")
            db.execute("INSERT OR IGNORE INTO market_series VALUES (?, ?, ?, ?, ?)", (*key, *series))
            stored = db.execute("SELECT source, license, adjustment FROM market_series WHERE instrument_id=? AND timeframe=?", key).fetchone()
            if stored != series:
                raise ValueError("Series provenance differs. Register the source as a separate venue dataset.")
            db.execute("INSERT OR IGNORE INTO market_imports VALUES (?, ?, ?, ?, ?)", (import_sha, *key, now, start))
            # Never modify preexisting values, even when a provider corrects them.
            compare = """
                SELECT time, open, high, low, close, volume FROM market_bars
                WHERE instrument_id=? AND timeframe=? AND time BETWEEN ? AND ?
            """
            existing = db.execute(compare, (*key, normalized[0][0], normalized[-1][0]))
            for previous in existing:
                incoming = validated.get(previous[0])
                if incoming is not None and incoming != previous:
                    raise ValueError(f"Conflicting immutable stored bar at {previous[0]}")
            written = db.executemany("INSERT OR IGNORE INTO market_bars VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                     ((*key, *bar, import_sha) for bar in normalized)).rowcount
            if backfill_page:
                db.execute("""
                    INSERT INTO market_backfills VALUES (?, ?, ?, ?)
                    ON CONFLICT(instrument_id, timeframe, requested_start) DO UPDATE
                    SET next_start=max(market_backfills.next_start, excluded.next_start)
                """, (*key, start, normalized[-1][0] + 1))
        result = {"inserted": written, "duplicates": len(normalized) - written, "import_sha": import_sha}
        if include_coverage:
            result["coverage"] = self.coverage(instrument_id, timeframe)
        return result

    def coverage(self, instrument_id: str, timeframe: str) -> dict:
        step = timeframe_seconds(timeframe)
        instrument = self.instrument(instrument_id)
        source = instrument["source"]
        license = "Generated synthetic fixture" if instrument["synthetic"] else None
        adjustment = "unknown"
        requested_start = None
        provenance = []
        calendar_coverage = []
        if instrument["synthetic"]:
            times = [row["time"] for row in self.bars(instrument_id, timeframe)]
        else:
            key = (instrument_id, timeframe)
            with self._connection() as db:
                series = db.execute("SELECT source, license, adjustment FROM market_series WHERE instrument_id=? AND timeframe=?", key).fetchone()
                if series is not None:
                    source, license, adjustment = series
                times = [row[0] for row in db.execute("SELECT time FROM market_bars WHERE instrument_id=? AND timeframe=? ORDER BY time", key)]
                calendar_coverage = [dict(zip(("covered_start", "covered_end", "source", "sha256"), row))
                                     for row in db.execute("""
                    SELECT covered_start, covered_end, source, sha FROM market_calendar_ranges
                    WHERE instrument_id=? ORDER BY covered_start
                """, (instrument_id,))]
                batches = db.execute("""
                    SELECT sha, imported_at, requested_start FROM market_imports
                    WHERE instrument_id=? AND timeframe=? ORDER BY imported_at, sha
                """, key).fetchall()
            provenance = [{"sha256": sha, "imported_at": imported, "requested_start": start}
                          for sha, imported, start in batches]
            requested_start = min((entry[2] for entry in batches if entry[2] is not None), default=None)
        gaps = None
        missing = None
        if instrument["calendar"] == "24/7":
            gaps = [{"after": left, "before": right, "missing_bars": (right - left) // step - 1}
                    for left, right in zip(times, times[1:]) if right - left > step]
            missing = sum(gap["missing_bars"] for gap in gaps)
        return {
            "instrument_id": instrument_id, "timeframe": timeframe, "synthetic": instrument["synthetic"],
            "source": source, "license": license, "calendar": instrument["calendar"],
            "timezone": "UTC", "market_timezone": instrument["market_timezone"], "adjustment": adjustment,
            "count": len(times), "available_start": times[0] if times else None,
            "available_end": times[-1] if times else None, "requested_start": requested_start,
            "gaps": gaps, "missing_bars": missing,
            "gap_percentage": None if missing is None or not times else 100 * missing / (len(times) + missing),
            "provenance": provenance, "calendar_coverage": calendar_coverage, "target_years": 10,
        }
