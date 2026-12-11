"""TradeBot's local research, visual presets and simulated trading API."""

import asyncio
from contextlib import asynccontextmanager, suppress
import hashlib
import json
import os
import time
from decimal import Decimal, ROUND_FLOOR, localcontext
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from . import research
from .contracts import (
    BacktestRequest,
    Epoch,
    FundingRequest,
    Id,
    IndicatorRequest,
    PaperDraftRequest,
    PaperOrderRequest,
    PresetRequest,
    Settings,
    SettingsPatch,
    Timeframe,
    TimeframeChoice,
    WalletRequest,
    Window,
)
from .hosts import CompanionRegistry, capability_matrix
from .gold_archive import is_gold_archive
from .live_market import LICENSE as LIVE_LICENSE, TwelveData
from .market import MarketStore
from .market_providers import ProviderUnavailable
from .paper import PaperError, PaperStore
from .state import SESSION_COOKIE, SESSION_SECONDS, State


def create_app(data_dir: Path | str | None = None) -> FastAPI:
    root = Path(data_dir or os.environ.get("TRADEBOT_DATA_DIR", ".tradebot-data"))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = State(root / "state.sqlite3")
    market = MarketStore(root / "market.sqlite3")
    paper = PaperStore(root / "paper.sqlite3")
    companion = CompanionRegistry.from_env()
    secure_cookies = os.environ.get("TRADEBOT_SECURE_COOKIES") == "1"
    live = TwelveData(os.environ.get("TRADEBOT_TWELVE_DATA_KEY", "").strip())
    real_only = live.enabled or os.environ.get("TRADEBOT_REAL_DATA_ONLY") == "1"

    @asynccontextmanager
    async def lifespan(_app):
        stream_task = asyncio.create_task(live.stream()) if live.enabled else None
        try:
            yield
        finally:
            if stream_task is not None:
                stream_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stream_task

    app = FastAPI(title="TradeBot AI", version="0.1.0", docs_url="/api/docs",
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    api = APIRouter(prefix="/api")

    @app.middleware("http")
    async def restrict_mutations(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("x-tradebot-request") != "1":
                return JSONResponse({"detail": "Missing TradeBot request header"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def browser_session(request: Request, response: Response) -> str:
        owner, cookie = state.session(request.cookies.get(SESSION_COOKIE))
        if cookie is not None:
            response.set_cookie(
                SESSION_COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True,
                secure=secure_cookies, samesite="strict", path="/",
            )
        return owner

    @app.exception_handler(PaperError)
    def paper_error(request: Request, exc: PaperError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ProviderUnavailable)
    def provider_error(request: Request, exc: ProviderUnavailable):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    def cutoff(as_of):
        now = int(time.time())
        if as_of is not None and as_of > now:
            raise HTTPException(422, "An analysis timestamp cannot be in the future")
        return as_of if as_of is not None else now

    def instrument_for(instrument_id):
        if real_only and instrument_id in live.instruments:
            return live.instruments[instrument_id]
        entry = next((item for item in market.instruments() if item["id"] == instrument_id), None)
        if entry is None or real_only and entry["synthetic"]:
            raise HTTPException(404, "Unknown instrument")
        return entry

    def check_timeframe(instrument, timeframe):
        if timeframe not in instrument["timeframes"]:
            raise HTTPException(422, "Timeframe is unavailable for this instrument")

    def get_bars(instrument_id, timeframe, as_of, *, limit=None):
        instrument = instrument_for(instrument_id)
        check_timeframe(instrument, timeframe)
        if instrument.get("live_feed"):
            return live.bars(instrument, timeframe, as_of=cutoff(as_of), limit=limit)
        return market.bars(instrument_id, timeframe, as_of=cutoff(as_of), limit=limit)

    def settings_for(owner):
        return Settings.model_validate(state.settings(owner)).model_dump()

    def analysis(instrument, timeframe, settings, as_of=None):
        now = cutoff(as_of)
        allowed = [frame for frame in instrument["timeframes"] if frame in settings["allowed_timeframes"]]
        requested = allowed if timeframe == "AUTO" else [timeframe] if timeframe in allowed else []
        if not requested:
            raise HTTPException(422, "Timeframe is unavailable or disabled in signal settings")
        bars_by_timeframe = {
            frame: get_bars(instrument["id"], frame, now) for frame in requested
        }
        try:
            return research.plan_signal(
                instrument, bars_by_timeframe, timeframe=timeframe,
                settings=settings | {"allowed_timeframes": requested},
                now=now, synthetic=instrument["synthetic"],
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc

    def eligible_preset(owner, signal_id, as_of):
        saved = state.signal(owner, signal_id)
        if saved is None:
            raise HTTPException(404, "Unknown signal")
        signal, analysis_time = saved
        if analysis_time != as_of:
            raise HTTPException(409, "Signal belongs to a different replay or market clock")
        if signal.get("preset") is None or signal.get("status") not in {"DEMO", "ELIGIBLE"}:
            raise HTTPException(422, "Signal has no applicable chart preset")
        if not signal["generated_at"] <= cutoff(as_of) < signal["expires_at"]:
            raise HTTPException(409, "Signal expired. Request a fresh setup.")
        return signal

    def demo_instrument(instrument_id, timeframe):
        instrument = instrument_for(instrument_id)
        check_timeframe(instrument, timeframe)
        if not instrument["synthetic"]:
            raise HTTPException(422, "Paper tickets currently use the synthetic market dataset")
        return instrument

    @api.get("/health")
    def health():
        return {"status": "ok", "paper_only": True, "version": app.version}

    @api.get("/instruments")
    def instruments():
        stored = [{**item, "training_archive": True} if is_gold_archive(item) else item
                  for item in market.instruments()]
        if not real_only:
            return stored
        return [*live.instruments.values(), *(item for item in stored if not item["synthetic"] and item["timeframes"])]

    @api.get("/quote")
    def quote(instrument_id: Id):
        if not instrument_for(instrument_id).get("live_feed"):
            raise HTTPException(404, "Instrument has no live price feed")
        return live.quote(instrument_id)

    @api.get("/bars")
    def bars(
        instrument_id: Id, timeframe: Timeframe, as_of: Epoch | None = None,
        limit: Annotated[int, Query(ge=1, le=50000)] = 10000,
    ):
        values = get_bars(instrument_id, timeframe, as_of, limit=limit)
        instrument = instrument_for(instrument_id)
        if instrument.get("live_feed"):
            return {"bars": values, "coverage": {
                "source": instrument["source"], "synthetic": False, "license": LIVE_LICENSE,
                "calendar": instrument["calendar"], "session_status": "UNKNOWN",
                "count": len(values), "available_start": values[0]["time"] if values else None,
                "available_end": values[-1]["time"] if values else None, "gaps": None,
            }}
        coverage = market.coverage(instrument_id, timeframe)
        if as_of is not None:
            # At a replay cutoff, omit the full dataset's end, gaps and future counts.
            coverage = {
                key: value for key, value in coverage.items()
                if key in {"source", "synthetic", "license", "calendar", "timezone"}
            }
            coverage.update(
                count=len(values), available_start=values[0]["time"] if values else None,
                available_end=values[-1]["time"] if values else None, gaps=None,
            )
        coverage["session_status"] = market.session_status(instrument_id, as_of=as_of)["market_session_status"]
        return {"bars": values, "coverage": coverage}

    @api.get("/indicators")
    def indicators():
        return research.indicator_catalog()

    @api.post("/indicator-series")
    def indicator_series(body: IndicatorRequest):
        values = get_bars(body.instrument_id, body.timeframe, body.as_of)
        try:
            return research.indicator_series(values, body.indicator_id, body.parameters)
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/strategies")
    def strategies():
        return research.strategy_catalog()

    @api.post("/backtests")
    def backtests(body: BacktestRequest):
        values = get_bars(body.instrument_id, body.timeframe, body.as_of)
        try:
            result = research.backtest(
                values, strategy_id=body.strategy_id, capital=body.capital,
                fee_bps=body.fee_bps, slippage_bps=body.slippage_bps,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return result | {
            "instrument_id": body.instrument_id, "timeframe": body.timeframe,
            "synthetic": instrument_for(body.instrument_id)["synthetic"],
        }

    @api.get("/signals")
    def signals(
        instrument_id: Id, owner: Annotated[str, Depends(browser_session)],
        timeframe: TimeframeChoice = "AUTO", as_of: Epoch | None = None,
    ):
        settings = settings_for(owner)
        result = analysis(instrument_for(instrument_id), timeframe, settings, as_of)
        snapshot = result | {"settings_version": settings["version"]}
        audit = json.dumps([snapshot, as_of], sort_keys=True, allow_nan=False)
        signal_id = hashlib.sha256(audit.encode()).hexdigest()[:32]
        snapshot.update(signal_id=signal_id, id=signal_id)
        if snapshot.get("preset") is not None:
            snapshot["preset"] = snapshot["preset"] | {"signal_id": signal_id}
        state.save_signal(owner, snapshot, as_of)
        return snapshot

    @api.post("/presets/applications")
    def validate_preset(body: PresetRequest, owner: Annotated[str, Depends(browser_session)]):
        signal = eligible_preset(owner, body.signal_id, body.as_of)
        return state.preset_receipt(owner, signal)

    @api.get("/settings")
    def settings(owner: Annotated[str, Depends(browser_session)]):
        return settings_for(owner)

    @api.patch("/settings")
    def change_settings(body: SettingsPatch, owner: Annotated[str, Depends(browser_session)]):
        patch = body.model_dump(exclude_none=True)
        if not patch:
            return settings_for(owner)
        if "allowed_timeframes" in patch:
            patch["allowed_timeframes"] = list(dict.fromkeys(patch["allowed_timeframes"]))
        return state.update_settings(owner, patch, lambda values: Settings.model_validate(values).model_dump())

    @api.get("/wallets")
    def wallets(owner: Annotated[str, Depends(browser_session)]):
        return paper.wallets(owner)

    @api.post("/wallets", status_code=201)
    def wallet(body: WalletRequest, owner: Annotated[str, Depends(browser_session)]):
        return paper.create_wallet(
            owner, body.amount, body.currency, name=body.name, idempotency_key=body.idempotency_key,
        )

    def portfolio(owner, wallet_id, as_of):
        result = paper.snapshot(owner, wallet_id)
        clock = result.get("clock")
        if as_of is not None:
            cutoff(as_of)
            if clock and (clock["mode"] != "replay" or clock["as_of"] > as_of):
                raise HTTPException(409, "Choose an unused portfolio or a replay portfolio at this cursor")
        elif clock and clock["mode"] == "replay":
            raise HTTPException(409, "Open this portfolio from its replay clock")
        return result

    @api.get("/wallets/{wallet_id}")
    def snapshot(wallet_id: Id, owner: Annotated[str, Depends(browser_session)], as_of: Epoch | None = None):
        return portfolio(owner, wallet_id, as_of)

    @api.post("/presets/paper-draft")
    def paper_draft(body: PaperDraftRequest, owner: Annotated[str, Depends(browser_session)]):
        signal = eligible_preset(owner, body.signal_id, body.as_of)
        preset = signal["preset"]
        instrument = demo_instrument(preset["instrument_id"], preset["timeframe"])
        if signal["direction"] != "BUY":
            raise HTTPException(422, "A risk-sized draft requires a simulated long setup")
        wallet = portfolio(owner, body.wallet_id, body.as_of)
        cash = Decimal(wallet["available_cash"].get(instrument["quote_currency"], "0"))
        risk_fraction = Decimal(str(settings_for(owner)["risk_per_paper_trade"]))
        entry = Decimal(preset["entry"])
        stop = Decimal(preset["stop_loss"])
        step = Decimal(instrument["quantity_step"])
        cost_bps = Decimal(signal.get("estimated_costs", {}).get("round_trip_bps", "30"))
        with localcontext() as context:
            context.prec = 128
            modeled_risk = entry - stop + entry * cost_bps / Decimal("10000")
            affordable = cash / (entry * (1 + cost_bps / Decimal("10000")))
            risk_sized = cash * risk_fraction / modeled_risk
            quantity = (min(affordable, risk_sized) / step).to_integral_value(rounding=ROUND_FLOOR) * step
        return {
            "signal_id": body.signal_id, "wallet_id": body.wallet_id, "instrument_id": instrument["id"],
            "timeframe": preset["timeframe"], "side": "BUY", "entry": preset["entry"],
            "stop_loss": preset["stop_loss"], "suggested_quantity": format(quantity, "f"),
            "currency": instrument["quote_currency"], "risk_fraction": str(risk_fraction), "paper_only": True,
        }

    @api.post("/wallets/{wallet_id}/fund")
    def fund(wallet_id: Id, body: FundingRequest, owner: Annotated[str, Depends(browser_session)]):
        return paper.fund(owner, wallet_id, body.amount, body.currency, idempotency_key=body.idempotency_key)

    @api.post("/wallets/{wallet_id}/orders", status_code=201)
    def place(wallet_id: Id, body: PaperOrderRequest, owner: Annotated[str, Depends(browser_session)]):
        instrument = demo_instrument(body.instrument_id, body.timeframe)
        if body.order_type == "LIMIT" and body.limit_price is None:
            raise HTTPException(422, "A limit ticket requires a limit price")
        if body.order_type == "MARKET" and body.limit_price is not None:
            raise HTTPException(422, "A market ticket cannot have a limit price")
        history = get_bars(body.instrument_id, body.timeframe, body.as_of)
        if not history:
            raise HTTPException(422, "No closed candle was available at this time")
        signal = None
        if body.signal_id:
            saved = state.signal(owner, body.signal_id)
            if saved is None or saved[1] != body.as_of:
                raise HTTPException(404, "Unknown signal for this market clock")
            signal = saved[0]
            preset = signal.get("preset")
            if (
                signal.get("status") != "DEMO" or not preset
                or preset["instrument_id"] != body.instrument_id
                or preset["timeframe"] != body.timeframe or signal["direction"] != body.side
            ):
                raise HTTPException(422, "Signal does not match the simulated order")
        return paper.submit(
            owner, wallet_id, instrument, body.side, body.quantity,
            idempotency_key=body.idempotency_key, confirmed=body.confirmed,
            bar=history[-1] | {"source": instrument["source"], "synthetic": True},
            timeframe=body.timeframe, order_type=body.order_type, limit_price=body.limit_price,
            signal=signal,
            market_clock="replay" if body.as_of is not None else "demo", simulation_time=body.as_of,
            validate_new=(lambda: eligible_preset(owner, body.signal_id, body.as_of)) if body.signal_id else None,
        )

    @api.delete("/wallets/{wallet_id}/orders/{order_id}")
    def cancel(wallet_id: Id, order_id: Id, owner: Annotated[str, Depends(browser_session)]):
        return paper.cancel(owner, wallet_id, order_id)

    @api.post("/wallets/{wallet_id}/advance")
    def advance(wallet_id: Id, body: Window, owner: Annotated[str, Depends(browser_session)]):
        instrument = demo_instrument(body.instrument_id, body.timeframe)
        values = get_bars(body.instrument_id, body.timeframe, body.as_of)
        observations = [bar | {"source": instrument["source"], "synthetic": True} for bar in values]
        return paper.advance(
            owner, wallet_id, instrument, observations, timeframe=body.timeframe, as_of=cutoff(body.as_of),
            market_clock="replay" if body.as_of is not None else "demo", simulation_time=body.as_of,
        )

    @api.get("/models")
    def experiments(owner: Annotated[str, Depends(browser_session)]):
        return state.experiments(owner)

    @api.post("/models/experiments", status_code=201)
    def train(body: Window, owner: Annotated[str, Depends(browser_session)]):
        instrument = instrument_for(body.instrument_id)
        if (real_only or not instrument["synthetic"]) and not is_gold_archive(instrument):
            raise HTTPException(422, "Model training requires the stored XAU/USD gold archive")
        values = get_bars(body.instrument_id, body.timeframe, body.as_of)
        try:
            result = research.train_walk_forward(
                values, synthetic=instrument["synthetic"], as_of=body.as_of,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc
        context = body.model_dump() | {
            "synthetic": instrument["synthetic"],
            "source": instrument["source"],
            "coverage_end": values[-1]["time"] if values else None,
            "observations": len(values),
            "dataset_sha256": hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest(),
        }
        return state.save_experiment(owner, result, context)

    @api.get("/hosts")
    def hosts():
        return capability_matrix()

    @api.get("/companion/feed", response_class=PlainTextResponse)
    def feed(authorization: Annotated[str | None, Header()] = None):
        if not companion.configured:
            raise HTTPException(503, "Native companion feed is disabled")
        binding = companion.authenticate(authorization)
        if binding is None:
            raise HTTPException(401, "Invalid companion credential")
        if not companion.allow_request(binding):
            raise HTTPException(429, "Poll limit exceeded", headers={"Retry-After": "3"})
        instrument = instrument_for(binding.instrument_id)
        now = int(time.time())
        if instrument["synthetic"]:
            return Response(status_code=204)
        result = analysis(instrument, binding.timeframe, Settings().model_dump(), now)
        if result.get("status") != "ELIGIBLE":
            return Response(status_code=204)
        wire = companion.render(binding, result, instrument, now=now)
        return PlainTextResponse(wire) if wire is not None else Response(status_code=204)

    app.include_router(api)
    return app
