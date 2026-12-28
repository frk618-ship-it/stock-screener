"""績優股回測(stock_screener.vibe):產生 Vibe-Trading 的策略檔、整理回測結果,都不需要裝 Vibe-Trading。"""

import csv
import json
from pathlib import Path

import pandas as pd

from stock_screener import vibe
from stock_screener.page import compact_vibe, render_page

RESULT = {"start": "2024-01-31", "end": "2024-04-30", "stocks": 3, "top_n": 2, "min_score": 60,
          "rebalance_dates": ["2024-01-31", "2024-02-29", "2024-03-29"], "dates": ["2024-02-29", "2024-03-29", "2024-04-30"],
          "sets": {"現行(35/45/20)": {"weights": {"technical": 0.35, "fundamental": 0.45, "chip": 0.2},
                                    "holdings": [["2330.TW", "2317.TW"], [], ["2330.TW"]], "stats": {"cagr": 0.1}, "ic": 0.05}}}
NAME = "現行(35/45/20)"


def load_engine(run_dir: Path):
    ns: dict = {}
    exec((run_dir / "code" / "signal_engine.py").read_text(encoding="utf-8"), ns)
    return ns["SignalEngine"]()


def test_prepare_writes_a_monthly_schedule(tmp_path):
    run = vibe.prepare(RESULT, NAME, tmp_path / "run0")
    cfg = json.loads((run / "config.json").read_text(encoding="utf-8"))
    assert cfg["codes"] == ["2317.TW", "2330.TW"] and cfg["benchmark"] == "0050.TW"
    assert cfg["position_adjustment"] == "rebalance"
    # 換股日 = 評分日的隔天起第一個交易日(評分日收盤選股,下一個交易日開盤成交)
    assert cfg["rebalance_mask"] == ["2024-02-01", "2024-03-01", "2024-03-30"]
    idx = pd.bdate_range("2024-01-29", "2024-04-30")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=idx)
    sig = load_engine(run).generate({"2330.TW": df, "2317.TW": df})
    assert sig["2330.TW"][: "2024-01-30"].eq(0).all()                       # 第一次評分前空手
    assert sig["2330.TW"]["2024-01-31":"2024-02-28"].eq(0.5).all()          # 兩檔等權
    assert sig["2330.TW"]["2024-02-29":"2024-03-28"].eq(0).all()            # 沒有股票通過:持有現金
    assert sig["2330.TW"]["2024-03-29":].eq(1).all() and sig["2317.TW"]["2024-03-29":].eq(0).all()


def write_artifacts(run: Path):
    art = run / "artifacts"
    art.mkdir(parents=True)
    days = list(pd.bdate_range("2024-01-31", "2024-04-30").strftime("%Y-%m-%d"))
    with (art / "equity.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "ret", "equity", "drawdown", "benchmark_equity", "active_ret"])
        for i, d in enumerate(days):
            w.writerow([d, 0, 100_000_000 * (1 + 0.001 * i), 0, 100_000_000 * (1 + 0.0005 * i), 0])
    for code, step in (("2330.TW", 1.0), ("2317.TW", -0.5)):
        with (art / f"ohlcv_{code}.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["trade_date", "open", "high", "low", "close", "volume"])
            for i, d in enumerate(days):
                w.writerow([d, 100 + step * i, 0, 0, 100 + step * i, 1])
    (art / "fills.jsonl").write_text('{"fee": 150000}\n{"fee": 50000}\n', encoding="utf-8")


def test_summarize_months_and_costs(tmp_path):
    run = vibe.prepare(RESULT, NAME, tmp_path / "run0")
    write_artifacts(run)
    s = vibe.summarize(run, RESULT, NAME, {"total_return": 0.064, "sharpe": 1.2, "benchmark_return": 0.032},
                       {"2330.TW": "台積電", "2317.TW": "鴻海"})
    assert s["curve"][0][:3] == ["2024-01-31", 0.0, 0.0] and len(s["months"]) == 3
    jan = s["months"][0]
    assert jan["exec"] == "2024-02-01" and jan["end"] == "2024-02-29"
    assert [p["n"] for p in jan["picks"]] == ["台積電", "鴻海"]               # 依當月報酬排序
    assert jan["picks"][0]["r"] > 0 > jan["picks"][1]["r"] and jan["ret"] > jan["bench"] > 0
    assert s["months"][1]["picks"] == [] and s["months"][2]["end"] == "2024-04-30"
    assert s["metrics"]["costs"] == 0.002 and s["metrics"]["month_win"] == 1 and s["metrics"]["beat"] == 1
    assert s["simple"] == {"cagr": 0.1} and s["ic"] == 0.05


def test_page_embeds_the_backtest_tab(tmp_path):
    run = vibe.prepare(RESULT, NAME, tmp_path / "run0")
    write_artifacts(run)
    s = vibe.summarize(run, RESULT, NAME, {"total_return": 0.064}, {})
    v = {"engine": "Vibe-Trading 0.1.21", "generated_at": "2024-05-01T00:00+00:00", "start": "2024-01-31", "end": "2024-04-30",
         "months": 3, "universe": 3, "top_n": 2, "min_score": 60, "rules": vibe.RULES, "strategies": [s, {**s, "name": "只看財務", "curve": s["curve"][:5]}]}
    c = compact_vibe(v)
    assert len(c["dates"]) == len(c["bench"]) == len(c["strategies"][1]["port"])
    assert c["strategies"][1]["port"][-1] == s["curve"][4][1]                 # 缺的日期沿用前一天
    assert compact_vibe(None) is None and compact_vibe({"strategies": []}) is None
    html = render_page({"date": "2024-05-01", "markets": [], "settings": {"min_score": 60}}, vibe=v)
    assert "/*__VIBE__*/" not in html and '"engine":"Vibe-Trading 0.1.21"' in html and "renderBacktest" in html
