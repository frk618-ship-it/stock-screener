"""Command line: ``python -m stock_screener run | diagnose | site | explain``."""

from __future__ import annotations

import argparse
import copy
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config, load_config
from .data import Source, load_fundamentals
from .diagnose import diagnose_row, load_store, save_store, specs_of
from .report import build_snapshot, load_latest, write_reports
from .resolve import Resolver, load_tw_list, parse_queries
from .scoring import screen_market

log = logging.getLogger("stock_screener")
TZ = ZoneInfo("Asia/Taipei")


@dataclass
class Sources:
    yahoo: Source
    finmind: object | None = None             # chips.FinMindSource; None = 不抓籌碼
    tw_list: list[list[str]] = field(default_factory=list)


def _industries(tw_list: list[list[str]], symbols) -> dict[str, str]:
    by_id = {s[0]: s[3] for s in tw_list if s[3]}
    return {sym: by_id[sym.split(".")[0]] for sym in symbols if sym.split(".")[0] in by_id}


def _fetch(cfg: Config, src: Sources, by_market: dict[str, list[str]], cache_path: Path | None, today,
           fetched: dict[str, str] | None = None):
    """Prices (with benchmarks), fundamentals, 台股籌碼 and industry names for these symbols."""
    from .chips import load_chips

    symbols = list(dict.fromkeys(s for syms in by_market.values() for s in syms))
    bench = [cfg.markets[k].benchmark for k in by_market if cfg.markets[k].benchmark]
    prices = src.yahoo.history(list(dict.fromkeys(symbols + bench)), cfg.history)
    infos = load_fundamentals(symbols, src.yahoo, cache_path, cfg.fundamentals_max_age_days, today, fetched=fetched)
    tw = [s for k, syms in by_market.items() if cfg.markets[k].weights.get("chip", 0) > 0 for s in syms]
    chips = load_chips(list(dict.fromkeys(tw)), src.finmind, today) if src.finmind and tw else {}
    return prices, infos, chips, _industries(src.tw_list, symbols)


def _score_extra(cfg: Config, key: str, stocks: dict[str, str], data, reference: dict) -> list[dict]:
    """Score stocks outside the ranking; the diagnosis compares them with ``reference`` (a screened market)."""
    m = copy.copy(cfg.markets[key])
    m.stocks = stocks
    prices, infos, chips, inds = data
    if reference.get("chip_note"):      # 參考的選股結果沒計籌碼面:診斷也不計,分數才能比較
        chips, floor = {}, 1.0
    else:
        floor = 0.0
    rows = screen_market(m, prices, infos, cfg, chips, inds, min_chip_coverage=floor)["rows"]
    for r in rows:
        r.pop("rank", None), r.pop("pick", None)
        r["diagnosis"] = diagnose_row(r, reference, cfg, specs_of(cfg.markets[key]))
    return rows


def _fundamentals_age(status: dict, stocks, fetched: dict[str, str], today, max_age_days: int) -> None:
    """Oldest fundamentals fetch date of the market, and how many stocks kept data older than the
    cache age (the refresh failed and the last complete answer was reused)."""
    from .report import data_status_text

    dates = [fetched[s] for s in stocks if s in fetched]
    status["fund_oldest"] = min(dates) if dates else None
    if today is not None:
        cutoff = (today - timedelta(days=max_age_days)).isoformat()
        status["fund_kept"] = sum(1 for d in dates if d < cutoff)
    status["text"] = data_status_text(status)


def run_screen(cfg: Config, src: Sources, market_keys: list[str], cache_path: Path | None, today=None,
               extra: dict[str, dict[str, str]] | None = None) -> tuple[list[dict], dict[str, list[dict]]]:
    """Screen ``market_keys``. ``extra``: market -> {symbol: name} scored with the same rules but
    outside the ranking (stored diagnoses). Returns (screened markets, extra rows per market)."""
    extra = extra or {}
    by_market = {k: [*cfg.markets[k].stocks, *extra.get(k, {})] for k in market_keys}
    fetched: dict[str, str] = {}
    data = _fetch(cfg, src, by_market, cache_path, today, fetched)
    results, extra_rows = [], {}
    for k in market_keys:
        m = cfg.markets[k]
        res = screen_market(m, data[0], data[1], cfg, data[2], data[3])
        _fundamentals_age(res["data_status"], m.stocks, fetched, today, cfg.fundamentals_max_age_days)
        for r in res["rows"]:
            r["diagnosis"] = diagnose_row(r, res, cfg, specs_of(m))
        results.append(res)
        wanted = extra.get(k, {})
        rows = [r for r in res["rows"] if r["symbol"] in wanted]
        others = {s: n for s, n in wanted.items() if s not in m.stocks}
        if others:
            rows += _score_extra(cfg, k, others, data, res)
        if rows:
            extra_rows[k] = rows
    return results, extra_rows


