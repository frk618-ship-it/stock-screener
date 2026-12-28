"""績優股回測(Vibe-Trading 台股引擎):把權重回測每月選出的績優股,交給 Vibe-Trading 照台股交易規則模擬實際買賣。

權重回測(backtest.py)每月底用「當時已公開」的資料評分選股,月報酬直接用收盤價計算、成本按換手比例估算。
這裡把同一份每月持股名單寫成 Vibe-Trading(HKUDS/Vibe-Trading,開源回測框架,pip 套件 vibe-trading-ai)
的策略檔,由它的台股引擎(backtest/engines/taiwan_equity.py)逐日模擬:

- 月底收盤評分,下一個交易日開盤等權買進(與績效追蹤的進場規則相同),之後每月只在換股日調整
- 整張交易(1,000 股,不買零股)、漲跌停 ±10% 時買不到 / 賣不掉、滑價 0.1%
- 手續費 0.1425%(買賣各一次,每筆最低 20 元)、證交稅 0.3%(賣出)
- 比較基準:元大台灣50(0050)買進持有

只用 Vibe-Trading 的回測引擎(不需要 LLM 或任何 API 金鑰);價格由它從 Yahoo Finance 下載(已還原除權息)。
整張交易需要較多資金才不會因湊不到一張而少買,所以模擬資金為新台幣 1 億元;報酬以百分比呈現,與金額大小無關。
"""

from __future__ import annotations

import csv
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

CASH = 100_000_000
BENCH = "0050.TW"
FILE = "vibe.json"
RULES = {"entry": "月底收盤評分,下一個交易日開盤買進", "lot": "整張 1,000 股", "limit": "漲跌停 ±10%",
         "slippage": 0.001, "fee": 0.001425, "fee_min": 20, "tax": 0.003, "benchmark": BENCH, "cash": CASH}

SIGNAL = '''"""績優股每月持股(由 stock_screener.vibe 產生):SCHEDULE 的日期收盤選出,下一個交易日開盤換股。"""
from typing import Dict

import pandas as pd

SCHEDULE = {schedule}


class SignalEngine:
    def generate(self, data_map: Dict[str, pd.DataFrame]) -> Dict[str, pd.Series]:
        days = sorted(SCHEDULE)
        out = {{}}
        for code, df in data_map.items():
            sig = pd.Series(0.0, index=df.index)
            for i, d in enumerate(days):
                picks = SCHEDULE[d]
                if code not in picks:
                    continue
                on = df.index >= pd.Timestamp(d)
                if i + 1 < len(days):
                    on = on & (df.index < pd.Timestamp(days[i + 1]))
                sig[on] = 1.0 / len(picks)
            out[code] = sig
        return out
'''


def schedule(result: dict, set_name: str) -> dict[str, list[str]]:
    """{評分日: 持股};空名單(持有現金)也保留,讓前一個月的持股在換股日賣出。"""
    return dict(zip(result["rebalance_dates"], result["sets"][set_name]["holdings"]))


def prepare(result: dict, set_name: str, run_dir: Path, cash: float = CASH) -> Path:
    """寫出 Vibe-Trading 的 run 資料夾:config.json 與 code/signal_engine.py。"""
    sched = schedule(result, set_name)
    codes = sorted({c for h in sched.values() for c in h})
    if not codes:
        raise ValueError(f"{set_name} 沒有任何持股")
    (run_dir / "code").mkdir(parents=True, exist_ok=True)
    # 換股日 = 評分日之後第一個交易日(rebalance_mask 取「當天或之後第一個交易日」,所以給評分日 +1 天)
    mask = [(date.fromisoformat(d) + timedelta(days=1)).isoformat() for d in sched]
    config = {"source": "auto", "codes": codes, "start_date": result["rebalance_dates"][0], "end_date": result["end"],
              "interval": "1D", "initial_cash": cash, "engine": "daily", "position_adjustment": "rebalance",
              "rebalance_mask": mask, "benchmark": BENCH, "slippage": RULES["slippage"]}
    (run_dir / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding="utf-8")
    (run_dir / "code" / "signal_engine.py").write_text(
        SIGNAL.format(schedule=json.dumps(sched, ensure_ascii=False)), encoding="utf-8")
    return run_dir


