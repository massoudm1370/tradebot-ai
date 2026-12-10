"""Request schemas and per-session filter defaults."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Timeframe = Literal["5m", "15m", "1h", "4h", "1d"]
TimeframeChoice = Literal["AUTO", "5m", "15m", "1h", "4h", "1d"]
Id = Annotated[str, Field(min_length=1, max_length=200)]
IdempotencyKey = Annotated[str, Field(min_length=1, max_length=120)]
DecimalString = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[+-]?[0-9]+(?:\.[0-9]+)?$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9]{1,11}$")]
Epoch = Annotated[int, Field(gt=0)]
Rate = Annotated[float, Field(ge=0.5, le=0.99)]
Sample = Annotated[int, Field(ge=30, le=10000)]
Drawdown = Annotated[float, Field(ge=0.01, le=0.8)]
QuoteAge = Annotated[int, Field(ge=10, le=3600)]
Timeframes = Annotated[list[Timeframe], Field(min_length=1, max_length=5)]
Locale = Literal["en", "fa"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Settings(Input):
    target_observed_win_rate: Rate = 0.90
    min_calibrated_probability: Rate = 0.90
    min_closed_trades: Sample = 200
    max_acceptable_drawdown: Drawdown = 0.10
    quote_max_age_seconds: QuoteAge = 120
    allowed_timeframes: Timeframes = Field(default_factory=lambda: ["5m", "15m", "1h", "4h", "1d"])
    locale: Locale = "en"
    risk_per_paper_trade: Annotated[float, Field(gt=0, le=0.10)] = 0.01
    version: int = 1


class SettingsPatch(Input):
    target_observed_win_rate: Rate | None = None
    min_calibrated_probability: Rate | None = None
    min_closed_trades: Sample | None = None
    max_acceptable_drawdown: Drawdown | None = None
    quote_max_age_seconds: QuoteAge | None = None
    allowed_timeframes: Timeframes | None = None
    locale: Locale | None = None
    risk_per_paper_trade: Annotated[float, Field(gt=0, le=0.10)] | None = None


class Window(Input):
    instrument_id: Id
    timeframe: Timeframe
    as_of: Epoch | None = None


class IndicatorRequest(Window):
    indicator_id: Id
    parameters: dict[str, int | float | str] | None = None


class BacktestRequest(Window):
    strategy_id: Id
    capital: DecimalString = "10000"
    fee_bps: DecimalString = "10"
    slippage_bps: DecimalString = "5"


class WalletRequest(Input):
    name: Annotated[str, Field(min_length=1, max_length=80)] = "Paper portfolio"
    amount: DecimalString
    currency: Currency = "USD"
    idempotency_key: IdempotencyKey


class FundingRequest(Input):
    amount: DecimalString
    currency: Currency
    idempotency_key: IdempotencyKey


class PaperOrderRequest(Window):
    side: Literal["BUY", "SELL"]
    quantity: DecimalString
    confirmed: Literal[True]
    idempotency_key: IdempotencyKey
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    limit_price: DecimalString | None = None
    signal_id: Id | None = None


    @field_validator("confirmed", mode="before")
    @classmethod
    def require_explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("Confirm the simulated order with a JSON true value")
        return value


class PresetRequest(Input):
    signal_id: Id
    as_of: Epoch | None = None


class PaperDraftRequest(PresetRequest):
    wallet_id: Id
