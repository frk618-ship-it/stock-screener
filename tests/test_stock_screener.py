"""stock_screener: indicators, scoring, filters, reports and the run pipeline, all offline."""

from datetime import date
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from stock_screener.config import load_config, parse_config
from stock_screener.indicators import crossed_up, kd, macd, rsi, sma
from stock_screener.scoring import fundamental, fundamental_metrics, ramp, screen_market, technical

ROOT = Path(__file__).resolve().parents[1]


def bars(closes, volume=1_000_000) -> pd.DataFrame:
    c = pd.Series(closes, dtype=float, index=pd.bdate_range("2024-01-01", periods=len(closes)))
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": float(volume)})


UPTREND = list(np.linspace(100, 200, 300) + np.sin(np.arange(300) / 3) * 2)
DOWNTREND = list(np.linspace(200, 100, 300) + np.sin(np.arange(300) / 3) * 2)
FLAT = [100.0] * 300

GOOD_INFO = {
    "longName": "Good Co", "sector": "Technology", "industry": "Semiconductors", "currentPrice": 200,
    "marketCap": 1e12, "trailingPE": 15, "trailingEps": 13, "returnOnEquity": 0.30, "operatingMargins": 0.35,
    "grossMargins": 0.55, "revenueGrowth": 0.30, "earningsGrowth": 0.40, "debtToEquity": 20,
    "currentRatio": 2.5, "freeCashflow": 6e10, "dividendRate": 8,
}
BAD_INFO = {
    "longName": "Bad Co", "sector": "Industrials", "currentPrice": 50, "marketCap": 1e10, "trailingPE": 80,
    "trailingEps": -1, "returnOnEquity": -0.05, "operatingMargins": -0.02, "grossMargins": 0.05,
    "revenueGrowth": -0.2, "earningsGrowth": -0.5, "debtToEquity": 400, "currentRatio": 0.6, "freeCashflow": -1e9,
}


def test_ramp_both_directions_and_clamps():
    assert ramp(0.15, 0.05, 0.25) == pytest.approx(0.5)
    assert ramp(1.0, 0.05, 0.25) == 1.0 and ramp(-1, 0.05, 0.25) == 0.0
    assert ramp(12, 45, 12) == 1.0 and ramp(28.5, 45, 12) == pytest.approx(0.5)  # lower P/E is better
    assert ramp(None, 0, 1) is None and ramp(float("nan"), 0, 1) is None


def test_indicators():
    s = pd.Series(np.arange(1, 41, dtype=float))
    assert sma(s, 5).iloc[-1] == pytest.approx(38.0) and sma(s, 5).isna().sum() == 4
    assert rsi(s).iloc[-1] == 100.0                      # only gains
    assert rsi(pd.Series(np.arange(40, 0, -1, dtype=float))).iloc[-1] == pytest.approx(0.0)
    _, _, hist = macd(pd.Series(UPTREND))
    assert hist.notna().sum() > 200
    k, d = kd(pd.Series(UPTREND) * 1.01, pd.Series(UPTREND) * 0.99, pd.Series(UPTREND))
    assert 0 <= k.dropna().min() and k.dropna().max() <= 100 and d.notna().sum() == 292
    a = pd.Series([1, 1, 1, 3, 3.0]); b = pd.Series([2.0] * 5)
    assert crossed_up(a, b, 2) and not crossed_up(a, b, 1) and not crossed_up(b, a, 3)


def test_technical_prefers_uptrend():
    spec = load_config(ROOT / "config" / "stock_screener.yaml").markets["tw"].technical
    bench = bars(FLAT)["Close"]
    up, down = technical(bars(UPTREND), bench, spec), technical(bars(DOWNTREND), bench, spec)
    assert up["score"] > 70 > 40 > down["score"]
    assert "均線多頭排列" in up["signals"] and "跌破季線" in down["signals"]
    assert up["parts"]["trend"] == 1.0 and up["metrics"]["rel_3m"] > 0
    assert up["coverage"] == 1.0
    short = technical(bars(UPTREND[:60]), bench, spec)
    assert short["score"] is None and "歷史資料不足" in short["signals"]


def test_fundamental_scores_and_financials():
    spec = load_config(ROOT / "config" / "stock_screener.yaml").markets["us"].fundamental
    good, bad = fundamental(GOOD_INFO, spec), fundamental(BAD_INFO, spec)
    assert good["score"] > 80 and bad["score"] < 15
    assert bad["parts"]["pe"] == 0.0                       # loss-making: worst valuation, not "missing"
    m = fundamental_metrics(GOOD_INFO)
    assert m["dividend_yield"] == pytest.approx(0.04) and m["fcf_yield"] == pytest.approx(0.06)
    assert m["peg"] == pytest.approx(15 / 40)
    bank = fundamental({**GOOD_INFO, "sector": "Financial Services", "debtToEquity": 900}, spec)
    assert "debt_to_equity" not in bank["parts"] and bank["financial"]
    ky = fundamental_metrics({**GOOD_INFO, "currency": "TWD", "financialCurrency": "USD"})
    assert ky["fcf_yield"] is None                         # statements in USD, quote in TWD
    assert fundamental({}, spec)["score"] is None


def test_market_overrides_merge():
    cfg = parse_config({
        "fundamental": {"pe": {"weight": 2, "bad": 45, "good": 12}, "roe": {"weight": 3, "bad": 0.05, "good": 0.25}},
        "market_overrides": {"tw": {"fundamental": {"pe": {"bad": 35}}}},
        "filters": {"min_avg_turnover": {"tw": 5e7}},
        "markets": {"tw": {"stocks": {"2330.TW": "台積電"}}, "us": {"stocks": {"AAPL": "Apple"}}},
    })
    assert cfg.markets["tw"].fundamental["pe"] == {"weight": 2, "bad": 35, "good": 12}
    assert cfg.markets["us"].fundamental["pe"]["bad"] == 45
    assert cfg.markets["tw"].min_avg_turnover == 5e7 and cfg.markets["us"].min_avg_turnover == 0


class FakeSource:
    def __init__(self):
        self.info_calls = []

    def history(self, symbols, period):
        shapes = {"GOOD": UPTREND, "BAD": DOWNTREND, "THIN": UPTREND, "^BENCH": FLAT}
        return {s: bars(shapes[s], volume=10 if s == "THIN" else 1_000_000) for s in symbols if s in shapes}

    def info(self, symbol):
        self.info_calls.append(symbol)
        return {"GOOD": GOOD_INFO, "THIN": GOOD_INFO, "BAD": BAD_INFO}.get(symbol, {})


def fake_config():
    raw = load_config.__globals__["yaml"].safe_load((ROOT / "config" / "stock_screener.yaml").read_text(encoding="utf-8"))
    raw["markets"] = {"x": {"name": "測試", "benchmark": "^BENCH", "currency": "USD",
                            "stocks": {"GOOD": "好公司", "BAD": "壞公司", "THIN": "冷門股", "GONE": "下市"}}}
    raw["filters"]["min_avg_turnover"] = {"x": 1_000_000}
    return parse_config(raw)