def diagnose_symbols(cfg: Config, src: Sources, wanted: dict[str, dict[str, str]], cache_path: Path | None,
                     today, snapshot: dict | None) -> dict[str, list[dict]]:
    """Fetch data only for ``wanted`` and compare with the latest screening (``snapshot``);
    a stock in the latest screening is taken from it as is when the snapshot is from ``today``."""
    by_key = {m["key"]: m for m in (snapshot or {}).get("markets", [])}
    fresh = snapshot is not None and snapshot.get("date") == (today.isoformat() if today else None)
    out: dict[str, list[dict]] = {}
    todo: dict[str, dict[str, str]] = {}
    for k, stocks in wanted.items():
        ref_rows = {r["symbol"]: r for r in (by_key.get(k) or {}).get("rows", [])}
        for sym, name in stocks.items():
            if fresh and sym in ref_rows and ref_rows[sym].get("diagnosis"):
                out.setdefault(k, []).append(ref_rows[sym])
            else:
                todo.setdefault(k, {})[sym] = name
    if todo:
        data = _fetch(cfg, src, {k: list(v) for k, v in todo.items()}, cache_path, today)
        for k, stocks in todo.items():
            ref = by_key.get(k) or {"key": k, "name": cfg.markets[k].name, "rows": []}
            out.setdefault(k, []).extend(_score_extra(cfg, k, stocks, data, ref))
    return out


def _store_rows(store: dict, extra_rows: dict[str, list[dict]], run_date: str, requested: set[str] = frozenset(),
                stamp: str = "") -> None:
    from .report import _clean

    for mk, rows in extra_rows.items():
        for r in rows:
            prev = store.get(r["symbol"], {})
            store[r["symbol"]] = {"date": run_date, "market": mk,
                                  "requested": stamp if r["symbol"] in requested else prev.get("requested", run_date),
                                  "row": _clean(r)}


