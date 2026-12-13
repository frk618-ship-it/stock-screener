"""Daily prices and fundamentals from Yahoo Finance (yfinance), with a small fundamentals cache.

Fundamentals only change when a quarterly report comes out, so ``Ticker.info`` results are kept
in ``data/stock_screener/fundamentals.json`` and refreshed after ``max_age_days``. The cache keeps
only the fields the screener reads.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Protocol

import pandas as pd

log = logging.getLogger(__name__)

INFO_KEYS = (
    "longName", "shortName", "sector", "industry", "currency", "financialCurrency",
    "currentPrice", "regularMarketPrice", "previousClose", "marketCap",
    "trailingPE", "forwardPE", "trailingEps", "priceToBook",
    "returnOnEquity", "returnOnAssets", "operatingMargins", "grossMargins", "profitMargins",
    "revenueGrowth", "earningsGrowth", "earningsQuarterlyGrowth",
    "debtToEquity", "currentRatio", "freeCashflow",
    "dividendRate", "trailingAnnualDividendRate", "trailingAnnualDividendYield",
)
# Yahoo sometimes answers with a quote-only info dict (price, P/E) and none of the ratios; at
# least one of these must be present for the fundamentals to count as complete.
CORE_KEYS = ("returnOnEquity", "operatingMargins", "profitMargins", "revenueGrowth")


def is_complete(info: dict) -> bool:
    return any(info.get(k) is not None for k in CORE_KEYS)


class Source(Protocol):
    def history(self, symbols: list[str], period: str) -> dict[str, pd.DataFrame]: ...
    def info(self, symbol: str) -> dict: ...


class YahooSource:
    def __init__(self, retries: int = 2):
        import yfinance  # lazy: tests use a fake source

        self.yf = yfinance
        self.retries = retries

    def history(self, symbols: list[str], period: str) -> dict[str, pd.DataFrame]:
        out: dict[str, pd.DataFrame] = {}
        for start in range(0, len(symbols), 40):
            chunk = symbols[start : start + 40]
            raw = self.yf.download(chunk, period=period, interval="1d", auto_adjust=True,
                                   group_by="ticker", threads=True, progress=False)
            for s in chunk:
                try:
                    df = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
                except KeyError:
                    continue
                df = df.dropna(how="all")
                if not df.empty:
                    out[s] = df
        missing = [s for s in symbols if s not in out]
        if missing:
            log.warning("no price data for %s", ", ".join(missing))
        return out

    def info(self, symbol: str) -> dict:
        """Fundamentals subset; retried when Yahoo answers with an incomplete dict, and the
        incomplete one is returned only if every attempt was incomplete."""
        last: Exception | None = None
        partial: dict = {}
        for attempt in range(self.retries + 1):
            try:
                info = self.yf.Ticker(symbol).info or {}
                if info.get("quoteType") or info.get("longName") or info.get("shortName"):
                    got = {k: info[k] for k in INFO_KEYS if info.get(k) is not None}
                    if is_complete(got):
                        return got
                    partial = got
                    last = ValueError("incomplete info (no ROE / margins / growth)")
                else:
                    last = ValueError("empty info")
            except Exception as exc:  # network / rate limit: retry
                last = exc
            time.sleep(1.5 * (attempt + 1))
        log.warning("fundamentals for %s unavailable: %s", symbol, last)
        return partial


def load_fundamentals(symbols: list[str], source: Source, cache_path: Path | None,
                      max_age_days: int, today: date | None = None, workers: int = 4,
                      fetched: dict[str, str] | None = None) -> dict[str, dict]:
    """Fundamentals per symbol. ``fetched`` (optional) is filled with each returned symbol's
    fetch date, so the report can show how old the data is."""
    today = today or date.today()
    cache: dict[str, dict] = {}
    if cache_path and cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except ValueError:
            log.warning("fundamentals cache %s unreadable; refetching", cache_path)

    def fresh(s: str) -> bool:
        e = cache.get(s)
        return (bool(e and e.get("info")) and is_complete(e["info"])
                and (today - date.fromisoformat(e["fetched"])).days < max_age_days)

    stale = [s for s in symbols if not fresh(s)]
    if stale:
        log.info("fetching fundamentals for %d / %d symbols", len(stale), len(symbols))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for s, info in zip(stale, ex.map(source.info, stale)):
                old = cache.get(s)
                if is_complete(info) or (info and not (old and is_complete(old["info"]))):
                    cache[s] = {"fetched": today.isoformat(), "info": info}
                elif old:
                    log.info("keeping cached fundamentals for %s (%s)", s, cache[s]["fetched"])
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=1), encoding="utf-8")
    if fetched is not None:
        fetched.update({s: cache[s]["fetched"] for s in symbols if s in cache})
    return {s: cache[s]["info"] for s in symbols if s in cache}