def test_run_pipeline_picks_and_reports(tmp_path):
    from stock_screener.cli import Sources, run_screen
    from stock_screener.page import write_site
    from stock_screener.report import build_snapshot, render_markdown, write_reports

    cfg, fake = fake_config(), FakeSource()
    src = Sources(fake)
    cache = tmp_path / "data" / "fundamentals.json"
    [m], _ = run_screen(cfg, src, ["x"], cache, date(2026, 12, 4))
    rows = {r["symbol"]: r for r in m["rows"]}
    assert m["picks"] == ["GOOD"]
    assert rows["GOOD"]["rank"] == 1 and rows["GOOD"]["pick"]
    assert "成交金額不足" in rows["THIN"]["excluded"]
    assert {"虧損(EPS ≤ 0)", "ROE < 5%", "負債比過高", "股價在 MA240 之下"} <= set(rows["BAD"]["excluded"])
    assert rows["GONE"]["score"] is None and "財務資料不足" in rows["GONE"]["excluded"]

    # fundamentals cache: fresh entries are not refetched, stale ones are
    calls = len(fake.info_calls)
    run_screen(cfg, src, ["x"], cache, date(2026, 12, 5))
    assert len(fake.info_calls) == calls + 1               # only GONE (never cached) is retried
    run_screen(cfg, src, ["x"], cache, date(2026, 12, 9))
    assert len(fake.info_calls) == calls + 1 + 4
    assert rows["GOOD"]["diagnosis"]["level"] == "績優股" and rows["BAD"]["diagnosis"]["level"] == "不符合"

    snap = build_snapshot([m], cfg, "2026-12-04", {"model": "m", "markets": {"x": "整體偏多"}, "picks": {"GOOD": "獲利強"}})
    js, md = write_reports(snap, tmp_path / "reports")
    assert json.loads(js.read_text(encoding="utf-8"))["markets"][0]["picks"] == ["GOOD"]
    text = render_markdown(snap)
    assert "| 1 | GOOD | 好公司 |" in text and "獲利強" in text and "整體偏多" in text and "壞公司" in text
    page = write_site(snap, tmp_path / "site" / "stocks", tmp_path / "reports", {}, TW_LIST, "me/repo",
                      {"輝達": "NVDA"}, cfg=cfg).read_text(encoding="utf-8")
    assert '"picks":["GOOD"]' in page and "/*__" not in page
    assert '["2330","台積電","twse"' in page and 'const REPO = "me/repo"' in page
    assert 'src="https://hits.sh/frk618-ship-it.github.io/stock-screener.svg?' in page and 'referrerpolicy="no-referrer"' in page
    assert "github_pat" not in page and "LIVE.diagnose" in page and '"min_score":60' in page   # 瀏覽器端即時診斷
    assert (tmp_path / "site" / "stocks" / "us_fundamentals.json").read_text(encoding="utf-8") == "{}"
    site = tmp_path / "site" / "stocks"                    # App(PWA):manifest、service worker、圖示
    manifest = json.loads((site / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone" and all((site / i["src"]).exists() for i in manifest["icons"])
    assert (site / "sw.js").exists() and (site / "apple-touch-icon.png").exists()
    assert 'rel="manifest" href="manifest.webmanifest"' in page and 'serviceWorker.register("sw.js")' in page
    empty = write_site(None, tmp_path / "empty").read_text(encoding="utf-8")
    assert "const DATA = null" in empty


def test_commentary_uses_structured_output():
    from stock_screener.commentary import Commentary, MarketView, PickComment, write_commentary

    cfg = fake_config()
    from stock_screener.cli import Sources, run_screen

    [m], _ = run_screen(cfg, Sources(FakeSource()), ["x"], None, date(2026, 12, 4))

    class Resp:
        stop_reason = "end_turn"
        parsed_output = Commentary(markets=[MarketView(market="x", summary=" 摘要 ")],
                                   picks=[PickComment(symbol="GOOD", comment="強勢")])

    class Client:
        class beta:
            class messages:
                @staticmethod
                def parse(**kw):
                    assert "GOOD" in kw["messages"][0]["content"] and "BAD" not in kw["messages"][0]["content"]
                    return Resp()

    out = write_commentary([m], model="test-model", client=Client())
    assert out == {"model": "test-model", "markets": {"x": "摘要"}, "picks": {"GOOD": "強勢"}}


def test_incomplete_fundamentals_are_refetched_and_never_replace_good_data(tmp_path):
    from stock_screener.data import load_fundamentals

    quote_only = {"longName": "TSMC", "trailingPE": 23, "marketCap": 1e13}

    class Flaky:
        def __init__(self, answers):
            self.answers, self.calls = answers, []

        def history(self, symbols, period):
            return {}

        def info(self, symbol):
            self.calls.append(symbol)
            return self.answers.pop(0)

    cache = tmp_path / "f.json"
    src = Flaky([quote_only, GOOD_INFO, quote_only])
    assert load_fundamentals(["2330.TW"], src, cache, 3, date(2026, 12, 4)) == {"2330.TW": quote_only}
    # incomplete entry is not "fresh": refetched the same day, and the complete answer replaces it
    assert load_fundamentals(["2330.TW"], src, cache, 3, date(2026, 12, 4))["2330.TW"] == GOOD_INFO
    assert len(src.calls) == 2
    # once stale, a quote-only answer must not overwrite the complete cached data
    assert load_fundamentals(["2330.TW"], src, cache, 3, date(2026, 12, 9))["2330.TW"] == GOOD_INFO
    assert json.loads(cache.read_text(encoding="utf-8"))["2330.TW"]["fetched"] == "2026-12-04"



# ---------------------------------------------------------------- 籌碼

def inst_rows(days, foreign, trust, dealer=0):
    out = []
    for d in days:
        for name, net in (("Foreign_Investor", foreign), ("Investment_Trust", trust), ("Dealer_self", dealer)):
            out.append({"date": d, "name": name, "buy": max(net, 0), "sell": max(-net, 0)})
    return out


DAYS = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-11-02", periods=25)]


def test_chip_scores_institutional_buying():
    from stock_screener.chips import chip, daily_flows

    spec = load_config(ROOT / "config" / "stock_screener.yaml").markets["tw"].chip
    vol = pd.Series([1_000_000.0] * 25)
    buying = {"inst": inst_rows(DAYS, 80_000, 30_000),
              "margin": [{"date": d, "MarginPurchaseTodayBalance": 1000 - i * 5} for i, d in enumerate(DAYS)],
              "holding": [{"date": d, "ForeignInvestmentSharesRatio": 40 + i * 0.1} for i, d in enumerate(DAYS)]}
    selling = {"inst": inst_rows(DAYS, -80_000, -10_000),
               "margin": [{"date": d, "MarginPurchaseTodayBalance": 1000 + i * 20} for i, d in enumerate(DAYS)],
               "holding": [{"date": d, "ForeignInvestmentSharesRatio": 40 - i * 0.1} for i, d in enumerate(DAYS)]}
    good, bad = chip(buying, vol, spec), chip(selling, vol, spec)
    assert good["score"] == 100.0 and bad["score"] == 0.0
    m = good["metrics"]
    assert m["foreign_net"] == pytest.approx(0.08) and m["foreign_net_lots"] == 1600   # 20 日 × 80 張
    assert m["inst_buy_days"] == 10 and m["foreign_holding"] == pytest.approx(2.0)
    assert m["margin_change"] == pytest.approx(880 / 980 - 1)
    assert "外資連買 20 日" in good["signals"] and "土洋同買" in good["signals"]
    assert "外資大賣" in bad["signals"] and "融資大增" in bad["signals"]
    assert chip(None, vol, spec)["score"] is None
    flows = daily_flows(inst_rows(DAYS[:2], 1000, -500, 200))
    assert list(flows["total"]) == [700.0, 700.0]


def test_chip_rate_limit_stops_requests():
    from stock_screener.chips import FinMindSource, load_chips

    calls = []

    def fetch(url, token):
        calls.append(url)
        return {"status": 402, "msg": "Requests reach the upper limit."}

    src = FinMindSource(token="", fetch=fetch, pause=0)
    assert load_chips(["2330.TW", "2454.TW", "2317.TW"], src, date(2026, 12, 4), workers=1) == {}
    assert len(calls) == 1                       # 達上限後不再送出請求


def test_chip_dropped_for_whole_market_when_coverage_is_low():
    cfg = parse_config({**load_config.__globals__["yaml"].safe_load((ROOT / "config" / "stock_screener.yaml").read_text(encoding="utf-8"))})
    tw = cfg.markets["tw"]
    tw.stocks = {"A.TW": "甲", "B.TW": "乙"}
    prices = {"A.TW": bars(UPTREND), "B.TW": bars(UPTREND), "^TWII": bars(FLAT)}
    infos = {"A.TW": GOOD_INFO, "B.TW": GOOD_INFO}
    chips = {"A.TW": {"inst": inst_rows(DAYS, 80_000, 30_000), "margin": [], "holding": []}}
    res = screen_market(tw, prices, infos, cfg, chips)
    assert "籌碼資料只取得 1 / 2 檔" in res["chip_note"] and not any("chip" in r for r in res["rows"])
    full = screen_market(tw, prices, infos, cfg, {**chips, "B.TW": chips["A.TW"]})
    assert full["chip_note"] == "" and all(r["chip"]["score"] is not None for r in full["rows"])
    from stock_screener.report import build_snapshot, render_markdown

    md = render_markdown(build_snapshot([full], cfg, "2026-12-04", {"model": "m", "markets": {}, "picks": {"A.TW": "法人買超"}}))
    from stock_screener.cli import _score_extra

    data = (prices, infos, {"C.TW": chips["A.TW"]}, {})
    cfg.markets["tw"] = tw
    prices["C.TW"], infos["C.TW"] = bars(UPTREND), GOOD_INFO
    assert "chip" not in _score_extra(cfg, "tw", {"C.TW": "丙"}, data, res)[0]          # 參考結果沒計籌碼
    assert _score_extra(cfg, "tw", {"C.TW": "丙"}, data, full)[0]["chip"]["score"] == 100.0
    assert "| 籌碼 | 外資 20 日 | 投信 20 日 |" in md and "+1,600 張" in md and "法人買超" in md


# ---------------------------------------------------------------- 名稱 / 代號

TW_LIST = [["2308", "台達電", "twse", "電子零組件業"], ["1309", "台達化", "twse", "塑膠工業"],
           ["2330", "台積電", "twse", "半導體業"], ["5274", "信驊", "tpex", "半導體業"],
           ["2454", "聯發科", "twse", "半導體業"]]


def test_resolver_codes_names_and_us():
    from stock_screener.resolve import Resolver, parse_queries

    def search(q):
        return {"microsoft": [{"symbol": "MSFT", "quoteType": "EQUITY", "shortname": "Microsoft"}],
                "AAPL": [{"symbol": "AAPL", "quoteType": "EQUITY", "shortname": "Apple Inc."}]}.get(q, [])

    r = Resolver(TW_LIST, {"輝達": "NVDA"}, search=search, known={"2308.TW": "台達電"})
    assert parse_queries("2330, 聯發科、AAPL  輝達;(5274)") == ["2330", "聯發科", "AAPL", "輝達", "5274"]
    assert (r.resolve("2330").symbol, r.resolve("2330").market) == ("2330.TW", "tw")
    assert r.resolve("5274").symbol == "5274.TWO" and r.resolve("信驊").symbol == "5274.TWO"
    assert r.resolve("臺積電").symbol == "2330.TW"
    t = r.resolve("台達")
    assert t.symbol == "2308.TW" and "台達化" in t.note           # 選股範圍內的股票優先
    assert r.resolve("輝達").symbol == "NVDA" and r.resolve("輝達").market == "us"
    assert r.resolve("microsoft").symbol == "MSFT" and r.resolve("aapl").symbol == "AAPL"
    assert r.resolve("brk.b").symbol == "BRK-B"
    assert r.resolve("9999").error and r.resolve("不存在").error


def test_tw_list_cache(tmp_path):
    from stock_screener.resolve import load_tw_list

    rows = [{"stock_id": "2330", "stock_name": "台積電", "type": "twse", "industry_category": "電子工業"},
            {"stock_id": "2330", "stock_name": "台積電", "type": "twse", "industry_category": "半導體業"},
            {"stock_id": "7777", "stock_name": "興櫃股", "type": "emerging", "industry_category": ""}]
    cache = tmp_path / "tw.json"
    assert load_tw_list(cache, lambda: rows, date(2026, 12, 4)) == [["2330", "台積電", "twse", "半導體業"]]
    assert load_tw_list(cache, lambda: 1 / 0, date(2026, 12, 6)) == [["2330", "台積電", "twse", "半導體業"]]  # 快取未過期
    assert load_tw_list(cache, lambda: 1 / 0, date(2026, 12, 20))[0][0] == "2330"   # 更新失敗時沿用舊清單


# ---------------------------------------------------------------- 個股診斷

def test_diagnose_outside_universe_and_store(tmp_path):
    from stock_screener.cli import Sources, diagnose_symbols, run_screen, _store_rows
    from stock_screener.diagnose import load_store, save_store

    class Src(FakeSource):
        def history(self, symbols, period):
            out = super().history([s for s in symbols if s != "EXTRA"], period)
            if "EXTRA" in symbols:
                out["EXTRA"] = bars(UPTREND)
            return out

        def info(self, symbol):
            return GOOD_INFO if symbol == "EXTRA" else super().info(symbol)

    cfg = fake_config()
    src = Sources(Src())
    markets, _ = run_screen(cfg, src, ["x"], None, date(2026, 12, 4))
    snap = {"date": "2026-12-04", "markets": markets}
    rows = diagnose_symbols(cfg, src, {"x": {"EXTRA": "額外", "BAD": "壞公司"}}, None, date(2026, 12, 4), snap)["x"]
    by = {r["symbol"]: r for r in rows}
    d = by["EXTRA"]["diagnosis"]
    assert d["level"] == "績優股" and d["percentile"] == 33 and "rank" not in by["EXTRA"]
    assert {x["label"] for x in d["strengths"]} >= {"ROE", "營業利益率"}
    assert by["BAD"] is next(r for r in markets[0]["rows"] if r["symbol"] == "BAD")   # 選股範圍內:直接沿用
    assert by["BAD"]["diagnosis"]["level"] == "不符合" and "負債比過高" in by["BAD"]["diagnosis"]["summary"]

    store = {}
    _store_rows(store, {"x": rows}, "2026-12-04", {"EXTRA"}, "2026-12-04T10:00:00+08:00")
    save_store(tmp_path / "d.json", store)
    loaded = load_store(tmp_path / "d.json")
    assert loaded["EXTRA"]["requested"] == "2026-12-04T10:00:00+08:00" and loaded["BAD"]["market"] == "x"

    # 每日選股時順便更新診斷過、但不在選股範圍內的股票(不影響排名)
    m2, extra_rows = run_screen(cfg, src, ["x"], None, date(2026, 12, 5), {"x": {"EXTRA": "額外"}})
    assert [r["symbol"] for r in extra_rows["x"]] == ["EXTRA"] and len(m2[0]["rows"]) == 4


def test_diagnosis_levels():
    from stock_screener.diagnose import diagnose_row

    cfg = fake_config()
    market = {"name": "測試", "rows": [{"symbol": s, "score": v} for s, v in (("A", 40), ("B", 55), ("C", 80))]}
    row = lambda score, excluded=(): {"symbol": "Z", "score": score, "excluded": list(excluded),  # noqa: E731
                                      "technical": {"score": score, "parts": {}, "metrics": {}},
                                      "fundamental": {"score": score, "parts": {}, "metrics": {}}}
    assert diagnose_row(row(70), market, cfg, {})["level"] == "績優股"
    assert diagnose_row(row(70), market, cfg, {})["percentile"] == 67
    assert diagnose_row(row(70, ["負債比過高"]), market, cfg, {})["level"] == "觀察"
    assert diagnose_row(row(52), market, cfg, {})["level"] == "觀察"
    assert diagnose_row(row(30), market, cfg, {})["level"] == "不符合"
    assert diagnose_row(row(None), market, cfg, {})["level"] == "資料不足"


def test_us_fundamentals_universe_and_refresh(tmp_path):
    from stock_screener.usfund import load, page_list, refresh, universe

    rows = [{"date": "2026-12-01", "stock_id": "BIG", "MarketCap": 9e11, "stock_name": "Big Corp. Common Stock"},
            {"date": "2026-12-01", "stock_id": "BRK.B", "MarketCap": 8e11, "stock_name": "Berkshire Hathaway Inc."},
            {"date": "2026-12-01", "stock_id": "TINY", "MarketCap": 1e8, "stock_name": "Tiny"},
            {"date": "2019-01-01", "stock_id": "GONE", "MarketCap": 5e11, "stock_name": "Delisted"},
            {"date": "2026-12-01", "stock_id": "SPY", "MarketCap": 0, "stock_name": "ETF"}]
    names = universe(rows, 5e9)
    assert list(names) == ["BIG", "BRK-B"] and names["BIG"] == "Big Corp."
    info = {"shortName": "Big", "sector": "Technology", "returnOnEquity": 0.3, "trailingEps": 5, "currentPrice": 100,
            "dividendRate": 2}
    path = tmp_path / "us.json"
    refresh(path, names, lambda s: info if s == "BIG" else {}, date(2026, 12, 4), max_fetch=1)
    st = load(path)["stocks"]
    assert list(st) == ["BIG"] and st["BIG"]["m"]["roe"] == 0.3 and st["BIG"]["dr"] == 2
    refresh(path, names, lambda s: {}, date(2026, 12, 5))                       # 只抓還沒有的
    assert set(load(path)["stocks"]) == {"BIG", "BRK-B"} and page_list(load(path))[0] == ["BIG", "Big"]


def test_sector_ranking(tmp_path):
    from stock_screener.page import write_site
    from stock_screener.sectors import load, rank_market, save, tw_universe

    members = tw_universe([["2330", "台積電", "twse", "半導體業"], ["0050", "元大台灣50", "twse", "ETF"],
                           ["6488", "環球晶", "tpex", "半導體業"], ["2454", "聯發科", "twse", "半導體業"],
                           ["1101", "台泥", "twse", "水泥工業"], ["2603", "長榮", "twse", "電子工業"]])
    assert set(members) == {"2330.TW", "6488.TWO", "2454.TW", "1101.TW", "2603.TW"}
    assert members["2603.TW"][1] == "其他電子業"                    # 同一類別不同名稱會合併
    cfg = fake_config()
    cfg.markets["tw"] = cfg.markets.pop("x")
    cfg.markets["tw"].key = "tw"
    up, down = bars(UPTREND), bars(DOWNTREND)
    prices = {"2330.TW": up, "6488.TWO": down, "2454.TW": up, "1101.TW": up}
    good = {"m": {"roe": 0.3, "operating_margin": 0.3, "gross_margin": 0.5, "revenue_growth": 0.3, "earnings_growth": 0.3,
                  "debt_to_equity": 20, "current_ratio": 2.5, "eps": 10}, "dr": 5}
    store = {"2330.TW": good, "6488.TWO": {"m": {"roe": 0.01, "eps": -1}}, "2454.TW": good, "1101.TW": good}
    res = rank_market(cfg, "tw", members, store, prices, None, picks={"2330.TW"})
    assert [g["name"] for g in res["industries"]] == ["半導體業"]            # 水泥只有 1 檔,不足 3 檔不列出
    top = res["industries"][0]["top"]
    assert top[-1]["symbol"] == "6488.TWO" and top[-1]["level"] != "績優股" and top[0]["pick"] is (top[0]["symbol"] == "2330.TW")
    assert res["industries"][0]["good"] == 2 and abs(top[0]["pe"] - top[0]["price"] / 10) < 1e-9   # 本益比用最新股價重算
    asp = res["industries"][0]["aspects"]                               # 同業平均(診斷比較的基準)
    assert set(asp) == {"趨勢", "動能", "獲利能力", "成長性", "財務體質", "估值"} and all("_asp" not in r for r in top)
    assert 0 <= asp["趨勢"] <= 100 and asp["獲利能力"] is not None
    save(tmp_path / "sectors.json", {"date": "2026-12-05", "min_score": 60, "markets": [res]})
    assert load(tmp_path / "sectors.json")["markets"][0]["industries"][0]["good"] == 2
    page = write_site(None, tmp_path / "site", tmp_path).read_text(encoding="utf-8")
    assert '"industries":[{"name":"半導體業"' in page and "renderSectors" in page
    assert '"alias":{' in page and "function peerOf" in page and "function prefHtml" in page
    prefs = {p["key"]: p for p in res["prefs"]}
    assert list(prefs) == ["volume", "tech", "trad", "fin", "high", "yield"]
    assert [r["symbol"] for r in prefs["tech"]["rows"]] == [r["symbol"] for r in top if r["level"] == "績優股"]
    assert [r["symbol"] for r in prefs["trad"]["rows"]] == ["1101.TW"] and prefs["fin"]["good"] == 0   # 水泥業不足 3 檔不列產業,仍算進偏好
    assert all({"status", "turnover", "industry"} <= set(r) for r in prefs["tech"]["rows"])
    assert all("turnover" not in r for r in top)


def test_preferences_categories():
    from stock_screener.sectors import preferences

    def row(sym, ind, price=100, dy=0.01, t=1e8, score=70, level="績優股"):
        return {"symbol": sym, "name": sym, "industry": ind, "price": price, "dividend_yield": dy, "turnover": t,
                "score": score, "level": level}

    rows = [row("A", "半導體業", score=80, t=5e9), row("B", "鋼鐵工業", price=600, dy=0.05), row("C", "金融保險", dy=0.06),
            row("D", "生技醫療業"), row("E", "航運業", level="觀察", t=9e9)]
    p = {x["key"]: [r["symbol"] for r in x["rows"]] for x in preferences(rows, "tw")}
    assert p["tech"] == ["A"] and p["trad"] == ["B"] and p["fin"] == ["C"] and p["high"] == ["B"]
    assert p["yield"] == ["B", "C"] and p["volume"] == ["A", "B", "C", "D"]          # 觀察股不列入


def test_levels_rules_and_ticks():
    from stock_screener.levels import levels, round_price

    assert round_price(1234.4, "tw") == 1235 and round_price(87.66, "tw") == 87.7 and round_price(5.123, "tw") == 5.12
    assert round_price(312.3, "tw", "down") == 312.0 and round_price(312.3, "tw", "up") == 312.5
    base = {"ma20": 100.0, "ma60": 90.0, "atr": 4.0, "high_52w": 110.0}
    lv = levels({**base, "price": 101.0}, "tw")
    assert (lv["entry_low"], lv["entry"], lv["entry_high"], lv["stop"], lv["target"]) == (98.0, 100.0, 102.0, 92.0, 116.0)
    assert lv["status"] == "buy" and lv["resistance"] == 110.0 and abs(lv["risk_now"] - 9 / 101) < 1e-9
    assert levels({**base, "price": 108.0}, "tw")["status"] == "wait"
    assert levels({**base, "price": 95.0}, "tw")["status"] == "below"
    assert levels({**base, "price": 88.0}, "tw")["status"] == "weak"
    assert levels({**base, "ma20": 89.0, "price": 95.0}, "us")["status"] == "weak"
    assert levels({"price": 1.0}, "tw") is None
    assert "季線 90 之下" in levels({**base, "price": 88.0}, "tw")["note"]


def test_levels_backtest_rules():
    import pandas as pd

    from stock_screener.backtest import Snapshot
    from stock_screener.levels_backtest import simulate_levels

    idx = pd.bdate_range("2025-01-01", periods=140)
    d0, d1 = idx[99], idx[139]                         # 前 100 天讓季線有值
    def frame(closes, lows=None, highs=None):
        c = pd.Series(closes, index=idx, dtype=float)
        return pd.DataFrame({"Open": c, "High": highs if highs is not None else c, "Low": lows if lows is not None else c,
                             "Close": c, "Volume": 1e6})
    base = [100.0] * 100
    # A:等待拉回 → 第 3 天盤中低點碰到 105 成交,之後漲到目標 120 賣一半,再跌回成本以下出清
    a = base + [110, 108, 107, 106, 110, 115, 121, 118, 112, 104] + [104] * 30
    a_low = pd.Series(a, index=idx); a_low.iloc[102] = 104.5
    a_high = pd.Series(a, index=idx); a_high.iloc[106] = 121
    # B:可分批進場,之後收盤跌破停損 90
    b = [85.0] * 99 + [100, 98, 95, 89] + [89] * 37      # 月底 100 買進;季線約 85,收盤 89 先跌破停損 90
    lv = lambda st, lo, hi, stop, tgt: {"status": st, "entry_low": lo, "entry_high": hi, "stop": stop, "target": tgt}
    rows = [{"symbol": "A", "technical": 80, "fundamental": 80, "chip": 80, "excluded": [], "levels": lv("wait", 100, 105, 95, 120)},
            {"symbol": "B", "technical": 70, "fundamental": 70, "chip": 70, "excluded": [], "levels": lv("buy", 98, 102, 90, 120)}]
    prices = {"A": frame(a, a_low, a_high), "B": frame(b)}
    snaps = [Snapshot(str(d0.date()), rows), Snapshot(str(d1.date()), rows)]
    w = {"technical": 1, "fundamental": 1, "chip": 1}
    full = simulate_levels(snaps, prices, [d0, d1], w, 60, 10, "levels", True)
    assert full["trades"] == 2 and full["fill_rate"] == 1.0
    assert full["reasons"] == {"回到成本": 1, "停損": 1}
    # A 成交 105 → 一半在 121 賣出(開盤 121 已高於目標 120,以開盤價成交)、一半 104(跌破成本);B 100 → 89
    assert abs((1 + full["returns"][0]) - (0.5 * (1 - 0.001425) * (0.5 * 121 + 0.5 * 104) / 105 * (1 - 0.004425)
                                           + 0.5 * (1 - 0.001425) * 89 / 100 * (1 - 0.004425))) < 1e-9
    hold = simulate_levels(snaps, prices, [d0, d1], w, 60, 10, "none", False)
    assert abs(hold["returns"][0] - (0.5 * (1 - 0.001425) * (104 / 100 + 89 / 100) - 1)) < 1e-9


SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>Google News</title>
<item><title>台積電法說會 營收創新高、上修全年展望 - 經濟日報</title><link>https://news.google.com/a1</link>
  <pubDate>Fri, 05 Dec 2026 08:00:00 GMT</pubDate><source url="https://money.udn.com">經濟日報</source></item>
<item><title>台積電法說會 營收創新高、上修全年展望 - 工商時報</title><link>https://news.google.com/a2</link>
  <pubDate>Fri, 05 Dec 2026 09:00:00 GMT</pubDate><source url="https://ctee.com.tw">工商時報</source></item>
<item><title>2330 外資賣超 股價收黑 - 鉅亨網</title><link>https://news.google.com/a3</link>
  <pubDate>Thu, 04 Dec 2026 10:00:00 GMT</pubDate><source url="https://cnyes.com">鉅亨網</source></item>
<item><title>台積電赴美設廠進度說明 - 中央社</title><link>https://news.google.com/a4</link>
  <pubDate>Thu, 04 Dec 2026 06:00:00 GMT</pubDate><source url="https://cna.com.tw">中央社</source></item>
<item><title>半導體類股今日表現 - 某網站</title><link>https://news.google.com/a5</link>
  <pubDate>Fri, 05 Dec 2026 06:00:00 GMT</pubDate><source url="https://x.com">某網站</source></item>
<item><title>台積電十天前的舊聞 大漲 - 舊報</title><link>https://news.google.com/a6</link>
  <pubDate>Mon, 24 Nov 2026 06:00:00 GMT</pubDate><source url="https://old.com">舊報</source></item>
</channel></rss>"""


def test_news_scoring():
    from datetime import datetime, timezone

    from stock_screener.news import parse_rss, score_items, search_url, sentiment

    items = parse_rss(SAMPLE_RSS)
    assert items[0]["title"] == "台積電法說會 營收創新高、上修全年展望" and items[0]["source"] == "經濟日報"
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    nw = score_items(items, "台積電", "2330", now, days=3)
    # 轉載去重、無關(沒提到公司)與超過 3 天的新聞不算 → 3 則:正 1、負 1、中性 1
    assert (nw["count"], nw["pos"], nw["neg"]) == (3, 1, 1) and nw["score"] == 50.0 and nw["label"] == "中性"
    assert [x["s"] for x in nw["items"]] == [1, -1, 0]           # 有立場的先列
    assert sentiment("旺宏擴產 營收年增") == 1 and sentiment("虧損收斂") == 1 and sentiment("砍單衝擊 股價重挫") == -1
    only_pos = score_items(items[:1], "台積電", "2330", now)
    assert only_pos["score"] == round(50 + 50 / 3, 1) and only_pos["label"] == "偏多"
    assert score_items([], "台積電", "2330", now)["score"] is None
    # 公司名稱裡的關鍵字不算:旺宏的「旺」、合作金庫的「合作」
    assert score_items([{"title": "合作金庫 董事會今召開", "source": "", "link": "", "time": ""}], "合作金庫", "5880", now)["pos"] == 0
    # 同名排除、別名、報價頁
    t = lambda x: {"title": x, "source": "", "link": "", "time": ""}
    yy = score_items([t("王陽明新片殺青"), t("陽明交大合併五年"), t("陽明 外資買超 股價走揚"), t("陽明(2609) 個股概覽"),
                      t("貨櫃三雄 長榮、萬海、陽明 運價回升")], "陽明", "2609", now, exclude=("王陽明", "陽明交大"))
    assert yy["count"] == 2 and yy["pos"] == 2
    assert score_items([t("和泰 11 月掛牌數成長")], "和泰車", "2207", now, aliases=("和泰",))["count"] == 1
    assert score_items([t("長榮航 外籍機師爭議")], "長榮", "2603", now, exclude=("長榮航",))["count"] == 0
    assert "%22%E5%92%8C%E6%B3%B0%22" in search_url("和泰車", "2207", 3, ("和泰",))     # "和泰" 在查詢裡
    assert "when%3A3d" in search_url("台積電", "2330", 3) and "ceid=TW%3Azh-Hant" in search_url("台積電", "2330", 3)


def test_attach_news_and_page(tmp_path):
    from stock_screener.cli import attach_news
    from stock_screener.config import parse_config
    from stock_screener.news import fetch_news
    from stock_screener.report import build_snapshot, render_markdown
    from datetime import datetime, timezone

    cfg = parse_config({"news": {"markets": ["tw"], "days": 3},
                        "markets": {"tw": {"name": "台股", "stocks": {"2330.TW": "台積電"}}, "us": {"name": "美股", "stocks": {}}}})
    got = fetch_news({"2330.TW": "台積電", "9999.TW": "壞掉"}, get=lambda url: SAMPLE_RSS if "2330" in url else b"<bad",
                     now=datetime(2026, 12, 6, tzinfo=timezone.utc), pause=0)
    assert set(got) == {"2330.TW"} and got["2330.TW"]["count"] == 3
    row = {"symbol": "2330.TW", "name": "台積電", "score": 70.0, "pick": True, "excluded": [], "rank": 1,
           "technical": {"score": 70, "metrics": {"price": 1000}, "signals": []}, "fundamental": {"score": 70, "metrics": {}}}
    markets = [{"key": "tw", "name": "台股", "rows": [row], "picks": ["2330.TW"], "weights": {}, "benchmark": "^TWII"},
               {"key": "us", "name": "美股", "rows": [], "picks": [], "weights": {}, "benchmark": "^GSPC"}]
    attach_news(cfg, markets, {}, fetch=lambda stocks, days: {s: got["2330.TW"] for s in stocks})
    assert row["news"]["label"] == "中性" and "news" not in markets[1] and markets[0]["news_note"] == ""
    md = render_markdown(build_snapshot(markets, cfg, "2026-12-06"))
    assert "**消息面**" in md and "| 2330.TW | 台積電 | 中性 50 | 3(1 / 1) | 台積電法說會 營收創新高、上修全年展望 |" in md
    attach_news(cfg, markets, {}, fetch=lambda stocks, days: {})
    assert "無法取得" in markets[0]["news_note"]
    from stock_screener.page import render_page
    assert "function newsHtml" in render_page(None)


def test_track_performance(tmp_path):
    from stock_screener.page import render_page, write_site
    from stock_screener.track import build, load_reports, update

    def snap(d, picks):
        rows = [{"symbol": s, "name": s.lower(), "score": 70.0} for s in ("A", "B", "C")]
        return {"date": d, "markets": [{"key": "tw", "name": "台股", "benchmark": "IX", "picks": picks, "rows": rows}]}

    days = pd.bdate_range("2026-12-01", periods=6)          # 12-01 (Tue) … 12-08 (Tue)
    s = lambda o, c: pd.DataFrame({"Open": o, "Close": c}, index=days)
    prices = {"A": s([10, 10, 10.5, 11, 12, 12.5], [10, 10, 11, 12, 12, 13]),
              "B": s([20, 20, 20, 19, 18, 18], [20, 20, 20, 18, 18, 18]),
              "C": s([5, 5, 5, 5, 4, 5.5], [5, 5, 5, 5, 5, 6]),
              "IX": s([100, 100, 100, 101, 102, 102], [100, 100, 101, 102, 102, 103])}
    for d, p in (("2026-12-02", ["A", "B"]), ("2026-12-05", ["C"]), ("2026-12-06", ["A"]), ("2026-12-09", ["B"])):
        (tmp_path / f"{d}.json").write_text(json.dumps(snap(d, p)), encoding="utf-8")
    reports = load_reports(tmp_path)
    assert [r["date"] for r in reports] == ["2026-12-02", "2026-12-05", "2026-12-06", "2026-12-09"]
    m = build(reports, prices)["markets"][0]
    # 12-05 (Sat) and 12-06 (Sun) both enter at Monday 12-07's open: only the first one counts
    assert [c["date"] for c in m["cohorts"]] == ["2026-12-09", "2026-12-05", "2026-12-02"]
    # the 12-02 report enters at the next trading day's (12-03) open, not the report day's close
    a = next(p for p in m["picks"] if p["date"] == "2026-12-02" and p["symbol"] == "A")
    assert a["entry_date"] == "2026-12-03" and a["entry"] == 10.5
    # the 12-05 report drops A and B: both are sold at the next trading day's (12-07) open
    assert a["status"] == "已出場" and a["exit_date"] == "2026-12-07" and a["last"] == 12 and a["days"] == 2
    assert a["ret"] == pytest.approx(12 / 10.5 - 1, abs=1e-4)
    assert a["bench"] == pytest.approx(0.02) and a["excess"] == pytest.approx(12 / 10.5 - 1.02, abs=1e-4)
    assert next(p for p in m["picks"] if p["date"] == "2026-12-09")["status"] == "待進場"
    late = next(p for p in m["picks"] if p["date"] == "2026-12-05")
    assert late["symbol"] == "C" and late["entry_date"] == "2026-12-07" and late["entry"] == 4
    assert late["ret"] == pytest.approx(0.5, abs=1e-4)
    # dropped by the 12-09 report, but no trading day after it yet: still held
    assert late["status"] == "持有中" and late["exit_pending"] == "2026-12-09" and late["bench"] == pytest.approx(103 / 102 - 1, abs=1e-4)
    s_ = m["summary"]
    assert s_["picks"] == 4 and s_["tracked"] == 3 and s_["win_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert s_["avg_ret"] == pytest.approx((12 / 10.5 - 1 - 0.1 + 0.5) / 3, abs=1e-4)
    # curve: flat at the 12-02 close, A+B bought at 12-03's open, swapped to C at 12-07's open
    assert [p["date"] for p in m["curve"]][:2] == ["2026-12-02", "2026-12-03"]
    assert m["curve"][1]["port"] == pytest.approx((11 / 10.5 - 1) / 2, abs=1e-4)
    assert m["curve"][1]["bench"] == pytest.approx(0.01) and m["curve"][-1]["bench"] == pytest.approx(0.03)
    assert m["curve"][-1]["port"] == pytest.approx(
        (1 + (11 / 10.5 - 1) / 2) * (1 + (12 / 11 - 1 - 0.1) / 2) * (5 / 4) * (6 / 5) - 1, abs=1e-4)
    # an entry bar that is the latest bar shows the open as the entry price but no return yet
    today = build(reports[:1], {k: v.iloc[:3] for k, v in prices.items()})["markets"][0]["picks"]
    assert {p["status"] for p in today} == {"今日進場"} and {p["entry"] for p in today} == {10.5, 20}

    class Src:
        def history(self, symbols, period):
            assert set(symbols) == {"IX", "A", "B", "C"}
            return prices

    update(tmp_path, Src())
    assert json.loads((tmp_path / "track.json").read_text(encoding="utf-8"))["reports"] == 4
    html = write_site(None, tmp_path / "site", tmp_path).read_text(encoding="utf-8")
    assert '"key":"tw"' in html and "function renderTrack" in html
    assert "const TRACK = null" in render_page(None)


def test_diagnosis_compare_radar_on_page():
    from stock_screener.page import render_page

    html = render_page(None)
    for needle in ('id="dcmp"', "function renderCompare", "function radarSvg", '"獲利能力"', '"估值"', "assignSlots"):
        assert needle in html


def test_pick_video(tmp_path):
    from stock_screener.page import render_page
    from stock_screener.video import available, make_videos

    assert "const VIDEOS = {}" in render_page(None) and "影片摘要" in render_page(None)
    snap_path = ROOT / "reports/stocks/latest.json"
    if available() or not snap_path.exists():
        pytest.skip(f"no video tools: {available()}")
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    snap["markets"] = snap["markets"][:1]
    m = snap["markets"][0]
    m["picks"] = m["picks"][:2]
    got = make_videos(snap, tmp_path, "example.github.io/x", voice=False)
    e = got[m["key"]]
    assert e["src"] == f"video/{m['key']}.mp4" and e["picks"] == 2 and e["seconds"] >= 4 + 5 * 2 + 6
    mp4 = tmp_path / e["src"]
    assert mp4.stat().st_size > 10_000 and mp4.read_bytes()[4:8] == b"ftyp" and (tmp_path / e["poster"]).exists()
    assert make_videos(None, tmp_path) == {}
    assert e["voice"] is False and e["captions"] is None and (tmp_path / e["script"]).read_text(encoding="utf-8")
    assert make_videos(snap, tmp_path, "example.github.io/x", voice=False)[m["key"]] == e   # 內容相同就沿用


def test_narration_script():
    from stock_screener import narration as n
    from stock_screener.video import ST

    assert n.code("2330.TW") == "二三三零" and n.say_date("2026-12-12") == "12月12日"
    assert n.change(-0.219) == "下跌百分之21.9" and n.change(0.05) == "上漲百分之5"
    assert n.money(1050.0, "元") == "1050元" and n.money(123.45, "美元") == "123.5美元" and n.money(12.345, "美元") == "12.35美元"
    tw = {"key": "tw", "name": "台股", "picks": ["2330.TW"], "weights": {"technical": 0.35, "fundamental": 0.45, "chip": 0.2},
          "benchmark_ret_3m": -0.1}
    r = {"symbol": "2330.TW", "name": "台積電", "industry": "半導體業", "score": 82.04, "diagnosis": {"level": "績優股"},
         "levels": {"status": "wait", "entry_low": 1050, "entry_high": 1080, "stop": 990}, "news": {"label": "偏多"}}
    t = n.title_script(tw, "2026-12-12")
    assert t[0] == (n.GUEST, "小雅,今天的台股績優股出爐了嗎?") and t[1] == (n.HOST, "出爐囉!這次一共精選出1檔!")
    assert t[-1] == (n.HOST, "大盤近三個月下跌百分之10,這時候更要挑體質好的公司!")
    assert n.pick_script(tw, r, 0, ST) == [
        (n.GUEST, "第1名是哪一檔?"), (n.HOST, "是台積電,代號二三三零,屬於半導體業!綜合分數82分,是績優股。"),
        (n.GUEST, "現在可以買嗎?"),
        (n.HOST, "可買進,追價風險較高。進場區間在1050元到1080元,跌破990元就停損。另外,近期消息面偏多。")]
    us = {**tw, "key": "us"}
    p = n.pick_script(us, {**r, "symbol": "NVDA", "name": "NVIDIA"}, 1, ST)
    assert p[0] == (n.GUEST, "那第2名呢?") and p[1][1].startswith("是NVIDIA!綜合分數")
    assert all(who in n.SPEAKERS for who, _ in n.outro_script(tw))
    assert n.as_text(p[:1]) == "小凱:那第2名呢?"
    # 小凱只說固定句子:每一句都有預先產生的真人聲音片段
    lines = n.guest_lines()
    said = [x for s in (t, n.pick_script(tw, r, 0, ST), p, n.outro_script(tw)) for who, x in s if who == n.GUEST]
    assert set(said) <= set(lines) and len(lines) == len(set(lines))
    assert set(n.guest_lines(picks=20)) >= {n.ASK_NEXT[i % 4].format(n=i + 1) for i in range(20)}
    have = {f.name for f in n.guest_dir().glob("*.wav")}
    assert {n.clip_name(x) for x in lines} <= have, "小凱的聲音片段不齊:請執行 python -m stock_screener.guest_voice"
    assert n.zh_int(249) == "兩百四十九" and n.zh_int(1050) == "一千零五十" and n.zh_int(12) == "十二"
    assert n.zh_int(20500) == "兩萬零五百" and n.zh_int(2412) == "兩千四百一十二" and n.zh_int(0) == "零"
    assert n.zh_number("258.5") == "兩百五十八點五" and n.zh_number("615.46") == "六百一十五點四六"
    fake = n.Kokoro.__new__(n.Kokoro)
    fake.en, fake.tokens = {"meta", "platform", "a"}, set("ʧAIɹəɜæksɛntbvi ˈˌ")
    assert fake.english("是Meta Platform和AbbVie!") == "是meta platform和a b b v i e!"
    assert fake.phones("æksˈɛntʃɚ") == "æ k s ˈ ɛ n ʧ ə ɹ" and fake.phones("tˈaɪm") == "t ˈ I"

# ---------------------------------------------------------------- review fixes (EGM 2026-12)

def test_market_weight_overrides_merge_per_facet():
    base = {"weights": {"technical": 0.45, "fundamental": 0.55},
            "markets": {"tw": {"stocks": {}}, "us": {"stocks": {}}}}
    cfg = parse_config({**base, "market_overrides": {"tw": {"weights": {"chip": 0.25}}}})
    # a partial override keeps the facets it leaves out (it used to replace the whole set)
    assert cfg.markets["tw"].weights == {"technical": 0.45, "fundamental": 0.55, "chip": 0.25}
    assert cfg.markets["us"].weights == {"technical": 0.45, "fundamental": 0.55}
    full = parse_config({**base, "market_overrides": {"tw": {"weights": {"technical": 0.35, "fundamental": 0.45, "chip": 0.2}}}})
    assert full.markets["tw"].weights == {"technical": 0.35, "fundamental": 0.45, "chip": 0.2}
    with pytest.raises(ValueError, match="technical"):
        parse_config({**base, "market_overrides": {"tw": {"weights": {"technical": 0}}}})
    assert load_config(ROOT / "config" / "stock_screener.yaml").markets["tw"].weights == \
        {"technical": 0.35, "fundamental": 0.45, "chip": 0.2}


def test_chip_coverage_counts_usable_chip_scores_not_empty_answers():
    cfg = load_config(ROOT / "config" / "stock_screener.yaml")
    tw = cfg.markets["tw"]
    tw.stocks = {"A.TW": "甲", "B.TW": "乙"}
    prices = {"A.TW": bars(UPTREND), "B.TW": bars(UPTREND), "^TWII": bars(FLAT)}
    infos = {"A.TW": GOOD_INFO, "B.TW": GOOD_INFO}
    good = {"inst": inst_rows(DAYS, 80_000, 30_000), "margin": [], "holding": []}
    empty = {"inst": [], "margin": [], "holding": []}            # FinMind answered, but with no rows
    res = screen_market(tw, prices, infos, cfg, {"A.TW": good, "B.TW": empty})
    assert "籌碼資料只取得 1 / 2 檔" in res["chip_note"] and not any("chip" in r for r in res["rows"])


def test_same_day_rerun_keeps_first_published_picks_for_tracking(tmp_path):
    import copy

    from stock_screener.cli import Sources, run_screen
    from stock_screener.report import build_snapshot, write_reports
    from stock_screener.track import load_reports

    cfg = fake_config()
    [m], _ = run_screen(cfg, Sources(FakeSource()), ["x"], None, date(2026, 12, 8))
    assert m["picks"] == ["GOOD"]
    first = {**build_snapshot([m], cfg, "2026-12-08"), "generated_at": "2026-12-07T22:45:00+00:00"}
    write_reports(first, tmp_path)
    rerun_m = copy.deepcopy(m)
    rerun_m["picks"] = []                                             # a manual rerun picks something else
    other = {**copy.deepcopy(m), "key": "z", "name": "其他"}           # and covers a market the first run did not
    js, _ = write_reports({**build_snapshot([rerun_m, other], cfg, "2026-12-08"),
                           "generated_at": "2026-12-08T06:00:00+00:00"}, tmp_path)
    saved = json.loads(js.read_text(encoding="utf-8"))
    assert saved["markets"][0]["picks"] == []                         # the page shows the latest run
    assert saved["first_published"]["generated_at"] == "2026-12-07T22:45:00+00:00"
    [rep] = load_reports(tmp_path)
    assert [p["symbol"] for p in rep["markets"]["x"]["picks"]] == ["GOOD"]   # tracking keeps the first picks
    assert [p["symbol"] for p in rep["markets"]["z"]["picks"]] == ["GOOD"]


def test_run_fails_when_a_requested_market_has_no_scores(tmp_path, monkeypatch):
    import yaml

    from stock_screener import cli

    raw = yaml.safe_load((ROOT / "config" / "stock_screener.yaml").read_text(encoding="utf-8"))
    raw["markets"] = {"x": {"name": "測試", "benchmark": "^BENCH", "currency": "USD", "stocks": {"GOOD": "好公司"}},
                      "y": {"name": "斷線", "benchmark": "^NONE", "currency": "USD", "stocks": {"GONE": "下市"}}}
    raw["filters"]["min_avg_turnover"] = {}
    conf = tmp_path / "c.yaml"
    conf.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(cli, "make_sources", lambda *a, **k: cli.Sources(FakeSource()))
    base = ["-c", str(conf), "run", "--no-llm", "--no-news", "--data-dir", str(tmp_path / "d")]
    assert cli.main(base + ["-o", str(tmp_path / "r1"), "-m", "x"]) == 0
    assert cli.main(base + ["-o", str(tmp_path / "r2")]) == 1          # y has no data at all


def test_data_status_reports_coverage_and_stale_fundamentals(tmp_path):
    from stock_screener.cli import Sources, run_screen
    from stock_screener.report import build_snapshot, render_markdown

    cfg, fake = fake_config(), FakeSource()
    cache = tmp_path / "fundamentals.json"
    [m], _ = run_screen(cfg, Sources(fake), ["x"], cache, date(2026, 12, 4))
    st = m["data_status"]
    assert (st["stocks"], st["prices"], st["chips"]) == (4, 3, None)     # GONE has no prices; market x has no chips
    assert st["fund_oldest"] == "2026-12-04" and st["fund_kept"] == 0
    assert st["text"].startswith("資料狀態:價格 3/4、財務 ") and "籌碼" not in st["text"]

    class Outage(FakeSource):                                           # Yahoo stops answering fundamentals
        def info(self, symbol):
            return {}

    [m2], _ = run_screen(cfg, Sources(Outage()), ["x"], cache, date(2026, 12, 10))
    st2 = m2["data_status"]
    assert st2["fund_oldest"] == "2026-12-04" and st2["fund_kept"] == 3   # GOOD, BAD, THIN reuse the 12-04 data
    assert "最舊 2026-12-04,3 檔沿用舊資料" in st2["text"]
    assert st2["text"] in render_markdown(build_snapshot([m2], cfg, "2026-12-10"))


def test_tw_data_status_counts_usable_chips():
    cfg = load_config(ROOT / "config" / "stock_screener.yaml")
    tw = cfg.markets["tw"]
    tw.stocks = {"A.TW": "甲", "B.TW": "乙"}
    prices = {"A.TW": bars(UPTREND), "B.TW": bars(UPTREND), "^TWII": bars(FLAT)}
    good = {"inst": inst_rows(DAYS, 80_000, 30_000), "margin": [], "holding": []}
    res = screen_market(tw, prices, {"A.TW": GOOD_INFO, "B.TW": GOOD_INFO}, cfg, {"A.TW": good})
    assert res["data_status"]["chips"] == 1 and res["data_status"]["prices"] == 2


def test_us_fundamentals_survives_finmind_rate_limit(tmp_path, monkeypatch):
    from stock_screener import chips, data
    from stock_screener.cli import main

    def limited(self, name, **kw):
        raise chips.RateLimited("FinMind: Requests reach the upper limit.")

    monkeypatch.setattr(chips.FinMindSource, "dataset", limited)
    monkeypatch.setattr(data.YahooSource, "info", lambda self, s: {"shortName": s, "returnOnEquity": 0.2})
    (tmp_path / "us_fundamentals.json").write_text(json.dumps(
        {"stocks": {"ZZZQ": {"n": "Old Co", "d": "2026-01-01"}}}), encoding="utf-8")
    assert main(["us-fundamentals", "--data-dir", str(tmp_path), "--max", "100", "--minutes", "1"]) == 0
    stocks = json.loads((tmp_path / "us_fundamentals.json").read_text(encoding="utf-8"))["stocks"]
    assert "ZZZQ" in stocks and stocks["ZZZQ"]["d"] != "2026-01-01"


def test_video_animation_helpers():
    from stock_screener import video as V
    from stock_screener.scoring import spark

    assert V.ease(0) == 0 and V.ease(1) == 1 and V.ease(2) == 1 and V.back(1) == pytest.approx(1)
    assert V.short(615.46) == "615.5" and V.short(1050) == "1,050" and V.short(12.345) in ("12.35", "12.34")
    df = pd.DataFrame({"Close": [float(x) for x in range(1, 201)]})
    assert spark(df) == [float(x) for x in range(81, 201)] and spark(None) == []
    cues, secs, sound, env = V.plan([[("小凱", "第1名是哪一檔?"), ("小雅", "是台積電!")]], [5.0])
    assert sound is None and secs[0] >= 5.0 and cues[0][1].start > cues[0][0].end
    assert set(env) == {"小凱", "小雅"} and env["小雅"].max() > 0
    sc = V.Scene("pick", secs[0], cues[0])
    assert sc.beat(1) == cues[0][1].start and sc.beat(5, 2.0) == 2.0
