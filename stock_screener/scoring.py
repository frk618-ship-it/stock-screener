"""Turn price history + fundamentals into technical / fundamental scores, filters and picks.

Every metric maps to 0..1 with ``ramp`` (or a hand-shaped curve for RSI / MACD / KD / trend);
a section score is the weighted mean of the metrics that have data, times 100. Metrics with no
data are left out of the mean and lower the section's ``coverage`` instead.
"""

from __future__ import annotations

import math

import pandas as pd

from .config import Config, Market
from .indicators import crossed_up, kd, macd, rsi, sma
from .levels import levels

FINANCIAL_SECTORS = {"Financial Services", "Financial"}
# Leverage / liquidity ratios mean something else for banks and insurers.
NOT_FOR_FINANCIALS = {"debt_to_equity", "current_ratio", "fcf_yield", "gross_margin"}
MIN_BARS = 130   # ~6 months of trading days: below this the technical score is not computed


def ramp(v: float | None, bad: float, good: float) -> float | None:
    """0 at ``bad``, 1 at ``good``, linear in between and clamped. Works for either direction."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or bad == good:
        return None
    return min(max((v - bad) / (good - bad), 0.0), 1.0)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _last(s: pd.Series, back: int = 0) -> float | None:
    s = s.dropna()
    return _num(s.iloc[-1 - back]) if len(s) > back else None


def _ret(close: pd.Series, n: int) -> float | None:
    c = close.dropna()
    return _num(c.iloc[-1] / c.iloc[-1 - n] - 1) if len(c) > n and c.iloc[-1 - n] > 0 else None


def weighted(parts: dict[str, float | None], spec: dict[str, dict]) -> tuple[float | None, float]:
    total_w = sum(float(spec[k].get("weight", 1)) for k in parts if k in spec)
    got = [(float(spec[k].get("weight", 1)), v) for k, v in parts.items() if k in spec and v is not None]
    w = sum(x for x, _ in got)
    if not w:
        return None, 0.0
    return round(100 * sum(x * v for x, v in got) / w, 1), round(w / total_w, 2) if total_w else 0.0


# ---------------------------------------------------------------- technical

def _rsi_score(v: float | None) -> float | None:
    if v is None:
        return None
    if v < 30:
        return 0.0
    if v < 40:
        return 0.2
    if v < 55:
        return 0.4 + 0.6 * (v - 40) / 15
    if v <= 70:
        return 1.0
    if v <= 80:
        return 1.0 - 0.5 * (v - 70) / 10
    return 0.2


def technical(df: pd.DataFrame, bench_close: pd.Series | None, spec: dict[str, dict]) -> dict:
    """``df``: daily bars with Close / High / Low / Volume, oldest first."""
    df = df.dropna(subset=["Close"])
    close, high, low = df["Close"], df["High"], df["Low"]
    vol = df["Volume"].fillna(0)
    out: dict = {"bars": len(df), "metrics": {}, "parts": {}, "signals": [], "score": None, "coverage": 0.0}
    if len(df) < MIN_BARS:
        out["signals"].append("歷史資料不足")
        return out

    price = float(close.iloc[-1])
    ma = {n: _last(sma(close, n)) for n in (20, 60, 120, 240)}
    ma60 = sma(close, 60)
    ma60_slope = (_last(ma60) / _last(ma60, 20) - 1) if _last(ma60, 20) else None
    r = _last(rsi(close))
    line, sig, hist = macd(close)
    k, d = kd(high, low, close)
    kv, dv = _last(k), _last(d)
    hi52 = float(high.iloc[-252:].max())
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = _last(tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean())   # Wilder ATR(14)
    off_high = 1 - price / hi52 if hi52 > 0 else None
    v5, v60 = float(vol.iloc[-5:].mean()), float(vol.iloc[-60:].mean())
    vol_ratio = v5 / v60 if v60 > 0 else None
    ret126 = _ret(close, 126)
    rel = None
    if bench_close is not None and len(bench_close.dropna()) > 63:
        r63, b63 = _ret(close, 63), _ret(bench_close, 63)
        rel = None if r63 is None or b63 is None else r63 - b63

    trend_checks = [
        ma[20] is not None and price > ma[20],
        ma[20] is not None and ma[60] is not None and ma[20] > ma[60],
        ma[60] is not None and ma[120] is not None and ma[60] > ma[120],
        ma60_slope is not None and ma60_slope > 0,
    ]
    h0, h3 = _last(hist), _last(hist, 3)
    if h0 is None:
        macd_s = None
    elif h0 > 0:
        macd_s = 1.0 if h3 is not None and h0 > h3 else 0.6
    else:
        macd_s = 0.3 if h3 is not None and h0 > h3 else 0.0
    if kv is None or dv is None:
        kd_s = None
    elif kv > dv:
        kd_s = 0.6 if kv >= 85 else 1.0
    else:
        kd_s = 0.4 if kv < 20 else 0.1

    def rp(key: str, v):
        c = spec.get(key) or {}
        return ramp(v, float(c.get("bad", 0)), float(c.get("good", 1))) if key in spec else None

    parts = {
        "trend": sum(trend_checks) / 4,
        "momentum": rp("momentum", ret126),
        "rel_strength": rp("rel_strength", rel),
        "rsi": _rsi_score(r),
        "macd": macd_s,
        "kd": kd_s,
        "high_52w": rp("high_52w", off_high),
        "volume": rp("volume", vol_ratio),
    }
    parts = {k: (round(v, 3) if v is not None else None) for k, v in parts.items() if k in spec}
    out["score"], out["coverage"] = weighted(parts, spec)
    out["parts"] = parts
    turnover = float((close * vol).iloc[-20:].mean())
    out["metrics"] = {
        "price": round(price, 2),
        "change_1d": _ret(close, 1),
        "ret_1m": _ret(close, 21),
        "ret_3m": _ret(close, 63),
        "ret_6m": ret126,
        "rel_3m": rel,
        "ma20": ma[20], "ma60": ma[60], "ma120": ma[120], "ma240": ma[240],
        "rsi": r, "k": kv, "d": dv, "macd_hist": h0,
        "off_52w_high": off_high,
        "high_52w": hi52,
        "atr": atr,
        "vol_ratio": vol_ratio,
        "avg_turnover": turnover,
    }

    sigs = out["signals"]
    if all(trend_checks):
        sigs.append("均線多頭排列")
    elif ma[60] is not None and price < ma[60]:
        sigs.append("跌破季線")
    if crossed_up(line, sig, 5):
        sigs.append("MACD 黃金交叉")
    if crossed_up(k, d, 3):
        sigs.append("KD 黃金交叉")
    if off_high is not None and off_high <= 0.03:
        sigs.append("接近 52 週新高")
    if vol_ratio is not None and vol_ratio >= 1.5:
        sigs.append("量增")
    if r is not None and r >= 80:
        sigs.append("RSI 過熱")
    if rel is not None and rel >= 0.10:
        sigs.append("強於大盤")
    return out


# ---------------------------------------------------------------- fundamental

def fundamental_metrics(info: dict) -> dict:
    """Raw ratios from a Yahoo ``Ticker.info`` dict (fractions, except debt_to_equity in %)."""
    g = lambda k: _num(info.get(k))  # noqa: E731
    price = g("currentPrice") or g("regularMarketPrice") or g("previousClose")
    eps = g("trailingEps")
    pe = g("trailingPE")
    if eps is not None and eps <= 0:
        pe = None
    eg = g("earningsGrowth")
    if eg is None:
        eg = g("earningsQuarterlyGrowth")
    mcap = g("marketCap")
    fcf = g("freeCashflow")
    if info.get("financialCurrency") and info.get("currency") and info["financialCurrency"] != info["currency"]:
        fcf = None   # statements in another currency than the quote (e.g. -KY stocks): ratio would be off
    div_rate = g("dividendRate") or g("trailingAnnualDividendRate")
    dy = div_rate / price if div_rate is not None and price else None
    if dy is None:
        dy = g("trailingAnnualDividendYield")
    return {
        "roe": g("returnOnEquity"),
        "operating_margin": g("operatingMargins"),
        "gross_margin": g("grossMargins"),
        "revenue_growth": g("revenueGrowth"),
        "earnings_growth": eg,
        "debt_to_equity": g("debtToEquity"),
        "current_ratio": g("currentRatio"),
        "fcf_yield": fcf / mcap if fcf is not None and mcap else None,
        "pe": pe,
        "peg": pe / (eg * 100) if pe is not None and eg is not None and eg > 0 else None,
        "dividend_yield": dy if dy is None or dy >= 0 else None,
        "eps": eps,
        "pb": g("priceToBook"),
        "market_cap": mcap,
    }


def fundamental(info: dict | None, spec: dict[str, dict]) -> dict:
    out: dict = {"metrics": {}, "parts": {}, "score": None, "coverage": 0.0, "sector": "", "industry": ""}
    if not info:
        return out
    m = fundamental_metrics(info)
    sector = str(info.get("sector") or "")
    financial = sector in FINANCIAL_SECTORS
    parts = {}
    for key, c in spec.items():
        if financial and key in NOT_FOR_FINANCIALS:
            continue
        v = m.get(key)
        if key == "pe" and v is None and m.get("eps") is not None and m["eps"] <= 0:
            parts[key] = 0.0                      # losing money: worst valuation score
            continue
        s = ramp(v, float(c.get("bad", 0)), float(c.get("good", 1)))
        parts[key] = round(s, 3) if s is not None else None
    spec_used = {k: v for k, v in spec.items() if k in parts}
    out["score"], out["coverage"] = weighted(parts, spec_used)
    out.update(metrics=m, parts=parts, sector=sector, industry=str(info.get("industry") or ""), financial=financial)
    return out


# ---------------------------------------------------------------- filters + ranking

def check_filters(tech: dict, fund: dict, market: Market, filters: dict) -> list[str]:
    """Reasons the stock is excluded (empty = passes). Missing data never excludes."""
    why = []
    tm, fm = tech.get("metrics") or {}, fund.get("metrics") or {}
    if tech.get("score") is None:
        why.append("技術資料不足")
    if fund.get("score") is None or fund.get("coverage", 0) < 0.5:
        why.append("財務資料不足")
    t = tm.get("avg_turnover")
    if market.min_avg_turnover and t is not None and t < market.min_avg_turnover:
        why.append("成交金額不足")
    roe = fm.get("roe")
    if filters.get("min_roe") is not None and roe is not None and roe < float(filters["min_roe"]):
        why.append(f"ROE < {float(filters['min_roe']):.0%}")
    eps = fm.get("eps")
    if filters.get("require_positive_eps") and eps is not None and eps <= 0:
        why.append("虧損(EPS ≤ 0)")
    de = fm.get("debt_to_equity")
    if (filters.get("max_debt_to_equity") and de is not None and not fund.get("financial")
            and de > float(filters["max_debt_to_equity"])):
        why.append("負債比過高")
    n = int(filters.get("above_ma") or 0)
    if n:
        ma_v, price = tm.get(f"ma{n}"), tm.get("price")
        if ma_v is not None and price is not None and price < ma_v:
            why.append(f"股價在 MA{n} 之下")
    return why


def composite(scores: dict[str, float | None], weights: dict[str, float]) -> float | None:
    """Weighted mean of the section scores. Technical and fundamental are required; other
    sections (籌碼) count when they have data and are left out of the mean otherwise."""
    if scores.get("technical") is None or scores.get("fundamental") is None:
        return None
    got = [(w, scores[k]) for k, w in weights.items() if w > 0 and scores.get(k) is not None]
    return round(sum(w * v for w, v in got) / sum(w for w, _ in got), 1)


def spark(df: pd.DataFrame | None, days: int = 120) -> list[float]:
    """Last ``days`` closes, rounded to 4 significant digits (compact for the snapshot)."""
    if df is None or df.empty or "Close" not in df:
        return []
    return [float(f"{v:.4g}") for v in df["Close"].dropna().tail(days)]


def screen_market(market: Market, prices: dict[str, pd.DataFrame], infos: dict[str, dict],
                  cfg: Config, chips: dict[str, dict] | None = None,
                  industries: dict[str, str] | None = None, min_chip_coverage: float = 0.8) -> dict:
    """Score every stock of ``market``. ``chips``: raw FinMind data per symbol (台股籌碼);
    ``industries``: optional local-language industry names that replace Yahoo's.

    When fewer than ``min_chip_coverage`` of the stocks have chip data (e.g. FinMind's rate limit
    was hit), the chip section is dropped for the whole market so the ranking stays comparable."""
    from .chips import chip as chip_score

    bench = prices.get(market.benchmark)
    bench_close = bench["Close"] if bench is not None and not bench.empty else None
    use_chip = market.weights.get("chip", 0) > 0 and bool(market.chip)
    chip_note = ""
    chip_rows: dict[str, dict] = {}
    if use_chip:
        for s in market.stocks:
            df = prices.get(s)
            vol = df["Volume"] if df is not None and not df.empty else None
            chip_rows[s] = chip_score((chips or {}).get(s), vol, market.chip)
    if use_chip and market.stocks:
        # count stocks with a usable chip score, not just a FinMind answer (it can be empty)
        have = sum(1 for c in chip_rows.values() if c["score"] is not None)
        if have < min_chip_coverage * len(market.stocks):
            chip_note = f"籌碼資料只取得 {have} / {len(market.stocks)} 檔,本次綜合分數不計籌碼面"
            use_chip = False
    rows = []
    for symbol, name in market.stocks.items():
        df = prices.get(symbol)
        tech = technical(df, bench_close, market.technical) if df is not None and not df.empty else \
            {"score": None, "coverage": 0.0, "metrics": {}, "parts": {}, "signals": ["無價格資料"]}
        info = infos.get(symbol)
        fund = fundamental(info, market.fundamental)
        scores = {"technical": tech["score"], "fundamental": fund["score"]}
        row = {
            "symbol": symbol,
            "name": name,
            "long_name": str((info or {}).get("longName") or (info or {}).get("shortName") or ""),
            "sector": fund.get("sector", ""),
            "industry": (industries or {}).get(symbol) or fund.get("industry", ""),
            "technical": tech,
            "fundamental": fund,
        }
        if use_chip:
            ch = chip_rows[symbol]
            scores["chip"] = ch["score"]
            row["chip"] = ch
        row["score"] = composite(scores, market.weights)
        row["excluded"] = check_filters(tech, fund, market, cfg.filters)
        row["levels"] = levels(tech.get("metrics") or {}, market.key)
        rows.append(row)
    n = len(market.stocks)
    status = {
        "stocks": n,
        "prices": sum(1 for s in market.stocks if prices.get(s) is not None and not prices[s].empty),
        "fundamentals": sum(1 for r in rows if r["fundamental"].get("score") is not None
                            and r["fundamental"].get("coverage", 0) >= 0.5),
        "chips": sum(1 for c in chip_rows.values() if c["score"] is not None) if chip_rows else None,
    }
    rows.sort(key=lambda r: (r["score"] is not None, r["score"] or 0), reverse=True)
    picks = [r["symbol"] for r in rows
             if not r["excluded"] and r["score"] is not None and r["score"] >= cfg.min_score][: cfg.top_n]
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        r["pick"] = r["symbol"] in picks
        if r["pick"]:                                   # 精選股另存近 6 個月收盤價(影片的走勢線)
            r["spark"] = spark(prices.get(r["symbol"]))
    return {
        "key": market.key,
        "name": market.name,
        "currency": market.currency,
        "benchmark": market.benchmark,
        "benchmark_ret_3m": _ret(bench_close, 63) if bench_close is not None else None,
        "weights": market.weights,
        "chip_note": chip_note,
        "data_status": status,
        "picks": picks,
        "rows": rows,
    }