def make_sources(cfg: Config, data_dir: Path, today, with_chips: bool = True) -> Sources:
    from .chips import FinMindSource
    from .data import YahooSource

    fm = FinMindSource()
    tw_list = load_tw_list(data_dir / "tw_stocks.json", fm.stock_list, today)
    need_chips = with_chips and any(m.weights.get("chip", 0) > 0 for m in cfg.markets.values())
    return Sources(YahooSource(), fm if need_chips else None, tw_list)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="stock_screener", description="台股 / 美股績優股選股:技術指標 + 財務指標 + 籌碼(台股)")
    p.add_argument("-c", "--config", default="config/stock_screener.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="抓資料、評分、選股,輸出報告(同時更新已診斷過的個股)")
    r.add_argument("-m", "--market", nargs="+", help="只跑這些市場(tw / us),預設全部")
    r.add_argument("-o", "--out", default="reports/stocks", help="報告資料夾")
    r.add_argument("--data-dir", default="data/stock_screener", help="快取資料夾(財務資料、台股清單)")
    r.add_argument("--no-llm", action="store_true", help="不呼叫 Claude 撰寫點評")
    r.add_argument("--no-chips", action="store_true", help="不抓台股籌碼資料")
    r.add_argument("--no-news", action="store_true", help="不抓 Google News 消息面")
    r.add_argument("--model", help="Claude 模型 ID(預設 claude-opus-5-5 或 STOCK_SCREENER_MODEL)")
    r.add_argument("--site", help="同時輸出網頁到此資料夾,例如 site/stocks")

    d = sub.add_parser("diagnose", help="個股診斷:輸入股票代號或公司名稱,判斷是否為績優股")
    d.add_argument("stocks", nargs="+", help="例如:2330 聯發科 AAPL 輝達(可用空白或逗號分隔)")
    d.add_argument("-o", "--out", default="reports/stocks")
    d.add_argument("--data-dir", default="data/stock_screener")
    d.add_argument("--save", action="store_true", help="把結果存進 diagnoses.json(網頁會顯示)")
    d.add_argument("--no-chips", action="store_true")
    d.add_argument("--json", action="store_true", help="輸出 JSON")

    s = sub.add_parser("site", help="用最近一次的結果產生靜態網頁")
    s.add_argument("-i", "--input", default="reports/stocks")
    s.add_argument("-o", "--out", default="site/stocks")
    s.add_argument("--data-dir", default="data/stock_screener")
    s.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""),
                   help="GitHub repo(owner/name)")
    s.add_argument("--video", action="store_true", help="同時產生精選股影片(需要 ffmpeg 與中文字型)")

    u = sub.add_parser("us-fundamentals", help="更新網頁即時診斷用的美股財務資料(Yahoo,每次更新最舊的一批)")
    u.add_argument("--data-dir", default="data/stock_screener")
    u.add_argument("--min-cap", type=float, default=5e9, help="市值下限(美元),預設 50 億")
    u.add_argument("--max", type=int, default=300, help="本次最多更新幾檔")
    u.add_argument("--minutes", type=float, default=30, help="最多執行幾分鐘")

    t = sub.add_parser("tw-fundamentals", help="更新產業排名用的台股財務資料(Yahoo,每次更新最舊的一批)")
    t.add_argument("--data-dir", default="data/stock_screener")
    t.add_argument("--max", type=int, default=400, help="本次最多更新幾檔")
    t.add_argument("--minutes", type=float, default=30, help="最多執行幾分鐘")

    g = sub.add_parser("sectors", help="產業(類股)績優排名:台股全部上市櫃普通股、美股市值約 50 億美元以上")
    g.add_argument("-m", "--market", nargs="+", help="只跑這些市場(tw / us),預設全部")
    g.add_argument("-o", "--out", default="reports/stocks")
    g.add_argument("--data-dir", default="data/stock_screener")

    b = sub.add_parser("backtest", help="台股權重回測:比較技術 / 財務 / 籌碼不同權重組合的選股績效")
    b.add_argument("--start", default="2023-01-01", help="第一次評分的月份")
    b.add_argument("--end", default="", help="最後一個月底(預設今天)")
    b.add_argument("--cache", default="data/backtest_cache", help="FinMind 歷史資料快取資料夾")
    b.add_argument("-o", "--out", default="reports/backtest")
    b.add_argument("--data-dir", default="data/stock_screener")

    b.add_argument("--vibe", action="store_true", help="完成後接著用 Vibe-Trading 台股引擎模擬實際交易(vibe-backtest)")

    vb = sub.add_parser("vibe-backtest", help="績優股回測:把權重回測的每月持股交給 Vibe-Trading 台股引擎模擬實際買賣")
    vb.add_argument("--result", default="reports/backtest/result.json", help="權重回測的結果(backtest 產生)")
    vb.add_argument("-o", "--out", default="reports/backtest/vibe.json")
    vb.add_argument("--sets", nargs="+", help="只跑這些權重組合(預設全部)")
    vb.add_argument("--work", default="data/vibe_runs", help="Vibe-Trading run 資料夾(暫存)")

    lb = sub.add_parser("levels-backtest", help="台股進出場點位回測:同一份選股名單,比較照點位進出與月底直接買進")
    lb.add_argument("--start", default="2023-01-01", help="第一次評分的月份")
    lb.add_argument("--end", default="", help="最後一個月底(預設今天)")
    lb.add_argument("--cache", default="data/backtest_cache", help="FinMind 歷史資料快取資料夾")
    lb.add_argument("-o", "--out", default="reports/backtest/levels")
    lb.add_argument("--data-dir", default="data/stock_screener")

    tr = sub.add_parser("track", help="歷史精選績效追蹤:更新每份報告精選股發布後的報酬(reports/stocks/track.json)")
    tr.add_argument("-i", "--input", default="reports/stocks")

    e = sub.add_parser("explain", help="顯示單一股票在最近一次結果中的評分細節")
    e.add_argument("symbol")
    e.add_argument("-i", "--input", default="reports/stocks")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("yfinance", "peewee", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING if args.verbose else logging.CRITICAL)

    if args.command == "run":
        return _run(p, args)
    if args.command == "diagnose":
        return _diagnose(args)
    if args.command == "site":
        from .page import write_site

        snap = load_latest(Path(args.input))
        store = load_store(Path(args.input) / "diagnoses.json")
        tw_list = load_tw_list(Path(args.data_dir) / "tw_stocks.json", None)
        cfg = load_config(args.config)
        page = write_site(snap, Path(args.out), Path(args.input), store, tw_list, args.repo, cfg.us_aliases,
                          us_store=_us_store(Path(args.data_dir)), cfg=cfg, video=args.video)
        print(f"網頁:{page}" + ("" if snap else "(尚無選股結果,輸出佔位頁)"))
        return 0
    if args.command == "us-fundamentals":
        return _us_fundamentals(args)
    if args.command == "tw-fundamentals":
        return _tw_fundamentals(args)
    if args.command == "sectors":
        return _sectors(args)
    if args.command in ("backtest", "levels-backtest"):
        code = _backtest(args)
        if code or not getattr(args, "vibe", False):
            return code
        args.result, args.out, args.sets, args.work = str(Path(args.out) / "result.json"), str(Path(args.out) / "vibe.json"), None, "data/vibe_runs"
        return _vibe(args)
    if args.command == "vibe-backtest":
        return _vibe(args)
    if args.command == "track":
        data = _track(Path(args.input))
        if not data:
            print("尚無選股結果")
            return 1
        for m in data["markets"]:
            s = m["summary"]
            pc = lambda v: "—" if v is None else f"{v * 100:+.2f}%"
            print(f"{m['name']}:追蹤 {s['tracked']} / {s['picks']} 筆,平均報酬 {pc(s['avg_ret'])},"
                  f"大盤 {pc(s['avg_bench'])},超額 {pc(s['avg_excess'])}")
        return 0
    if args.command == "explain":
        snap = load_latest(Path(args.input))
        if not snap:
            print("尚無選股結果,請先執行 run")
            return 1
        for m in snap["markets"]:
            for row in m["rows"]:
                if row["symbol"].upper() == args.symbol.upper():
                    _explain(row)
                    return 0
        print(f"找不到 {args.symbol}")
        return 1
    return 2


