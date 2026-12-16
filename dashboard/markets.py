"""Strictly read-only Kalshi metadata discovery. Never infers exact settlement semantics."""
import re
import time
import httpx
from .config import ASSETS

BASE = "https://external-api.kalshi.com/trade-api/v2"
# Stable public Kalshi 15-minute crypto series, verified against series metadata
# on each lookup (the actual contract ticker is NEVER constructed locally).
QUARTER_HOUR_SERIES = {"BTC":"KXBTC15M","ETH":"KXETH15M", "SOL":"KXSOL15M", "XRP":"KXXRP15M"}
ASSET_WORDS={"BTC":("bitcoin","btc"),"ETH":("ethereum","eth"),
             "SOL":("solana","sol"),"XRP":("xrp","ripple")}


def safe_ticker(ticker):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{2,120}",ticker or ""):
        raise ValueError("Invalid market ticker")
    return ticker


def classify_contract_rules(rules_primary, rules_secondary, strike_type=None):
    """Conservative display hints. None of these is automatic rule verification.

    A 15-minute CF Benchmarks relative price market compares *two* minute
    averages; a single point-price strike or a single trailing-average model
    would misrepresent its YES conditions.
    """
    raw="\n".join(str(x or "") for x in (rules_primary, rules_secondary))
    low=raw.lower()
    paired=(low.count("simple average")>=2 and
            bool(re.search(r"\b(?:sixty|60) seconds?\b", low)) and
            low.count(" before ")>=2 and "cf benchmarks" in low)
    comp=None
    if paired:
        if "is at least" in low: comp="gte"
        elif "is greater than" in low: comp="gt"
        elif "is at most" in low: comp="lte"
        elif "is less than" in low: comp="lt"
    else:
        comp={"greater":"gt", "greater_or_equal":"gte", "less":"lt",
              "less_or_equal":"lte"}.get(str(strike_type or "").lower())
    idx=re.search(r"CF Benchmarks['’]?\s+([A-Z][A-Z0-9_]{2,30})",raw,re.I)
    source=("CF Benchmarks " + idx.group(1).upper() if idx else "Unverified — review Kalshi contract")
    return {"settlement_method_hint":"paired_averages" if paired else None,
            "comparison_hint":comp, "settlement_source_hint":source,
            "rule_review_required":True}


def market_preview(m):
    """Expose data, not a claim that a market can be modeled with this exchange feed."""
    return {**classify_contract_rules(m.get("rules_primary"), m.get("rules_secondary"), m.get("strike_type")),
            "ticker":m.get("ticker"),"title":m.get("title") or m.get("subtitle"),
            "status":m.get("status"),"open_time":m.get("open_time"),
            "close_time":m.get("close_time"),"expiration_time":m.get("expiration_time"),
            "expected_expiration_time":m.get("expected_expiration_time"),
            "floor_strike":m.get("floor_strike"),"cap_strike":m.get("cap_strike"),
            "strike_type":m.get("strike_type"),"rules_primary":m.get("rules_primary"),
            "rules_secondary":m.get("rules_secondary"),
            "yes_bid_dollars":m.get("yes_bid_dollars"),
            "yes_bid_size_fp":m.get("yes_bid_size_fp"),
            "yes_ask_dollars":m.get("yes_ask_dollars"),
            "yes_ask_size_fp":m.get("yes_ask_size_fp"),
            "no_bid_dollars":m.get("no_bid_dollars"),
            "no_bid_size_fp":m.get("no_bid_size_fp"),
            "no_ask_size_fp":m.get("no_ask_size_fp"),
            "updated_time":m.get("updated_time"),
            "series_ticker":m.get("series_ticker"),
            "no_ask_dollars":m.get("no_ask_dollars"),
            "result":m.get("result"),"is_provisional":m.get("is_provisional"),
            "url":None}


class KalshiReader:
    def __init__(self):
        self.client = httpx.AsyncClient(timeout=10, headers={"User-Agent":"ReadOnly-Crypto-Signal-Dashboard/1.0"})
        self.cached = (0.0, [])

    async def get_ticker(self,ticker):
        ticker = safe_ticker(ticker)
        resp = await self.client.get(f"{BASE}/markets/{ticker}")
        resp.raise_for_status()
        market = resp.json().get("market")
        if not isinstance(market,dict):
            raise ValueError("Kalshi returned no market object")
        preview=market_preview(market)
        if not preview.get("series_ticker"):
            preview["series_ticker"]=next((series for series in QUARTER_HOUR_SERIES.values()
                if ticker.startswith(series+"-")),None)
        return preview

    async def open_series_markets(self, series_ticker):
        """Reliable successor discovery for a series obtained from Kalshi metadata."""
        series_ticker=safe_ticker(series_ticker)
        resp=await self.client.get(f"{BASE}/markets",
                                   params={"series_ticker":series_ticker,"status":"open","limit":100})
        resp.raise_for_status()
        return [{**market_preview(m), "series_ticker":series_ticker}
                for m in resp.json().get("markets",[])
                if isinstance(m,dict) and str(m.get("ticker", "")).startswith(series_ticker+"-")]

    async def discover(self, force=False):
        """Best-effort candidate discovery. No hardcoded or assumed series symbols."""
        if not force and time.time()-self.cached[0]<45:
            return self.cached[1]
        resp=await self.client.get(f"{BASE}/series",params={"category":"Crypto"})
        resp.raise_for_status()
        series=resp.json().get("series",[])
        matches=[]
        for s in series:
            title=str(s.get("title") or "").lower()
            freq=str(s.get("frequency") or "").lower()
            terms=title+" "+freq
            if not any(term in terms for term in ("15 minute","15-minute","15 min","15m", "quarter hour", "quarter-hour")):
                continue
            ticker=s.get("ticker","")
            if not re.fullmatch(r"[A-Za-z0-9_-]{2,120}",ticker):
                continue
            asset=next((a for a,words in ASSET_WORDS.items() if any(re.search(r"\b"+w+r"\b",title) for w in words)),None)
            if not asset:
                continue
            try:
                m=await self.client.get(f"{BASE}/markets",params={"series_ticker":ticker,"status":"open","limit":30})
                m.raise_for_status()
                for item in m.json().get("markets",[]):
                    matches.append({**market_preview(item),"asset":asset,"series_ticker":ticker})
            except (httpx.HTTPError,ValueError):
                continue
        self.cached=(time.time(),matches[:100])
        return self.cached[1]

    async def close(self):
        await self.client.aclose()