def execute(run_dir: Path, timeout: int = 1800) -> dict:
    """用 Vibe-Trading 的回測入口(python -m backtest.runner)執行;回傳它印出的績效指標。"""
    env = {**os.environ, "VIBE_TRADING_ALLOWED_RUN_ROOTS": str(run_dir.resolve().parent)}
    p = subprocess.run([sys.executable, "-m", "backtest.runner", str(run_dir.resolve())], capture_output=True, text=True,
                       env=env, timeout=timeout)
    text = p.stdout.strip()
    try:
        metrics = json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        metrics = {}
    if p.returncode or "error" in metrics or not (run_dir / "artifacts" / "equity.csv").exists():
        raise RuntimeError(f"Vibe-Trading 回測失敗:{metrics.get('error') or (p.stderr or text)[-800:]}")
    return metrics


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x or x in (float("inf"), float("-inf")) else x


def _r(v, d=5):
    return None if v is None else round(v, d)


def summarize(run_dir: Path, result: dict, set_name: str, metrics: dict, names: dict[str, str] | None = None) -> dict:
    """把 Vibe-Trading 的產出(equity.csv、ohlcv_*.csv、fills.jsonl)整理成網頁用的資料。"""
    names = names or {}
    art = run_dir / "artifacts"
    cash = float(json.loads((run_dir / "config.json").read_text(encoding="utf-8"))["initial_cash"])
    eq = [(r["timestamp"][:10], _f(r["equity"]), _f(r["benchmark_equity"]), _f(r["drawdown"])) for r in _rows(art / "equity.csv")]
    eq = [e for e in eq if e[1] is not None]
    curve = [[d, _r(v / cash - 1), _r(b / cash - 1) if b else None, _r(dd, 4)] for d, v, b, dd in eq]
    at = {d: i for i, (d, *_rest) in enumerate(eq)}

    def close_on(d: str) -> int:              # 該日(或之前最近一個交易日)在 equity 的位置
        for k in range(10):
            x = (date.fromisoformat(d) - timedelta(days=k)).isoformat()
            if x in at:
                return at[x]
        return 0

    opens = {}
    for code in {c for h in result["sets"][set_name]["holdings"] for c in h}:
        f = art / f"ohlcv_{code}.csv"
        if f.exists():
            opens[code] = {r["trade_date"][:10]: (_f(r["open"]), _f(r["close"])) for r in _rows(f)}
    days = [d for d, *_ in eq]

    def stock_ret(code: str, a: int, b: int | None) -> float | None:
        """換股日開盤買進,到下一個換股日開盤(最後一期到最後收盤)的報酬。"""
        px = opens.get(code) or {}
        p0 = (px.get(days[a]) or (None, None))[0] if a < len(days) else None
        p1 = (px.get(days[b]) or (None, None))[0] if b is not None and b < len(days) else (px.get(days[-1]) or (None, None))[1]
        return p1 / p0 - 1 if p0 and p1 else None

    sched = schedule(result, set_name)
    ds = list(sched)
    ends = ds[1:] + [result["end"]]
    months = []
    for i, d in enumerate(ds):
        a, b = close_on(d), close_on(ends[i])
        ex_a = min(a + 1, len(eq) - 1)
        ex_b = min(b + 1, len(eq) - 1) if i + 1 < len(ds) else None
        v0, v1, b0, b1 = eq[a][1], eq[b][1], eq[a][2], eq[b][2]
        picks = [{"s": c, "n": names.get(c, c), "r": _r(stock_ret(c, ex_a, ex_b), 4)} for c in sched[d]]
        picks.sort(key=lambda p: -(p["r"] if p["r"] is not None else -9))
        months.append({"date": d, "exec": days[ex_a] if ex_a > a else None, "end": eq[b][0],
                       "ret": _r(v1 / v0 - 1, 4) if v0 else None,
                       "bench": _r(b1 / b0 - 1, 4) if b0 and b1 else None, "picks": picks})
    fees = sum(float(json.loads(line).get("fee") or 0) for line in (art / "fills.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()) if (art / "fills.jsonl").exists() else None
    m = {k: _f(metrics.get(k)) for k in ("total_return", "annual_return", "max_drawdown", "sharpe", "sortino", "calmar",
                                           "win_rate", "profit_factor", "trade_count", "benchmark_return", "excess_return",
                                           "information_ratio", "benchmark_beta", "avg_holding_days")}
    m["vol"] = _f((metrics.get("risk_xray_annualized_vol")))
    m["costs"] = fees / cash if fees is not None else None
    rets = [x["ret"] for x in months if x["ret"] is not None]
    m["month_win"] = sum(r > 0 for r in rets) / len(rets) if rets else None
    bm = [(x["ret"], x["bench"]) for x in months if x["ret"] is not None and x["bench"] is not None]
    m["beat"] = sum(r > b for r, b in bm) / len(bm) if bm else None
    s = result["sets"][set_name]
    return {"name": set_name, "weights": s.get("weights"), "metrics": {k: _r(v, 4) for k, v in m.items()},
            "simple": {k: _r(v, 4) for k, v in (s.get("stats") or {}).items()}, "ic": _r(s.get("ic"), 4),
            "curve": curve, "months": months}


def run_all(result: dict, work: Path, sets: list[str] | None = None, names: dict[str, str] | None = None,
            workers: int | None = None) -> dict:
    """依序回測各權重組合;單一組合失敗只記在 errors,不影響其他組合。"""
    import importlib.metadata as md

    try:
        ver = md.version("vibe-trading-ai")
    except md.PackageNotFoundError:
        raise RuntimeError("沒有安裝 Vibe-Trading:pip install -r requirements-backtest.txt") from None
    sets = sets or list(result["sets"])
    workers = max(1, min(workers or os.cpu_count() or 1, len(sets)))
    out = {"engine": f"Vibe-Trading {ver}", "generated_at": datetime.now(timezone.utc).isoformat(timespec="minutes"),
           "start": result["rebalance_dates"][0], "end": result["end"], "months": len(result["rebalance_dates"]),
           "universe": result.get("stocks"), "top_n": result.get("top_n"), "min_score": result.get("min_score"),
           "rules": RULES, "strategies": [], "errors": {}}
    def one(i: int, name: str):
        run_dir = work / f"run{i}"
        try:
            prepare(result, name, run_dir)
            metrics = execute(run_dir)
            log.info("Vibe-Trading 回測 %s:總報酬 %s", name, metrics.get("total_return"))
            return name, summarize(run_dir, result, name, metrics, names), None
        except Exception as e:  # noqa: BLE001 — 單一組合失敗照樣產出其他組合
            log.warning("Vibe-Trading 回測 %s 失敗:%s", name, e)
            return name, None, str(e)[:500]

    from concurrent.futures import ThreadPoolExecutor   # 每個組合是獨立的子程序,可以同時跑

    with ThreadPoolExecutor(workers) as pool:
        for name, summary, err in pool.map(lambda a: one(*a), enumerate(sets)):
            if summary:
                out["strategies"].append(summary)
            else:
                out["errors"][name] = err
    cur = next((s for s in out["strategies"] if s["name"].startswith("現行")), None)
    out["strategies"].sort(key=lambda s: (s is not cur, -(s["metrics"].get("sharpe") or -9)))
    return out


def load(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if d.get("strategies") else None