def _run(p, args) -> int:
    cfg = load_config(args.config)
    keys = args.market or list(cfg.markets)
    unknown = [k for k in keys if k not in cfg.markets]
    if unknown:
        p.error(f"未知的市場:{', '.join(unknown)}(可用:{', '.join(cfg.markets)})")
    today = datetime.now(TZ).date()
    data_dir, out = Path(args.data_dir), Path(args.out)
    src = make_sources(cfg, data_dir, today, with_chips=not args.no_chips)
    store_path = out / "diagnoses.json"
    store = load_store(store_path)
    extra: dict[str, dict[str, str]] = {}
    for sym, e in store.items():                     # 每天順便更新診斷過的個股
        if e["market"] in keys:
            extra.setdefault(e["market"], {})[sym] = e["row"]["name"]
    markets, extra_rows = run_screen(cfg, src, keys, data_dir / "fundamentals.json", today, extra)
    if not args.no_news:
        attach_news(cfg, markets, extra_rows)
    commentary = None
    if not args.no_llm and os.environ.get("ANTHROPIC_API_KEY"):
        from .commentary import write_commentary

        commentary = write_commentary(markets, model=args.model)
    elif not args.no_llm:
        log.info("未設定 ANTHROPIC_API_KEY,略過 Claude 點評")
    snap = build_snapshot(markets, cfg, today.isoformat(), commentary)
    js, md = write_reports(snap, out)
    _track(out, src.yahoo)
    if store:
        _store_rows(store, extra_rows, today.isoformat())
        save_store(store_path, store)
    if args.site:
        from .page import write_site

        write_site(snap, Path(args.site), out, store, src.tw_list, os.environ.get("GITHUB_REPOSITORY", ""), cfg.us_aliases,
                   us_store=_us_store(data_dir), cfg=cfg)
    _summary(snap)
    print(f"\n報告:{md}\n資料:{js}")
    empty = [m["name"] for m in snap["markets"] if not any(r["score"] is not None for r in m["rows"])]
    if empty:
        log.error("這些市場沒有任何股票算出綜合分數(資料來源可能失敗):%s", "、".join(empty))
        return 1
    return 0


