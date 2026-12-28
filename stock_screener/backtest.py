"""權重回測(台股):比較技術 / 財務 / 籌碼不同權重組合的選股績效。

方法(避免偷看未來資料):
- 每月最後一個交易日收盤,用「當時已公開」的資料評分:
  - 技術面:Yahoo 還原日 K(截至當日)
  - 財務面:FinMind 季報,只用已過法定公告期限的季報(Q1 5/15、Q2 8/14、Q3 11/14、Q4 隔年 3/31),
    近四季 TTM 計算方式與網頁即時診斷(live.js)相同;本益比用當日股價 / 近四季 EPS,殖利率用當日公告值
  - 籌碼面:截至當日的近 20 個交易日三大法人、融資、外資持股
- 規則與每日選股相同:通過必要條件且綜合分數 ≥ min_score,取分數最高的 top_n 檔等權持有一個月;
  沒有股票符合時持有現金。
- 交易成本:手續費 0.1425% × 2 + 證交稅 0.3%,按每月換手比例扣除。
- 另計「排名能力」(IC):每月所有股票的綜合分數與下個月報酬的 Spearman 相關係數平均。

限制:選股範圍是設定檔目前的 50 檔(今日的大型股,有存活者偏差);美股沒有免費的歷史財報,無法回測。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .chips import FinMindSource, RateLimited, chip
from .config import Config
from .scoring import check_filters, composite, technical
from .sectors import fundamental_from_metrics

log = logging.getLogger(__name__)

FEE, TAX = 0.001425, 0.003
DEBT_TYPES = ("ShortTermBorrowings", "ShortTermNotesAndBillsPayable", "LongtermBorrowings", "BondsPayable",
              "LongtermLiabilitiesCurrentPortion")
DATASETS = {"income": "TaiwanStockFinancialStatements", "balance": "TaiwanStockBalanceSheet",
            "cashflow": "TaiwanStockCashFlowsStatement", "per": "TaiwanStockPER", "holding": "TaiwanStockShareholding",
            "inst": "TaiwanStockInstitutionalInvestorsBuySell", "margin": "TaiwanStockMarginPurchaseShortSale"}

WEIGHT_SETS = {
    "現行(35/45/20)": {"technical": 0.35, "fundamental": 0.45, "chip": 0.20},
    "平均(33/33/33)": {"technical": 1, "fundamental": 1, "chip": 1},
    "重技術(60/25/15)": {"technical": 0.60, "fundamental": 0.25, "chip": 0.15},
    "重財務(20/65/15)": {"technical": 0.20, "fundamental": 0.65, "chip": 0.15},
    "重籌碼(25/35/40)": {"technical": 0.25, "fundamental": 0.35, "chip": 0.40},
    "不計籌碼(44/56/0)": {"technical": 0.4375, "fundamental": 0.5625},
    "只看技術": {"technical": 1, "fundamental": 0},
    "只看財務": {"technical": 0, "fundamental": 1},
}


# ---------------------------------------------------------------- data

def fetch_finmind(stock_ids: list[str], cache_dir: Path, start: str, source: FinMindSource | None = None,
                  wait_minutes: float = 10, max_wait_hours: float = 3) -> dict[str, dict]:
    """每檔 7 個資料集,快取在 cache_dir;碰到免費額度上限就等一下再繼續。"""
    source = source or FinMindSource(pause=0.3)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, dict] = {}
    give_up = time.time() + max_wait_hours * 3600
    for sid in stock_ids:
        path = cache_dir / f"{sid}.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        for key, ds in DATASETS.items():
            while key not in data:
                try:
                    data[key] = source.dataset(ds, sid, start)
                    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                except RateLimited:
                    if time.time() > give_up:
                        raise
                    log.info("FinMind 額度用完,等 %.0f 分鐘(%s %s)", wait_minutes, sid, key)
                    time.sleep(wait_minutes * 60)
                    source.limited = False
        out[sid] = data
    return out


# ---------------------------------------------------------------- point-in-time fundamentals

def available(period_end: str) -> str:
    """季報最晚公告日(台灣法定期限)。"""
    y, md = int(period_end[:4]), period_end[5:]
    return {"03-31": f"{y}-05-15", "06-30": f"{y}-08-14", "09-30": f"{y}-11-14", "12-31": f"{y + 1}-03-31"}.get(md, period_end)


def _by_date(rows: list[dict], asof: str) -> dict[str, dict]:
    o: dict[str, dict] = {}
    for r in rows or []:
        if available(r["date"]) <= asof:
            try:
                o.setdefault(r["date"], {})[r["type"]] = float(r["value"])
            except (TypeError, ValueError):
                pass
    return o


def _year_ago(d: str) -> str:
    return f"{int(d[:4]) - 1}{d[4:]}"


def tw_metrics(raw: dict, asof: str, price: float | None) -> dict | None:
    """與 live.js 的 twMetrics 相同的定義,只用 asof 當天已公告的季報。"""
    inc, bs, cf = _by_date(raw.get("income"), asof), _by_date(raw.get("balance"), asof), _by_date(raw.get("cashflow"), asof)
    qs = sorted(inc)
    if not qs:
        return None
    q = qs[-1]
    last4 = qs[-4:]

    def ni(d):
        x = inc.get(d) or {}
        return x.get("EquityAttributableToOwnersOfParent", x.get("IncomeAfterTaxes", x.get("IncomeAfterTax")))

    def ttm(f):
        if len(last4) < 4 or not last4[0] > _year_ago(last4[3]):
            return None
        v = [f(d) for d in last4]
        return sum(v) if all(x is not None for x in v) else None

    get = lambda t: (lambda d: inc[d].get(t))  # noqa: E731
    m: dict = {}
    rev_t, ni_t = ttm(get("Revenue")), ttm(ni)
    bq = sorted(bs)[-1] if bs else None
    b = bs.get(bq, {}) if bq else {}
    equity = b.get("EquityAttributableToOwnersOfParent", b.get("Equity"))
    m["roe"] = ni_t / equity if ni_t is not None and equity and equity > 0 else None
    op_t, gp_t = ttm(get("OperatingIncome")), ttm(get("GrossProfit"))
    m["operating_margin"] = op_t / rev_t if op_t is not None and rev_t and rev_t > 0 else None
    m["gross_margin"] = gp_t / rev_t if gp_t is not None and rev_t and rev_t > 0 else None
    qa = _year_ago(q)
    r0, r1 = inc[q].get("Revenue"), (inc.get(qa) or {}).get("Revenue")
    m["revenue_growth"] = r0 / r1 - 1 if r0 is not None and r1 and r1 > 0 else None
    n0, n1 = ni(q), ni(qa) if qa in inc else None
    m["earnings_growth"] = n0 / n1 - 1 if n0 is not None and n1 and n1 > 0 else None
    eps_t = ttm(get("EPS"))
    m["eps"] = eps_t
    if bq:
        debt = sum(b.get(t, 0) for t in DEBT_TYPES)
        eq = b.get("Equity", equity)
        m["debt_to_equity"] = debt / eq * 100 if equity and equity > 0 and b.get("Liabilities") is not None and eq else None
        m["current_ratio"] = (b["CurrentAssets"] / b["CurrentLiabilities"]
                              if b.get("CurrentAssets") is not None and b.get("CurrentLiabilities") else None)
    else:
        m["debt_to_equity"] = m["current_ratio"] = None
    cq = sorted(cf)[-1] if cf else None

    def cf_ttm(t):
        if not cq:
            return None
        cur = cf[cq].get(t)
        if cq.endswith("-12-31"):
            return cur
        fy, prev = (cf.get(f"{int(cq[:4]) - 1}-12-31") or {}).get(t), (cf.get(_year_ago(cq)) or {}).get(t)
        return cur + fy - prev if None not in (cur, fy, prev) else None

    cfo, capex = cf_ttm("CashFlowsFromOperatingActivities"), cf_ttm("PropertyAndPlantAndEquipment")
    hold = [r for r in raw.get("holding") or [] if r["date"] <= asof]
    shares = float(hold[-1]["NumberOfSharesIssued"]) if hold and hold[-1].get("NumberOfSharesIssued") else None
    mcap = shares * price if shares and price else None
    m["market_cap"] = mcap
    m["fcf_yield"] = (cfo + (capex or 0)) / mcap if cfo is not None and mcap else None
    m["pe"] = price / eps_t if eps_t and eps_t > 0 and price else None
    eg = m["earnings_growth"]
    m["peg"] = m["pe"] / (eg * 100) if m["pe"] is not None and eg is not None and eg > 0 else None
    per = [r for r in raw.get("per") or [] if r["date"] <= asof]
    dy = per[-1].get("dividend_yield") if per else None
    m["dividend_yield"] = dy / 100 if dy is not None and dy >= 0 else None
    return m


def _window(rows, asof: str, days: int = 50) -> list[dict]:
    lo = (date.fromisoformat(asof) - timedelta(days=days)).isoformat()
    return [r for r in rows or [] if lo <= r["date"] <= asof]


# ---------------------------------------------------------------- scoring per month

@dataclass
class Snapshot:
    date: str
    rows: list[dict]           # symbol, sections, excluded


def score_universe(cfg: Config, market_key: str, prices: dict[str, pd.DataFrame], bench: pd.Series,
                   raw: dict[str, dict], industries: dict[str, str], asof: str) -> Snapshot:
    mk = cfg.markets[market_key]
    ts = pd.Timestamp(asof)
    rows = []
    for sym in mk.stocks:
        df = prices.get(sym)
        if df is None:
            continue
        df = df[df.index <= ts]
        if df.empty:
            continue
        tech = technical(df, bench[bench.index <= ts], mk.technical)
        price = tech["metrics"].get("price")
        r = raw.get(sym.split(".")[0]) or {}
        fin = "金融" in industries.get(sym, "")
        fund = fundamental_from_metrics(tw_metrics(r, asof, price), mk.fundamental, fin)
        ch = chip({"inst": _window(r.get("inst"), asof), "margin": _window(r.get("margin"), asof),
                   "holding": _window(r.get("holding"), asof)}, df["Volume"], mk.chip)
        rows.append({"symbol": sym, "technical": tech["score"], "fundamental": fund["score"], "chip": ch["score"],
                     "excluded": check_filters(tech, fund, mk, cfg.filters)})
    return Snapshot(asof, rows)


def month_ends(index: pd.DatetimeIndex, start: str, end: str) -> list[pd.Timestamp]:
    s = pd.Series(index, index=index)
    s = s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end))]
    return list(s.groupby([s.index.year, s.index.month]).max())


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 5:
        return None
    ra, rb = pd.Series(a).rank(), pd.Series(b).rank()
    c = np.corrcoef(ra, rb)[0, 1]
    return None if np.isnan(c) else float(c)


def simulate(snaps: list[Snapshot], closes: pd.DataFrame, dates: list[pd.Timestamp], weights: dict[str, float],
             min_score: float, top_n: int) -> dict:
    """回傳每月報酬(扣成本)、持股、IC。snaps[i] 在 dates[i] 收盤評分,持有到 dates[i+1]。"""
    rets, holds, ics, prev = [], [], [], {}
    for i in range(len(dates) - 1):
        d0, d1 = dates[i], dates[i + 1]
        fwd = (closes.loc[d1] / closes.loc[d0] - 1)
        scored = []
        for r in snaps[i].rows:
            s = composite({k: r.get(k) for k in ("technical", "fundamental", "chip")}, weights)
            if s is not None:
                scored.append((s, r))
        ok = [(s, r) for s, r in scored if not r["excluded"] and s >= min_score]
        ok.sort(key=lambda x: -x[0])
        picks = [r["symbol"] for _, r in ok[:top_n] if not np.isnan(fwd.get(r["symbol"], np.nan))]
        w = {s: 1 / len(picks) for s in picks}
        gross = float(sum(w[s] * fwd[s] for s in picks)) if picks else 0.0
        turnover = sum(abs(w.get(s, 0) - prev.get(s, 0)) for s in set(w) | set(prev)) / 2
        cost = turnover * (2 * FEE + TAX)
        rets.append(gross - cost)
        holds.append(picks)
        pairs = [(s, fwd[r["symbol"]]) for s, r in scored if not np.isnan(fwd.get(r["symbol"], np.nan))]
        ic = spearman([p[0] for p in pairs], [p[1] for p in pairs])
        if ic is not None:
            ics.append(ic)
        # 持有一個月後的權重(隨股價漂移),作為下月換手的基準
        if picks:
            grown = {s: w[s] * (1 + fwd[s]) for s in picks}
            tot = sum(grown.values())
            prev = {s: v / tot for s, v in grown.items()}
        else:
            prev = {}
    return {"returns": rets, "holdings": holds, "ic": float(np.mean(ics)) if ics else None,
            "ic_pos": float(np.mean([x > 0 for x in ics])) if ics else None}


def stats(rets: list[float]) -> dict:
    r = np.array(rets, dtype=float)
    if not len(r):
        return {}
    nav = np.cumprod(1 + r)
    years = len(r) / 12
    cagr = nav[-1] ** (1 / years) - 1 if years > 0 and nav[-1] > 0 else None
    vol = float(r.std(ddof=1) * np.sqrt(12)) if len(r) > 1 else None
    dd = float((nav / np.maximum.accumulate(nav) - 1).min())
    return {"total": float(nav[-1] - 1), "cagr": cagr, "vol": vol,
            "sharpe": (float(r.mean() * 12) / vol) if vol else None,   # 無風險利率以 0 計
            "max_dd": dd, "win": float((r > 0).mean())}


# ---------------------------------------------------------------- run + report

def run(cfg: Config, raw: dict[str, dict], prices: dict[str, pd.DataFrame], industries: dict[str, str],
        start: str, end: str, weight_sets: dict[str, dict] | None = None, market_key: str = "tw",
        benchmark_etf: str = "0050.TW") -> dict:
    mk = cfg.markets[market_key]
    weight_sets = weight_sets or WEIGHT_SETS
    bench = prices[mk.benchmark]["Close"].dropna()
    dates = month_ends(bench.index, start, end)
    syms = [s for s in mk.stocks if s in prices]
    closes = pd.DataFrame({s: prices[s]["Close"] for s in syms + [benchmark_etf] if s in prices})
    closes = closes.reindex(closes.index.union(dates)).sort_index().ffill().loc[dates]
    snaps = []
    for d in dates:
        snaps.append(score_universe(cfg, market_key, prices, bench, raw, industries, d.date().isoformat()))
        log.info("評分 %s:%d 檔", d.date(), len(snaps[-1].rows))
    labels = [d.date().isoformat() for d in dates[1:]]
    half = len(labels) // 2
    out = {"start": dates[0].date().isoformat(), "end": dates[-1].date().isoformat(), "months": len(labels),
           "stocks": len(syms), "top_n": cfg.top_n, "min_score": cfg.min_score, "dates": labels,
           "rebalance_dates": [d.date().isoformat() for d in dates[:-1]], "sets": {}}
    for name, w in weight_sets.items():
        sim = simulate(snaps, closes[syms], dates, w, cfg.min_score, cfg.top_n)
        out["sets"][name] = {"weights": w, "returns": sim["returns"], "stats": stats(sim["returns"]),
                             "first": stats(sim["returns"][:half]), "second": stats(sim["returns"][half:]),
                             "ic": sim["ic"], "ic_pos": sim["ic_pos"],
                             "avg_hold": float(np.mean([len(h) for h in sim["holdings"]])),
                             "cash_months": int(sum(1 for h in sim["holdings"] if not h)),
                             "last_holdings": sim["holdings"][-1] if sim["holdings"] else [],
                             "holdings": sim["holdings"]}   # holdings[i]:rebalance_dates[i] 收盤選出,持有到 dates[i]
    ew = [float((closes[syms].iloc[i + 1] / closes[syms].iloc[i] - 1).mean()) for i in range(len(dates) - 1)]
    out["benchmarks"] = {f"{len(syms)} 檔等權持有": {"returns": ew, "stats": stats(ew), "first": stats(ew[:half]), "second": stats(ew[half:])}}
    if benchmark_etf in closes:
        etf = [float(closes[benchmark_etf].iloc[i + 1] / closes[benchmark_etf].iloc[i] - 1) for i in range(len(dates) - 1)]
        out["benchmarks"]["元大台灣50(0050)"] = {"returns": etf, "stats": stats(etf), "first": stats(etf[:half]),
                                                "second": stats(etf[half:])}
    return out


def _p(v, d=1):
    return "—" if v is None else f"{v * 100:+.{d}f}%"


def render_markdown(res: dict) -> str:
    half = res["months"] // 2
    lines = [f"# 台股權重回測:{res['start']} ~ {res['end']}({res['months']} 個月)", "",
             f"選股範圍:設定檔的 {res['stocks']} 檔台股。每月底用當時已公開的資料評分,通過必要條件且綜合分數 ≥ "
             f"{res['min_score']:g} 的前 {res['top_n']} 檔等權持有一個月(沒有符合時持有現金),已扣交易成本。", "",
             "| 權重組合(技術/財務/籌碼) | 年化報酬 | 年化波動 | 夏普值 | 最大回撤 | 月勝率 | 平均持股 | 排名能力 IC | "
             f"前 {half} 個月年化 | 後 {res['months'] - half} 個月年化 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    rows = sorted(res["sets"].items(), key=lambda kv: -(kv[1]["stats"].get("sharpe") or -9))
    for name, s in rows:
        st = s["stats"]
        lines.append(f"| {name} | {_p(st.get('cagr'))} | {_p(st.get('vol'), 1).lstrip('+')} | "
                     f"{st.get('sharpe') or 0:.2f} | {_p(st.get('max_dd'))} | {st.get('win', 0) * 100:.0f}% | "
                     f"{s['avg_hold']:.1f} | {ic_txt(s)} | "
                     f"{_p(s['first'].get('cagr'))} | {_p(s['second'].get('cagr'))} |")
    for name, b in res["benchmarks"].items():
        st = b["stats"]
        lines.append(f"| *{name}(比較基準)* | {_p(st.get('cagr'))} | {_p(st.get('vol'), 1).lstrip('+')} | "
                     f"{st.get('sharpe') or 0:.2f} | {_p(st.get('max_dd'))} | {st.get('win', 0) * 100:.0f}% | — | — | "
                     f"{_p(b['first'].get('cagr'))} | {_p(b['second'].get('cagr'))} |")
    lines += ["", "- 夏普值 = 年化報酬 / 年化波動(無風險利率以 0 計);排名能力 IC = 每月全部股票綜合分數與下月報酬的等級相關係數平均,"
              "大於 0 代表分數高的股票下個月傾向表現較好。",
              "- 限制:選股範圍是今天的大型股(存活者偏差);期間只有約 4 年、每月最多 10 檔,結果受少數月份影響大,不代表未來績效。"]
    return "\n".join(lines) + "\n"


def ic_txt(s: dict) -> str:
    return "—" if s.get("ic") is None else f"{s['ic']:+.3f}"
