"""產業(類股)績優排名:台股全部上市櫃普通股、美股市值約 50 億美元以上的公司,依產業分組排名。

- 技術面:Yahoo 日 K(與每日選股相同);財務面:``tw_fundamentals.json`` / ``us_fundamentals.json``
  (GitHub Actions 每天輪流更新,本益比、PEG、殖利率用最新股價重算)。
- 台股籌碼面需要逐檔向 FinMind 取資料,全市場超過免費額度,所以產業排名不計籌碼,
  綜合分數 = 技術面與財務面依設定權重的比例(台股 35:45)。
- 判定規則與每日選股相同:通過必要條件且綜合分數 ≥ min_score 為績優股。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pandas as pd

from .config import Config
from .levels import levels
from .scoring import (FINANCIAL_SECTORS, NOT_FOR_FINANCIALS, _ret, check_filters, composite, ramp, technical,
                      weighted)

log = logging.getLogger(__name__)

TOP = 20                     # 每個產業列出前幾名
MIN_GROUP = 3                # 少於這麼多檔有分數的產業不列出

# FinMind 台股產業別:同一類別在上市 / 上櫃名稱不同時合併;非普通股的類別排除
TW_MERGE = {"其他電子類": "其他電子業", "電子通路類": "電子通路業", "數位雲端類": "數位雲端", "綠能環保類": "綠能環保",
            "居家生活類": "居家生活", "運動休閒類": "運動休閒", "觀光餐旅": "觀光事業", "金融業": "金融保險",
            "創新版股票": "創新板", "創新板股票": "創新板", "電子工業": "其他電子業"}
TW_SKIP = {"ETF", "上櫃指數股票型基金(ETF)", "上櫃ETF", "ETN", "指數投資證券(ETN)", "所有證券", "存託憑證",
           "Index", "受益證券", "大盤", ""}
US_SECTORS = {"Technology": "科技", "Financial Services": "金融", "Healthcare": "醫療保健",
              "Consumer Cyclical": "非必需消費", "Consumer Defensive": "必需消費", "Industrials": "工業",
              "Communication Services": "通訊服務", "Energy": "能源", "Basic Materials": "原物料",
              "Real Estate": "不動產", "Utilities": "公用事業"}


# 個股診斷「綜合比較」的面向(與 template.html 的 AXES 相同):評分細項(0–1)平均 × 100
ASPECTS = {
    "趨勢": ("technical", ("trend", "rel_strength", "high_52w")),
    "動能": ("technical", ("momentum", "rsi", "macd", "kd", "volume")),
    "獲利能力": ("fundamental", ("roe", "operating_margin", "gross_margin")),
    "成長性": ("fundamental", ("revenue_growth", "earnings_growth")),
    "財務體質": ("fundamental", ("debt_to_equity", "current_ratio", "fcf_yield")),
    "估值": ("fundamental", ("pe", "peg", "pb", "dividend_yield")),
}


# 偏好分類(網頁精選股上方的「偏好」):全市場績優股依類別各列前 PREF_TOP 名
PREF_TOP = 10
HIGH_VOLUME_RANK = 100                               # 高成交量 = 近 20 日平均成交金額全市場前 100 名
HIGH_PRICE = {"tw": 500, "us": 300}                  # 高價位:台股 ≥ 500 元、美股 ≥ 300 美元
HIGH_YIELD = 0.04                                    # 高殖利率:≥ 4%
TW_ELECTRONICS = {"半導體業", "電子零組件業", "電腦及週邊設備業", "光電業", "通信網路業", "電子通路業",
                  "資訊服務業", "其他電子業", "數位雲端"}
TW_FINANCE = {"金融保險"}
TW_TRADITIONAL = {"水泥工業", "食品工業", "塑膠工業", "紡織纖維", "電機機械", "電器電纜", "化學工業", "玻璃陶瓷",
                  "造紙工業", "鋼鐵工業", "橡膠工業", "汽車工業", "建材營造", "航運業", "觀光事業", "貿易百貨",
                  "油電燃氣業", "居家生活", "運動休閒", "綠能環保", "農業科技業"}
US_ELECTRONICS = {"科技"}
US_FINANCE = {"金融"}
US_TRADITIONAL = {"工業", "原物料", "能源", "必需消費", "非必需消費", "公用事業", "不動產"}
PREFS = [("volume", "高成交量"), ("tech", "電子科技"), ("trad", "傳產"), ("fin", "金融"),
         ("high", "高價位"), ("yield", "高殖利率")]


def _pref_test(key: str, market: str, hot: set[str]):
    elec = TW_ELECTRONICS if market == "tw" else US_ELECTRONICS
    fin = TW_FINANCE if market == "tw" else US_FINANCE
    return {
        "volume": lambda r: r["symbol"] in hot,
        "tech": lambda r: r["industry"] in elec,
        "trad": lambda r: r["industry"] in (TW_TRADITIONAL if market == "tw" else US_TRADITIONAL),
        "fin": lambda r: r["industry"] in fin,
        "high": lambda r: (r["price"] or 0) >= HIGH_PRICE[market],
        "yield": lambda r: (r["dividend_yield"] or 0) >= HIGH_YIELD,
    }[key]


def preferences(rows: list[dict], market: str) -> list[dict]:
    """每個偏好類別的績優股前 PREF_TOP 名(依綜合分數);績優股不足時只列有的。"""
    by_turnover = sorted((r for r in rows if r.get("turnover")), key=lambda r: r["turnover"], reverse=True)
    hot = {r["symbol"] for r in by_turnover[:HIGH_VOLUME_RANK]}
    good = sorted((r for r in rows if r["level"] == "績優股"), key=lambda r: r["score"], reverse=True)
    keep = ("symbol", "name", "industry", "sub", "score", "technical", "fundamental", "price", "ret_6m", "roe", "pe",
            "dividend_yield", "revenue_growth", "turnover", "status", "pick")
    out = []
    for key, label in PREFS:
        test = _pref_test(key, market, hot)
        got = [r for r in good if test(r)]
        out.append({"key": key, "label": label, "good": len(got),
                    "rows": [{k: r.get(k) for k in keep} for r in got[:PREF_TOP]]})
    return out


def aspects(tech: dict, fund: dict) -> dict[str, float | None]:
    out = {}
    for name, (sec, keys) in ASPECTS.items():
        parts = (tech if sec == "technical" else fund).get("parts") or {}
        xs = [parts[k] for k in keys if parts.get(k) is not None]
        out[name] = round(sum(xs) / len(xs) * 100, 1) if xs else None
    return out


def tw_industry(name: str) -> str | None:
    name = TW_MERGE.get(name, name)
    return None if name in TW_SKIP else name


def tw_universe(tw_list: list[list[str]]) -> dict[str, tuple[str, str]]:
    """台股普通股:{代號: (名稱, 產業)}(四碼、非 00 開頭、排除 ETF / 存託憑證等類別)。"""
    out = {}
    for s in tw_list:
        sid, name, kind = s[0], s[1], s[2]
        ind = tw_industry(s[3] if len(s) > 3 else "")
        if ind and re.fullmatch(r"[1-9]\d{3}", sid):
            out[sid + (".TW" if kind == "twse" else ".TWO")] = (name, ind)
    return out


def metrics_now(entry: dict, price: float | None) -> dict | None:
    """儲存的財務指標,用最新股價重算本益比、PEG、殖利率、市值(與 live.js 的 usMetrics 相同)。"""
    m = dict(entry.get("m") or {})
    if not m:
        return None
    if m.get("eps") is not None and price:
        m["pe"] = price / m["eps"] if m["eps"] > 0 else None
    eg = m.get("earnings_growth")
    m["peg"] = m["pe"] / (eg * 100) if m.get("pe") is not None and eg is not None and eg > 0 else None
    if entry.get("dr") is not None and price:
        m["dividend_yield"] = entry["dr"] / price
    if entry.get("p") and m.get("market_cap") and price:
        m["market_cap"] = m["market_cap"] * price / entry["p"]
    return m


def fundamental_from_metrics(m: dict | None, spec: dict, financial: bool) -> dict:
    out: dict = {"metrics": m or {}, "parts": {}, "score": None, "coverage": 0.0, "financial": financial}
    if not m:
        return out
    parts = {}
    for key, c in spec.items():
        if financial and key in NOT_FOR_FINANCIALS:
            continue
        v = m.get(key)
        if key == "pe" and v is None and m.get("eps") is not None and m["eps"] <= 0:
            parts[key] = 0.0
            continue
        s = ramp(v, float(c.get("bad", 0)), float(c.get("good", 1)))
        parts[key] = round(s, 3) if s is not None else None
    out["score"], out["coverage"] = weighted(parts, {k: v for k, v in spec.items() if k in parts})
    out["parts"] = parts
    return out


def _level(score, excluded, min_score) -> str:
    if score is None:
        return "資料不足"
    if not excluded and score >= min_score:
        return "績優股"
    return "觀察" if score >= min_score - 10 else "不符合"


def rank_market(cfg: Config, key: str, members: dict[str, tuple[str, str]], store: dict,
                prices: dict[str, pd.DataFrame], bench: pd.Series | None, picks: set[str] = frozenset()) -> dict:
    """``members``: {代號: (名稱, 產業)};``store``: 財務資料 stocks。回傳產業排名(只留每產業前 TOP 名)。"""
    mk = cfg.markets[key]
    weights = {k: w for k, w in mk.weights.items() if k != "chip"}
    groups: dict[str, list[dict]] = {}
    for sym, (name, ind) in members.items():
        df = prices.get(sym)
        if df is None or df.empty:
            continue
        e = store.get(sym) or {}
        tech = technical(df, bench, mk.technical)
        price = tech["metrics"].get("price")
        fin = bool(e.get("f")) or ind in ("金融保險",) or e.get("s") in FINANCIAL_SECTORS
        fund = fundamental_from_metrics(metrics_now(e, price), mk.fundamental, fin)
        score = composite({"technical": tech["score"], "fundamental": fund["score"]}, weights)
        excluded = check_filters(tech, fund, mk, cfg.filters)
        tm, fm = tech["metrics"], fund["metrics"]
        groups.setdefault(ind, []).append({
            "symbol": sym, "name": name, "sub": e.get("i", "") if key != "tw" else "", "score": score, "technical": tech["score"], "fundamental": fund["score"],
            "level": _level(score, excluded, cfg.min_score), "excluded": excluded, "pick": sym in picks,
            "price": tm.get("price"), "ret_6m": tm.get("ret_6m"), "roe": fm.get("roe"), "pe": fm.get("pe"),
            "dividend_yield": fm.get("dividend_yield"), "revenue_growth": fm.get("revenue_growth"),
            "market_cap": fm.get("market_cap"), "_asp": aspects(tech, fund),
            "turnover": tm.get("avg_turnover"), "industry": ind, "status": (levels(tm, key) or {}).get("status"),
        })
    prefs = preferences([r for rows in groups.values() for r in rows], key)
    industries = []
    for ind, rows in groups.items():
        scored = [r for r in rows if r["score"] is not None]
        if len(scored) < MIN_GROUP:
            continue
        rows.sort(key=lambda r: (r["score"] is not None, r["score"] or 0), reverse=True)
        for i, r in enumerate(rows, 1):
            r["rank"] = i
        good = [r for r in rows if r["level"] == "績優股"]
        asp = {}
        for a in ASPECTS:                                  # 同業平均(診斷比較的基準)
            xs = [r["_asp"][a] for r in rows if r["_asp"][a] is not None]
            asp[a] = round(sum(xs) / len(xs), 1) if len(xs) >= MIN_GROUP else None
        for r in rows:
            for k in ("_asp", "turnover", "industry", "status"):
                r.pop(k)
        industries.append({
            "name": ind, "count": len(rows), "scored": len(scored), "good": len(good),
            "avg": round(sum(r["score"] for r in scored) / len(scored), 1),
            "top": rows[:TOP], "aspects": asp,
        })
    industries.sort(key=lambda g: (g["good"], g["avg"]), reverse=True)
    return {"key": key, "name": mk.name, "weights": weights,
            "benchmark_ret_3m": _ret(bench, 63) if bench is not None else None,
            "stocks": sum(g["count"] for g in industries), "industries": industries, "prefs": prefs}


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def clean(o):
        if isinstance(o, float):
            return None if o != o or o in (float("inf"), float("-inf")) else round(o, 4)
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items()}
        if isinstance(o, list):
            return [clean(v) for v in o]
        return o

    path.write_text(json.dumps(clean(data), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def load(path: Path) -> dict | None:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
    return None