def _track(reports_dir: Path, source=None) -> dict | None:
    """歷史精選績效追蹤;抓不到價格時不影響選股結果。"""
    from .track import update

    try:
        if source is None:
            from .data import YahooSource

            source = YahooSource()
        return update(reports_dir, source)
    except Exception as exc:                                   # 網路或資料問題:保留上一次的 track.json
        log.warning("績效追蹤更新失敗:%s", exc)
        return None


def attach_news(cfg: Config, markets: list[dict], extra_rows: dict[str, list[dict]], fetch=None) -> None:
    """消息面:每檔股票的 Google News 近 N 天新聞評比,存在 row["news"](不影響綜合分數)。"""
    from .news import fetch_news

    want = set(cfg.news.get("markets") or [])
    for m in markets:
        if m["key"] not in want:
            continue
        rows = m["rows"] + [r for r in extra_rows.get(m["key"], []) if r not in m["rows"]]
        kw = {"aliases": {str(k): v for k, v in (cfg.news.get("aliases") or {}).items()},
              "exclude": {str(k): v for k, v in (cfg.news.get("exclude") or {}).items()}} if fetch is None else {}
        got = (fetch or fetch_news)({r["symbol"]: r["name"] for r in rows}, days=int(cfg.news.get("days", 3)), **kw)
        for r in rows:
            if r["symbol"] in got:
                r["news"] = got[r["symbol"]]
        m["news_note"] = "" if got else "本次無法取得 Google News 新聞,消息面暫缺"


def _us_store(data_dir: Path) -> dict:
    from .usfund import load

    return load(data_dir / "us_fundamentals.json")


def _us_fundamentals(args) -> int:
    import time

    from .chips import FinMindSource, RateLimited
    from .data import YahooSource
    from .usfund import refresh, universe

    cfg = load_config(args.config)
    today = datetime.now(TZ).date()
    path = Path(args.data_dir) / "us_fundamentals.json"
    try:
        names = universe(FinMindSource().dataset("USStockInfo"), args.min_cap)
    except RateLimited as exc:      # FinMind 額度用完:沿用上次的美股清單,照樣更新財務資料
        from .usfund import load as load_store

        names = {s: e.get("n", s) for s, e in load_store(path).get("stocks", {}).items()}
        log.warning("%s;沿用上次的美股清單(%d 檔)", exc, len(names))
    for m in cfg.markets.values():
        if m.key == "us":
            for s, n in m.stocks.items():
                names.setdefault(s, n)
    if not names:
        print("取不到美股清單")
        return 1
    store = refresh(path, names, YahooSource().info, today,
                    max_fetch=args.max, deadline=time.time() + args.minutes * 60)
    have = sum(1 for e in store["stocks"].values() if e.get("m"))
    print(f"美股財務資料:{have} / {len(names)} 檔有資料")
    return 0


def _tw_fundamentals(args) -> int:
    import time

    from .chips import FinMindSource
    from .data import YahooSource
    from .sectors import tw_universe
    from .usfund import refresh

    today = datetime.now(TZ).date()
    data_dir = Path(args.data_dir)
    members = tw_universe(load_tw_list(data_dir / "tw_stocks.json", FinMindSource().stock_list, today))
    if not members:
        print("取不到台股清單")
        return 1
    store = refresh(data_dir / "tw_fundamentals.json", {s: n for s, (n, _) in members.items()}, YahooSource().info,
                    today, max_fetch=args.max, deadline=time.time() + args.minutes * 60, keep_name=True, label="台股")
    have = sum(1 for e in store["stocks"].values() if e.get("m"))
    print(f"台股財務資料:{have} / {len(members)} 檔有資料")
    return 0


