"""歷史精選績效追蹤:每天的精選股,發布後實際漲跌多少、有沒有贏大盤。

規則(固定、可重現,不挑結果):
- 每份報告(reports/stocks/YYYY-MM-DD.json)的精選股都追蹤,不管後來有沒有被剔除。追蹤的是**第一次發布**的精選:
  同一天重跑會覆寫報告,但報告裡的 first_published 保留第一次的精選;同一個進場日之前發布了好幾份報告
  (例如週六、週日)時,只算第一份。事後重跑不能換掉已發布的精選。
- 進場價 = 報告日期當天(或之後第一個交易日)的收盤價。報告在開盤前發布,用收盤價比開盤價保守,
  也不會用到發布前的價格。還沒收盤標示「待進場」;進場日就是最新一天時還看不出績效,標示「今日進場」。
- 報酬 = 最新收盤價 / 進場價 − 1(已還原除權息);大盤用同一段期間的指數報酬,超額報酬 = 報酬 − 大盤。
- 另外記錄持有 5、20、60 個交易日的報酬,資料不夠的天數不算。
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


def _closes(df: pd.DataFrame | pd.Series | None) -> pd.Series | None:
    if df is None:
        return None
    s = df["Close"] if isinstance(df, pd.DataFrame) else df
    s = s.dropna()
    if s.empty:
        return None
    idx = pd.to_datetime(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s = s.copy()
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


def _entry(s: pd.Series, date: str) -> int | None:
    """Position of the first bar on or after ``date``."""
    i = int(s.index.searchsorted(pd.Timestamp(date)))
    return i if i < len(s) else None


def _r(a: float, b: float) -> float:
    return round(float(b) / float(a) - 1, 5)


def build(reports: list[dict], prices: dict, now: datetime | None = None) -> dict:
    """``prices``: symbol → DataFrame with a Close column (or a Series of closes)."""
    closes = {k: c for k, v in prices.items() if (c := _closes(v)) is not None}
    keys = list(dict.fromkeys(k for rep in reports for k in rep["markets"]))
    markets = []
    for key in keys:
        reps = [r for r in reports if key in r["markets"]]
        if not reps:
            continue
        meta = reps[-1]["markets"][key]
        bench = closes.get(meta.get("benchmark") or "")
        if bench is not None:                      # 同一個進場日前發布多份報告(例如週末重跑):只算第一份,事後重跑不能換掉已發布的精選
            pos = [_entry(bench, r["date"]) for r in reps]
            reps = [r for k, r in enumerate(reps) if pos[k] is None or k == 0 or pos[k - 1] != pos[k]]
        picks, cohorts = [], []
        for rep in reps:
            m = rep["markets"][key]
            rows = []
            for p in m["picks"]:
                s = closes.get(p["symbol"])
                row = {"date": rep["date"], "symbol": p["symbol"], "name": p["name"], "score": p["score"]}
                i = _entry(s, rep["date"]) if s is not None else None
                if s is None:
                    row["status"] = "無價格"
                elif i is None:
                    row["status"] = "待進場"
                elif i == len(s) - 1:
                    row.update(status="今日進場", entry_date=s.index[i].date().isoformat(), entry=round(float(s.iloc[i]), 4))
                else:
                    e = s.iloc[i]
                    row.update(status="持有中", entry_date=s.index[i].date().isoformat(), entry=round(float(e), 4),
                               last_date=s.index[-1].date().isoformat(), last=round(float(s.iloc[-1]), 4),
                               days=len(s) - 1 - i, ret=_r(e, s.iloc[-1]))
                    for h in HORIZONS:
                        if i + h < len(s):
                            row[f"ret_{h}"] = _r(e, s.iloc[i + h])
                    if bench is not None and (j := _entry(bench, row["entry_date"])) is not None:
                        row["bench"] = _r(bench.iloc[j], bench.iloc[-1])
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
                        "summary": _summary(picks, cohorts), "curve": _curve(reps, key, closes, bench),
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


def _curve(reps: list[dict], key: str, closes: dict, bench: pd.Series | None) -> list[dict]:
    """Daily equal-weight portfolio of the latest report's picks that has entered, against the benchmark."""
    if bench is None or len(bench) < 2:
        return []
    days = bench.index
    start = _entry(bench, reps[0]["date"])
    if start is None:
        return []
    # report → the bench bar it entered on (its picks are held from the next bar on)
    entered = [(_entry(bench, r["date"]), [p["symbol"] for p in r["markets"][key]["picks"]]) for r in reps]
    curve, port, ix = [{"date": days[start].date().isoformat(), "port": 0.0, "bench": 0.0}], 1.0, 1.0
    for t in range(start + 1, len(days)):
        held = None
        for pos, syms in entered:
            if pos is not None and pos < t:
                held = syms
        rets = []
        for s in held or []:
            c = closes.get(s)
            if c is None:
                continue
            a, b = c.asof(days[t - 1]), c.asof(days[t])
            if pd.notna(a) and pd.notna(b) and a > 0:
                rets.append(b / a - 1)
        port *= 1 + (sum(rets) / len(rets) if rets else 0.0)
        ix *= bench.iloc[t] / bench.iloc[t - 1]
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
