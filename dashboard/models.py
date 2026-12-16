from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from urllib.parse import urlparse
from pydantic import BaseModel, Field, field_validator, model_validator
from .config import ASSETS


class MarketContext(BaseModel):
    asset: Literal["BTC", "ETH", "SOL", "XRP"]
    title: str = Field(min_length=2, max_length=180)
    # Relative opening-vs-closing-average contracts have no fixed exchange strike.
    # Their opening reference is unknown until the official index average is supplied.
    target: Decimal | None = Field(default=None, gt=0)
    start_at: datetime
    cutoff_at: datetime
    trading_close_at: datetime | None = None
    comparator: Literal["gt", "gte", "lt", "lte"] = "gt"
    settlement_method: Literal["spot", "average", "paired_averages", "other"] = "spot"
    averaging_start_at: datetime | None = None
    settlement_source: str = Field(default="Unverified", min_length=2, max_length=180)
    market_ticker: str | None = Field(default=None, max_length=120)
    market_url: str | None = None
    yes_ask: Decimal | None = Field(default=None, ge=0, le=1)
    no_ask: Decimal | None = Field(default=None, ge=0, le=1)
    rules: str = Field(default="", max_length=7000)
    source: Literal["manual", "kalshi_review", "kalshi_auto", "demo"] = "manual"
    series_ticker: str | None = Field(default=None, max_length=120)
    auto_follow: bool = False
    verified_rules: bool = False
    reference_feed_matches_chart: bool = False

    @field_validator("start_at", "cutoff_at", "averaging_start_at", "trading_close_at")
    @classmethod
    def timezone_aware(cls, v):
        if v is not None and v.tzinfo is None:
            raise ValueError("All timestamps must include UTC offset or Z")
        return v.astimezone(timezone.utc) if v else None

    @field_validator("market_url")
    @classmethod
    def url_safe(cls, v):
        if not v:
            return None
        p = urlparse(v)
        if p.scheme != "https" or p.hostname not in ("kalshi.com", "www.kalshi.com"):
            raise ValueError("Only HTTPS kalshi.com market links are allowed")
        return v

    @model_validator(mode="after")
    def check_times(self):
        if self.cutoff_at <= self.start_at:
            raise ValueError("Cutoff must be after market start")
        if self.trading_close_at is not None and self.trading_close_at < self.start_at:
            raise ValueError("Trading close cannot precede market start")
        if self.target is None and (self.settlement_method != "paired_averages" or not self.market_ticker):
            raise ValueError("Target required unless this is a ticker-linked paired-averages market")
        if self.settlement_method == "average":
            if self.averaging_start_at is None or not self.start_at <= self.averaging_start_at < self.cutoff_at:
                raise ValueError("Averaging markets require averaging_start_at within market window")
        if self.series_ticker and not all(ch.isalnum() or ch in "-_" for ch in self.series_ticker):
            raise ValueError("Invalid Kalshi series ticker")
        if self.market_ticker and not all(ch.isalnum() or ch in "-_" for ch in self.market_ticker):
            raise ValueError("Invalid Kalshi ticker")
        return self

    def comparison(self, price: Decimal) -> bool:
        if self.target is None:
            raise ValueError("No official starting-average target available")
        return {"gt": lambda: price > self.target,
                "gte": lambda: price >= self.target,
                "lt": lambda: price < self.target,
                "lte": lambda: price <= self.target}[self.comparator]()

    def model_json(self) -> dict:
        return self.model_dump(mode="json")