def _sectors(args) -> int:
    from .data import YahooSource
    from .sectors import US_SECTORS, rank_market, save, tw_universe
    from .usfund import load

    cfg = load_config(args.config)
    today = datetime.now(TZ).date()
    data_dir, out = Path(args.data_dir), Path(args.out)
    keys = [k for k in (args.market or ["tw", "us"]) if k in cfg.markets]
    snap = load_latest(out)
    picks = {s for m in (snap or {}).get("markets", []) for s in m.get("picks", [])}
    members: dict[str, dict] = {}
    stores: dict[str, dict] = {}
    if "tw" in keys:
        stores["tw"] = load(data_dir / "tw_fundamentals.json")["stocks"]
        members["tw"] = {s: v for s, v in tw_universe(load_tw_list(data_dir / "tw_stocks.json", None)).items()
                         if (stores["tw"].get(s) or {}).get("m")}
    if "us" in keys:
        stores["us"] = load(data_dir / "us_fundamentals.json")["stocks"]
        members["us"] = {s: (e.get("n", s), US_SECTORS.get(e.get("s", ""), e.get("s", "")))
                         for s, e in stores["us"].items() if e.get("m") and e.get("s")}
    src = YahooSource()
    result = {"date": today.isoformat(), "min_score": cfg.min_score, "markets": []}
    for k in keys:
        syms = list(members.get(k, {}))
        if not syms:
            continue
        bench_sym = cfg.markets[k].benchmark
        prices = src.history(syms + [bench_sym], cfg.history)
        bench = prices.get(bench_sym)
        res = rank_market(cfg, k, members[k], stores[k], prices,
                          bench["Close"] if bench is not None and not bench.empty else None, picks)
        result["markets"].append(res)
        print(f"{res['name']}:{res['stocks']} 檔、{len(res['industries'])} 個產業;績優股 "
              f"{sum(g['good'] for g in res['industries'])} 檔")
    if not result["markets"]:
        print("沒有財務資料,請先執行 tw-fundamentals / us-fundamentals")
        return 1
    save(out / "sectors.json", result)
    return 0


