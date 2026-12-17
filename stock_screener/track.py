"""歷史精選績效追蹤:每天的精選股,發布後實際漲跌多少、有沒有贏大盤。

規則(固定、可重現,不挑結果):
- 每份報告(reports/stocks/YYYY-MM-DD.json)的精選股都追蹤,不管後來有沒有被剔除。追蹤的是**第一次發布**的精選:
  同一天重跑會覆寫報告,但報告裡的 first_published 保留第一次的精選;同一個進場日之前發布了好幾份報告
  (例如週六、週日)時,只算第一份。事後重跑不能換掉已發布的精選。
- 進場價 = 報告日期**之後第一個交易日的開盤價**(報告日當天不進場;週五的報告在下週一開盤進場)。
  讀到報告後最早能買進的價格就是隔一個交易日開盤,不會用到發布前或發布當天的價格。
  報告日之後還沒有交易日標示「待進場」;進場日就是最新一天時還看不出績效,標示「今日進場」。
- 出場:之後的報告不再把它列入精選(從績優名單消失)時,在那份報告日期之後第一個交易日的開盤價賣出,
  標示「已出場」;名單消失但還沒到下一個交易日的,仍算持有中。之後又重新入選,算新的一筆。
- 報酬 = 出場價(還沒出場用最新收盤價)/ 進場開盤價 − 1(已還原除權息);大盤用同一段期間
  (進場日開盤到出場日開盤或最新收盤)的指數報酬,超額報酬 = 報酬 − 大盤。
- 另外記錄持有 5、20、60 個交易日的報酬(之前就出場的用出場報酬),資料不夠的天數不算。
- 每日組合:每天等權持有最近一份已進場報告的精選股,和大盤比累積報酬;換股不計手續費與稅。
- 價格資料抓不到的股票標示為「無價格」,不計入平均。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

HORIZONS = (5, 20, 60)
FILE = "track.json"


def load_reports(reports_dir: Path) -> list[dict]:
    """Every dated snapshot, oldest first: ``[{date, markets: {key: {name, benchmark, picks: [{symbol, name, price, score}]}}}]``."""
    out = []
    for p in sorted(reports_dir.glob("????-??-??.json")):
        try:
            snap = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        mk = {}
        first = (snap.get("first_published") or {}).get("picks") or {}
        for m in snap.get("markets", []):
            rows = {r["symbol"]: r for r in m.get("rows", [])}
            picks = first.get(m["key"])
            if picks is None:
                picks = [{"symbol": s, "name": rows.get(s, {}).get("name", s),
                          "score": rows.get(s, {}).get("score")} for s in m.get("picks", [])]
            mk[m["key"]] = {"name": m.get("name", m["key"]), "benchmark": m.get("benchmark"), "picks": picks}
        out.append({"date": snap["date"], "markets": mk})
    return out


def symbols_needed(reports: list[dict]) -> list[str]:
    syms: dict[str, None] = {}
    for rep in reports:
        for m in rep["markets"].values():
            if m.get("benchmark"):
                syms[m["benchmark"]] = None
            for p in m["picks"]:
                syms[p["symbol"]] = None
    return list(syms)


def _bars(df: pd.DataFrame | pd.Series | None) -> pd.DataFrame | None:
    """Daily ``Open``/``Close`` bars on a tz-naive date index; a missing open falls back to the close."""
    if df is None:
        return None
    if isinstance(df, pd.DataFrame):
        close = df["Close"]
        open_ = df["Open"] if "Open" in df else close
    else:
        close = open_ = df
    b = pd.DataFrame({"Open": open_, "Close": close}).dropna(subset=["Close"])
    if b.empty:
        return None
    b["Open"] = b["Open"].where(b["Open"] > 0, b["Close"])
    idx = pd.to_datetime(b.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    b.index = idx.normalize()
    return b[~b.index.duplicated(keep="last")].sort_index()


def _entry(s: pd.DataFrame | pd.Series, date: str) -> int | None:
    """Position of the entry bar: the first trading day strictly after the report ``date``."""
    i = int(s.index.searchsorted(pd.Timestamp(date), side="right"))
    return i if i < len(s) else None


def _r(a: float, b: float) -> float:
    return round(float(b) / float(a) - 1, 5)


def build(reports: list[dict], prices: dict, now: datetime | None = None) -> dict:
    """``prices``: symbol → DataFrame with Open/Close columns (or a Series of closes)."""
    bars = {k: b for k, v in prices.items() if (b := _bars(v)) is not None}
    keys = list(dict.fromkeys(k for rep in reports for k in rep["markets"]))
    markets = []
    for key in keys:
        reps = [r for r in reports if key in r["markets"]]
        if not reps:
            continue
        meta = reps[-1]["markets"][key]
        bench = bars.get(meta.get("benchmark") or "")
        if bench is not None:                      # 同一個進場日前發布多份報告(例如週末重跑):只算第一份,事後重跑不能換掉已發布的精選
            pos = [_entry(bench, r["date"]) for r in reps]
            reps = [r for k, r in enumerate(reps) if pos[k] is None or k == 0 or pos[k - 1] != pos[k]]
        picks, cohorts = [], []
        for k, rep in enumerate(reps):
            m = rep["markets"][key]
            rows = []
            for p in m["picks"]:
                # 第一份不再列入精選的後續報告:在它之後第一個交易日開盤賣出
                drop = next((r["date"] for r in reps[k + 1:]
                             if p["symbol"] not in {q["symbol"] for q in r["markets"][key]["picks"]}), None)
                b = bars.get(p["symbol"])
                row = {"date": rep["date"], "symbol": p["symbol"], "name": p["name"], "score": p["score"]}
                i = _entry(b, rep["date"]) if b is not None else None
                if b is None:
                    row["status"] = "無價格"
                elif i is None:
                    row["status"] = "待進場"
                elif i == len(b) - 1:
                    row.update(status="今日進場", entry_date=b.index[i].date().isoformat(), entry=round(float(b.Open.iloc[i]), 4))
                else:
                    s, e = b.Close, b.Open.iloc[i]
                    x = _entry(b, drop) if drop else None
                    if x is not None and x > i:             # 已出場:賣在出場日開盤
                        out, end = b.Open.iloc[x], x
                        row.update(status="已出場", exit_date=s.index[x].date().isoformat())
                    else:
                        out, end = s.iloc[-1], len(s) - 1
                        row.update(status="持有中")
                        if drop:
                            row["exit_pending"] = drop
                    row.update(entry_date=s.index[i].date().isoformat(), entry=round(float(e), 4),
                               last_date=s.index[end].date().isoformat(), last=round(float(out), 4),
                               days=end - i, ret=_r(e, out))
                    for h in HORIZONS:                      # 持有 h 日前就出場的,算實際出場的報酬
                        if i + h < len(s):
                            row[f"ret_{h}"] = _r(e, s.iloc[i + h]) if i + h < end or end == len(s) - 1 else row["ret"]
                    if bench is not None and (j := _entry(bench, rep["date"])) is not None:
                        jx = _entry(bench, drop) if row["status"] == "已出場" else None
                        row["bench"] = _r(bench.Open.iloc[j], bench.Open.iloc[jx] if jx is not None else bench.Close.iloc[-1])
                        row["excess"] = round(row["ret"] - row["bench"], 5)
                rows.append(row)
            picks += rows
            done = [r for r in rows if "ret" in r]
            co = {"date": rep["date"], "n": len(rows), "tracked": len(done)}
            if any("entry_date" in r for r in rows):
                co["entry_date"] = next(r["entry_date"] for r in rows if "entry_date" in r)
            if done:
                co["ret"] = round(sum(r["ret"] for r in done) / len(done), 5)
                b = [r["bench"] for r in done if "bench" in r]
                if b:
                    co["bench"] = round(sum(b) / len(b), 5)
                    co["excess"] = round(co["ret"] - co["bench"], 5)
                co["best"] = max(done, key=lambda r: r["ret"])["symbol"]
            cohorts.append(co)
        markets.append({"key": key, "name": meta["name"], "benchmark": meta.get("benchmark"),
                        "summary": _summary(picks, cohorts), "curve": _curve(reps, key, bars, bench),
                        "cohorts": cohorts[::-1], "picks": picks[::-1]})
    return {"generated_at": (now or datetime.now(timezone.utc)).isoformat(timespec="minutes"),
            "first": reports[0]["date"] if reports else None, "last": reports[-1]["date"] if reports else None,
            "reports": len(reports), "markets": markets}


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 5) if xs else None


def _summary(picks: list[dict], cohorts: list[dict]) -> dict:
    done = [p for p in picks if "ret" in p]
    vs = [p for p in done if "excess" in p]
    out = {"picks": len(picks), "tracked": len(done), "unique": len({p["symbol"] for p in picks}),
           "avg_ret": _avg([p["ret"] for p in done]), "avg_bench": _avg([p["bench"] for p in vs]),
           "avg_excess": _avg([p["excess"] for p in vs]),
           "win_rate": round(sum(p["ret"] > 0 for p in done) / len(done), 4) if done else None,
           "beat_rate": round(sum(p["excess"] > 0 for p in vs) / len(vs), 4) if vs else None}
    for h in HORIZONS:
        xs = [p[f"ret_{h}"] for p in done if f"ret_{h}" in p]
        out[f"n_{h}"] = len(xs)
        out[f"avg_{h}"] = _avg(xs)
        out[f"win_{h}"] = round(sum(x > 0 for x in xs) / len(xs), 4) if xs else None
    return out


def _curve(reps: list[dict], key: str, bars: dict, bench: pd.DataFrame | None) -> list[dict]:
    """Daily equal-weight portfolio of the latest report's picks that has entered, against the benchmark.

    A report's picks are bought at the open of its entry day; on that day the previous picks are held from
    the prior close to that open and the new ones from the open to the close. Otherwise close to close."""
    if bench is None or len(bench) < 2:
        return []
    days = bench.index
    start = _entry(bench, reps[0]["date"])
    if start is None:
        return []
    entered = {}
    for r in reps:                                # entry bar → that report's picks (later reports win)
        if (pos := _entry(bench, r["date"])) is not None:
            entered[pos] = [p["symbol"] for p in r["markets"][key]["picks"]]

    def px(c: pd.DataFrame, col: str, t: int):
        """Close as of day ``t`` (carried over a missing bar); an open only from that exact day's bar."""
        return c.Close.asof(days[t]) if col == "Close" else c.Open.get(days[t])

    def leg(held, a: tuple[str, int], b: tuple[str, int]) -> float:
        rets = []
        for s in held or []:
            if (c := bars.get(s)) is None:
                continue
            x, y = px(c, *a), px(c, *b)
            if x is not None and y is not None and pd.notna(x) and pd.notna(y) and x > 0:
                rets.append(y / x - 1)
        return sum(rets) / len(rets) if rets else 0.0

    # the curve starts flat at the close before the first entry (without that bar, at the first entry's close)
    base = max(start - 1, 0)
    held = entered[start] if start == 0 else None
    curve, port, ix = [{"date": days[base].date().isoformat(), "port": 0.0, "bench": 0.0}], 1.0, 1.0
    for t in range(base + 1, len(days)):
        if t in entered:
            if held:
                port *= 1 + leg(held, ("Close", t - 1), ("Open", t))
            held = entered[t]
            port *= 1 + leg(held, ("Open", t), ("Close", t))
            ix *= bench.Close.iloc[t] / (bench.Open.iloc[t] if t == start else bench.Close.iloc[t - 1])
        else:
            port *= 1 + leg(held, ("Close", t - 1), ("Close", t))
            ix *= bench.Close.iloc[t] / bench.Close.iloc[t - 1]
        curve.append({"date": days[t].date().isoformat(), "port": round(port - 1, 5), "bench": round(ix - 1, 5)})
    return curve


def update(reports_dir: Path, source, now: datetime | None = None) -> dict | None:
    """Fetch prices for every past pick and write ``track.json``."""
    reports = load_reports(reports_dir)
    if not reports:
        return None
    first = datetime.fromisoformat(reports[0]["date"])
    span = (datetime.now() - first).days
    period = "6mo" if span < 150 else "1y" if span < 330 else "2y" if span < 700 else "5y"
    prices = source.history(symbols_needed(reports), period)
    data = build(reports, prices, now)
    (reports_dir / FILE).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("績效追蹤:%d 份報告,%s", len(reports),
             "、".join(f"{m['name']} {m['summary']['tracked']} 筆" for m in data["markets"]))
    return data


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