def _backtest(args) -> int:
    import json

    from . import backtest as bt
    from .data import YahooSource

    cfg = load_config(args.config)
    today = datetime.now(TZ).date()
    mk = cfg.markets["tw"]
    data_start = (date.fromisoformat(args.start) - timedelta(days=600)).isoformat()   # 季報 TTM 與年增率需要前兩年
    raw = bt.fetch_finmind([s.split(".")[0] for s in mk.stocks], Path(args.cache), data_start)
    prices = YahooSource().history(list(mk.stocks) + [mk.benchmark, "0050.TW"], "6y")
    tw = load_tw_list(Path(args.data_dir) / "tw_stocks.json", None)
    industries = {s[0] + (".TW" if s[2] == "twse" else ".TWO"): s[3] for s in tw if len(s) > 3}
    if args.command == "levels-backtest":
        from . import levels_backtest as lbt

        res = lbt.run(cfg, raw, prices, industries, args.start, args.end or today.isoformat())
        render = lbt.render_markdown
    else:
        res = bt.run(cfg, raw, prices, industries, args.start, args.end or today.isoformat())
        render = bt.render_markdown
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    md = render(res)
    (out / "README.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


def _vibe(args) -> int:
    import json
    import shutil

    from . import vibe

    result = json.loads(Path(args.result).read_text(encoding="utf-8"))
    if "rebalance_dates" not in result or not all("holdings" in s for s in result["sets"].values()):
        print(f"{args.result} 沒有每月持股,請先重新執行 python -m stock_screener backtest")
        return 1
    cfg = load_config(args.config)
    names = {**cfg.markets["tw"].stocks}
    work = Path(args.work)
    shutil.rmtree(work, ignore_errors=True)
    res = vibe.run_all(result, work, args.sets, names)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for s in res["strategies"]:
        m = s["metrics"]
        print(f"{s['name']}: 總報酬 {m['total_return']:+.1%}  年化 {m['annual_return']:+.1%}  夏普 {m['sharpe']:.2f}  "
              f"最大回撤 {m['max_drawdown']:.1%}  0050 {m['benchmark_return']:+.1%}")
    for k, e in res["errors"].items():
        print(f"{k}: 失敗 {e}")
    return 0 if res["strategies"] else 1


def _diagnose(args) -> int:
    from .report import _clean

    cfg = load_config(args.config)
    today = datetime.now(TZ).date()
    data_dir, out = Path(args.data_dir), Path(args.out)
    src = make_sources(cfg, data_dir, today, with_chips=not args.no_chips)
    known = {s: n for m in cfg.markets.values() for s, n in m.stocks.items()}
    resolver = Resolver(src.tw_list, cfg.us_aliases, known=known)
    resolved = [resolver.resolve(q) for q in parse_queries(args.stocks)]
    ok = [r for r in resolved if r.symbol and r.market in cfg.markets]
    for r in resolved:
        if r.symbol and r.market not in cfg.markets:
            r.error = f"設定檔沒有 {r.market} 市場"
    extra: dict[str, dict[str, str]] = {}
    for r in ok:
        extra.setdefault(r.market, {})[r.symbol] = r.name
    rows_by_symbol: dict[str, dict] = {}
    if extra:
        extra_rows = diagnose_symbols(cfg, src, extra, data_dir / "fundamentals.json", today, load_latest(out))
        rows_by_symbol = {row["symbol"]: _clean(row) for rows in extra_rows.values() for row in rows}
        if args.save:
            store_path = out / "diagnoses.json"
            store = load_store(store_path)
            stamp = datetime.now(TZ).isoformat(timespec="seconds")
            _store_rows(store, {mk: [rows_by_symbol[s] for s in syms if s in rows_by_symbol]
                                for mk, syms in extra.items()}, today.isoformat(), set(rows_by_symbol), stamp)
            save_store(store_path, store)

    if args.json:
        import json

        print(json.dumps([{"query": r.query, "symbol": r.symbol, "error": r.error, "note": r.note,
                           "row": rows_by_symbol.get(r.symbol or "")} for r in resolved], ensure_ascii=False, indent=1))
    else:
        for r in resolved:
            _print_diagnosis(r, rows_by_symbol.get(r.symbol or ""))
    return 0 if rows_by_symbol else 1


def _print_diagnosis(res, row: dict | None) -> None:
    print("\n" + "=" * 60)
    if res.error or row is None:
        print(f"{res.query}:{res.error or '沒有資料'}")
        return
    d = row["diagnosis"]
    print(f"{row['symbol']} {row['name']}({row.get('industry') or row.get('sector') or ''})  →  【{d['level']}】")
    if res.note:
        print(f"  ({res.note})")
    print("  " + d["summary"])
    if d["strengths"]:
        print("  優勢:" + ";".join(f"{x['label']} {x['value']}" for x in d["strengths"]))
    if d["weaknesses"]:
        print("  弱點:" + ";".join(f"{x['label']} {x['value']}" for x in d["weaknesses"]))
    sig = row["technical"].get("signals", []) + (row.get("chip") or {}).get("signals", [])
    if sig:
        print("  訊號:" + "、".join(sig))
    lv = row.get("levels")
    if lv:
        print(f"  點位:進場 {lv['entry_low']:g}–{lv['entry_high']:g}、停損 {lv['stop']:g}、目標 {lv['target']:g}({lv['note']})")


def _summary(snap: dict) -> None:
    for m in snap["markets"]:
        rows = {r["symbol"]: r for r in m["rows"]}
        print(f"\n== {m['name']} 精選 {len(m['picks'])} 檔(共評分 {len(m['rows'])} 檔)")
        if (m.get("data_status") or {}).get("text"):
            print(m["data_status"]["text"])
        for i, sym in enumerate(m["picks"], 1):
            r = rows[sym]
            chip = (r.get("chip") or {}).get("score")
            print(f"{i:>2}. {sym:<10} {r['name']:<12} 綜合 {r['score']:>5.1f}  技術 {r['technical']['score']:>5.1f}  "
                  f"財務 {r['fundamental']['score']:>5.1f}" + (f"  籌碼 {chip:>5.1f}" if chip is not None else "")
                  + f"  {'、'.join(r['technical']['signals'] + (r.get('chip') or {}).get('signals', []))}")


def _explain(row: dict) -> None:
    print(f"{row['symbol']} {row['name']}({row['sector']} / {row['industry']})")
    print(f"排名 #{row['rank']}  綜合 {row['score']}  {'★ 精選' if row['pick'] else ''}")
    if row.get("diagnosis"):
        print(f"診斷:{row['diagnosis']['level']} — {row['diagnosis']['summary']}")
    if row["excluded"]:
        print("未通過:" + "、".join(row["excluded"]))
    for label, key in (("技術面", "technical"), ("財務面", "fundamental"), ("籌碼面", "chip")):
        sec = row.get(key)
        if not sec:
            continue
        print(f"\n{label} {sec['score']}(資料涵蓋 {sec['coverage']:.0%})")
        for k, v in sec["parts"].items():
            print(f"  {k:<16} {'—' if v is None else f'{v * 100:5.0f}'}")
        print("  原始數值:" + ", ".join(f"{k}={v}" for k, v in sec["metrics"].items() if v is not None))
    sig = row["technical"]["signals"] + (row.get("chip") or {}).get("signals", [])
    if sig:
        print("\n訊號:" + "、".join(sig))
